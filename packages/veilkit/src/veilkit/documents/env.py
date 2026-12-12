"""Reversible and one-way masking for .env / KEY=VALUE files."""

from __future__ import annotations

import re
from codecs import BOM_UTF8
from collections.abc import Iterable
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from functools import partial
from typing import Any

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetEntry, KeysetNotFoundError, KeysetReader, KeysetWriter
from .._length import LengthWidth, _load_length_document, _prepare_length_document
from .._policy import MaskMode, Policy, _whole_mode
from .._surfaces import SurfaceReport, _normalize_surface_items
from .._tokens import TokenMode, TokenProfile, _resolve_token_profile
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
_KEY_ASSIGN_RE = re.compile(
    r"([ \t]*(?:export[ \t]+)?)([A-Za-z_][A-Za-z0-9_.-]*)([ \t]*=[ \t]*)"
)
_DOUBLE_ESCAPE_CHARS = frozenset({"\\", '"', "n", "r", "t"})


@dataclass(frozen=True, slots=True)
class _EnvEntry:
    prefix_text: str  # leading whitespace + optional export + key + '=' + spacing
    key: str
    quote: str  # "", "'", or '"'
    raw_value: str  # raw body inside quotes (or raw unquoted value)
    suffix_text: str  # trailing whitespace + optional inline comment + line ending


def _compile_key_patterns(
    patterns: Iterable[str] | None, *, require_nonempty: bool = False
) -> tuple[str, ...] | None:
    if patterns is None:
        return None
    if isinstance(patterns, (str, bytes)):
        raise TypeError("Key filters must be an iterable of strings, not a single string")
    result = tuple(patterns)
    if not result:
        if require_nonempty:
            raise ValueError("include_keys must be nonempty when provided")
        return None
    for item in result:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("Env key filter must be a nonempty string")
    return result


def _key_selected(
    key: str,
    include: tuple[str, ...] | None,
    exclude: tuple[str, ...] | None,
) -> bool:
    if include is not None and not any(fnmatchcase(key, pat) for pat in include):
        return False
    if exclude is not None and any(fnmatchcase(key, pat) for pat in exclude):
        return False
    return True


def _unescape_double_with_map(raw: str) -> tuple[str, list[int]]:
    out: list[str] = []
    pos_map: list[int] = []
    i = 0
    n = len(raw)
    while i < n:
        pos_map.append(i)
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            mapping = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
        out.append(ch)
        i += 1
    pos_map.append(n)
    return "".join(out), pos_map


def _unescape_double(raw: str) -> str:
    return _unescape_double_with_map(raw)[0]


def _analyze_double_escapes(
    raw_slice: str,
) -> tuple[list[int], list[int], list[int], bool]:
    """Return exact logical-index positions of escaped newlines, tabs, backslashes, and raw-newline flag."""
    esc_nl: list[int] = []
    esc_tab: list[int] = []
    esc_bs: list[int] = []
    has_raw_nl = False
    i = 0
    n = len(raw_slice)
    logical_idx = 0
    while i < n:
        ch = raw_slice[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw_slice[i + 1]
            if nxt in ("n", "r"):
                esc_nl.append(logical_idx)
                i += 2
                logical_idx += 1
                continue
            if nxt == "t":
                esc_tab.append(logical_idx)
                i += 2
                logical_idx += 1
                continue
            if nxt == "\\":
                esc_bs.append(logical_idx)
                i += 2
                logical_idx += 1
                continue
            if nxt == '"':
                i += 2
                logical_idx += 1
                continue
        if ch in ("\n", "\r"):
            has_raw_nl = True
        i += 1
        logical_idx += 1
    return esc_nl, esc_tab, esc_bs, has_raw_nl


def _escape_double_segment(
    text: str, *, escape_nl: bool = False, escape_tab: bool = False
) -> str:
    """Escape a double-quoted .env replacement without doubling unmapped \\X sequences."""
    out: list[str] = []
    n = len(text)
    for i, ch in enumerate(text):
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            if i + 1 == n or text[i + 1] in _DOUBLE_ESCAPE_CHARS:
                out.append("\\\\")
            else:
                out.append("\\")
        elif escape_nl and ch == "\r":
            out.append("\\r")
        elif escape_nl and ch == "\n":
            out.append("\\n")
        elif escape_tab and ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
    return "".join(out)


def _escape_double_exact(
    text: str,
    *,
    esc_nl: frozenset[int],
    esc_tab: frozenset[int],
    esc_bs: frozenset[int],
) -> str:
    """Restore a double-quoted .env span using exact non-secret escape positions."""
    out: list[str] = []
    n = len(text)
    for i, ch in enumerate(text):
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            if i in esc_bs or i + 1 == n or text[i + 1] in _DOUBLE_ESCAPE_CHARS:
                out.append("\\\\")
            else:
                out.append("\\")
        elif ch == "\r" and i in esc_nl:
            out.append("\\r")
        elif ch == "\n" and i in esc_nl:
            out.append("\\n")
        elif ch == "\t" and i in esc_tab:
            out.append("\\t")
        else:
            out.append(ch)
    return "".join(out)


def _decode_env_bytes(data: bytes) -> tuple[bytes, str]:
    data = _prepare_length_document(data)
    if len(data) > _LIMIT:
        raise ValueError(".env input exceeds the 16 MiB limit")
    prefix = BOM_UTF8 if data.startswith(BOM_UTF8) else b""
    body = data[len(prefix) :]
    if b"\x00" in body:
        raise ValueError(".env input contains NUL bytes")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(".env input must be valid UTF-8") from None
    return prefix, text


def _parse_env(text: str) -> list[str | _EnvEntry]:
    """Parse .env text into verbatim non-entry chunks and editable _EnvEntry nodes."""
    nodes: list[str | _EnvEntry] = []
    n = len(text)
    i = 0
    while i < n:
        line_start = i
        nl_idx = text.find("\n", i)
        cr_idx = text.find("\r", i)
        if nl_idx == -1 and cr_idx == -1:
            line_end = n
            ending = ""
        elif cr_idx != -1 and (nl_idx == -1 or cr_idx < nl_idx):
            if cr_idx + 1 < n and text[cr_idx + 1] == "\n":
                line_end = cr_idx
                ending = "\r\n"
            else:
                line_end = cr_idx
                ending = "\r"
        else:
            line_end = nl_idx
            ending = "\n"

        line = text[line_start:line_end]
        stripped = line.lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            nodes.append(line + ending)
            i = line_end + len(ending)
            continue

        m = _KEY_ASSIGN_RE.match(text, line_start, line_end)
        if m is None:
            raise ValueError("Invalid .env syntax: expected KEY=VALUE assignment")
        prefix_text = m.group(0)
        key = m.group(2)
        val_pos = m.end()

        if val_pos < line_end and text[val_pos] in ('"', "'"):
            quote = text[val_pos]
            cur = val_pos + 1
            closed = False
            while cur < n:
                ch = text[cur]
                if quote == '"' and ch == "\\" and cur + 1 < n:
                    cur += 2
                    continue
                if ch == quote:
                    closed = True
                    break
                cur += 1
            if not closed:
                raise ValueError(f"Unterminated {quote}-quoted value for key {key!r}")
            raw_val = text[val_pos + 1 : cur]
            after_quote = cur + 1
            nl2 = text.find("\n", after_quote)
            cr2 = text.find("\r", after_quote)
            if nl2 == -1 and cr2 == -1:
                close_end = n
                close_ending = ""
            elif cr2 != -1 and (nl2 == -1 or cr2 < nl2):
                if cr2 + 1 < n and text[cr2 + 1] == "\n":
                    close_end = cr2
                    close_ending = "\r\n"
                else:
                    close_end = cr2
                    close_ending = "\r"
            else:
                close_end = nl2
                close_ending = "\n"
            trailing = text[after_quote:close_end]
            if trailing.strip() and not trailing.lstrip(" \t").startswith("#"):
                raise ValueError(
                    f"Unexpected trailing characters after quoted value for key {key!r}"
                )
            nodes.append(
                _EnvEntry(
                    prefix_text=prefix_text,
                    key=key,
                    quote=quote,
                    raw_value=raw_val,
                    suffix_text=trailing + close_ending,
                )
            )
            i = close_end + len(close_ending)
            continue

        # Unquoted value: split off optional inline comment (` #...` or `\t#...`)
        rest = text[val_pos:line_end]
        comment_idx = -1
        for idx, ch in enumerate(rest):
            if ch == "#" and (idx == 0 or rest[idx - 1] in (" ", "\t")):
                comment_idx = idx
                break
        if comment_idx >= 0:
            val_part = rest[:comment_idx]
            comment_part = rest[comment_idx:]
            trimmed_val = val_part.rstrip(" \t")
            mid_ws = val_part[len(trimmed_val) :]
            suffix = mid_ws + comment_part + ending
        else:
            trimmed_val = rest.rstrip(" \t")
            suffix = rest[len(trimmed_val) :] + ending
        nodes.append(
            _EnvEntry(
                prefix_text=prefix_text,
                key=key,
                quote="",
                raw_value=trimmed_val,
                suffix_text=suffix,
            )
        )
        i = line_end + len(ending)
    return nodes


def _has_unquoted_comment_start(text: str) -> bool:
    return text.startswith("#") or " #" in text or "\t#" in text


def _trailing_backslashes(text: str, pos: int) -> int:
    count = 0
    k = pos - 1
    while k >= 0 and text[k] == "\\":
        count += 1
        k -= 1
    return count


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    include: tuple[str, ...] | None = None,
    exclude: tuple[str, ...] | None = None,
    whole: bool = False,
    veiler: _Pseudonymizer | None = None,
    occ_styles: dict[tuple[str, int, int], tuple[frozenset[int], frozenset[int], frozenset[int]]] | None = None,
) -> bytes:
    prefix, text = _decode_env_bytes(data)
    nodes = _parse_env(text)
    out_parts: list[str] = []
    recorded_occs: list[dict[str, Any]] = []
    key_counts: dict[str, int] = {}

    for node in nodes:
        if isinstance(node, str):
            out_parts.append(node)
            continue
        key_occ = key_counts.get(node.key, 0)
        key_counts[node.key] = key_occ + 1
        if not _key_selected(node.key, include, exclude):
            out_parts.append(
                f"{node.prefix_text}{node.quote}{node.raw_value}{node.quote}{node.suffix_text}"
            )
            continue
        if node.quote == '"':
            logical, pos_map = _unescape_double_with_map(node.raw_value)
        else:
            logical, pos_map = node.raw_value, []
        if not logical:
            edits = []
        elif veiler is None:
            edits = edit(logical, whole)
        else:
            edits = veiler.edits(
                logical,
                whole,
                f"{node.key}={node.quote}",
                node.quote,
                ("env", node.key),
            )
        if not edits:
            out_parts.append(
                f"{node.prefix_text}{node.quote}{node.raw_value}{node.quote}{node.suffix_text}"
            )
            continue
        if node.quote == '"':
            raw_edits: list[tuple[int, int, str]] = []
            for edit_idx, (start, end, rep) in enumerate(edits):
                raw_start, raw_end = pos_map[start], pos_map[end]
                if veiler is not None:
                    raw_slice = node.raw_value[raw_start:raw_end]
                    esc_nl, esc_tab, esc_bs, has_raw_nl = _analyze_double_escapes(raw_slice)
                    if (
                        veiler._session is None
                        and not getattr(veiler, "_is_redactor", False)
                        and veiler.token_mode != "length"
                        and (esc_nl or esc_tab or esc_bs or has_raw_nl)
                    ):
                        recorded_occs.append(
                            {
                                "k": node.key,
                                "o": key_occ,
                                "e": edit_idx,
                                "nl": esc_nl,
                                "t": esc_tab,
                                "bs": esc_bs,
                            }
                        )
                    escaped_rep = _escape_double_segment(
                        rep,
                        escape_nl=bool(esc_nl) and not has_raw_nl,
                        escape_tab=bool(esc_tab),
                    )
                else:
                    style = (
                        occ_styles.get((node.key, key_occ, edit_idx))
                        if occ_styles
                        else None
                    )
                    if style is not None:
                        s_nl, s_tab, s_bs = style
                        escaped_rep = _escape_double_exact(
                            rep, esc_nl=s_nl, esc_tab=s_tab, esc_bs=s_bs
                        )
                    else:
                        single_line = (
                            "\n" not in node.raw_value and "\r" not in node.raw_value
                        )
                        escaped_rep = _escape_double_segment(
                            rep, escape_nl=single_line, escape_tab=False
                        )
                # Guard against an odd run of unescaped backslashes right before raw_start
                # turning the first char of escaped_rep (or the closing quote) into an escape.
                bs_before = _trailing_backslashes(node.raw_value, raw_start)
                if bs_before % 2 == 1 and (
                    not raw_edits or raw_edits[-1][1] < raw_start
                ):
                    next_ch = (
                        escaped_rep[0]
                        if escaped_rep
                        else (
                            node.raw_value[raw_end]
                            if raw_end < len(node.raw_value)
                            else '"'
                        )
                    )
                    if next_ch in _DOUBLE_ESCAPE_CHARS:
                        raw_start -= 1
                        escaped_rep = "\\\\" + escaped_rep
                raw_edits.append((raw_start, raw_end, escaped_rep))
            encoded_val = f'"{apply_edits(node.raw_value, raw_edits)}"'
        elif node.quote == "'":
            replaced = apply_edits(logical, edits)
            if "'" in replaced:
                raise ValueError(
                    "Replacement value cannot contain single quotes inside a single-quoted .env value"
                )
            encoded_val = f"'{replaced}'"
        else:
            replaced = apply_edits(logical, edits)
            if (
                "\n" in replaced
                or "\r" in replaced
                or _has_unquoted_comment_start(replaced)
                or replaced.startswith(('"', "'"))
                or replaced != replaced.strip(" \t")
            ):
                raise ValueError(
                    "Replacement value cannot introduce newlines, comment delimiters, leading quotes, or edge spaces in an unquoted .env value"
                )
            encoded_val = replaced
        out_parts.append(f"{node.prefix_text}{encoded_val}{node.suffix_text}")

    # Attach non-secret per-occurrence escape metadata to single-shot keysets only.
    if (
        recorded_occs
        and veiler is not None
        and veiler._session is None
        and len(veiler.entries) > veiler._initial_count
    ):
        first = veiler.entries[veiler._initial_count]
        if first.transform is None:
            veiler.entries[veiler._initial_count] = KeysetEntry(
                ordinal=first.ordinal,
                original=first.original,
                kind=first.kind,
                data_type=first.data_type,
                token=first.token,
                transform={"op": "env_double_occ", "items": recorded_occs},
            )

    result = prefix + "".join(out_parts).encode("utf-8")
    if len(result) > _LIMIT:
        raise ValueError("Rewritten .env output exceeds the 16 MiB limit")
    return result


def preview(
    data: bytes,
    *,
    include_keys: Iterable[str] | None = None,
    exclude_keys: Iterable[str] | None = None,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> tuple[TextMatch, ...]:
    """Find matches in selected .env values without writing a file."""
    include = _compile_key_patterns(include_keys, require_nonempty=True)
    exclude = _compile_key_patterns(exclude_keys)
    detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    _, text = _decode_env_bytes(data)
    matches: list[TextMatch] = []
    for node in _parse_env(text):
        if isinstance(node, str) or not _key_selected(node.key, include, exclude):
            continue
        logical = (
            _unescape_double(node.raw_value) if node.quote == '"' else node.raw_value
        )
        for hit in labeled_matches(
            detect, logical, f"{node.key}={node.quote}", node.quote
        ):
            matches.append(TextMatch("env", node.key, hit.start, hit.end, hit.kind))
    return tuple(matches)


def _review_units(
    data: bytes,
    *,
    include_keys: Iterable[str] | None = None,
    exclude_keys: Iterable[str] | None = None,
) -> list[tuple[str, str, str, tuple[str, str] | None]]:
    recorder = UnitRecorder()
    _rewrite(
        data,
        recorder.edits,
        include=_compile_key_patterns(include_keys, require_nonempty=True),
        exclude=_compile_key_patterns(exclude_keys),
        veiler=recorder,  # type: ignore[arg-type]
    )
    # Variable names are source text, so review plans locate values by unit only.
    return [
        (context, value, suffix, None if label is None else (label[0], None))
        for context, value, suffix, label in recorder.units
    ]


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    include_keys: Iterable[str] | None = None,
    exclude_keys: Iterable[str] | None = None,
    mode: MaskMode = "detect",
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
    """Veil values in a .env / KEY=VALUE payload while preserving keys and comments."""
    whole = _whole_mode(mode)
    include = _compile_key_patterns(include_keys, require_nonempty=True)
    exclude = _compile_key_patterns(exclude_keys)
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
        session=_extract_session(store),
    )
    result = _veil_file(
        data,
        store,
        partial(_rewrite, include=include, exclude=exclude, whole=whole, veiler=veiler),
        veiler,
        kind="env",
    )
    omitted = ["env_keys", "comments"]
    if include is not None:
        omitted.append("unselected_keys")
    if exclude is not None:
        omitted.append("excluded_keys")
    report = SurfaceReport(
        covered=("env_values",),
        omitted=_normalize_surface_items(omitted),
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    include_keys: Iterable[str] | None = None,
    exclude_keys: Iterable[str] | None = None,
    mode: MaskMode = "detect",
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
    """One-way redact values in a .env / KEY=VALUE payload without a keyset store."""
    whole = _whole_mode(mode)
    include = _compile_key_patterns(include_keys, require_nonempty=True)
    exclude = _compile_key_patterns(exclude_keys)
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
    return _redact_file(
        data,
        partial(_rewrite, include=include, exclude=exclude, whole=whole, veiler=redactor),
        redactor,
        kind="env",
    )


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore tokens or a length-masked snapshot in a .env payload."""
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if resolved_mode == "length":
        return _load_length_document(data, keyset_id, store, "env")
    try:
        record = _load_keyset_record(keyset_id, store)
    except KeysetNotFoundError:
        if token_mode == "key" and token_profile is None:
            try:
                return _load_length_document(data, keyset_id, store, "env")
            except KeysetNotFoundError:
                pass
        raise
    if record.token_mode == "length":
        return _load_length_document(data, keyset_id, store, "env")
    if any(
        entry.data_type in ("image_original", "image_pixels")
        for entry in record.entries
    ):
        raise ValueError("Image keysets require image.unveil")
    effective_mode, semantic_prefix = _effective_unveil_mode(
        record, token_mode, token_profile
    )
    occ_styles: dict[
        tuple[str, int, int], tuple[frozenset[int], frozenset[int], frozenset[int]]
    ] = {}
    if not record.shared:
        for entry in record.entries:
            if (
                entry.transform is not None
                and entry.transform.get("op") == "env_double_occ"
                and isinstance(entry.transform.get("items"), list)
            ):
                for item in entry.transform["items"]:
                    if (
                        isinstance(item, dict)
                        and isinstance(item.get("k"), str)
                        and type(item.get("o")) is int
                        and type(item.get("e")) is int
                    ):
                        occ_styles[(item["k"], item["o"], item["e"])] = (
                            frozenset(item.get("nl") or ()),
                            frozenset(item.get("t") or ()),
                            frozenset(item.get("bs") or ()),
                        )
    edit = _restoration_edits(
        keyset_id,
        record,
        token_mode=effective_mode,
        semantic_prefix=semantic_prefix,
    )
    return _rewrite(data, edit, occ_styles=occ_styles or None)
