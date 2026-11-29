"""Veil selected cells in an XLSX workbook."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import partial
from io import BytesIO
from math import isfinite
from posixpath import dirname, join, normpath
from typing import Literal
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import DefusedXMLParser, fromstring
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.packaging.manifest import Manifest
from openpyxl.packaging.relationship import RelationshipList, get_rels_path
from openpyxl.packaging.workbook import WorkbookPackage
from openpyxl.reader.excel import _find_workbook_part
from openpyxl.styles.numbers import (
    BUILTIN_FORMATS,
    FORMAT_DATE_TIMEDELTA,
    is_date_format,
    is_timedelta_format,
)
from openpyxl.utils.cell import range_boundaries
from openpyxl.utils.datetime import to_excel
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.workbook import Workbook
from openpyxl.xml.constants import ARC_CONTENT_TYPES

from . import _xlsx_cell_values
from ._detection import DictionaryMatcher
from ._files import (
    EditText,
    PseudonymizedFile,
    apply_edits,
    check_zip,
    rewrite_text_nodes,
    veil_file,
)
from ._keyset_store import KeysetStore
from ._policy import DetectionPolicy
from ._text import (
    _Pseudonymizer,
    _load_keyset,
    _restoration_edits,
    _token_prefix,
    _xlsx_cell_value_prefix,
)

_MAX_ROW = 1_048_576
_MAX_COLUMN = 16_384
_MAX_CELL_TEXT = 32_767
_MAX_MERGED_CELLS = 250_000
_MAX_BULK_CELL_RECORDS = 1_000_000
_MERGE_TAG = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}mergeCell"
_ROW_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
_CELL_COORDINATE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_PACKAGE_ERRORS = (
    BadZipFile,
    DefusedXmlException,
    InvalidFileException,
    KeyError,
    ParseError,
    OSError,
)


@dataclass(slots=True)
class _RichRun:
    text: str | None
    font: InlineFont | None


@dataclass(slots=True)
class _BulkRules:
    date_styles: frozenset[int] = frozenset()


def _bounds(bounds: tuple[int, int] | None, limit: int, name: str) -> tuple[int, int]:
    if bounds is None:
        return 1, limit
    if (
        not isinstance(bounds, tuple)
        or len(bounds) != 2
        or any(type(value) is not int for value in bounds)
        or not 1 <= bounds[0] <= bounds[1] <= limit
    ):
        raise ValueError(f"{name} must be an inclusive pair within the XLSX grid")
    return bounds


def _related_part(workbook_name: str, target: str) -> str:
    if target.startswith("/"):
        return target[1:]
    return normpath(join(dirname(workbook_name), target))


def _bulk_date_styles(archive: ZipFile, path: str) -> frozenset[int]:
    tree = fromstring(archive.read(path), forbid_dtd=True)
    overrides = {
        int(item.attrib["numFmtId"]): item.attrib["formatCode"]
        for item in tree.findall("{*}numFmts/{*}numFmt")
    }
    date_styles = set()
    for index, style in enumerate(tree.findall("{*}cellXfs/{*}xf")):
        format_id = int(style.get("numFmtId", "0"))
        fmt = overrides.get(format_id, BUILTIN_FORMATS.get(format_id))
        locale_date = fmt is None and (27 <= format_id <= 36 or 50 <= format_id <= 58)
        if locale_date or is_date_format(fmt) or is_timedelta_format(fmt):
            date_styles.add(index)
    if 0 in date_styles:
        raise ValueError(
            "XLSX bulk export does not support a default date or duration style"
        )
    return frozenset(date_styles)


def _check_bulk_relationships(
    archive: ZipFile, workbook_name: str, rels, xml_parts, rules: _BulkRules
) -> None:
    entries = archive.namelist()
    names = {name.lower(): name for name in entries}
    if len(names) != len(entries):
        raise ValueError("Ambiguous XLSX package member names")
    package_rels = RelationshipList.from_tree(
        fromstring(archive.read("_rels/.rels"), forbid_dtd=True)
    )
    documents = [
        rel
        for rel in package_rels
        if rel.Type.endswith("/relationships/officeDocument")
    ]
    if (
        len(documents) != 1
        or documents[0].TargetMode == "External"
        or documents[0].Target.lstrip("/") != workbook_name
    ):
        raise ValueError("XLSX workbook relationships disagree with its manifest")
    for rel in rels.values():
        if rel.Type.rsplit("/", 1)[-1] == "worksheet":
            if rel.TargetMode == "External":
                raise ValueError("External XLSX worksheet target")
            target = _related_part(workbook_name, rel.Target)
            xml_parts.add(names[target.lower()])

    for kind in ("styles", "sharedStrings"):
        canonical = join(dirname(workbook_name), f"{kind}.xml").lower()
        related = [rel for rel in rels.values() if rel.Type.rsplit("/", 1)[-1] == kind]
        if not related and canonical not in names:
            continue
        if (
            len(related) != 1
            or related[0].TargetMode == "External"
            or _related_part(workbook_name, related[0].Target).lower() != canonical
            or canonical not in names
        ):
            raise ValueError("Unsupported XLSX styles or shared-string relationship")
        if kind == "styles":
            rules.date_styles = _bulk_date_styles(archive, names[canonical])


def _part_layout(
    archive: ZipFile,
    *,
    bulk_rules: _BulkRules | None = None,
    require_standard: bool = False,
) -> tuple[set[str], Counter[str]]:
    manifest = Manifest.from_tree(
        fromstring(archive.read(ARC_CONTENT_TYPES), forbid_dtd=True)
    )
    workbook_part = _find_workbook_part(manifest).PartName
    if require_standard and workbook_part != "/xl/workbook.xml":
        raise ValueError("The umya engine requires a standard XLSX workbook path")
    workbook_name = workbook_part[1:]
    workbook = WorkbookPackage.from_tree(
        fromstring(archive.read(workbook_name), forbid_dtd=True)
    )
    rels = RelationshipList.from_tree(
        fromstring(archive.read(get_rels_path(workbook_name)), forbid_dtd=True)
    ).to_dict()

    # Follow loader targets even with alternate suffixes, counting each reference.
    worksheets: Counter[str] = Counter()
    for sheet in workbook.sheets:
        if not sheet.id or "chartsheet" in rels[sheet.id].Type:
            continue
        rel = rels[sheet.id]
        if rel.TargetMode != "External":
            target = _related_part(workbook_name, rel.Target)
            worksheets[target] += 1
    if require_standard and (
        len(worksheets) != len(workbook.sheets)
        or any(
            not path.startswith("xl/worksheets/") or not path.endswith(".xml")
            for path in worksheets
        )
    ):
        raise ValueError("The umya engine requires distinct standard XLSX worksheets")

    xml_extensions = {".xml", ".rels", ".vml"}
    xml_extensions.update(
        "." + part.Extension.lower()
        for part in manifest.Default
        if part.ContentType.lower().endswith(("+xml", "/xml"))
    )
    xml_parts = {
        part.PartName[1:]
        for part in manifest.Override
        if part.ContentType.lower().endswith(("+xml", "/xml"))
    }
    xml_parts.update(
        name
        for name in archive.namelist()
        if name.lower().endswith(tuple(xml_extensions))
    )
    xml_parts.update(worksheets)
    if bulk_rules is not None:
        _check_bulk_relationships(archive, workbook_name, rels, xml_parts, bulk_rules)
    return xml_parts, worksheets


def _merged_cell_count(ref: str) -> int:
    try:
        col1, row1, col2, row2 = range_boundaries(ref)
    except ValueError:
        raise ValueError("Invalid merged cell range") from None
    if not (
        None not in (col1, row1, col2, row2)
        and 1 <= row1 <= row2 <= _MAX_ROW
        and 1 <= col1 <= col2 <= _MAX_COLUMN
    ):
        raise ValueError("Merged range is outside the XLSX grid")
    return (col2 - col1 + 1) * (row2 - row1 + 1)


class _MergeTarget:
    def __init__(self, total: int, usage: int) -> None:
        self.total = total
        self._usage = usage
        self._merges: list[dict[str, str]] = []

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if tag == _MERGE_TAG:
            self._merges.append(attributes)

    def end(self, tag: str) -> None:
        if tag == _MERGE_TAG:
            self.total += _merged_cell_count(self._merges.pop()["ref"]) * self._usage
            if self.total > _MAX_MERGED_CELLS:
                raise ValueError("XLSX exceeds the merged-cell limit")


def _validate_cell_coordinate(coordinate: str) -> None:
    match = _CELL_COORDINATE.fullmatch(coordinate)
    if match is not None:
        column, row = match.groups()
        if (len(column) < 3 or column <= "XFD") and int(row) <= _MAX_ROW:
            return
    raise ValueError("Cell coordinate is outside the XLSX grid")


class _BulkGridTarget(_MergeTarget):
    def __init__(self, total: int, usage: int, date_styles: frozenset[int]) -> None:
        super().__init__(total, usage)
        self._is_worksheet: bool | None = True if usage else None
        self._shared_cell = False
        self._shared_index: str | None = None
        self._shared_strings = 0
        self._in_value = False
        self._cell_type: str | None = None
        self._date_styles = date_styles

    def bind(self, parser: DefusedXMLParser) -> None:
        # Calamine uses the first text event. Expat exposes raw entity references.
        parser.parser.buffer_text = False
        self._input_context = parser.parser.GetInputContext
        parser.parser.StartCdataSectionHandler = self._reject_special_value
        parser.parser.CommentHandler = self._reject_special_value
        parser.parser.ProcessingInstructionHandler = self._reject_special_value

    def _reject_special_value(self, *_unused: str) -> None:
        if self._in_value:
            raise ValueError("Unsupported XLSX scalar value encoding")

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        # Bound references before the Rust decoder converts them to integers.
        local_name = tag.rsplit("}", 1)[-1]
        if self._is_worksheet is None:
            self._is_worksheet = local_name == "worksheet"
        if local_name == "sst" and "uniqueCount" in attributes:
            count = attributes["uniqueCount"]
            if (
                not 1 <= len(count) <= 7
                or not count.isascii()
                or not count.isdecimal()
                or int(count) > _MAX_BULK_CELL_RECORDS
            ):
                raise ValueError("Invalid XLSX shared-string table size")
        elif local_name == "si":
            self._shared_strings += 1
            if self._shared_strings > _MAX_BULK_CELL_RECORDS:
                raise ValueError("XLSX exceeds the bulk shared-string limit")
        if not self._is_worksheet:
            return
        if self._in_value:
            self._reject_special_value()
        if local_name == "f":
            raise ValueError("XLSX bulk export requires values without formulas")
        if local_name == "c":
            self._cell_type = attributes.get("t")
            self._shared_cell = self._cell_type == "s"
            if self._date_styles and self._cell_type in (None, "n"):
                style = int(attributes.get("s", "0"))
                if style in self._date_styles:
                    raise ValueError(
                        "XLSX bulk export requires values without dates or durations"
                    )
            if "r" in attributes:
                _validate_cell_coordinate(attributes["r"])
        elif local_name == "row" and "r" in attributes:
            row = attributes["r"]
            if _ROW_NUMBER.fullmatch(row) is None or int(row) > _MAX_ROW:
                raise ValueError("Row number is outside the XLSX grid")
        elif local_name == "dimension" and "ref" in attributes:
            reference = attributes["ref"]
            start, separator, end = reference.partition(":")
            _validate_cell_coordinate(start)
            if separator:
                _validate_cell_coordinate(end)
                first_column, first_row, last_column, last_row = range_boundaries(
                    reference
                )
                if first_column > last_column or first_row > last_row:
                    raise ValueError("XLSX dimension coordinates are reversed")
        elif local_name == "v":
            self._in_value = True
            if self._shared_cell:
                self._shared_index = ""
        super().start(tag, attributes)

    def data(self, text: str) -> None:
        if self._in_value and self._cell_type in (None, "n", "b", "s", "e"):
            context = self._input_context()
            if context is None or context.startswith((b"&", b"\0&")):
                raise ValueError("Unsupported XLSX scalar value encoding")
        if self._shared_index is not None and text:
            if (
                len(self._shared_index) + len(text) > 8
                or not text.isascii()
                or not text.isdecimal()
            ):
                raise ValueError("Invalid XLSX shared-string index")
            self._shared_index += text

    def end(self, tag: str) -> None:
        if not self._is_worksheet:
            return
        if self._shared_cell or self._in_value:
            local_name = tag.rsplit("}", 1)[-1]
            if local_name == "v":
                self._in_value = False
                if self._shared_index == "":
                    raise ValueError("Invalid XLSX shared-string index")
                self._shared_index = None
            elif local_name == "c":
                self._shared_cell = False
        super().end(tag)


def _check_merge_budget(
    data: bytes, *, validate_grid: bool = False, require_standard: bool = False
) -> Counter[str]:
    # openpyxl materializes each cell of a merged range, even in tiny XML inputs.
    total = 0
    with ZipFile(BytesIO(data)) as archive:
        rules = _BulkRules() if validate_grid else None
        xml_parts, worksheets = _part_layout(
            archive, bulk_rules=rules, require_standard=require_standard
        )
        for item in archive.infolist():
            if item.filename not in xml_parts:
                continue
            usage = worksheets[item.filename]
            if rules is not None:
                merge_target = _BulkGridTarget(total, usage, rules.date_styles)
            else:
                merge_target = _MergeTarget(total, usage) if usage else None
            parser = DefusedXMLParser(
                target=merge_target if merge_target is not None else object(),
                forbid_dtd=True,
            )
            if isinstance(merge_target, _BulkGridTarget):
                merge_target.bind(parser)
            with archive.open(item) as source:
                while chunk := source.read(16 * 1024):
                    parser.feed(chunk)
                parser.close()
            if merge_target is not None:
                total = merge_target.total
        return worksheets


def _preflight(
    data: bytes, *, validate_grid: bool = False, require_standard: bool = False
) -> Counter[str]:
    check_zip(data)
    try:
        if require_standard:
            return _check_merge_budget(
                data, validate_grid=validate_grid, require_standard=True
            )
        if validate_grid:
            return _check_merge_budget(data, validate_grid=True)
        return _check_merge_budget(data)
    except _PACKAGE_ERRORS:
        raise ValueError("Invalid or unsupported XLSX workbook") from None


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


def _veil_cell(cell: Cell, veiler: _Pseudonymizer, *, whole: bool) -> bool:
    if cell.value is None or cell.value == "" or (not whole and cell.data_type != "n"):
        return False
    if cell.data_type == "s" and len(str(cell.value)) > _MAX_CELL_TEXT:
        raise ValueError("XLSX cell exceeds the text limit")
    original = _xlsx_cell_values.pack(cell)
    if veiler.prefix in original:
        raise ValueError("An input cell contains the newly generated token prefix")
    ordinal = veiler.ordinal(_xlsx_cell_value_prefix(veiler.keyset_id) + original)
    cell.value = f"{veiler.prefix}cell:{ordinal}]]"
    return True


def _unveil_cell(
    cell: Cell, tokens: re.Pattern[str], originals: dict[str, str]
) -> bool:
    if cell.data_type != "s" or not isinstance(cell.value, (str, CellRichText)):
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
                or not is_date_format(cell.number_format)
                or is_timedelta_format(cell.number_format)
                or (
                    isinstance(value, datetime)
                    and 0 <= to_excel(value, workbook.epoch) < 1
                )
            ):
                # Use ISO for dates or times that a numeric serial would retype.
                workbook.iso_dates = True


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    sheet: str | None = None,
    rows: tuple[int, int] = (1, _MAX_ROW),
    columns: tuple[int, int] = (1, _MAX_COLUMN),
    header_rows: int = 0,
    whole: bool = False,
    edit_cell: Callable[[Cell], bool] | None = None,
) -> bytes:
    workbook = _load(data)
    try:
        worksheets = [
            ws for ws in workbook.worksheets if sheet is None or ws.title == sheet
        ]
        if sheet is not None and not worksheets:
            raise ValueError("The requested worksheet does not exist")

        first_row = max(rows[0], header_rows + 1)
        for worksheet in worksheets:
            # iter_rows visits the entire rectangular extent, even on sparse sheets.
            for cell in worksheet._cells.values():
                if (
                    not isinstance(cell, Cell)
                    or not first_row <= cell.row <= rows[1]
                    or not columns[0] <= cell.column <= columns[1]
                ):
                    continue
                if edit_cell is not None and edit_cell(cell):
                    continue
                if cell.data_type != "s" or not isinstance(
                    cell.value, (str, CellRichText)
                ):
                    continue
                updated = _edit_value(cell.value, edit, whole)
                if updated is None:
                    continue
                if len(str(updated)) > _MAX_CELL_TEXT:
                    raise ValueError("Rewritten XLSX cell exceeds the text limit")
                cell.value = updated
                # openpyxl can infer formulas or errors from restored strings.
                cell.data_type = "s"

        _prepare_workbook_for_write(workbook)
        output = BytesIO()
        workbook.save(output)
        result = output.getvalue()
        check_zip(result)
        return result
    finally:
        workbook.close()


def _native_parts(data: bytes) -> set[str]:
    with ZipFile(BytesIO(data)) as archive:
        _, worksheets = _part_layout(archive, require_standard=True)
    return set(worksheets)


def _rewrite_umya(
    data: bytes,
    edit: EditText,
    *,
    sheet: str | None = None,
    rows: tuple[int, int] = (1, _MAX_ROW),
    columns: tuple[int, int] = (1, _MAX_COLUMN),
    header_rows: int = 0,
    whole: bool = False,
) -> bytes:
    try:
        from veilkit_native_xlsx import rewrite_workbook
    except ImportError:
        raise ImportError(
            "Install the latest veilkit-native-xlsx wheel for umya"
        ) from None
    from ._xlsx_shared_strings import compact

    worksheets = _preflight(data, require_standard=True)
    data = compact(
        data,
        set(worksheets),
        validate_coordinate=_validate_cell_coordinate,
        prune=False,
    )

    def check_text(text: str) -> None:
        if len(text.encode("utf-16-le")) // 2 > _MAX_CELL_TEXT:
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
        data, sheet, (max(rows[0], header_rows + 1), rows[1]), columns, plain, rich
    )
    check_zip(result)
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


def _validate_scope(sheet: str | None, header_rows: int) -> None:
    if sheet is not None and not isinstance(sheet, str):
        raise ValueError("sheet must be a worksheet name or None")
    if type(header_rows) is not int or not 0 <= header_rows <= _MAX_ROW:
        raise ValueError(
            "header_rows must be a nonnegative integer within the XLSX grid"
        )


def veil(
    data: bytes,
    store: KeysetStore,
    *,
    sheet: str | None = None,
    rows: tuple[int, int] | None = None,
    columns: tuple[int, int] | None = None,
    header_rows: int = 1,
    mode: Literal["pii", "all", "all_cells"] = "pii",
    engine: Literal["openpyxl", "umya"] = "openpyxl",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
) -> PseudonymizedFile:
    """Veil detected spans, whole text cells or every populated cell in scope."""
    _validate_scope(sheet, header_rows)
    if mode not in ("pii", "all", "all_cells"):
        raise ValueError("mode must be 'pii', 'all', or 'all_cells'")
    if mode == "all_cells" and engine != "openpyxl":
        raise ValueError("XLSX mode='all_cells' requires the openpyxl engine")

    veiler = _Pseudonymizer(
        dictionary=dictionary, nouns=nouns, numbers=numbers, policy=policy
    )
    rewrite = partial(
        _writer(engine),
        data,
        sheet=sheet,
        rows=_bounds(rows, _MAX_ROW, "rows"),
        columns=_bounds(columns, _MAX_COLUMN, "columns"),
        header_rows=header_rows,
        whole=mode == "all",
    )
    if engine == "openpyxl" and (mode == "all_cells" or (mode == "pii" and veiler.numbers)):
        rewrite = partial(
            rewrite,
            edit_cell=partial(_veil_cell, veiler=veiler, whole=mode == "all_cells"),
        )
    return veil_file(store, rewrite, veiler)


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetStore,
    *,
    engine: Literal["openpyxl", "umya"] = "openpyxl",
) -> bytes:
    """Restore exact tokens from a saved keyset across all worksheets."""
    writer = _writer(engine)
    originals = _load_keyset(keyset_id, store)
    cell_prefix = _xlsx_cell_value_prefix(keyset_id)
    cell_originals = {
        ordinal: value.removeprefix(cell_prefix)
        for ordinal, value in originals.items()
        if value.startswith(cell_prefix)
    }
    edit = _restoration_edits(keyset_id, originals)
    if not cell_originals:
        return writer(data, edit)
    if engine == "umya":
        raise ValueError("XLSX typed cell keysets require the openpyxl engine")

    tokens = re.compile(
        re.escape(_token_prefix(keyset_id) + "cell:") + r"([1-9][0-9]*)\]\]"
    )
    return _rewrite(
        data,
        edit,
        edit_cell=partial(_unveil_cell, tokens=tokens, originals=cell_originals),
    )


pseudonymize = veil
restore = unveil
