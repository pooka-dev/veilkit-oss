import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from veilkit import SQLiteKeysetStore

try:
    from openpyxl import Workbook, load_workbook
except ModuleNotFoundError as exc:
    raise unittest.SkipTest("Install the xlsx extra") from exc

from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Font
from veilkit import xlsx


def _serialize(workbook):
    target = BytesIO()
    workbook.save(target)
    return target.getvalue()


def _replace_xml_part(data, part, edit):
    modified = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(modified, "w") as target:
        for name in source.namelist():
            content = source.read(name)
            target.writestr(name, edit(content) if name == part else content)
    return modified.getvalue()


class XlsxTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)
        self.workbook = Workbook()
        self.addCleanup(self.workbook.close)
        self.sheet = self.workbook.active
        self.sheet.title = "Contacts"

    def test_pii_scope_round_trips_without_changing_workbook_structure(self):
        self.sheet.append(["header@example.org", "Nonsensitive"])
        self.sheet.append(["연락 user@example.org", "secondary@example.org", "=2+2"])
        self.sheet.append(["outside@example.org", 42])
        self.sheet["A2"].font = Font(bold=True)
        self.sheet["B4"] = "public"
        self.sheet.merge_cells("B4:C4")
        self.workbook.create_sheet("Archive")["A2"] = "archived@example.org"
        source = _serialize(self.workbook)

        result = xlsx.pseudonymize(
            source, self.store, sheet="Contacts", rows=(1, 2), columns=(1, 1)
        )
        masked = load_workbook(BytesIO(result.data))
        protected = masked["Contacts"]
        self.assertEqual(
            protected["A2"].value, f"연락 [[veilkit:{result.keyset_id}:1]]"
        )
        self.assertEqual(protected["A1"].value, "header@example.org")
        self.assertEqual(protected["A3"].value, "outside@example.org")
        self.assertEqual(protected["B2"].value, "secondary@example.org")
        self.assertEqual(protected["B3"].value, 42)
        self.assertEqual(protected["C2"].value, "=2+2")
        self.assertEqual(protected["C2"].data_type, "f")
        self.assertTrue(protected["A2"].font.bold)
        self.assertIn("B4:C4", protected.merged_cells)
        self.assertEqual(masked["Archive"]["A2"].value, "archived@example.org")

        restored = xlsx.restore(
            result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
        )
        reopened = load_workbook(BytesIO(restored))
        self.assertEqual(reopened["Contacts"]["A2"].value, "연락 user@example.org")
        self.assertTrue(reopened["Contacts"]["A2"].font.bold)
        self.assertIn("B4:C4", reopened["Contacts"].merged_cells)
        self.assertEqual(reopened["Contacts"]["C2"].value, "=2+2")

    def test_full_cell_mode_keeps_formula_like_strings_in_text_cells(self):
        self.sheet["A1"] = "Ordinary label"
        self.sheet["B1"] = "=literal"
        self.sheet["B1"].data_type = "s"
        self.sheet["C1"] = "#REF!"
        self.sheet["C1"].data_type = "s"
        self.sheet["D1"] = "=2+2"
        self.sheet["XFD1048576"] = "Ordinary label"
        result = xlsx.pseudonymize(
            _serialize(self.workbook), self.store, header_rows=0, mode="all"
        )
        masked = load_workbook(BytesIO(result.data)).active
        self.assertTrue(masked["A1"].value.startswith("[[veilkit:"))
        self.assertEqual(masked["A1"].value, masked["XFD1048576"].value)
        self.assertEqual(masked["D1"].value, "=2+2")

        restored = xlsx.restore(result.data, result.keyset_id, self.store)
        sheet = load_workbook(BytesIO(restored)).active
        self.assertEqual(sheet["A1"].value, "Ordinary label")
        self.assertEqual(sheet["B1"].value, "=literal")
        self.assertEqual(sheet["B1"].data_type, "s")
        self.assertEqual(sheet["C1"].value, "#REF!")
        self.assertEqual(sheet["C1"].data_type, "s")
        self.assertEqual(sheet["D1"].data_type, "f")

    def test_detects_across_rich_text_runs(self):
        self.sheet["A2"] = CellRichText(
            [
                "Contact ",
                TextBlock(InlineFont(b=True), "user"),
                "@example.org",
                " today",
            ]
        )
        result = xlsx.pseudonymize(_serialize(self.workbook), self.store)
        masked = load_workbook(BytesIO(result.data), rich_text=True).active["A2"].value
        self.assertEqual(str(masked), f"Contact [[veilkit:{result.keyset_id}:1]] today")
        self.assertTrue(masked[1].font.b)
        restored = xlsx.restore(result.data, result.keyset_id, self.store)
        value = load_workbook(BytesIO(restored), rich_text=True).active["A2"].value
        self.assertEqual(str(value), "Contact user@example.org today")
        self.assertTrue(value[1].font.b)

    def test_rejects_invalid_scope_and_packages(self):
        source = _serialize(self.workbook)
        for options in (
            {"sheet": "Missing"},
            {"rows": (0, 2)},
            {"rows": (3, 2)},
            {"columns": (1, 16385)},
            {"header_rows": -1},
            {"mode": "invalid"},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                xlsx.pseudonymize(source, self.store, **options)
        with self.assertRaisesRegex(ValueError, "ZIP"):
            xlsx.pseudonymize(b"not an xlsx file", self.store)

    def test_rejects_oversized_merge_before_expanding_it(self):
        self.sheet.merge_cells("A1:B1")
        modified = BytesIO()
        with (
            ZipFile(BytesIO(_serialize(self.workbook))) as source,
            ZipFile(modified, "w") as target,
        ):
            for name in source.namelist():
                data = source.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    data = data.replace(b'ref="A1:B1"', b'ref="A1:XFD1048576"')
                target.writestr(name, data)
        with self.assertRaisesRegex(ValueError, "merged-cell limit"):
            xlsx.pseudonymize(modified.getvalue(), self.store)

    def test_merge_budget_follows_worksheet_relationships(self):
        self.sheet.merge_cells("A1:C1")
        source_part = "xl/worksheets/sheet1.xml"
        source_content = _serialize(self.workbook)
        for extension in ("XML", "part"):
            with self.subTest(extension=extension):
                renamed_part = f"xl/worksheets/sheet1.{extension}"
                modified = BytesIO()
                with (
                    ZipFile(BytesIO(source_content)) as source,
                    ZipFile(modified, "w") as target,
                ):
                    for name in source.namelist():
                        data = source.read(name)
                        if name in (
                            "[Content_Types].xml",
                            "xl/_rels/workbook.xml.rels",
                        ):
                            data = data.replace(
                                source_part.encode(), renamed_part.encode()
                            )
                        target.writestr(
                            renamed_part if name == source_part else name, data
                        )
                self.assertIn(
                    "A1:C1",
                    load_workbook(BytesIO(modified.getvalue())).active.merged_cells,
                )
                with (
                    patch.object(xlsx, "_MAX_MERGED_CELLS", 2),
                    self.assertRaisesRegex(ValueError, "merged-cell limit"),
                ):
                    xlsx.pseudonymize(modified.getvalue(), self.store)

    def test_merge_budget_counts_each_workbook_reference_to_a_worksheet(self):
        self.sheet.merge_cells("A1:C1")
        self.workbook.create_sheet("Archive")
        source = _replace_xml_part(
            _serialize(self.workbook),
            "xl/_rels/workbook.xml.rels",
            lambda data: data.replace(
                b"xl/worksheets/sheet2.xml", b"xl/worksheets/sheet1.xml"
            ),
        )
        workbook = load_workbook(BytesIO(source))
        self.addCleanup(workbook.close)
        self.assertIn("A1:C1", workbook["Archive"].merged_cells)

        with (
            patch.object(xlsx, "_MAX_MERGED_CELLS", 5),
            self.assertRaisesRegex(ValueError, "merged-cell limit"),
        ):
            xlsx.pseudonymize(source, self.store)

    def test_preflight_rejects_unsafe_or_malformed_xml_in_scanned_parts(self):
        source = _serialize(self.workbook)
        for part, root in (
            ("xl/worksheets/sheet1.xml", b"worksheet"),
            ("xl/styles.xml", b"styleSheet"),
        ):
            variants = {
                "dtd": lambda data, root=root: b"<!DOCTYPE " + root + b">" + data,
                "unclosed": lambda data, root=root: data.removesuffix(
                    b"</" + root + b">"
                ),
            }
            for case, edit in variants.items():
                modified = _replace_xml_part(source, part, edit)
                with (
                    self.subTest(part=part, case=case),
                    self.assertRaisesRegex(
                        ValueError, "^Invalid or unsupported XLSX workbook$"
                    ),
                ):
                    xlsx.pseudonymize(modified, self.store)

        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )

    def test_overlong_replacement_does_not_persist_keyset(self):
        address = "user@example.org"
        self.sheet["A2"] = "a" * (32767 - len(address) - 1) + " " + address
        with self.assertRaisesRegex(ValueError, "text limit"):
            xlsx.pseudonymize(_serialize(self.workbook), self.store)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )
