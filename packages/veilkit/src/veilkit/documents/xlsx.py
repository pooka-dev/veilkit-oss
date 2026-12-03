"""Edit selected cells in an XLSX workbook."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import partial
from io import BytesIO
from math import isfinite
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles.numbers import (
    FORMAT_DATE_TIMEDELTA,
    is_date_format,
    is_timedelta_format,
)
from openpyxl.utils.datetime import to_excel
from openpyxl.workbook import Workbook
from openpyxl.writer.excel import ExcelWriter
from openpyxl.xml.constants import ARC_CORE, DCTERMS_NS

from .._detection import Detector, DictionaryMatcher, _uses_numbers
from .._edits import EditText, apply_edits
from .._keyset_store import KeysetReader, KeysetWriter
from .._length import _load_length_document
from .._policy import DetectionPolicy
from .._tokens import (
    TokenMode,
    _image_value_prefix,
    _token_prefix,
    _validate_token_mode,
    _xlsx_cell_value_prefix,
)
from ..masking import PseudonymizedFile, _Pseudonymizer, _veil_file
from ..restoration import _load_keyset, _restoration_edits
from . import _office_values, _xlsx_cell_values
from ._preview import TextMatch, document_detector
from ._shared import check_zip, rewrite_text_nodes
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


@dataclass(slots=True)
class _RichRun:
    text: str | None
    font: InlineFont | None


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
    if veiler.token_mode == "length":
        basis = _xlsx_cell_values.length_basis(cell)
        if len(basis) > _MAX_CELL_TEXT:
            raise ValueError("XLSX cell exceeds the text limit")
        cell.value = veiler.token(basis)
        return True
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


def _selected_cells(
    workbook: Workbook,
    *,
    sheet: str | None,
    rows: tuple[int, int],
    columns: tuple[int, int],
    header_rows: int,
) -> Iterator[tuple[int, Cell]]:
    positions = {title: number for number, title in enumerate(workbook.sheetnames, 1)}
    worksheets = [
        (positions[ws.title], ws)
        for ws in workbook.worksheets
        if sheet is None or ws.title == sheet
    ]
    if sheet is not None and not worksheets:
        raise ValueError("The requested worksheet does not exist")
    first_row = max(rows[0], header_rows + 1)
    for number, worksheet in worksheets:
        # iter_rows visits the entire rectangular extent, even on sparse sheets.
        for cell in worksheet._cells.values():
            if (
                isinstance(cell, Cell)
                and first_row <= cell.row <= rows[1]
                and columns[0] <= cell.column <= columns[1]
            ):
                yield number, cell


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
    rows: tuple[int, int] = (1, _MAX_ROW),
    columns: tuple[int, int] = (1, _MAX_COLUMN),
    header_rows: int = 0,
    whole: bool = False,
    edit_cell: Callable[[Cell], bool] | None = None,
) -> bytes:
    workbook = _load(data)
    try:
        for _, cell in _selected_cells(
            workbook, sheet=sheet, rows=rows, columns=columns, header_rows=header_rows
        ):
            if edit_cell is not None and edit_cell(cell):
                continue
            if cell.data_type != "s" or not isinstance(cell.value, (str, CellRichText)):
                continue
            updated = _edit_value(cell.value, edit, whole)
            if updated is None:
                continue
            if len(str(updated)) > _MAX_CELL_TEXT:
                raise ValueError("Rewritten XLSX cell exceeds the text limit")
            cell.value = updated
            # openpyxl can infer formulas or errors from restored strings.
            cell.data_type = "s"
        return _save(workbook, data)
    finally:
        workbook.close()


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
        from .._native_formats import install_hint

        raise ImportError(
            "The umya engine needs the veilkit-native-xlsx wheel released with this Veilkit version: "
            + install_hint("veilkit-native-xlsx")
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
    rows: tuple[int, int] | None = None,
    columns: tuple[int, int] | None = None,
    header_rows: int = 1,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    detector: Detector | None = None,
) -> tuple[TextMatch, ...]:
    """Find matches in the default XLSX engine's PII scope without writing."""
    _validate_scope(sheet, header_rows)
    rows = _bounds(rows, _MAX_ROW, "rows")
    columns = _bounds(columns, _MAX_COLUMN, "columns")
    detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
    )
    native_numbers = _uses_numbers(numbers, policy)
    matches = []
    workbook = _load(data)
    try:
        for number, cell in _selected_cells(
            workbook, sheet=sheet, rows=rows, columns=columns, header_rows=header_rows
        ):
            part = f"sheet:{number}"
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
    rows: tuple[int, int] | None = None,
    columns: tuple[int, int] | None = None,
    header_rows: int = 1,
    mode: Literal["pii", "all", "all_cells"] = "pii",
    engine: Literal["openpyxl", "umya"] = "openpyxl",
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Veil detected spans, whole text cells or every populated cell in scope."""
    _validate_scope(sheet, header_rows)
    if mode not in ("pii", "all", "all_cells"):
        raise ValueError("mode must be 'pii', 'all', or 'all_cells'")
    if mode == "all_cells" and engine != "openpyxl":
        raise ValueError("XLSX mode='all_cells' requires the openpyxl engine")

    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_mode=token_mode,
        detector=detector,
    )
    rewrite = partial(
        _writer(engine),
        sheet=sheet,
        rows=_bounds(rows, _MAX_ROW, "rows"),
        columns=_bounds(columns, _MAX_COLUMN, "columns"),
        header_rows=header_rows,
        whole=mode == "all",
    )
    if engine == "openpyxl" and (
        mode == "all_cells" or (mode == "pii" and veiler.numbers)
    ):
        rewrite = partial(
            rewrite,
            edit_cell=partial(_veil_cell, veiler=veiler, whole=mode == "all_cells"),
        )
    return _veil_file(data, store, rewrite, veiler, kind="xlsx")


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    engine: Literal["openpyxl", "umya"] = "openpyxl",
    token_mode: TokenMode = "key",
) -> bytes:
    """Restore worksheet tokens or recover the original workbook in length mode."""
    writer = _writer(engine)
    _validate_token_mode(token_mode)
    if token_mode == "length":
        return _load_length_document(data, keyset_id, store, "xlsx")
    originals = _load_keyset(keyset_id, store)
    image_prefix = _image_value_prefix(keyset_id)
    if any(value.startswith(image_prefix) for value in originals.values()):
        raise ValueError("Image keysets require image.unveil")
    cell_prefix = _xlsx_cell_value_prefix(keyset_id)
    cell_originals = {
        ordinal: value.removeprefix(cell_prefix)
        for ordinal, value in originals.items()
        if value.startswith(cell_prefix)
    }
    edit = _restoration_edits(keyset_id, originals)
    data = _office_values.restore_links(data, "xlsx", keyset_id, originals)
    if not cell_originals:
        return _office_values.visit(writer(data, edit), "xlsx", edit)
    if engine == "umya":
        raise ValueError("XLSX typed cell keysets require the openpyxl engine")

    tokens = re.compile(
        re.escape(_token_prefix(keyset_id) + "cell:") + r"([1-9][0-9]*)\]\]"
    )
    restored = _rewrite(
        data,
        edit,
        edit_cell=partial(_unveil_cell, tokens=tokens, originals=cell_originals),
    )
    return _office_values.visit(restored, "xlsx", edit)


pseudonymize = veil
restore = unveil
