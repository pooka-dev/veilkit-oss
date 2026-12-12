"""Veil UTF-8 delimited records (CSV/TSV) with optional Rust wheel acceleration."""

from __future__ import annotations

from codecs import BOM_UTF8
from collections.abc import Iterable, Mapping
from dataclasses import replace
from functools import partial
from typing import Any, Literal

from .. import _native_formats
from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetReader, KeysetWriter
from .._length import LengthWidth
from .._policy import Policy, _check_policy
from .._surfaces import SurfaceReport, _normalize_surface_items
from .._tokens import TokenMode, TokenProfile
from ..masking import (
    RedactStyle,
    VeiledFile,
    _Pseudonymizer,
    _extract_session,
    _redact_file,
    _veil_file,
)
from ..restoration import _unveil_file
from ._preview import TextMatch, document_detector

_LIMIT = 16 * 1024 * 1024

RowSelection = tuple[int, int] | Iterable[int] | None
ColumnSelection = tuple[int, int] | Iterable[int] | Iterable[str] | None
_ParsedRows = tuple[str, Any]  # ("all", None) | ("range", (s, e)) | ("set", frozenset[int])
_ParsedCols = tuple[str, Any]  # ("all", None) | ("range", (s, e)) | ("set", frozenset[int]) | ("names", tuple[str, ...])


def _validate_delimiter(delimiter: str) -> str:
    if (
        type(delimiter) is not str
        or len(delimiter) != 1
        or delimiter in ('"', "\r", "\n")
        or not (delimiter == "\t" or 32 <= ord(delimiter) <= 126)
    ):
        raise ValueError(
            "CSV delimiter must be a single printable ASCII character or tab (not quote or newline)"
        )
    return delimiter


def _parse_rows(rows: RowSelection) -> _ParsedRows:
    if rows is None:
        return ("all", None)
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Iterable):
        raise ValueError("CSV rows must be an inclusive pair or iterable of 1-based integers")
    if isinstance(rows, tuple) and len(rows) == 2:
        a, b = rows
        if type(a) is not int or type(b) is not int or not 1 <= a <= b <= _LIMIT:
            raise ValueError("CSV rows pair must be an inclusive 1-based (start, end) range")
        return ("range", (a, b))
    items = list(rows)
    if not items:
        raise ValueError("CSV rows selection must be nonempty")
    for item in items:
        if type(item) is not int or not 1 <= item <= _LIMIT:
            raise ValueError("CSV rows indices must be 1-based integers within bounds")
    return ("set", frozenset(items))


def _parse_columns(columns: ColumnSelection, *, header: bool) -> _ParsedCols:
    if columns is None:
        return ("all", None)
    if isinstance(columns, (str, bytes)) or not isinstance(columns, Iterable):
        raise ValueError(
            "CSV columns must be a range or iterable of column indices/names, not a single string"
        )
    if isinstance(columns, tuple) and len(columns) == 2 and all(type(v) is int for v in columns):
        a, b = columns
        if not 1 <= a <= b <= _LIMIT:
            raise ValueError("CSV columns must be an inclusive one-based pair")
        return ("range", (a, b))
    items = list(columns)
    if not items:
        raise ValueError("CSV columns selection must be nonempty")
    if all(type(item) is str for item in items):
        if not header:
            raise ValueError("CSV column names require header=True")
        if any(item == "" for item in items):
            raise ValueError("CSV column names must be nonempty strings")
        return ("names", tuple(items))
    if all(type(item) is int for item in items):
        for item in items:
            if not 1 <= item <= _LIMIT:
                raise ValueError("CSV column indices must be 1-based integers within bounds")
        return ("set", frozenset(items))
    raise ValueError(
        "CSV columns must contain either 1-based integer indices or string header names (not mixed)"
    )


def _validate_column_policies(
    column_policies: Mapping[int | str, Policy] | None, *, header: bool
) -> dict[int | str, Policy] | None:
    if column_policies is None:
        return None
    if not isinstance(column_policies, Mapping):
        raise TypeError("column_policies must be a mapping from column index/name to Policy")
    validated: dict[int | str, Policy] = {}
    for key, pol in column_policies.items():
        if type(key) is int:
            if not 1 <= key <= _LIMIT:
                raise ValueError("column_policies integer keys must be 1-based column indices")
        elif type(key) is str:
            if not header:
                raise ValueError("String keys in column_policies require header=True")
            if key == "":
                raise ValueError("column_policies string keys must be nonempty")
        else:
            raise ValueError("column_policies keys must be 1-based int indices or str names")
        if not isinstance(pol, Policy):
            raise TypeError("column_policies values must be Policy instances")
        _check_policy(pol)
        validated[key] = pol
    return validated


def _parse_csv_records(
    text: str, delimiter: str
) -> list[tuple[list[tuple[str, bool, str]], str]]:
    """Parse RFC 4180 delimited text while retaining raw slices and exact line endings."""
    records: list[tuple[list[tuple[str, bool, str]], str]] = []
    n = len(text)
    pos = 0
    while pos < n:
        fields: list[tuple[str, bool, str]] = []
        newline = ""
        while True:
            if pos >= n:
                fields.append(("", False, ""))
                break
            ch = text[pos]
            if ch == '"':
                start = pos
                pos += 1
                buf: list[str] = []
                closed = False
                while pos < n:
                    c = text[pos]
                    if c == '"':
                        if pos + 1 < n and text[pos + 1] == '"':
                            buf.append('"')
                            pos += 2
                        else:
                            pos += 1
                            closed = True
                            break
                    else:
                        buf.append(c)
                        pos += 1
                if not closed:
                    raise ValueError("Malformed CSV: unterminated quoted field")
                raw = text[start:pos]
                fields.append(("".join(buf), True, raw))
                if pos >= n:
                    break
                nxt = text[pos]
                if nxt == delimiter:
                    pos += 1
                    continue
                if nxt == "\r":
                    if pos + 1 < n and text[pos + 1] == "\n":
                        newline = "\r\n"
                        pos += 2
                    else:
                        newline = "\r"
                        pos += 1
                    break
                if nxt == "\n":
                    newline = "\n"
                    pos += 1
                    break
                raise ValueError("Malformed CSV: unexpected character after closing quote")
            else:
                start = pos
                while pos < n:
                    c = text[pos]
                    if c == delimiter or c == "\r" or c == "\n":
                        break
                    if c == '"':
                        raise ValueError("Malformed CSV: unexpected quote in unquoted field")
                    pos += 1
                raw = text[start:pos]
                fields.append((raw, False, raw))
                if pos >= n:
                    break
                nxt = text[pos]
                if nxt == delimiter:
                    pos += 1
                    continue
                if nxt == "\r":
                    if pos + 1 < n and text[pos + 1] == "\n":
                        newline = "\r\n"
                        pos += 2
                    else:
                        newline = "\r"
                        pos += 1
                    break
                if nxt == "\n":
                    newline = "\n"
                    pos += 1
                    break
        records.append((fields, newline))
    return records


def _format_csv_field(
    updated: str | None, was_quoted: bool, raw: str, delimiter: str
) -> str:
    if updated is None:
        return raw
    # Use RFC 4180 minimal quoting on modified fields so token-colliding
    # delimiters (e.g. ':' or '_') round-trip cleanly and match native csv.rs.
    if (
        delimiter in updated
        or '"' in updated
        or "\r" in updated
        or "\n" in updated
    ):
        return '"' + updated.replace('"', '""') + '"'
    return updated


def _resolve_header_map(
    header_fields: list[tuple[str, bool, str]],
) -> dict[str, list[int]]:
    mapping: dict[str, list[int]] = {}
    for col_idx, (value, _, _) in enumerate(header_fields, 1):
        mapping.setdefault(value, []).append(col_idx)
    return mapping


def _resolve_column_selection(
    parsed_cols: _ParsedCols,
    header_map: dict[str, list[int]] | None,
) -> tuple[str, Any]:
    mode, val = parsed_cols
    if mode != "names":
        return parsed_cols
    if header_map is None:
        raise ValueError("CSV header row is missing for column name selection")
    indices: set[int] = set()
    for name in val:
        cols = header_map.get(name)
        if not cols:
            raise ValueError(f"CSV column name not found in header: {name!r}")
        indices.update(cols)
    return ("set", frozenset(indices))


def _resolve_column_policies(
    column_policies: dict[int | str, Policy] | None,
    header_map: dict[str, list[int]] | None,
) -> dict[int, Policy]:
    if not column_policies:
        return {}
    resolved: dict[int, Policy] = {}
    for key, pol in column_policies.items():
        if type(key) is int:
            if key in resolved:
                raise ValueError(f"Ambiguous column_policies for column {key}")
            resolved[key] = pol
        else:
            if header_map is None:
                raise ValueError("CSV header row is missing for column_policies names")
            cols = header_map.get(key)
            if not cols:
                raise ValueError(f"CSV column_policies name not found in header: {key!r}")
            for col_idx in cols:
                if col_idx in resolved:
                    raise ValueError(
                        f"Ambiguous column_policies: column {col_idx} specified by both index and name"
                    )
                resolved[col_idx] = pol
    return resolved


def _row_selected(row_idx: int, parsed_rows: _ParsedRows, header: bool) -> bool:
    if header and row_idx == 1:
        return False
    mode, val = parsed_rows
    if mode == "all":
        return True
    if mode == "range":
        return val[0] <= row_idx <= val[1]
    return row_idx in val


def _col_selected(col_idx: int, resolved_cols: tuple[str, Any]) -> bool:
    mode, val = resolved_cols
    if mode == "all":
        return True
    if mode == "range":
        return val[0] <= col_idx <= val[1]
    return col_idx in val


def _can_use_native(
    delimiter: str,
    parsed_rows: _ParsedRows,
    parsed_cols: _ParsedCols,
    column_policies: dict[int | str, Policy] | None,
) -> bool:
    return (
        delimiter == ","
        and parsed_rows[0] == "all"
        and parsed_cols[0] in ("all", "range")
        and not column_policies
    )


def _rewrite_native(
    data: bytes,
    edit: EditText,
    *,
    header: bool,
    columns: tuple[int, int] | None,
    whole: bool = False,
) -> bytes:
    if len(data) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB input limit")
    prefix = BOM_UTF8 if data.startswith(BOM_UTF8) else b""
    native = _native_formats.load()

    def field(text: str) -> str | None:
        edits = edit(text, whole)
        return apply_edits(text, edits) if edits else None

    output = prefix + native.rewrite_csv(data, header, columns, field)
    if len(output) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB output limit")
    return output


def _is_blank_csv_record(
    fields: list[tuple[str, bool, str]], newline: str
) -> bool:
    return newline != "" and len(fields) == 1 and fields[0] == ("", False, "")


def _rewrite_python(
    data: bytes,
    edit: EditText,
    *,
    header: bool,
    delimiter: str,
    parsed_rows: _ParsedRows,
    parsed_cols: _ParsedCols,
    column_policies: dict[int | str, Policy] | None,
    veiler: _Pseudonymizer | None,
    whole: bool = False,
) -> bytes:
    if len(data) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB input limit")
    prefix = BOM_UTF8 if data.startswith(BOM_UTF8) else b""
    body = data[len(BOM_UTF8) :] if prefix else data
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("CSV must be valid UTF-8") from None

    records = _parse_csv_records(text, delimiter)
    first_nonblank = next(
        (fields for fields, nl in records if not _is_blank_csv_record(fields, nl)),
        None,
    )
    header_map = (
        _resolve_header_map(first_nonblank) if (header and first_nonblank) else None
    )
    resolved_cols = _resolve_column_selection(parsed_cols, header_map)
    resolved_policies = _resolve_column_policies(column_policies, header_map)
    max_required_col = 0
    if resolved_cols[0] == "range":
        max_required_col = resolved_cols[1][1]
    elif resolved_cols[0] == "set" and resolved_cols[1]:
        max_required_col = max(resolved_cols[1])

    expected_width: int | None = None
    out_chunks: list[str] = []
    record_idx = 0
    for fields, newline in records:
        if _is_blank_csv_record(fields, newline):
            out_chunks.append(newline)
            continue
        record_idx += 1
        if expected_width is None:
            expected_width = len(fields)
        elif len(fields) != expected_width:
            raise ValueError("Invalid or inconsistent UTF-8 CSV")
        if max_required_col and max_required_col > len(fields):
            raise ValueError("CSV column scope exceeds the record width")
        row_active = _row_selected(record_idx, parsed_rows, header)
        row_out: list[str] = []
        for col_idx, (value, was_quoted, raw) in enumerate(fields, 1):
            if row_active and _col_selected(col_idx, resolved_cols):
                col_policy = resolved_policies.get(col_idx)
                if col_policy is not None and veiler is not None:
                    with veiler._override_policy(col_policy):
                        edits = edit(value, whole)
                else:
                    edits = edit(value, whole)
                updated = apply_edits(value, edits) if edits else None
                row_out.append(_format_csv_field(updated, was_quoted, raw, delimiter))
            else:
                row_out.append(raw)
        out_chunks.append(delimiter.join(row_out) + newline)

    output = prefix + "".join(out_chunks).encode("utf-8")
    if len(output) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB output limit")
    return output


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    header: bool,
    delimiter: str = ",",
    parsed_rows: _ParsedRows = ("all", None),
    parsed_cols: _ParsedCols = ("all", None),
    column_policies: dict[int | str, Policy] | None = None,
    veiler: _Pseudonymizer | None = None,
    whole: bool = False,
) -> bytes:
    if _can_use_native(delimiter, parsed_rows, parsed_cols, column_policies):
        native_cols = parsed_cols[1] if parsed_cols[0] == "range" else None
        return _rewrite_native(
            data, edit, header=header, columns=native_cols, whole=whole
        )
    return _rewrite_python(
        data,
        edit,
        header=header,
        delimiter=delimiter,
        parsed_rows=parsed_rows,
        parsed_cols=parsed_cols,
        column_policies=column_policies,
        veiler=veiler,
        whole=whole,
    )


def preview(
    data: bytes,
    *,
    header: bool = True,
    delimiter: str = ",",
    rows: RowSelection = None,
    columns: ColumnSelection = None,
    column_policies: Mapping[int | str, Policy] | None = None,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> tuple[TextMatch, ...]:
    """Find matches in selected CSV/TSV cells without modifying the payload."""
    if type(header) is not bool:
        raise ValueError("CSV header must be a boolean")
    delimiter = _validate_delimiter(delimiter)
    parsed_rows = _parse_rows(rows)
    parsed_cols = _parse_columns(columns, header=header)
    validated_policies = _validate_column_policies(column_policies, header=header)
    if len(data) > _LIMIT:
        raise ValueError("CSV exceeds the 16 MiB input limit")
    body = data[len(BOM_UTF8) :] if data.startswith(BOM_UTF8) else data
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("CSV must be valid UTF-8") from None

    default_detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    records = _parse_csv_records(text, delimiter)
    first_nonblank = next(
        (fields for fields, nl in records if not _is_blank_csv_record(fields, nl)),
        None,
    )
    header_map = (
        _resolve_header_map(first_nonblank) if (header and first_nonblank) else None
    )
    resolved_cols = _resolve_column_selection(parsed_cols, header_map)
    resolved_policies = _resolve_column_policies(validated_policies, header_map)
    max_required_col = 0
    if resolved_cols[0] == "range":
        max_required_col = resolved_cols[1][1]
    elif resolved_cols[0] == "set" and resolved_cols[1]:
        max_required_col = max(resolved_cols[1])

    col_detectors = {}
    for col_idx, col_pol in resolved_policies.items():
        col_detectors[col_idx] = document_detector(
            dictionary=dictionary,
            nouns=False if not col_pol.builtins else nouns,
            numbers=False if not col_pol.builtins else numbers,
            policy=col_pol,
            detector=detector,
            allowlist=allowlist,
        )

    expected_width: int | None = None
    matches: list[TextMatch] = []
    record_idx = 0
    for fields, newline in records:
        if _is_blank_csv_record(fields, newline):
            continue
        record_idx += 1
        if expected_width is None:
            expected_width = len(fields)
        elif len(fields) != expected_width:
            raise ValueError("Invalid or inconsistent UTF-8 CSV")
        if max_required_col and max_required_col > len(fields):
            raise ValueError("CSV column scope exceeds the record width")
        if not _row_selected(record_idx, parsed_rows, header):
            continue
        for col_idx, (value, _, _) in enumerate(fields, 1):
            if not _col_selected(col_idx, resolved_cols) or not value:
                continue
            detect_fn = col_detectors.get(col_idx, default_detect)
            location = f"R{record_idx}C{col_idx}"
            for hit in detect_fn(value):
                matches.append(TextMatch("csv", location, hit.start, hit.end, hit.kind))
    return tuple(matches)


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    header: bool = True,
    delimiter: str = ",",
    rows: RowSelection = None,
    columns: ColumnSelection = None,
    column_policies: Mapping[int | str, Policy] | None = None,
    mode: Literal["detect", "all"] = "detect",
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
    """Mask cells in the selected row/column scope (supporting ranges, indices, names, and per-column policies)."""
    if type(header) is not bool or mode not in ("all", "detect"):
        raise ValueError("Invalid CSV header or masking mode")
    delimiter = _validate_delimiter(delimiter)
    parsed_rows = _parse_rows(rows)
    parsed_cols = _parse_columns(columns, header=header)
    validated_policies = _validate_column_policies(column_policies, header=header)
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
        partial(
            _rewrite,
            header=header,
            delimiter=delimiter,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            column_policies=validated_policies,
            veiler=veiler,
            whole=mode == "all",
        ),
        veiler,
        kind="csv",
    )
    omitted = []
    if header:
        omitted.append("header_row")
    if columns is not None:
        omitted.append("unselected_columns")
    if rows is not None:
        omitted.append("unselected_rows")
    report = SurfaceReport(
        covered=("cells",),
        omitted=_normalize_surface_items(omitted),
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    header: bool = True,
    delimiter: str = ",",
    rows: RowSelection = None,
    columns: ColumnSelection = None,
    column_policies: Mapping[int | str, Policy] | None = None,
    mode: Literal["detect", "all"] = "detect",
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
    """One-way redact cells in a CSV/TSV payload without a keyset store."""
    if type(header) is not bool or mode not in ("all", "detect"):
        raise ValueError("Invalid CSV header or masking mode")
    delimiter = _validate_delimiter(delimiter)
    parsed_rows = _parse_rows(rows)
    parsed_cols = _parse_columns(columns, header=header)
    validated_policies = _validate_column_policies(column_policies, header=header)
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
        partial(
            _rewrite,
            header=header,
            delimiter=delimiter,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            column_policies=validated_policies,
            veiler=redactor,
            whole=mode == "all",
        ),
        redactor,
        kind="csv",
    )


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    header: bool = True,
    delimiter: str = ",",
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore CSV/TSV data-row tokens or recover the original file in length mode."""
    if type(header) is not bool:
        raise ValueError("CSV header must be a boolean")
    delimiter = _validate_delimiter(delimiter)
    return _unveil_file(
        data,
        keyset_id,
        store,
        partial(_rewrite, header=header, delimiter=delimiter),
        kind="csv",
        token_mode=token_mode,
        token_profile=token_profile,
    )
