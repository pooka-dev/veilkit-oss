"""Reversible and one-way masking for JSON and JSONL documents."""

from __future__ import annotations

import json as _stdlib_json
import re
from codecs import BOM_UTF8
from collections.abc import Iterable
from dataclasses import replace
from functools import partial
from math import isclose
from typing import Any, Literal

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetEntry, KeysetNotFoundError, KeysetReader, KeysetWriter
from .._length import LengthWidth, _load_length_document, _prepare_length_document
from .._policy import MaskMode, Policy, _whole_mode
from .._surfaces import SurfaceReport, _normalize_surface_items
from .._tokens import TokenMode, TokenProfile, _resolve_token_profile
from .._type_preserving import NumericBijection
from ..masking import (
    RedactStyle,
    VeiledFile,
    _Pseudonymizer,
    _extract_session,
    _redact_file,
    _veil_file,
)
from ..restoration import (
    _effective_unveil_mode,
    _load_keyset_record,
    _restoration_edits,
)
from ._preview import TextMatch, UnitRecorder, document_detector, labeled_matches

_LIMIT = 16 * 1024 * 1024
_MAX_DEPTH = 128
_BLANK_LINE = object()
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)?")
_SIMPLE_KEY_RE = re.compile(r"^[^.\[\]\"'\\]+$")
JsonlMode = bool | Literal["auto"]
NumericMode = Literal["token", "preserve_type"]
_PathStep = tuple[str, Any]  # ("key", str) | ("any_key", None) | ("index", int) | ("any_index", None)
_PathToken = tuple[str, Any]  # ("key", str) | ("index", int)
_STEP_RE = re.compile(
    r'\.([^.\[\]]+)|\[(\*|[0-9]+|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')\]'
)


def _reject_constant(token: str) -> Any:
    raise ValueError(f"Unsupported non-standard JSON constant: {token}")


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _unescape_quoted_key(raw_quoted: str) -> str:
    quote = raw_quoted[0]
    inner = raw_quoted[1:-1]
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in (quote, "\\"):
                out.append(nxt)
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_selector(selector: str) -> tuple[_PathStep, ...]:
    if not isinstance(selector, str) or not selector.strip():
        raise ValueError("JSON path selector must be a nonempty string")
    raw = selector.strip()
    if raw == "$":
        return ()
    if raw.startswith("$"):
        if not raw.startswith(("$.", "$[")):
            raise ValueError(f"Invalid JSON path selector: {selector!r}")
        work = raw[1:]
    elif raw.startswith(("[", ".")):
        work = raw
    else:
        work = "." + raw
    steps: list[_PathStep] = []
    pos = 0
    while pos < len(work):
        m = _STEP_RE.match(work, pos)
        if m is None:
            raise ValueError(f"Invalid JSON path selector: {selector!r}")
        key_part, bracket_part = m.group(1), m.group(2)
        if key_part is not None:
            if key_part == "*":
                steps.append(("any_key", None))
            else:
                steps.append(("key", key_part))
        else:
            if bracket_part == "*":
                steps.append(("any_index", None))
            elif bracket_part[0] in ('"', "'"):
                steps.append(("key", _unescape_quoted_key(bracket_part)))
            else:
                steps.append(("index", int(bracket_part)))
        pos = m.end()
    return tuple(steps)


def _compile_selectors(
    selectors: Iterable[str] | None, *, require_nonempty: bool = False
) -> tuple[tuple[_PathStep, ...], ...] | None:
    if selectors is None:
        return None
    if isinstance(selectors, (str, bytes)):
        raise TypeError("Path selectors must be an iterable of strings, not a single string")
    compiled = tuple(_parse_selector(s) for s in selectors)
    if not compiled:
        if require_nonempty:
            raise ValueError("include_paths must be nonempty when provided")
        return None
    return compiled


def _path_matches_prefix(
    path: tuple[_PathToken, ...], selector: tuple[_PathStep, ...]
) -> bool:
    """Return True if `selector` matches `path` or an ancestor container of `path`."""
    if len(selector) > len(path):
        return False
    for (pt, pv), (st, sv) in zip(path, selector):
        if st == "any_key":
            if pt != "key":
                return False
        elif st == "key":
            if pt != "key" or pv != sv:
                return False
        elif st == "any_index":
            if pt != "index":
                return False
        elif st == "index":
            if pt != "index" or pv != sv:
                return False
    return True


def _is_selected(
    path: tuple[_PathToken, ...],
    include: tuple[tuple[_PathStep, ...], ...] | None,
    exclude: tuple[tuple[_PathStep, ...], ...] | None,
) -> bool:
    if include is not None and not any(_path_matches_prefix(path, sel) for sel in include):
        return False
    if exclude is not None and any(_path_matches_prefix(path, sel) for sel in exclude):
        return False
    return True


def _format_path(path: tuple[_PathToken, ...]) -> str:
    """Human-readable JSONPath for TextMatch.unit."""
    if not path:
        return "$"
    parts = ["$"]
    for kind, val in path:
        if kind == "key":
            if val and _SIMPLE_KEY_RE.match(val):
                parts.append(f".{val}")
            else:
                escaped = val.replace("\\", "\\\\").replace('"', '\\"')
                parts.append(f'["{escaped}"]')
        else:
            parts.append(f"[{val}]")
    return "".join(parts)


def _format_pointer(path: tuple[_PathToken, ...]) -> str:
    """Unambiguous typed pointer for keyset transform lookup (collision-free)."""
    if not path:
        return "/"
    parts: list[str] = []
    for kind, val in path:
        if kind == "key":
            esc = val.replace("~", "~0").replace("/", "~1")
            parts.append(f"/k:{esc}")
        else:
            parts.append(f"/i:{val}")
    return "".join(parts)


def _decode_json_bytes(data: bytes) -> tuple[bytes, str]:
    data = _prepare_length_document(data)
    if len(data) > _LIMIT:
        raise ValueError("JSON input exceeds the 16 MiB limit")
    prefix = BOM_UTF8 if data.startswith(BOM_UTF8) else b""
    body = data[len(prefix) :]
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("JSON input must be valid UTF-8") from None
    return prefix, text


def _split_crlf_lines(text: str) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = []
    n = len(text)
    for m in _LINE_RE.finditer(text):
        chunk = m.group(0)
        if not chunk and m.start() == n:
            break
        if chunk.endswith("\r\n"):
            lines.append((chunk[:-2], "\r\n"))
        elif chunk.endswith("\n") or chunk.endswith("\r"):
            lines.append((chunk[:-1], chunk[-1]))
        else:
            lines.append((chunk, ""))
    return lines


def _load_records(
    text: str,
    *,
    jsonl: JsonlMode,
    strict_unique_keys: bool = True,
) -> tuple[bool, list[tuple[Any, str]]]:
    """Parse JSON or JSONL into (is_jsonl, [(value_or__BLANK_LINE, line_ending)])."""
    if jsonl not in (True, False, "auto"):
        raise ValueError("jsonl must be True, False, or 'auto'")
    pairs_hook = _unique_object_pairs if strict_unique_keys else None

    def loads(chunk: str) -> Any:
        try:
            return _stdlib_json.loads(
                chunk,
                parse_constant=_reject_constant,
                object_pairs_hook=pairs_hook,
            )
        except RecursionError:
            raise ValueError("JSON nesting exceeds supported depth") from None
        except _stdlib_json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON input: {exc.msg}") from None

    if jsonl is False:
        return False, [(loads(text), "")]

    if jsonl == "auto":
        try:
            val = loads(text)
            return False, [(val, "")]
        except ValueError:
            if "\n" not in text and "\r" not in text:
                raise

    # Parse JSONL splitting strictly on CR/LF/CRLF (not U+2028/U+2029/U+0085).
    records: list[tuple[Any, str]] = []
    parsed_any = False
    for body, ending in _split_crlf_lines(text):
        if not body.strip():
            records.append((_BLANK_LINE, body + ending))
            continue
        records.append((loads(body), ending))
        parsed_any = True
    if not parsed_any:
        raise ValueError("Invalid or empty JSONL input")
    return True, records


_WS_RE = re.compile(r"[ \t\n\r]*")
_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.DOTALL)
_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_Leaf = tuple[tuple[_PathToken, ...], str, int, int]


def _raw_records(text: str, jsonl: JsonlMode) -> tuple[bool, list[tuple[str | None, str]]]:
    """Validate JSON or JSONL and return each record's raw text with its line ending."""
    is_jsonl, parsed = _load_records(text, jsonl=jsonl, strict_unique_keys=True)
    if not is_jsonl:
        return False, [(text, "")]
    records: list[tuple[str | None, str]] = []
    for (body, ending), (value, _) in zip(_split_crlf_lines(text), parsed):
        records.append((None, body + ending) if value is _BLANK_LINE else (body, ending))
    return True, records


def _leaves(body: str) -> list[_Leaf]:
    """Return string and number literals with their paths, in document order."""
    leaves: list[_Leaf] = []

    def skip(position: int) -> int:
        return _WS_RE.match(body, position).end()  # type: ignore[union-attr]

    def literal(position: int) -> int:
        found = _STRING_RE.match(body, position)
        if found is None:
            raise ValueError("Invalid JSON input")
        return found.end()

    def value(position: int, path: tuple[_PathToken, ...], depth: int) -> int:
        if depth > _MAX_DEPTH:
            raise ValueError("JSON nesting exceeds the maximum depth of 128")
        position = skip(position)
        lead = body[position]
        if lead == "{":
            position = skip(position + 1)
            if body[position] == "}":
                return position + 1
            while True:
                end = literal(position)
                key = _stdlib_json.loads(body[position:end])
                position = skip(skip(end) + 1)
                position = skip(value(position, (*path, ("key", key)), depth + 1))
                if body[position] == ",":
                    position = skip(position + 1)
                    continue
                return position + 1
        if lead == "[":
            position = skip(position + 1)
            if body[position] == "]":
                return position + 1
            index = 0
            while True:
                position = skip(value(position, (*path, ("index", index)), depth + 1))
                index += 1
                if body[position] == ",":
                    position += 1
                    continue
                return position + 1
        if lead == '"':
            end = literal(position)
            leaves.append((path, "string", position, end))
            return end
        number = _NUMBER_RE.match(body, position)
        if number is not None and number.end() > position:
            leaves.append((path, "number", position, number.end()))
            return number.end()
        for word in ("true", "false", "null"):
            if body.startswith(word, position):
                return position + len(word)
        raise ValueError("Invalid JSON input")

    value(0, (), 0)
    return leaves


def _selected(
    path: tuple[_PathToken, ...],
    include: tuple[tuple[_PathStep, ...], ...] | None,
    exclude: tuple[tuple[_PathStep, ...], ...] | None,
) -> bool:
    if exclude is not None and path and any(_path_matches_prefix(path, s) for s in exclude):
        return False
    return _is_selected(path, include, exclude)


def _field_context(path: tuple[_PathToken, ...], *, quoted: bool) -> tuple[str, str]:
    for kind, name in reversed(path):
        if kind == "key":
            label = _stdlib_json.dumps(name, ensure_ascii=False)
            return (f'{label}: "', '"') if quoted else (f"{label}: ", "")
    return "", ""


def _encode_string(value: str, is_jsonl: bool) -> str:
    encoded = _stdlib_json.dumps(value, ensure_ascii=False)
    if is_jsonl:
        encoded = encoded.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return encoded


def _record_numeric_entry(
    veiler: _Pseudonymizer,
    original: str,
    masked: int | float | None,
    *,
    record_index: int,
    pointer: str,
    op: str = "numeric_bijection",
) -> None:
    if getattr(veiler, "_is_redactor", False) or veiler.token_mode == "length":
        return
    transform: dict[str, Any] = {"op": op, "line": record_index, "path": pointer}
    if masked is not None:
        transform["masked"] = masked
        transform["py_type"] = "int" if type(masked) is int else "float"
    veiler.entries.append(
        KeysetEntry(
            ordinal=len(veiler.entries) + 1,
            original=original,
            kind="NUMBER",
            data_type="number",
            token=None,
            transform=transform,
        )
    )


def _restore_typed_number(entry: KeysetEntry, raw: str) -> str:
    transform = entry.transform or {}
    expected = transform.get("masked")
    expected_py_type = transform.get("py_type")
    num = _stdlib_json.loads(raw)
    if type(expected) not in (int, float):
        raise ValueError("JSON type-preserving numeric value does not match keyset")
    if expected_py_type is not None and type(num).__name__ != expected_py_type:
        raise ValueError("JSON type-preserving numeric type does not match keyset")
    if isinstance(expected, int) and isinstance(num, int):
        matched = num == expected
    elif float(expected) == 0.0:
        matched = float(num) == 0.0
    else:
        matched = isclose(float(num), float(expected), rel_tol=1e-12, abs_tol=0.0)
    if not matched or not _NUMBER_RE.fullmatch(entry.original):
        raise ValueError("JSON type-preserving numeric value does not match keyset")
    return entry.original


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    jsonl: JsonlMode = "auto",
    include: tuple[tuple[_PathStep, ...], ...] | None = None,
    exclude: tuple[tuple[_PathStep, ...], ...] | None = None,
    whole: bool = False,
    numeric_mode: NumericMode = "token",
    veiler: _Pseudonymizer | None = None,
    bijection: NumericBijection | None = None,
    unveil_transforms: dict[tuple[int, str], KeysetEntry] | None = None,
    restored_transforms: set[tuple[int, str]] | None = None,
) -> bytes:
    # Only changed literals are replaced, so layout, key order, untouched
    # escapes and number spellings stay byte-identical.
    prefix, text = _decode_json_bytes(data)
    is_jsonl, records = _raw_records(text, jsonl)
    parts: list[str] = []
    record_idx = 0
    for line, (body, ending) in enumerate(records, 1):
        if body is None:
            parts.append(ending)
            continue
        record_idx += 1
        cursor = 0
        part = f"line:{line}" if is_jsonl else "json"
        for path, kind, start, end in _leaves(body):
            if not _selected(path, include, exclude):
                continue
            raw = body[start:end]
            key = (record_idx, _format_pointer(path))
            replacement: str | None = None
            if kind == "string":
                value = _stdlib_json.loads(raw)
                if veiler is None:
                    edits = edit(value, whole)
                    restored = apply_edits(value, edits) if edits else value
                    entry = unveil_transforms.get(key) if unveil_transforms else None
                    if entry is not None and entry.transform.get("op") == "number_token":
                        if not _NUMBER_RE.fullmatch(restored) or restored != entry.original:
                            raise ValueError("JSON number token does not match keyset")
                        replacement = restored
                        if restored_transforms is not None:
                            restored_transforms.add(key)
                    elif edits:
                        replacement = _encode_string(restored, is_jsonl)
                else:
                    context, suffix = _field_context(path, quoted=True)
                    edits = veiler.edits(
                        value, whole, context, suffix, (part, _format_path(path))
                    )
                    if edits:
                        replacement = _encode_string(apply_edits(value, edits), is_jsonl)
            elif unveil_transforms is not None:
                entry = unveil_transforms.get(key)
                if entry is not None and entry.transform.get("op") == "numeric_bijection":
                    replacement = _restore_typed_number(entry, raw)
                    if restored_transforms is not None:
                        restored_transforms.add(key)
            elif veiler is not None and numeric_mode == "preserve_type":
                assert bijection is not None
                fake = bijection.mask(_stdlib_json.loads(raw))
                _record_numeric_entry(
                    veiler, raw, fake, record_index=record_idx, pointer=key[1]
                )
                replacement = _stdlib_json.dumps(fake)
            elif veiler is not None:
                context, suffix = _field_context(path, quoted=False)
                edits = veiler.edits(
                    raw, whole, context, suffix, (part, _format_path(path))
                )
                if edits:
                    if veiler._session is not None:
                        raise ValueError(
                            "Masking a JSON number needs a per-file keyset or numeric_mode='preserve_type'"
                        )
                    # The number becomes a string token; unveil restores the bare number.
                    _record_numeric_entry(
                        veiler,
                        raw,
                        None,
                        record_index=record_idx,
                        pointer=key[1],
                        op="number_token",
                    )
                    replacement = _encode_string(apply_edits(raw, edits), is_jsonl)
            if replacement is not None:
                parts.append(body[cursor:start])
                parts.append(replacement)
                cursor = end
        parts.append(body[cursor:] + ending)
    out = prefix + "".join(parts).encode("utf-8")
    if len(out) > _LIMIT:
        raise ValueError("Rewritten JSON output exceeds the 16 MiB limit")
    return out


def preview(
    data: bytes,
    *,
    jsonl: JsonlMode = "auto",
    include_paths: Iterable[str] | None = None,
    exclude_paths: Iterable[str] | None = None,
    numeric_mode: NumericMode = "token",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> tuple[TextMatch, ...]:
    """Find matches in selected JSON/JSONL string and number values.

    With ``numeric_mode="preserve_type"`` every selected number is reported
    as ``NUMBER``; otherwise numbers are reported where detection finds them.
    """
    if numeric_mode not in ("token", "preserve_type"):
        raise ValueError("numeric_mode must be 'token' or 'preserve_type'")
    include = _compile_selectors(include_paths, require_nonempty=True)
    exclude = _compile_selectors(exclude_paths)
    detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    _, text = _decode_json_bytes(data)
    is_jsonl, records = _raw_records(text, jsonl)
    matches: list[TextMatch] = []
    for line, (body, _ending) in enumerate(records, 1):
        if body is None:
            continue
        part = f"line:{line}" if is_jsonl else "json"
        for path, kind, start, end in _leaves(body):
            if not _selected(path, include, exclude):
                continue
            raw = body[start:end]
            unit = _format_path(path)
            if kind == "number" and numeric_mode == "preserve_type":
                matches.append(TextMatch(part, unit, 0, len(raw), "NUMBER"))
                continue
            value = _stdlib_json.loads(raw) if kind == "string" else raw
            context, suffix = _field_context(path, quoted=kind == "string")
            for hit in labeled_matches(detect, value, context, suffix):
                matches.append(TextMatch(part, unit, hit.start, hit.end, hit.kind))
    return tuple(matches)


def _review_units(
    data: bytes,
    *,
    jsonl: JsonlMode = "auto",
    include_paths: Iterable[str] | None = None,
    exclude_paths: Iterable[str] | None = None,
) -> list[tuple[str, str, str, tuple[str, str] | None]]:
    recorder = UnitRecorder()
    _rewrite(
        data,
        recorder.edits,
        jsonl=jsonl,
        include=_compile_selectors(include_paths, require_nonempty=True),
        exclude=_compile_selectors(exclude_paths),
        veiler=recorder,  # type: ignore[arg-type]
    )
    # Object keys are source text, so review plans locate values by unit only.
    return [
        (context, value, suffix, None if label is None else (label[0], None))
        for context, value, suffix, label in recorder.units
    ]


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    jsonl: JsonlMode = "auto",
    include_paths: Iterable[str] | None = None,
    exclude_paths: Iterable[str] | None = None,
    mode: MaskMode = "detect",
    numeric_mode: NumericMode = "token",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    token_mode: TokenMode | None = None,
    token_profile: TokenProfile | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> VeiledFile:
    """Veil JSON or JSONL leaf values while preserving document structure and keys."""
    whole = _whole_mode(mode)
    if numeric_mode not in ("token", "preserve_type"):
        raise ValueError("numeric_mode must be 'token' or 'preserve_type'")
    include = _compile_selectors(include_paths, require_nonempty=True)
    exclude = _compile_selectors(exclude_paths)
    session = _extract_session(store)
    if session is not None and numeric_mode == "preserve_type":
        raise ValueError(
            "JSON numeric_mode='preserve_type' requires a per-file keyset store, not a shared VeilSession"
        )
    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        token_profile=token_profile,
        preserve_newlines=preserve_newlines,
        width=width,
        detector=detector,
        allowlist=allowlist,
        session=session,
    )
    if veiler.token_mode == "length" and numeric_mode == "preserve_type":
        raise ValueError(
            "JSON numeric_mode='preserve_type' requires token_mode='key' or 'semantic'"
        )
    bijection = NumericBijection() if numeric_mode == "preserve_type" else None
    result = _veil_file(
        data,
        store,
        partial(
            _rewrite,
            jsonl=jsonl,
            include=include,
            exclude=exclude,
            whole=whole,
            numeric_mode=numeric_mode,
            veiler=veiler,
            bijection=bijection,
        ),
        veiler,
        kind="json",
    )
    covered = ["json_strings"]
    if numeric_mode == "preserve_type":
        covered.append("json_numbers")
    omitted = ["json_keys"]
    if include is not None:
        omitted.append("unselected_paths")
    if exclude is not None:
        omitted.append("excluded_paths")
    if numeric_mode == "token":
        omitted.append("json_numbers")
    report = SurfaceReport(
        covered=_normalize_surface_items(covered),
        omitted=_normalize_surface_items(omitted),
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    jsonl: JsonlMode = "auto",
    include_paths: Iterable[str] | None = None,
    exclude_paths: Iterable[str] | None = None,
    mode: MaskMode = "detect",
    numeric_mode: NumericMode = "token",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    style: RedactStyle = "length",
    label: str | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> bytes:
    """One-way redact JSON or JSONL leaf values without a keyset store."""
    whole = _whole_mode(mode)
    if numeric_mode not in ("token", "preserve_type"):
        raise ValueError("numeric_mode must be 'token' or 'preserve_type'")
    include = _compile_selectors(include_paths, require_nonempty=True)
    exclude = _compile_selectors(exclude_paths)
    redactor = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode="length",
        preserve_newlines=preserve_newlines,
        width=width,
        redact_style=style,
        redact_label=label,
        detector=detector,
        allowlist=allowlist,
    )
    bijection = NumericBijection() if numeric_mode == "preserve_type" else None
    return _redact_file(
        data,
        partial(
            _rewrite,
            jsonl=jsonl,
            include=include,
            exclude=exclude,
            whole=whole,
            numeric_mode=numeric_mode,
            veiler=redactor,
            bijection=bijection,
        ),
        redactor,
        kind="json",
    )


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    jsonl: JsonlMode = "auto",
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore tokens, type-preserving numeric leaves, or length snapshots in JSON/JSONL."""
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if resolved_mode == "length":
        return _load_length_document(data, keyset_id, store, "json")
    try:
        record = _load_keyset_record(keyset_id, store)
    except KeysetNotFoundError:
        if token_mode == "key" and token_profile is None:
            try:
                return _load_length_document(data, keyset_id, store, "json")
            except KeysetNotFoundError:
                pass
        raise
    if record.token_mode == "length":
        return _load_length_document(data, keyset_id, store, "json")
    if any(
        entry.data_type in ("image_original", "image_pixels")
        for entry in record.entries
    ):
        raise ValueError("Image keysets require image.unveil")
    effective_mode, semantic_prefix = _effective_unveil_mode(
        record, token_mode, token_profile
    )
    typed_transforms: dict[tuple[int, str], KeysetEntry] = {}
    for entry in record.entries:
        if (
            entry.transform is not None
            and entry.transform.get("op") in ("numeric_bijection", "number_token")
            and type(entry.transform.get("line")) is int
            and isinstance(entry.transform.get("path"), str)
        ):
            typed_transforms[(entry.transform["line"], entry.transform["path"])] = entry
    edit = _restoration_edits(
        keyset_id,
        record,
        token_mode=effective_mode,
        semantic_prefix=semantic_prefix,
    )
    restored_transforms: set[tuple[int, str]] = set()
    restored = _rewrite(
        data,
        edit,
        jsonl=jsonl,
        unveil_transforms=typed_transforms or None,
        restored_transforms=restored_transforms if typed_transforms else None,
    )
    if typed_transforms and len(restored_transforms) != len(typed_transforms):
        raise ValueError("JSON type-preserving numeric field is missing from document")
    return restored
