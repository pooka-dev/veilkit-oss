"""Edit selected cells (and optional chart caches) in an XLSX workbook."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from functools import partial
from io import BytesIO
from math import isclose, isfinite
from posixpath import dirname, join, normpath
from typing import Any, Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring
from lxml import etree
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.packaging.manifest import Manifest
from openpyxl.packaging.relationship import RelationshipList, get_rels_path
from openpyxl.packaging.workbook import WorkbookPackage
from openpyxl.reader.excel import _find_workbook_part
from openpyxl.styles.numbers import (
    FORMAT_DATE_TIMEDELTA,
    is_date_format,
    is_timedelta_format,
)
from openpyxl.utils.datetime import to_ISO8601, to_excel
from openpyxl.workbook import Workbook
from openpyxl.writer.excel import ExcelWriter
from openpyxl.xml.constants import ARC_CONTENT_TYPES, ARC_CORE, DCTERMS_NS

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher, _uses_numbers
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetEntry, KeysetReader, KeysetWriter
from .._length import LengthWidth, _load_length_document
from .._policy import Policy, _check_policy
from .._tokens import (
    TokenMode,
    TokenProfile,
    _resolve_token_profile,
    _semantic_scope,
    _semantic_token,
    _token_prefix,
)
from .._type_preserving import DateShifter, NumericBijection
from ..masking import (
    RedactStyle,
    VeiledFile,
    _Pseudonymizer,
    _extract_session,
    _redact_file,
    _repeat_all,
    _veil_file,
)
from ..restoration import (
    _effective_unveil_mode,
    _load_keyset_record,
    _restoration_edits,
)
from . import _office_values, _xlsx_cell_values
from ._preview import TextMatch, document_detector
from ._shared import check_zip, rewrite_text_nodes, text_groups
from ._xlsx_validation import (
    _MAX_COLUMN,
    _MAX_ROW,
    _PACKAGE_ERRORS,
    _bounds,
    _native_parts,
    _preflight,
    _validate_cell_coordinate,
    _validate_scope,
)

_MAX_CELL_TEXT = 32_767
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_INT_LITERAL = re.compile(r"[+-]?[0-9]+")
_ABS_CELL_RE = re.compile(r"\$?([A-Z]{1,3})\$?([1-9][0-9]{0,6})")

TypePreservingMode = Literal["token", "preserve_type"]
RowSelection = tuple[int, int] | Iterable[int] | None
ColumnSelection = tuple[int, int] | Iterable[int] | Iterable[str] | None
CellSelection = Iterable[str] | None
_ParsedRows = tuple[str, Any]
_ParsedCols = tuple[str, Any]


@dataclass(slots=True)
class _RichRun:
    text: str | None
    font: InlineFont | None


def _parse_xlsx_rows(rows: RowSelection) -> _ParsedRows:
    if rows is None:
        return ("all", (1, _MAX_ROW))
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Iterable):
        raise ValueError("rows must be an inclusive pair or iterable of 1-based integers")
    if isinstance(rows, tuple) and len(rows) == 2:
        return ("range", _bounds(rows, _MAX_ROW, "rows"))
    items = list(rows)
    if not items:
        raise ValueError("rows selection must be nonempty")
    for item in items:
        if type(item) is not int or not 1 <= item <= _MAX_ROW:
            raise ValueError("rows indices must be 1-based integers within the XLSX grid")
    return ("set", frozenset(items))


def _parse_xlsx_columns(
    columns: ColumnSelection, *, header_rows: int
) -> _ParsedCols:
    if columns is None:
        return ("all", (1, _MAX_COLUMN))
    if isinstance(columns, (str, bytes)) or not isinstance(columns, Iterable):
        raise ValueError(
            "columns must be a range or iterable of column indices/names, not a single string"
        )
    if isinstance(columns, tuple) and len(columns) == 2 and all(type(v) is int for v in columns):
        return ("range", _bounds(columns, _MAX_COLUMN, "columns"))
    items = list(columns)
    if not items:
        raise ValueError("columns selection must be nonempty")
    if all(type(item) is str for item in items):
        if header_rows < 1:
            raise ValueError("XLSX column names require header_rows >= 1")
        if any(item == "" for item in items):
            raise ValueError("XLSX column names must be nonempty strings")
        return ("names", tuple(items))
    if all(type(item) is int for item in items):
        for item in items:
            if not 1 <= item <= _MAX_COLUMN:
                raise ValueError(
                    "columns indices must be 1-based integers within the XLSX grid"
                )
        return ("set", frozenset(items))
    raise ValueError(
        "columns must contain either 1-based integer indices or string header names (not mixed)"
    )


def _normalize_cell_coord(raw_coord: str) -> str:
    upper = raw_coord.strip().upper()
    m = _ABS_CELL_RE.fullmatch(upper)
    if m is None:
        raise ValueError("Cell coordinate is outside the XLSX grid")
    coord = m.group(1) + m.group(2)
    _validate_cell_coordinate(coord)
    return coord


def _parse_xlsx_cells(
    cells: CellSelection, *, sheet: str | None
) -> dict[str | None, frozenset[str]] | None:
    if cells is None:
        return None
    if isinstance(cells, (str, bytes)) or not isinstance(cells, Iterable):
        raise ValueError("cells must be an iterable of cell coordinates, not a single string")
    items = list(cells)
    if not items:
        raise ValueError("cells selection must be nonempty")
    by_sheet: dict[str | None, set[str]] = {}
    for item in items:
        if type(item) is not str or not item.strip():
            raise ValueError("Each cell coordinate must be a nonempty string")
        raw = item.strip()
        if "!" in raw:
            sh_part, coord_part = raw.rsplit("!", 1)
            sh_name = sh_part.strip()
            if len(sh_name) >= 2 and sh_name.startswith("'") and sh_name.endswith("'"):
                sh_name = sh_name[1:-1].replace("''", "'")
            if not sh_name:
                raise ValueError(f"Invalid sheet-qualified cell coordinate: {item!r}")
            if sheet is not None and sh_name != sheet:
                raise ValueError(
                    f"Cell coordinate {item!r} targets sheet {sh_name!r}, not {sheet!r}"
                )
            coord = _normalize_cell_coord(coord_part)
            by_sheet.setdefault(sh_name, set()).add(coord)
        else:
            coord = _normalize_cell_coord(raw)
            by_sheet.setdefault(None, set()).add(coord)
    return {k: frozenset(v) for k, v in by_sheet.items()}


def _validate_column_policies(
    column_policies: Mapping[int | str, Policy] | None, *, header_rows: int
) -> dict[int | str, Policy] | None:
    if column_policies is None:
        return None
    if not isinstance(column_policies, Mapping):
        raise TypeError("column_policies must be a mapping from column index/name to Policy")
    validated: dict[int | str, Policy] = {}
    for key, pol in column_policies.items():
        if type(key) is int:
            if not 1 <= key <= _MAX_COLUMN:
                raise ValueError(
                    "column_policies integer keys must be 1-based column indices within the XLSX grid"
                )
        elif type(key) is str:
            if header_rows < 1:
                raise ValueError("String keys in column_policies require header_rows >= 1")
            if key == "":
                raise ValueError("column_policies string keys must be nonempty")
        else:
            raise ValueError("column_policies keys must be 1-based int indices or str names")
        if not isinstance(pol, Policy):
            raise TypeError("column_policies values must be Policy instances")
        _check_policy(pol)
        validated[key] = pol
    return validated


def _check_umya_compat(
    *,
    engine: str,
    mode: str,
    numeric_mode: TypePreservingMode,
    date_mode: TypePreservingMode,
    parsed_rows: _ParsedRows,
    parsed_cols: _ParsedCols,
    parsed_cells: dict[str | None, frozenset[str]] | None,
    column_policies: dict[int | str, Policy] | None,
    mask_charts: bool,
) -> None:
    if engine == "openpyxl":
        return
    if engine != "umya":
        raise ValueError("engine must be 'openpyxl' or 'umya'")
    if mode == "all_cells":
        raise ValueError("XLSX mode='all_cells' requires the openpyxl engine")
    if numeric_mode == "preserve_type" or date_mode == "preserve_type":
        raise ValueError("XLSX type-preserving modes require the openpyxl engine")
    if parsed_rows[0] == "set":
        raise ValueError("XLSX non-contiguous rows selection requires the openpyxl engine")
    if parsed_cols[0] in ("set", "names"):
        raise ValueError(
            "XLSX non-contiguous or named columns selection requires the openpyxl engine"
        )
    if parsed_cells is not None:
        raise ValueError("XLSX cells selection requires the openpyxl engine")
    if column_policies:
        raise ValueError("XLSX column_policies requires the openpyxl engine")
    if mask_charts:
        raise ValueError("XLSX mask_charts=True requires the openpyxl engine")


def _load(data: bytes) -> Workbook:
    _preflight(data)
    try:
        return load_workbook(BytesIO(data), data_only=False, rich_text=True)
    except _PACKAGE_ERRORS:
        raise ValueError("Invalid or unsupported XLSX workbook") from None


def _edit_value(
    value: str | CellRichText, edit: EditText, whole: bool
) -> str | CellRichText | None:
    if isinstance(value, str):
        edits = edit(value, whole)
        return apply_edits(value, edits) if edits else None

    runs = [
        _RichRun(part, None)
        if isinstance(part, str)
        else _RichRun(part.text, part.font)
        for part in value
    ]
    if not rewrite_text_nodes(runs, lambda text, _: edit(text, whole)):
        return None
    return CellRichText(
        [
            run.text if run.font is None else TextBlock(run.font, run.text)
            for run in runs
            if run.text
        ]
    )


def _is_date_cell(cell: Cell) -> bool:
    return (
        cell.data_type == "d"
        or isinstance(cell.value, (date, datetime, time))
    ) and not isinstance(cell.value, timedelta)


def _record_type_preserving_entry(
    veiler: _Pseudonymizer,
    original: str,
    *,
    kind: str,
    data_type: Literal["number", "date", "datetime", "time"],
    transform: dict[str, Any],
) -> None:
    if getattr(veiler, "_is_redactor", False):
        return
    ordinal = len(veiler.entries) + 1
    veiler.entries.append(
        KeysetEntry(
            ordinal=ordinal,
            original=original,
            kind=kind,
            data_type=data_type,
            token=None,
            transform=transform,
        )
    )


def _veil_cell(
    cell: Cell,
    veiler: _Pseudonymizer,
    *,
    whole: bool,
    mask_numbers: bool = False,
    numeric_mode: TypePreservingMode = "token",
    date_mode: TypePreservingMode = "token",
    numeric_bijection: NumericBijection | None = None,
    date_shifter: DateShifter | None = None,
) -> bool:
    if cell.value is None or cell.value == "":
        return False
    # Preserve formula cells when type-preserving mode is requested so spreadsheets stay live.
    if (
        whole
        and cell.data_type == "f"
        and (numeric_mode == "preserve_type" or date_mode == "preserve_type")
    ):
        return True
    if (
        numeric_mode == "preserve_type"
        and cell.data_type == "n"
        and type(cell.value) in (int, float)
    ):
        if numeric_bijection is None:
            raise ValueError("Missing numeric bijection state")
        packed = _xlsx_cell_values.pack(cell)
        fake = numeric_bijection.mask(cell.value)
        _record_type_preserving_entry(
            veiler,
            packed,
            kind="NUMBER",
            data_type="number",
            transform={
                "op": "numeric_bijection",
                "sheet": cell.parent.title,
                "cell": cell.coordinate,
                "masked": fake,
                "py_type": "int" if type(fake) is int else "float",
            },
        )
        cell.value = fake
        cell.data_type = "n"
        return True
    if date_mode == "preserve_type" and _is_date_cell(cell):
        if date_shifter is None:
            raise ValueError("Missing date shifter state")
        packed = _xlsx_cell_values.pack(cell)
        value = cell.value
        wb_epoch = cell.parent.parent.epoch
        min_date = max(wb_epoch.date() + timedelta(days=1), date(1900, 1, 2))
        if isinstance(value, datetime):
            timed = value.time() != time(0, 0)
            shifted = date_shifter.mask_datetime(value, timed=timed, min_date=min_date)
            dt_kind: Literal["date", "datetime", "time"] = "datetime"
        elif isinstance(value, date):
            shifted = date_shifter.mask_date(value, min_date=min_date)
            dt_kind = "date"
        elif isinstance(value, time):
            shifted = date_shifter.mask_time(value)
            dt_kind = "time"
        else:
            return False
        _record_type_preserving_entry(
            veiler,
            packed,
            kind="DATE",
            data_type=dt_kind,
            transform={
                "op": "date_shift",
                "sheet": cell.parent.title,
                "cell": cell.coordinate,
                "masked": to_ISO8601(shifted),
            },
        )
        cell._value = shifted
        cell.data_type = "d"
        # Use ISO date/datetime serialization so microsecond values round-trip losslessly.
        cell.parent.parent.iso_dates = True
        return True
    if not whole and not (mask_numbers and cell.data_type == "n"):
        return False
    if veiler.token_mode == "length" or getattr(veiler, "_is_redactor", False):
        basis = _xlsx_cell_values.length_basis(cell)
        if len(basis) > _MAX_CELL_TEXT:
            raise ValueError("XLSX cell exceeds the text limit")
        cell.value = veiler._wrap_mask(
            veiler.token(basis, kind="CELL" if whole else "NUMBER")
        )
        return True
    if cell.data_type == "s" and len(str(cell.value)) > _MAX_CELL_TEXT:
        raise ValueError("XLSX cell exceeds the text limit")
    original = _xlsx_cell_values.pack(cell)
    if veiler._session is None and veiler._collision_in(original):
        raise ValueError("An input cell contains the newly generated token prefix")
    ordinal = veiler.ordinal(original, kind="CELL", data_type="xlsx_cell")
    if veiler.token_mode == "semantic":
        token = _semantic_token(
            veiler.keyset_id, "CELL", ordinal, prefix=veiler.semantic_prefix
        )
    else:
        token = f"{veiler.prefix}cell:{ordinal}]]"
    # Record the exact cell token on the entry metadata as well.
    entry = veiler.entries[ordinal - 1]
    if entry.token is None:
        veiler.entries[ordinal - 1] = KeysetEntry(
            ordinal=entry.ordinal,
            original=entry.original,
            kind=entry.kind,
            data_type=entry.data_type,
            token=token,
            transform=entry.transform,
        )
    cell.value = token
    return True


def _unveil_cell(
    cell: Cell,
    tokens: re.Pattern[str] | None,
    originals: dict[str, str],
    transforms: dict[tuple[str, str], KeysetEntry] | None = None,
    restored_transforms: set[tuple[str, str]] | None = None,
) -> bool:
    if transforms is not None:
        key = (cell.parent.title, cell.coordinate)
        entry = transforms.get(key)
        if entry is not None and entry.transform is not None:
            op = entry.transform.get("op")
            if op == "numeric_bijection":
                expected = entry.transform.get("masked")
                expected_py_type = entry.transform.get("py_type")
                if (
                    cell.data_type != "n"
                    or type(cell.value) not in (int, float)
                    or type(expected) not in (int, float)
                ):
                    raise ValueError("XLSX type-preserving numeric cell does not match keyset")
                if (
                    expected_py_type is not None
                    and type(cell.value).__name__ != expected_py_type
                ):
                    raise ValueError("XLSX type-preserving numeric cell type does not match keyset")
                if isinstance(expected, int) and isinstance(cell.value, int):
                    matched = cell.value == expected
                elif float(expected) == 0.0:
                    matched = float(cell.value) == 0.0
                else:
                    matched = isclose(
                        float(cell.value), float(expected), rel_tol=1e-12, abs_tol=0.0
                    )
                if not matched:
                    raise ValueError("XLSX type-preserving numeric cell does not match keyset")
                _xlsx_cell_values.restore_value(cell, entry.original)
                if restored_transforms is not None:
                    restored_transforms.add(key)
                return True
            if op == "date_shift":
                expected_iso = entry.transform.get("masked")
                actual = cell.value
                if not isinstance(expected_iso, str) or not isinstance(
                    actual, (date, datetime, time)
                ):
                    raise ValueError("XLSX type-preserving date cell does not match keyset")
                if entry.data_type == "date" and isinstance(actual, datetime):
                    if actual.time() != time(0, 0):
                        raise ValueError(
                            "XLSX type-preserving date cell does not match keyset"
                        )
                    actual_iso = to_ISO8601(actual.date())
                else:
                    actual_iso = to_ISO8601(actual)
                if actual_iso != expected_iso:
                    raise ValueError("XLSX type-preserving date cell does not match keyset")
                _xlsx_cell_values.restore_value(cell, entry.original)
                if restored_transforms is not None:
                    restored_transforms.add(key)
                return True
    if tokens is None or cell.data_type != "s" or not isinstance(cell.value, (str, CellRichText)):
        return False
    token = tokens.fullmatch(str(cell.value))
    if token is None:
        return False
    original = originals.get(token[1])
    if original is None:
        return False
    _xlsx_cell_values.restore_value(cell, original)
    return True


def _prepare_workbook_for_write(workbook: Workbook) -> None:
    for worksheet in workbook.worksheets:
        for cell in worksheet._cells.values():
            if not 1 <= cell.row <= _MAX_ROW or not 1 <= cell.column <= _MAX_COLUMN:
                raise ValueError("Cell coordinate is outside the XLSX grid")
            value = cell.value
            if cell.data_type == "n" and type(value) in (int, float):
                if type(value) is float and not isfinite(value):
                    raise ValueError("Unsupported XLSX cell value")
                # The openpyxl writer rounds numbers to 16 significant digits.
                cell._value = str(value)
            elif isinstance(value, timedelta) and not is_timedelta_format(
                cell.number_format
            ):
                cell.number_format = FORMAT_DATE_TIMEDELTA
            elif isinstance(value, (date, time)) and (
                type(value) is date
                or (isinstance(value, (datetime, time)) and value.microsecond != 0)
                or not is_date_format(cell.number_format)
                or is_timedelta_format(cell.number_format)
                or (
                    isinstance(value, datetime)
                    and 0 <= to_excel(value, workbook.epoch) < 1
                )
            ):
                # Use ISO for dates or times that a numeric serial would retype or truncate.
                workbook.iso_dates = True


def _sheet_header_map(worksheet, header_rows: int) -> dict[str, list[int]]:
    mapping: dict[str, list[int]] = {}
    if header_rows < 1:
        return mapping
    for cell in worksheet._cells.values():
        if isinstance(cell, Cell) and cell.row == header_rows and cell.value is not None:
            key = str(cell.value)
            mapping.setdefault(key, []).append(cell.column)
    return mapping


def _row_matches(row: int, parsed_rows: _ParsedRows) -> bool:
    mode, val = parsed_rows
    if mode == "all":
        return True
    if mode == "range":
        return val[0] <= row <= val[1]
    return row in val


def _col_matches(col: int, sheet_cols: tuple[str, Any]) -> bool:
    mode, val = sheet_cols
    if mode == "all":
        return True
    if mode == "range":
        return val[0] <= col <= val[1]
    return col in val


def _selected_cells(
    workbook: Workbook,
    *,
    sheet: str | None,
    parsed_rows: _ParsedRows,
    parsed_cols: _ParsedCols,
    parsed_cells: dict[str | None, frozenset[str]] | None,
    column_policies: dict[int | str, Policy] | None,
    header_rows: int,
) -> Iterator[tuple[int, Cell, Policy | None]]:
    positions = {title: number for number, title in enumerate(workbook.sheetnames, 1)}
    worksheets = [
        (positions[ws.title], ws)
        for ws in workbook.worksheets
        if sheet is None or ws.title == sheet
    ]
    if sheet is not None and not worksheets:
        raise ValueError("The requested worksheet does not exist")
    if parsed_cells is not None:
        known_titles = {ws.title for _, ws in worksheets}
        for target_sheet in parsed_cells:
            if target_sheet is not None and target_sheet not in known_titles:
                raise ValueError(
                    f"The requested worksheet {target_sheet!r} in cells does not exist"
                )

    need_headers = parsed_cols[0] == "names" or (
        column_policies is not None
        and any(type(k) is str for k in column_policies)
    )
    requested_col_names = set(parsed_cols[1]) if parsed_cols[0] == "names" else set()
    requested_policy_names = (
        {k for k in column_policies if type(k) is str} if column_policies else set()
    )
    found_col_names: set[str] = set()
    found_policy_names: set[str] = set()

    sheet_plans: list[tuple[int, Any, tuple[str, Any], dict[int, Policy]]] = []
    for number, worksheet in worksheets:
        header_map = _sheet_header_map(worksheet, header_rows) if need_headers else {}
        if parsed_cols[0] == "names":
            indices: set[int] = set()
            for name in parsed_cols[1]:
                cols = header_map.get(name)
                if cols:
                    found_col_names.add(name)
                    indices.update(cols)
            sheet_cols: tuple[str, Any] = ("set", frozenset(indices))
        else:
            sheet_cols = parsed_cols

        resolved_policies: dict[int, Policy] = {}
        if column_policies:
            for key, pol in column_policies.items():
                if type(key) is int:
                    if key in resolved_policies:
                        raise ValueError(f"Ambiguous column_policies for column {key}")
                    resolved_policies[key] = pol
                else:
                    cols = header_map.get(key)
                    if cols:
                        found_policy_names.add(key)
                        for col_idx in cols:
                            if col_idx in resolved_policies:
                                raise ValueError(
                                    f"Ambiguous column_policies: column {col_idx} specified by both index and name"
                                )
                            resolved_policies[col_idx] = pol
        sheet_plans.append((number, worksheet, sheet_cols, resolved_policies))

    missing_cols = requested_col_names - found_col_names
    if missing_cols:
        raise ValueError(
            f"XLSX column name(s) not found in header row {header_rows}: {sorted(missing_cols)}"
        )
    missing_policy_cols = requested_policy_names - found_policy_names
    if missing_policy_cols:
        raise ValueError(
            f"XLSX column_policies name(s) not found in header row {header_rows}: {sorted(missing_policy_cols)}"
        )

    for number, worksheet, sheet_cols, resolved_policies in sheet_plans:
        if parsed_cells is not None:
            allowed_coords = parsed_cells.get(None, frozenset()) | parsed_cells.get(
                worksheet.title, frozenset()
            )
            if not allowed_coords:
                continue
        else:
            allowed_coords = None
        for cell in worksheet._cells.values():
            if not isinstance(cell, Cell):
                continue
            if allowed_coords is not None:
                if cell.coordinate not in allowed_coords:
                    continue
                if parsed_rows[0] != "all" and not _row_matches(cell.row, parsed_rows):
                    continue
                if parsed_cols[0] != "all" and not _col_matches(cell.column, sheet_cols):
                    continue
            else:
                if cell.row < header_rows + 1:
                    continue
                if not _row_matches(cell.row, parsed_rows):
                    continue
                if not _col_matches(cell.column, sheet_cols):
                    continue
            yield number, cell, resolved_policies.get(cell.column)


def _rel_target_path(base_part: str, target: str) -> str:
    if target.startswith("/"):
        return normpath(target.lstrip("/"))
    return normpath(join(dirname(base_part), target))


def _sheet_chart_parts(data: bytes, sheet: str) -> frozenset[str]:
    """Return the ZIP part names of charts attached to the named worksheet."""
    check_zip(data)
    chart_parts: set[str] = set()
    with ZipFile(BytesIO(data)) as archive:
        names_lower = {name.lower(): name for name in archive.namelist()}

        def read_member(path: str) -> bytes:
            actual = names_lower.get(path.lower(), path)
            return archive.read(actual)

        try:
            manifest = Manifest.from_tree(
                fromstring(read_member(ARC_CONTENT_TYPES), forbid_dtd=True)
            )
            wb_part_raw = _find_workbook_part(manifest).PartName.lstrip("/")
            wb_part = names_lower.get(wb_part_raw.lower(), wb_part_raw)
            wb_xml = WorkbookPackage.from_tree(
                fromstring(read_member(wb_part), forbid_dtd=True)
            )
            wb_rels = RelationshipList.from_tree(
                fromstring(read_member(get_rels_path(wb_part)), forbid_dtd=True)
            ).to_dict()
        except _PACKAGE_ERRORS:
            return frozenset()

        sheet_part: str | None = None
        for sh in wb_xml.sheets:
            if sh.name == sheet and sh.id in wb_rels:
                rel = wb_rels[sh.id]
                if rel.TargetMode != "External":
                    resolved = _rel_target_path(wb_part, rel.Target)
                    sheet_part = names_lower.get(resolved.lower(), resolved)
                break
        if sheet_part is None:
            return frozenset()

        def read_rels(part_path: str) -> list:
            rel_path = get_rels_path(part_path)
            actual = names_lower.get(rel_path.lower())
            if actual is None:
                return []
            try:
                return list(
                    RelationshipList.from_tree(
                        fromstring(archive.read(actual), forbid_dtd=True)
                    )
                )
            except _PACKAGE_ERRORS:
                return []

        for rel in read_rels(sheet_part):
            if rel.TargetMode == "External":
                continue
            rel_kind = rel.Type.rsplit("/", 1)[-1]
            target_resolved = _rel_target_path(sheet_part, rel.Target)
            target_actual = names_lower.get(target_resolved.lower(), target_resolved)
            if rel_kind == "chart":
                chart_parts.add(target_actual)
            elif rel_kind == "drawing":
                for drel in read_rels(target_actual):
                    if drel.TargetMode == "External":
                        continue
                    if drel.Type.rsplit("/", 1)[-1] == "chart":
                        c_resolved = _rel_target_path(target_actual, drel.Target)
                        chart_parts.add(names_lower.get(c_resolved.lower(), c_resolved))
    return frozenset(chart_parts)


def _is_chart_str_cache_node(node) -> bool:
    parent = node.getparent()
    if parent is None:
        return False
    if parent.tag == _C + "tx":
        return True
    gp = parent.getparent()
    if gp is None:
        return False
    if gp.tag in {_C + "strCache", _C + "strLit"}:
        return True
    if gp.tag == _C + "lvl":
        ggp = gp.getparent()
        if ggp is not None and ggp.tag == _C + "multiLvlStrCache":
            return True
    return False


def _rewrite_xlsx_charts(
    data: bytes,
    edit: EditText,
    *,
    whole: bool = False,
    veiler: _Pseudonymizer | None,
    numeric_mode: TypePreservingMode,
    numeric_bijection: NumericBijection | None,
    allowed_parts: frozenset[str] | None = None,
) -> bytes:
    """Opt-in rewrite of chart string/title caches and type-preserving numeric caches."""
    check_zip(data)
    updates: dict[str, bytes] = {}
    with ZipFile(BytesIO(data)) as source:
        for name in source.namelist():
            low = name.lower()
            if not (low.startswith("xl/charts/") and low.endswith(".xml")):
                continue
            if allowed_parts is not None and name not in allowed_parts:
                continue
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            root = etree.fromstring(source.read(name), parser=parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError("Cannot rewrite XLSX chart with a DTD")
            changed = False

            # 1. Chart rich-text titles / labels (<a:p>/<a:r>/<a:t>).
            for paragraph in root.iter(_A + "p"):
                for nodes in text_groups(
                    child.find(_A + "t") if child.tag == _A + "r" else None
                    for child in paragraph
                ):
                    if rewrite_text_nodes(nodes, lambda text, _: edit(text, whole)):
                        changed = True

            # 2. Chart string caches / multi-level caches / literals / literal titles.
            for node in root.iter(_C + "v"):
                if not node.text or not _is_chart_str_cache_node(node):
                    continue
                edits = edit(node.text, whole)
                if edits:
                    node.text = apply_edits(node.text, edits)
                    changed = True

            # 3. Chart numeric caches (<c:numCache>/<c:numLit>) when preserve_type is active.
            if numeric_mode == "preserve_type" and numeric_bijection is not None and veiler is not None:
                pt_idx = 0
                for node in root.iter(_C + "v"):
                    parent = node.getparent()
                    if parent is None:
                        continue
                    gp = parent.getparent()
                    if gp is None or gp.tag not in {_C + "numCache", _C + "numLit"}:
                        continue
                    current_idx = pt_idx
                    pt_idx += 1
                    raw_text = node.text
                    if raw_text is None:
                        continue
                    stripped = raw_text.strip()
                    if not stripped:
                        continue
                    if _INT_LITERAL.fullmatch(stripped):
                        val: int | float = int(stripped)
                    else:
                        try:
                            val = float(stripped)
                        except ValueError:
                            continue
                        if not isfinite(val):
                            raise ValueError("Unsupported non-finite XLSX chart numeric cache")
                    fake = numeric_bijection.mask(val)
                    _record_type_preserving_entry(
                        veiler,
                        raw_text,
                        kind="NUMBER",
                        data_type="number",
                        transform={
                            "op": "chart_num_bijection",
                            "part": name,
                            "index": current_idx,
                            "masked": fake,
                            "py_type": "int" if type(fake) is int else "float",
                        },
                    )
                    node.text = str(fake)
                    changed = True

            if changed:
                updates[name] = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
        if not updates:
            return data
        buffer = BytesIO()
        with ZipFile(buffer, "w") as target:
            for info in source.infolist():
                raw = updates.get(info.filename)
                target.writestr(info, source.read(info) if raw is None else raw)
            target.comment = source.comment
    result = buffer.getvalue()
    check_zip(result)
    return result


def _unveil_xlsx_charts(
    data: bytes,
    chart_transforms: dict[tuple[str, int], KeysetEntry],
    *,
    verify_only: bool = False,
    check_py_type: bool = True,
) -> bytes:
    """Verify and restore type-preserving numeric chart cache entries fail-closed."""
    if not chart_transforms:
        return data
    check_zip(data)
    updates: dict[str, bytes] = {}
    restored: set[tuple[str, int]] = set()
    needed_parts = {part for part, _ in chart_transforms}
    with ZipFile(BytesIO(data)) as source:
        for name in source.namelist():
            if name not in needed_parts:
                continue
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            root = etree.fromstring(source.read(name), parser=parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError("Cannot restore XLSX chart with a DTD")
            changed = False
            pt_idx = 0
            for node in root.iter(_C + "v"):
                parent = node.getparent()
                if parent is None:
                    continue
                gp = parent.getparent()
                if gp is None or gp.tag not in {_C + "numCache", _C + "numLit"}:
                    continue
                key = (name, pt_idx)
                pt_idx += 1
                entry = chart_transforms.get(key)
                if entry is None or entry.transform is None:
                    continue
                expected = entry.transform.get("masked")
                expected_py_type = entry.transform.get("py_type")
                raw_text = (node.text or "").strip()
                if not raw_text or type(expected) not in (int, float):
                    raise ValueError("XLSX chart numeric cache does not match keyset")
                if _INT_LITERAL.fullmatch(raw_text):
                    actual: int | float = int(raw_text)
                else:
                    try:
                        actual = float(raw_text)
                    except ValueError:
                        raise ValueError("XLSX chart numeric cache does not match keyset") from None
                    if not isfinite(actual):
                        raise ValueError("XLSX chart numeric cache does not match keyset")
                if (
                    check_py_type
                    and expected_py_type is not None
                    and type(actual).__name__ != expected_py_type
                ):
                    raise ValueError("XLSX chart numeric cache type does not match keyset")
                if isinstance(expected, int) and isinstance(actual, int):
                    matched = actual == expected
                elif float(expected) == 0.0:
                    matched = float(actual) == 0.0
                else:
                    matched = isclose(
                        float(actual), float(expected), rel_tol=1e-12, abs_tol=0.0
                    )
                if not matched:
                    raise ValueError("XLSX chart numeric cache does not match keyset")
                restored.add(key)
                if not verify_only:
                    node.text = entry.original
                    changed = True
            if changed:
                updates[name] = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
        if len(restored) != len(chart_transforms):
            raise ValueError(
                "XLSX type-preserving chart numeric cache or part is missing from workbook"
            )
        if not updates:
            return data
        buffer = BytesIO()
        with ZipFile(buffer, "w") as target:
            for info in source.infolist():
                raw = updates.get(info.filename)
                target.writestr(info, source.read(info) if raw is None else raw)
            target.comment = source.comment
    result = buffer.getvalue()
    check_zip(result)
    return result


_EPOCH = datetime(1980, 1, 1)


class _Archive(ZipFile):
    """Give rewritten parts the source timestamps instead of the current time."""

    def __init__(self, file: BytesIO, source: bytes) -> None:
        with ZipFile(BytesIO(source)) as archive:
            self._times = {item.filename: item.date_time for item in archive.infolist()}
            self.invented_times = _invented_times(archive)
        super().__init__(file, "w", ZIP_DEFLATED, allowZip64=True)

    def open(self, name, mode="r", pwd=None, *, force_zip64=False):
        if mode == "w" and isinstance(name, ZipInfo):
            name.date_time = self._times.get(name.filename, _EPOCH.timetuple()[:6])
        return super().open(name, mode, pwd, force_zip64=force_zip64)


def _invented_times(archive: ZipFile) -> tuple[str, ...]:
    """Name the core times that openpyxl set to the current time on load."""
    try:
        core = fromstring(archive.read(ARC_CORE), forbid_dtd=True)
    except KeyError:
        return ("created", "modified")
    except (DefusedXmlException, ParseError):
        return ()
    return tuple(
        name
        for name in ("created", "modified")
        if core.find(f"{{{DCTERMS_NS}}}{name}") is None
    )


def _save(workbook: Workbook, source: bytes) -> bytes:
    _prepare_workbook_for_write(workbook)
    output = BytesIO()
    archive = _Archive(output, source)
    for name in archive.invented_times:
        setattr(workbook.properties, name, _EPOCH)
    # Workbook.save also stamps the current time as the modified property.
    ExcelWriter(workbook, archive).save()
    result = output.getvalue()
    check_zip(result)
    return result


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    sheet: str | None = None,
    parsed_rows: _ParsedRows = ("all", (1, _MAX_ROW)),
    parsed_cols: _ParsedCols = ("all", (1, _MAX_COLUMN)),
    parsed_cells: dict[str | None, frozenset[str]] | None = None,
    column_policies: dict[int | str, Policy] | None = None,
    header_rows: int = 0,
    whole: bool = False,
    edit_cell: Callable[[Cell], bool] | None = None,
    veiler: _Pseudonymizer | None = None,
    veil_mode: Literal["detect", "all", "all_cells"] = "detect",
    numeric_mode: TypePreservingMode = "token",
    date_mode: TypePreservingMode = "token",
    mask_charts: bool = False,
    final_length: Callable[[str], int] = len,
) -> bytes:
    bijection = NumericBijection() if numeric_mode == "preserve_type" else None
    shifter = DateShifter() if date_mode == "preserve_type" else None
    workbook = _load(data)
    try:
        for _, cell, col_policy in _selected_cells(
            workbook,
            sheet=sheet,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            parsed_cells=parsed_cells,
            column_policies=column_policies,
            header_rows=header_rows,
        ):
            if edit_cell is not None:
                if edit_cell(cell):
                    continue
            elif veiler is not None:
                with veiler._override_policy(col_policy):
                    need_cell = (
                        veil_mode == "all_cells"
                        or (veil_mode == "detect" and veiler.numbers)
                        or numeric_mode == "preserve_type"
                        or date_mode == "preserve_type"
                    )
                    if need_cell and _veil_cell(
                        cell,
                        veiler,
                        whole=veil_mode == "all_cells",
                        mask_numbers=veiler.numbers,
                        numeric_mode=numeric_mode,
                        date_mode=date_mode,
                        numeric_bijection=bijection,
                        date_shifter=shifter,
                    ):
                        continue
                    if cell.data_type != "s" or not isinstance(
                        cell.value, (str, CellRichText)
                    ):
                        continue
                    updated = _edit_value(cell.value, edit, whole)
                    if updated is None:
                        continue
                    if final_length(str(updated)) > _MAX_CELL_TEXT:
                        raise ValueError("Rewritten XLSX cell exceeds the text limit")
                    cell.value = updated
                    cell.data_type = "s"
                continue
            if cell.data_type != "s" or not isinstance(cell.value, (str, CellRichText)):
                continue
            updated = _edit_value(cell.value, edit, whole)
            if updated is None:
                continue
            if final_length(str(updated)) > _MAX_CELL_TEXT:
                raise ValueError("Rewritten XLSX cell exceeds the text limit")
            cell.value = updated
            # openpyxl can infer formulas or errors from restored strings.
            cell.data_type = "s"
        saved = _save(workbook, data)
    finally:
        workbook.close()
    if mask_charts:
        allowed_charts = _sheet_chart_parts(saved, sheet) if sheet is not None else None
        saved = _rewrite_xlsx_charts(
            saved,
            edit,
            whole=whole or veil_mode == "all_cells",
            veiler=veiler,
            numeric_mode=numeric_mode,
            numeric_bijection=bijection,
            allowed_parts=allowed_charts,
        )
    return saved


def _rewrite_umya(
    data: bytes,
    edit: EditText,
    *,
    sheet: str | None = None,
    parsed_rows: _ParsedRows = ("all", (1, _MAX_ROW)),
    parsed_cols: _ParsedCols = ("all", (1, _MAX_COLUMN)),
    header_rows: int = 0,
    whole: bool = False,
    final_utf16_units: Callable[[str], int] | None = None,
) -> bytes:
    try:
        from veilkit_native_xlsx import rewrite_workbook
    except ImportError:
        from .._native_formats import install_hint

        raise ImportError(
            "The umya engine needs the veilkit-native-xlsx wheel released with this Veilkit version: "
            + install_hint("veilkit-native-xlsx")
        ) from None
    from ._xlsx_shared_strings import compact

    rows_bounds = parsed_rows[1]
    cols_bounds = parsed_cols[1]
    worksheets = _preflight(data, require_standard=True)
    data = compact(
        data,
        set(worksheets),
        validate_coordinate=_validate_cell_coordinate,
        prune=False,
    )

    def check_text(text: str) -> None:
        units = (
            final_utf16_units(text)
            if final_utf16_units is not None
            else len(text.encode("utf-16-le")) // 2
        )
        if units > _MAX_CELL_TEXT:
            raise ValueError("Rewritten XLSX cell exceeds the text limit")

    def plain(text: str) -> str | None:
        edits = edit(text, whole)
        if not edits:
            return None
        changed = apply_edits(text, edits)
        check_text(changed)
        return changed

    def rich(parts: list[str]) -> list[str] | None:
        runs = [_RichRun(text, None) for text in parts]
        if not rewrite_text_nodes(runs, lambda text, _: edit(text, whole)):
            return None
        changed = [run.text or "" for run in runs]
        check_text("".join(changed))
        return changed

    result = rewrite_workbook(
        data,
        sheet,
        (max(rows_bounds[0], header_rows + 1), rows_bounds[1]),
        cols_bounds,
        plain,
        rich,
    )
    pruned = compact(
        result,
        _native_parts(result),
        validate_coordinate=_validate_cell_coordinate,
        prune=True,
    )
    check_zip(pruned)
    return pruned


def _writer(engine: str):
    if engine == "openpyxl":
        return _rewrite
    if engine == "umya":
        return _rewrite_umya
    raise ValueError("engine must be 'openpyxl' or 'umya'")


def preview(
    data: bytes,
    *,
    sheet: str | None = None,
    rows: RowSelection = None,
    columns: ColumnSelection = None,
    cells: CellSelection = None,
    column_policies: Mapping[int | str, Policy] | None = None,
    header_rows: int = 1,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> tuple[TextMatch, ...]:
    """Find matches in the default XLSX engine's PII scope without writing."""
    _validate_scope(sheet, header_rows)
    parsed_rows = _parse_xlsx_rows(rows)
    parsed_cols = _parse_xlsx_columns(columns, header_rows=header_rows)
    parsed_cells = _parse_xlsx_cells(cells, sheet=sheet)
    validated_policies = _validate_column_policies(
        column_policies, header_rows=header_rows
    )
    default_detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    default_numbers = _uses_numbers(numbers, policy)
    policy_detectors: dict[int, tuple[Callable, bool]] = {}
    if validated_policies:
        for pol in validated_policies.values():
            pid = id(pol)
            if pid not in policy_detectors:
                col_nouns = False if not pol.builtins else nouns
                col_numbers_arg = False if not pol.builtins else numbers
                policy_detectors[pid] = (
                    document_detector(
                        dictionary=dictionary,
                        nouns=col_nouns,
                        numbers=col_numbers_arg,
                        policy=pol,
                        detector=detector,
                        allowlist=allowlist,
                    ),
                    False if not pol.builtins else _uses_numbers(numbers, pol),
                )

    matches = []
    workbook = _load(data)
    try:
        for number, cell, col_policy in _selected_cells(
            workbook,
            sheet=sheet,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            parsed_cells=parsed_cells,
            column_policies=validated_policies,
            header_rows=header_rows,
        ):
            part = f"sheet:{number}"
            if col_policy is not None:
                detect, native_numbers = policy_detectors[id(col_policy)]
            else:
                detect, native_numbers = default_detect, default_numbers
            if cell.data_type == "s" and isinstance(cell.value, (str, CellRichText)):
                matches.extend(
                    TextMatch(part, cell.coordinate, match.start, match.end, match.kind)
                    for match in detect(str(cell.value))
                )
            elif (
                native_numbers
                and cell.data_type == "n"
                and cell.value is not None
                and cell.value != ""
            ):
                matches.append(
                    TextMatch(
                        part,
                        cell.coordinate,
                        0,
                        len(_xlsx_cell_values.length_basis(cell)),
                        "NUMBER",
                    )
                )
    finally:
        workbook.close()
    return tuple(matches)


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    sheet: str | None = None,
    rows: RowSelection = None,
    columns: ColumnSelection = None,
    cells: CellSelection = None,
    column_policies: Mapping[int | str, Policy] | None = None,
    header_rows: int = 1,
    mode: Literal["detect", "all", "all_cells"] = "detect",
    engine: Literal["openpyxl", "umya"] = "openpyxl",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    token_mode: TokenMode | None = None,
    token_profile: TokenProfile | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    numeric_mode: TypePreservingMode = "token",
    date_mode: TypePreservingMode = "token",
    mask_charts: bool = False,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    repeat_all: bool = False,
) -> VeiledFile:
    """Veil detected spans, whole text cells or every populated cell in scope."""
    _validate_scope(sheet, header_rows)
    if mode not in ("detect", "all", "all_cells"):
        raise ValueError("mode must be 'detect', 'all', or 'all_cells'")
    repeat_whole = _repeat_all(mode, repeat_all)
    if numeric_mode not in ("token", "preserve_type"):
        raise ValueError("numeric_mode must be 'token' or 'preserve_type'")
    if date_mode not in ("token", "preserve_type"):
        raise ValueError("date_mode must be 'token' or 'preserve_type'")
    if type(mask_charts) is not bool:
        raise ValueError("mask_charts must be a boolean")

    parsed_rows = _parse_xlsx_rows(rows)
    parsed_cols = _parse_xlsx_columns(columns, header_rows=header_rows)
    parsed_cells = _parse_xlsx_cells(cells, sheet=sheet)
    validated_policies = _validate_column_policies(
        column_policies, header_rows=header_rows
    )
    _check_umya_compat(
        engine=engine,
        mode=mode,
        numeric_mode=numeric_mode,
        date_mode=date_mode,
        parsed_rows=parsed_rows,
        parsed_cols=parsed_cols,
        parsed_cells=parsed_cells,
        column_policies=validated_policies,
        mask_charts=mask_charts,
    )

    session = _extract_session(store)
    if session is not None and (
        numeric_mode == "preserve_type" or date_mode == "preserve_type"
    ):
        raise ValueError(
            "XLSX type-preserving modes require a per-file keyset store, not a shared VeilSession"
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
        repeat_whole=repeat_whole,
    )
    if veiler.token_mode == "length" and (
        numeric_mode == "preserve_type" or date_mode == "preserve_type"
    ):
        raise ValueError(
            "XLSX type-preserving modes require token_mode='key' or 'semantic'"
        )
    if engine == "openpyxl":
        rewrite = partial(
            _rewrite,
            sheet=sheet,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            parsed_cells=parsed_cells,
            column_policies=validated_policies,
            header_rows=header_rows,
            whole=mode == "all",
            veiler=veiler,
            veil_mode=mode,
            numeric_mode=numeric_mode,
            date_mode=date_mode,
            mask_charts=mask_charts,
            final_length=veiler._final_length,
        )
    else:
        rewrite = partial(
            _rewrite_umya,
            sheet=sheet,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            header_rows=header_rows,
            whole=mode == "all",
            final_utf16_units=veiler._final_utf16_units,
        )
    result = _veil_file(data, store, rewrite, veiler, kind="xlsx")
    omitted: list[str] = []
    if sheet is not None:
        omitted.append("unselected_sheets")
    if rows is not None:
        omitted.append("unselected_rows")
    if columns is not None:
        omitted.append("unselected_columns")
    if cells is not None:
        omitted.append("unselected_cells")
    if header_rows > 0 and cells is None:
        omitted.append("header_rows")
    allowed_charts = (
        _sheet_chart_parts(result.data, sheet)
        if (mask_charts and sheet is not None)
        else None
    )
    report = _office_values.inspect_surfaces(
        result.data if mask_charts else data,
        "xlsx",
        covered=("cells", "rich_text", "links", "properties"),
        omitted=tuple(omitted),
        mask_charts=mask_charts,
        chart_numeric_preserved=mask_charts and numeric_mode == "preserve_type",
        allowed_chart_parts=allowed_charts,
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    sheet: str | None = None,
    rows: RowSelection = None,
    columns: ColumnSelection = None,
    cells: CellSelection = None,
    column_policies: Mapping[int | str, Policy] | None = None,
    header_rows: int = 1,
    mode: Literal["detect", "all", "all_cells"] = "detect",
    engine: Literal["openpyxl", "umya"] = "openpyxl",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    style: RedactStyle = "length",
    label: str | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    numeric_mode: TypePreservingMode = "token",
    date_mode: TypePreservingMode = "token",
    mask_charts: bool = False,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    repeat_all: bool = False,
) -> bytes:
    """One-way redact an XLSX workbook without a keyset store."""
    _validate_scope(sheet, header_rows)
    if mode not in ("detect", "all", "all_cells"):
        raise ValueError("mode must be 'detect', 'all', or 'all_cells'")
    repeat_whole = _repeat_all(mode, repeat_all)
    if numeric_mode not in ("token", "preserve_type"):
        raise ValueError("numeric_mode must be 'token' or 'preserve_type'")
    if date_mode not in ("token", "preserve_type"):
        raise ValueError("date_mode must be 'token' or 'preserve_type'")
    if type(mask_charts) is not bool:
        raise ValueError("mask_charts must be a boolean")

    parsed_rows = _parse_xlsx_rows(rows)
    parsed_cols = _parse_xlsx_columns(columns, header_rows=header_rows)
    parsed_cells = _parse_xlsx_cells(cells, sheet=sheet)
    validated_policies = _validate_column_policies(
        column_policies, header_rows=header_rows
    )
    _check_umya_compat(
        engine=engine,
        mode=mode,
        numeric_mode=numeric_mode,
        date_mode=date_mode,
        parsed_rows=parsed_rows,
        parsed_cols=parsed_cols,
        parsed_cells=parsed_cells,
        column_policies=validated_policies,
        mask_charts=mask_charts,
    )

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
        repeat_whole=repeat_whole,
    )
    if engine == "openpyxl":
        rewrite = partial(
            _rewrite,
            sheet=sheet,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            parsed_cells=parsed_cells,
            column_policies=validated_policies,
            header_rows=header_rows,
            whole=mode == "all",
            veiler=redactor,
            veil_mode=mode,
            numeric_mode=numeric_mode,
            date_mode=date_mode,
            mask_charts=mask_charts,
            final_length=redactor._final_length,
        )
    else:
        rewrite = partial(
            _rewrite_umya,
            sheet=sheet,
            parsed_rows=parsed_rows,
            parsed_cols=parsed_cols,
            header_rows=header_rows,
            whole=mode == "all",
            final_utf16_units=redactor._final_utf16_units,
        )
    return _redact_file(data, rewrite, redactor, kind="xlsx")


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    engine: Literal["openpyxl", "umya"] = "openpyxl",
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore worksheet tokens, type-preserving cells/charts, or length snapshots."""
    writer = _writer(engine)
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    if resolved_mode == "length":
        return _load_length_document(data, keyset_id, store, "xlsx")
    record = _load_keyset_record(keyset_id, store)
    if any(
        entry.data_type in ("image_original", "image_pixels")
        for entry in record.entries
    ):
        raise ValueError("Image keysets require image.unveil")
    effective_mode, semantic_prefix = _effective_unveil_mode(
        record, token_mode, token_profile
    )
    cell_originals = {
        str(entry.ordinal): entry.original
        for entry in record.entries
        if entry.data_type == "xlsx_cell"
    }
    typed_transforms: dict[tuple[str, str], KeysetEntry] = {}
    chart_transforms: dict[tuple[str, int], KeysetEntry] = {}
    for entry in record.entries:
        if entry.transform is None:
            continue
        op = entry.transform.get("op")
        if (
            op in ("numeric_bijection", "date_shift")
            and isinstance(entry.transform.get("sheet"), str)
            and isinstance(entry.transform.get("cell"), str)
        ):
            typed_transforms[(entry.transform["sheet"], entry.transform["cell"])] = entry
        elif (
            op == "chart_num_bijection"
            and isinstance(entry.transform.get("part"), str)
            and type(entry.transform.get("index")) is int
        ):
            chart_transforms[(entry.transform["part"], entry.transform["index"])] = entry
    edit = _restoration_edits(
        keyset_id,
        record,
        token_mode=effective_mode,
        semantic_prefix=semantic_prefix,
    )
    data = _office_values.restore_links(
        data, "xlsx", keyset_id, record, semantic_prefix=semantic_prefix
    )
    if not cell_originals and not typed_transforms and not chart_transforms:
        return _office_values.visit(writer(data, edit), "xlsx", edit)
    if engine == "umya":
        raise ValueError("XLSX typed cell keysets require the openpyxl engine")

    tokens = None
    if cell_originals:
        if effective_mode == "semantic":
            tokens = re.compile(
                rf"{re.escape(semantic_prefix)}_{_semantic_scope(keyset_id)}_CELL_([1-9][0-9]*)"
            )
        else:
            tokens = re.compile(
                re.escape(_token_prefix(keyset_id) + "cell:") + r"([1-9][0-9]*)\]\]"
            )
    if chart_transforms:
        # Verify raw incoming chart XML before openpyxl normalizes numeric formatting (e.g. 374.0 -> 374).
        _unveil_xlsx_charts(data, chart_transforms, verify_only=True, check_py_type=True)
    restored_transforms: set[tuple[str, str]] = set()
    restored = _rewrite(
        data,
        edit,
        edit_cell=partial(
            _unveil_cell,
            tokens=tokens,
            originals=cell_originals,
            transforms=typed_transforms or None,
            restored_transforms=restored_transforms if typed_transforms else None,
        ),
    )
    if typed_transforms and len(restored_transforms) != len(typed_transforms):
        raise ValueError(
            "XLSX type-preserving cell or worksheet is missing from workbook"
        )
    restored = _office_values.visit(restored, "xlsx", edit)
    if chart_transforms:
        restored = _unveil_xlsx_charts(restored, chart_transforms, check_py_type=False)
    return restored
