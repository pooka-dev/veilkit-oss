import re
import sqlite3
import unittest
from contextlib import closing
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from veilkit import DetectionPolicy, SQLiteKeysetStore

try:
    import veilkit_native_xlsx
    from lxml import etree
    from openpyxl import Workbook, load_workbook
    from openpyxl.cell.rich_text import CellRichText
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
except ImportError as error:
    raise unittest.SkipTest(
        "Install the xlsx extra and the native XLSX wheel"
    ) from error

from veilkit import xlsx
from veilkit.documents import _xlsx_shared_strings

if not hasattr(veilkit_native_xlsx, "rewrite_workbook"):
    raise unittest.SkipTest("Install the latest native XLSX wheel")

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_SST = "xl/sharedStrings.xml"
_PII = "scoped@example.invalid"
_CACHED_PII = "stale-cache@example.invalid"
_ORPHAN = "unused@example.invalid"


def _workbook(
    *,
    invalid_index=False,
    prefixed=False,
    formula_type="str",
    empty_item=False,
    workbook_part="/xl/workbook.xml",
):
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["Header"])
    sheet.append([_PII, "=1+2", "=A2"])
    sheet["A3"] = "=literal"
    sheet["A3"].data_type = "s"
    book.create_sheet("Hidden", 1)["A2"] = "hidden live string"
    book["Hidden"].sheet_state = "veryHidden"
    source = BytesIO()
    book.save(source)
    book.close()

    prefix = "sheet" if prefixed else None
    values = [_PII, "=literal", _ORPHAN, "hidden live string"]
    if formula_type == "s":
        values.append(_CACHED_PII)
    table = etree.Element(
        f"{_MAIN}sst", nsmap={prefix: _MAIN[1:-1]}, uniqueCount=str(len(values))
    )
    if empty_item:
        etree.SubElement(table, f"{_MAIN}si")
    for value in values:
        etree.SubElement(
            etree.SubElement(table, f"{_MAIN}si"), f"{_MAIN}t"
        ).text = value

    output = BytesIO()
    with ZipFile(source) as archive, ZipFile(output, "w") as result:
        for name in archive.namelist():
            data = archive.read(name)
            if name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
                root = etree.fromstring(data)
                cells = {cell.get("r"): cell for cell in root.iter(f"{_MAIN}c")}
                mapping = (
                    {"A2": 999 if invalid_index else 0, "A3": 1}
                    if "sheet1" in name
                    else {"A2": 3}
                )
                for coordinate, index in mapping.items():
                    cell = cells[coordinate]
                    cell.set("t", "s")
                    cell.remove(cell.find(f"{_MAIN}is"))
                    etree.SubElement(cell, f"{_MAIN}v").text = str(index)
                if "B2" in cells:
                    cells["B2"].find(f"{_MAIN}v").text = "3"
                    cells["C2"].set("t", formula_type)
                    cells["C2"].find(f"{_MAIN}v").text = (
                        "4" if formula_type == "s" else _CACHED_PII
                    )
            elif name == "xl/_rels/workbook.xml.rels":
                root = etree.fromstring(data)
                etree.SubElement(
                    root,
                    root[0].tag,
                    Id="rId9",
                    Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings",
                    Target="sharedStrings.xml",
                )
            elif name == "[Content_Types].xml":
                root = etree.fromstring(data)
                for entry in root:
                    if entry.get("PartName") == "/xl/workbook.xml":
                        entry.set("PartName", workbook_part)
                etree.SubElement(
                    root,
                    f"{{{root.nsmap[None]}}}Override",
                    PartName=f"/{_SST}",
                    ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
                )
            else:
                result.writestr(name, data)
                continue
            result.writestr(name, etree.tostring(root))
        result.writestr(_SST, etree.tostring(table))
    return output.getvalue()


class UmyaTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keys.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)

    def test_corrupt_native_output_is_rejected_before_saving(self):
        with (
            patch.object(veilkit_native_xlsx, "rewrite_workbook", return_value=b"invalid zip"),
            patch.object(self.store, "_save") as save,
            self.assertRaisesRegex(ValueError, "Invalid Office ZIP package"),
        ):
            xlsx.veil(_workbook(), self.store, engine="umya")
        save.assert_not_called()

    def test_corrupt_compacted_output_is_rejected_without_detected_values(self):
        compact = _xlsx_shared_strings.compact

        def corrupt_when_pruned(*args, **kwargs):
            if kwargs["prune"]:
                return b"invalid zip"
            return compact(*args, **kwargs)

        with (
            patch.object(_xlsx_shared_strings, "compact", side_effect=corrupt_when_pruned),
            patch.object(self.store, "_save") as save,
            self.assertRaisesRegex(ValueError, "Invalid Office ZIP package"),
        ):
            xlsx.veil(
                _workbook(), self.store, engine="umya", policy=DetectionPolicy(kinds=frozenset())
            )
        save.assert_not_called()

    def test_length_masks_with_umya_and_restores_the_source(self):
        source = _workbook()
        masked = xlsx.veil(
            source, self.store, engine="umya", sheet="Data", token_mode="length"
        )
        with closing(load_workbook(BytesIO(masked.data))) as workbook:
            self.assertEqual(workbook["Data"]["A2"].value, "X" * len(_PII))
        self.assertEqual(
            xlsx.unveil(
                masked.data,
                masked.keyset_id,
                self.store,
                engine="umya",
                token_mode="length",
            ),
            source,
        )

    def test_prunes_shared_strings_and_string_caches_with_hidden_sheet_intact(self):
        result = xlsx.pseudonymize(
            _workbook(),
            self.store,
            engine="umya",
            sheet="Data",
            columns=(1, 1),
            mode="all",
        )
        masked = load_workbook(BytesIO(result.data), data_only=True)
        with closing(masked), ZipFile(BytesIO(result.data)) as archive:
            for filename in archive.namelist():
                if filename.endswith((".xml", ".rels")):
                    self.assertIsNone(
                        re.search(
                            rb"scoped@|unused@|stale-cache@|=literal",
                            archive.read(filename),
                        ),
                        filename,
                    )
            table = etree.fromstring(archive.read(_SST))
            self.assertEqual(
                int(table.get("uniqueCount")), len(table.findall(f"{_MAIN}si"))
            )
            self.assertEqual(masked["Data"]["B2"].value, 3)
            self.assertTrue(masked["Data"]["A2"].value.startswith("[[veilkit:"))
            self.assertIsNone(masked["Data"]["C2"].value)
            self.assertEqual(masked["Hidden"].sheet_state, "veryHidden")
            self.assertEqual(masked["Hidden"]["A2"].value, "hidden live string")

        restored = xlsx.restore(
            result.data, result.keyset_id, self.store, engine="umya"
        )
        with closing(load_workbook(BytesIO(restored))) as book:
            sheet = book["Data"]
            self.assertEqual(sheet["A1"].value, "Header")
            self.assertEqual(sheet["A2"].value, _PII)
            self.assertEqual(
                (sheet["A3"].value, sheet["A3"].data_type), ("=literal", "s")
            )
            self.assertEqual((sheet["B2"].value, sheet["C2"].value), ("=1+2", "=A2"))

    def test_invalid_shared_string_reference_does_not_commit_keyset(self):
        with self.assertRaisesRegex(ValueError, "Invalid XLSX shared-string reference"):
            xlsx.pseudonymize(_workbook(invalid_index=True), self.store, engine="umya")
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(
                conn.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )

    def test_nonstandard_workbook_part_never_reaches_umya(self):
        with self.assertRaisesRegex(ValueError, "standard XLSX workbook path"):
            xlsx.pseudonymize(
                _workbook(workbook_part="xxl/workbook.xml"), self.store, engine="umya"
            )

    def test_rejects_qualified_native_elements_that_umya_would_skip(self):
        with self.assertRaisesRegex(ValueError, "default SpreadsheetML namespaces"):
            xlsx.pseudonymize(_workbook(prefixed=True), self.store, engine="umya")

    def test_shared_string_formula_cache_cannot_turn_into_a_plain_cell(self):
        result = xlsx.pseudonymize(
            _workbook(formula_type="s"), self.store, engine="umya", columns=(1, 1)
        )
        with (
            closing(load_workbook(BytesIO(result.data))) as book,
            ZipFile(BytesIO(result.data)) as archive,
        ):
            self.assertEqual(book["Data"]["C2"].value, "=A2")
            self.assertNotIn(_CACHED_PII.encode(), archive.read(_SST))

    def test_rejects_inline_rich_text_and_iso_dates_that_umya_would_lose(self):
        with closing(Workbook(iso_dates=True)) as book:
            book.active["A2"] = CellRichText(["private@", "example.invalid"])
            data = BytesIO()
            book.save(data)
            with self.assertRaisesRegex(ValueError, "inline rich text"):
                xlsx.pseudonymize(data.getvalue(), self.store, engine="umya")
            book.active["A2"] = None
            book.active["B2"] = date(2026, 11, 28)
            data = BytesIO()
            book.save(data)
            with self.assertRaisesRegex(ValueError, "ISO date"):
                xlsx.pseudonymize(
                    data.getvalue(), self.store, columns=(1, 1), engine="umya"
                )

    def test_rejects_shared_string_record_that_umya_would_skip(self):
        with self.assertRaisesRegex(ValueError, "empty shared-string record"):
            xlsx.pseudonymize(_workbook(empty_item=True), self.store, engine="umya")

    def test_rejects_unrecognized_error_that_umya_would_treat_as_text(self):
        for error in ("#SPILL!", "#GETTING_DATA"):
            with self.subTest(error=error), closing(Workbook()) as book:
                book.active["A2"] = error
                book.active["A2"].data_type = "e"
                data = BytesIO()
                book.save(data)
                with self.assertRaisesRegex(ValueError, "Excel error value"):
                    xlsx.pseudonymize(
                        data.getvalue(), self.store, engine="umya", mode="all"
                    )

    def test_rejects_array_and_data_table_formulas_that_umya_would_change(self):
        for formula in (ArrayFormula("C1:C2", "=B1:B2*2"), DataTableFormula("C1:E3")):
            with self.subTest(formula=type(formula)), closing(Workbook()) as book:
                book.active["C1"] = formula
                data = BytesIO()
                book.save(data)
                with self.assertRaisesRegex(ValueError, "Excel formula type"):
                    xlsx.pseudonymize(data.getvalue(), self.store, engine="umya")

    def test_cell_carriage_returns_survive_native_mask_and_restore(self):
        original = "line 1\r\nline 2\rline 3"
        formula = '=LEN("one\r\ntwo")'
        with closing(Workbook()) as book:
            book.active.append(["header"])
            book.active.append([_PII, original, formula])
            data = BytesIO()
            book.save(data)
        result = xlsx.pseudonymize(
            data.getvalue(), self.store, engine="umya", columns=(1, 1)
        )
        with closing(load_workbook(BytesIO(result.data))) as book:
            self.assertEqual(book.active["B2"].value, original)
            self.assertEqual(book.active["C2"].value, formula)
        result = xlsx.pseudonymize(
            data.getvalue(), self.store, engine="umya", mode="all"
        )
        restored = xlsx.restore(
            result.data, result.keyset_id, self.store, engine="umya"
        )
        with closing(load_workbook(BytesIO(restored))) as book:
            self.assertEqual(book.active["B2"].value, original)
            self.assertEqual(book.active["C2"].value, formula)
