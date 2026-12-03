import sqlite3
import unittest
from contextlib import closing
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree.ElementTree import Element, fromstring, tostring
from zipfile import ZipFile

from veilkit import DetectionPolicy, KeysetNotFoundError, SQLiteKeysetStore, unveil

try:
    from openpyxl import Workbook, load_workbook
except ModuleNotFoundError as exc:
    raise unittest.SkipTest("Install the xlsx extra") from exc

from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from veilkit.documents import TextMatch, _xlsx_validation, xlsx, xlsx_bulk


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
    def test_preview_sheet_position_includes_chart_tabs(self):
        self.sheet["A2"] = "sample@example.org"
        self.sheet["B2"] = 2
        chart = BarChart()
        chart.add_data(Reference(self.sheet, min_col=2, min_row=2, max_row=2))
        self.workbook.create_chartsheet("Overview", 0).add_chart(chart)
        self.assertEqual(
            xlsx.preview(_serialize(self.workbook)),
            (TextMatch("sheet:2", "A2", 0, 18, "EMAIL"),),
        )

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)
        self.workbook = Workbook()
        self.addCleanup(self.workbook.close)
        self.sheet = self.workbook.active
        self.sheet.title = "Contacts"

    def test_preview_applies_scope_and_numeric_policy_without_saving(self):
        self.sheet.append(["header@example.org", "Amount", "Formula"])
        self.sheet.append(["sample@example.org", -12.5, "=B2*2"])
        self.sheet.append(["outside@example.org", 99])
        source = _serialize(self.workbook)
        with patch("veilkit.documents.xlsx._save", side_effect=AssertionError):
            self.assertEqual(
                xlsx.preview(source, rows=(1, 2), numbers=True),
                (
                    TextMatch("sheet:1", "A2", 0, 18, "EMAIL"),
                    TextMatch("sheet:1", "B2", 0, 5, "NUMBER"),
                ),
            )
        self.assertEqual(
            xlsx.preview(source, rows=(2, 2), numbers=True,
                         policy=DetectionPolicy(kinds=["EMAIL"])),
            (TextMatch("sheet:1", "A2", 0, 18, "EMAIL"),),
        )

    def test_non_geographic_phone_preview_and_round_trip(self):
        self.sheet["B2"] = "인터넷전화 070-0000-0000, 대표번호 1588-0000"
        self.sheet["B3"] = "주문번호: 1588-1111"
        source = _serialize(self.workbook)
        policy = DetectionPolicy(regions=["KR"], kinds=["PHONE"])
        self.assertEqual(
            xlsx.preview(source, policy=policy),
            (
                TextMatch("sheet:1", "B2", 6, 19, "PHONE"),
                TextMatch("sheet:1", "B2", 26, 35, "PHONE"),
            ),
        )
        result = xlsx.veil(source, self.store, policy=policy)
        masked = load_workbook(BytesIO(result.data))
        self.addCleanup(masked.close)
        self.assertNotIn("070-0000-0000", masked.active["B2"].value)
        self.assertNotIn("1588-0000", masked.active["B2"].value)
        self.assertEqual(masked.active["B3"].value, self.sheet["B3"].value)
        self.assertEqual(xlsx.unveil(result.data, result.keyset_id, self.store), source)

    def test_opt_in_financial_and_phone_spans_round_trip_without_callback(self):
        cells = (
            (
                "B2",
                "이체 119-77-123456 국민인가요?",
                "119-77-123456 국민",
                "ACCOUNT",
                "인가요?",
            ),
            (
                "B3",
                "NH 프라임한국 1000-0000-0000-0000\u00a0９입니다.",
                "NH 프라임한국 1000-0000-0000-0000\u00a0９",
                "CARD",
                "입니다.",
            ),
            ("B4", "전화 070-0000-0000으로", "070-0000-0000", "PHONE", "으로"),
        )
        for cell, text, _, _, _ in cells:
            self.sheet[cell] = text
        self.sheet["C2"] = "범위 밖"
        source = _serialize(self.workbook)
        options = {"policy": DetectionPolicy(korean_finance=True), "columns": (2, 2)}
        self.assertEqual(
            xlsx.preview(source, **options),
            tuple(
                TextMatch(
                    "sheet:1",
                    cell,
                    text.index(value),
                    text.index(value) + len(value),
                    kind,
                )
                for cell, text, value, kind, _ in cells
            ),
        )
        result = xlsx.veil(source, self.store, **options)
        masked = load_workbook(BytesIO(result.data))
        self.addCleanup(masked.close)
        for cell, _, value, _, visible in cells:
            self.assertNotIn(value, masked.active[cell].value)
            self.assertIn(visible, masked.active[cell].value)
        self.assertEqual(masked.active["C2"].value, "범위 밖")
        self.assertEqual(xlsx.unveil(result.data, result.keyset_id, self.store), source)

    def test_rewritten_workbook_bytes_do_not_depend_on_the_clock(self):
        self.sheet["A1"] = "연락 user@example.org"
        source = _serialize(self.workbook)
        result = xlsx.veil(source, self.store)
        later = datetime.now() + timedelta(hours=1)
        with (
            patch("time.time", return_value=later.timestamp()),
            patch("openpyxl.writer.excel.datetime") as clock,
        ):
            clock.datetime.now.return_value = later
            restored = xlsx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(restored, source)

        # Without core properties, openpyxl would fill both times with the clock.
        bare = BytesIO()
        with ZipFile(BytesIO(source)) as archive, ZipFile(bare, "w") as target:
            for item in archive.infolist():
                if item.filename != "docProps/core.xml":
                    target.writestr(item, archive.read(item))
        outputs = []
        for moment in (datetime(2026, 1, 2, 3, 4, 5), later):
            with (
                patch("time.time", return_value=moment.timestamp()),
                patch("openpyxl.packaging.core.datetime") as clock,
            ):
                clock.datetime.now.return_value = moment
                outputs.append(xlsx.veil(bare.getvalue(), self.store).data)
        self.assertEqual(outputs[0], outputs[1])

    def test_length_masks_typed_cells_and_restores_the_original_workbook_bytes(self):
        self.sheet.append(["이름", "금액", "검사", "수식", "배열"])
        self.sheet.append(["홍예시", -12.5, True, "=B2*2"])
        self.sheet["E2"] = ArrayFormula("E2:E2", "=B2*3")
        source = _serialize(self.workbook)
        for mode in ("all_cells", "pii"):
            with self.subTest(mode=mode):
                result = xlsx.veil(
                    source, self.store, mode=mode, numbers=True, token_mode="length"
                )
                masked = load_workbook(BytesIO(result.data))
                self.addCleanup(masked.close)
                header, values = masked.active.values
                self.assertEqual(header, ("이름", "금액", "검사", "수식", "배열"))
                self.assertEqual(masked.active["B2"].value, "XXXXX")
                if mode == "all_cells":
                    self.assertEqual(values, ("XXX", "XXXXX", "XXXX", "XXXXX", "XXXXX"))
                else:
                    self.assertEqual(masked.active["D2"].value, "=B2*2")
                self.assertEqual(
                    xlsx.unveil(
                        result.data, result.keyset_id, self.store, token_mode="length"
                    ),
                    source,
                )
                with self.assertRaises(KeysetNotFoundError):
                    xlsx.unveil(
                        result.data + b"\x00",
                        result.keyset_id,
                        self.store,
                        token_mode="length",
                    )
                with self.assertRaises(KeysetNotFoundError):
                    xlsx_bulk.unveil(
                        result.data, result.keyset_id, self.store, token_mode="length"
                    )

    def test_shared_policy_and_number_kind_control_in_workbook(self):
        original = "Diagnosis: example condition"
        self.sheet.append([original, 101])
        self.sheet.append([original, 42])
        data = _serialize(self.workbook)
        for kinds, numeric in ((["HEALTH"], False), (["HEALTH", "NUMBER"], True)):
            with self.subTest(kinds=kinds):
                policy = DetectionPolicy(regions=["EU"], kinds=kinds, numbers=True)
                result = xlsx.veil(data, self.store, policy=policy)
                masked = load_workbook(BytesIO(result.data))
                self.addCleanup(masked.close)
                self.assertEqual(masked.active["A1"].value, masked.active["A2"].value)
                self.assertEqual(masked.active["B1"].value, 101)
                self.assertTrue(masked.active["A2"].value.startswith("Diagnosis: [[veilkit:"))
                if numeric:
                    self.assertTrue(masked.active["B2"].value.startswith("[[veilkit:"))
                else:
                    self.assertEqual(masked.active["B2"].value, 42)
                restored_data = xlsx.unveil(result.data, result.keyset_id, self.store)
                restored = load_workbook(BytesIO(restored_data))
                self.addCleanup(restored.close)
                self.assertEqual(list(restored.active.values), [(original, 101), (original, 42)])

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

    def test_veil_all_cells_preserves_headers_and_restores_value_types(self):
        self.workbook.iso_dates = True
        header = ["Example header", 2026, date(2026, 4, 5)]
        self.sheet.append(header)
        self.sheet.append(
            [
                "Example value",
                -137.125,
                False,
                date(2026, 2, 3),
                datetime(2026, 2, 3, 14, 15),
                time(12, 34, 56),
                timedelta(days=2, seconds=12),
                "#N/A",
                '="Example formula literal"',
                ArrayFormula("J2:J2", "=ABS(B2)"),
                DataTableFormula("K2:K3", r1="$B$2"),
                CellRichText(["Example ", TextBlock(InlineFont(b=True), "rich text")]),
                "=Example literal",
                -137.125,
            ]
        )
        self.sheet["M2"].data_type = "s"
        self.sheet["E2"].number_format = "General"
        self.sheet["B2"].number_format = "#,##0.000"
        self.sheet["B2"].font = Font(bold=True)
        hidden = self.workbook.create_sheet("Hidden")
        hidden.sheet_state = "hidden"
        hidden.append(["Other header"])
        hidden.append(["Other value"])
        data = _serialize(self.workbook)

        result = xlsx.veil(data, self.store, mode="all_cells")
        masked = load_workbook(BytesIO(result.data), rich_text=True)
        self.addCleanup(masked.close)
        self.assertEqual([cell.value for cell in masked.active[1][:3]], header)
        self.assertTrue(
            all(
                cell.value.startswith(f"[[veilkit:{result.keyset_id}:")
                for cell in masked.active[2]
            )
        )
        self.assertEqual(masked.active["B2"].value, masked.active["N2"].value)
        self.assertIsNone(masked.active["B3"].value)
        self.assertTrue(masked.active["B2"].font.bold)
        self.assertEqual(masked["Hidden"]["A1"].value, "Other header")
        self.assertTrue(masked["Hidden"]["A2"].value.startswith("[[veilkit:"))
        with ZipFile(BytesIO(result.data)) as archive:
            worksheet = archive.read("xl/worksheets/sheet1.xml")
            for value in (
                b"Example value",
                b"-137.125",
                b"Example formula literal",
                b"rich text",
            ):
                self.assertNotIn(value, worksheet)

        reopened = SQLiteKeysetStore(self.path, plaintext=True)
        restored_data = xlsx.unveil(result.data, result.keyset_id, reopened)
        original = load_workbook(BytesIO(data), rich_text=True)
        restored = load_workbook(BytesIO(restored_data), rich_text=True)
        self.addCleanup(original.close)
        self.addCleanup(restored.close)
        for expected, actual in zip(original.active[2], restored.active[2], strict=True):
            with self.subTest(cell=expected.coordinate):
                self.assertEqual(actual.data_type, expected.data_type)
                if isinstance(expected.value, (ArrayFormula, DataTableFormula)):
                    self.assertEqual(vars(actual.value), vars(expected.value))
                else:
                    self.assertIs(type(actual.value), type(expected.value))
                    self.assertEqual(actual.value, expected.value)
        self.assertTrue(restored.active["B2"].font.bold)
        self.assertEqual(restored.active["B2"].number_format, "#,##0.000")
        self.assertEqual(restored.active["E2"].number_format, "General")
        self.assertEqual(restored["Hidden"]["A2"].value, "Other value")

    def test_all_cells_preserves_numeric_precision_epoch_datetimes_and_durations(self):
        self.workbook.iso_dates = True
        epoch_time = datetime(1899, 12, 30, 8, 15)
        self.sheet.append([0.3, "Duration", "Datetime", "ID", "Float"])
        self.sheet.append([0.3, 0, epoch_time, 123, 42])
        self.sheet["B2"].number_format = "h:mm:ss"

        def inject_values(xml):
            root = fromstring(xml)
            for coordinate, raw in (
                ("A1", "0.30000000000000004"),
                ("A2", "0.30000000000000004"),
                ("D2", "12345678901234567"),
                ("E2", "42.0"),
            ):
                root.find(f".//{{*}}c[@r='{coordinate}']/{{*}}v").text = raw
            duration = root.find(".//{*}c[@r='B2']")
            duration.set("t", "d")
            node = Element(duration.tag.removesuffix("c") + "v")
            node.text = "PT5M"
            duration[:] = [node]
            return tostring(root)

        data = _replace_xml_part(
            _serialize(self.workbook), "xl/worksheets/sheet1.xml", inject_values
        )
        masked = xlsx.veil(data, self.store, mode="all_cells")
        restored = load_workbook(
            BytesIO(xlsx.unveil(masked.data, masked.keyset_id, self.store))
        )
        self.addCleanup(restored.close)
        for coordinate, value in (
            ("A1", 0.30000000000000004),
            ("A2", 0.30000000000000004),
            ("B2", timedelta(minutes=5)),
            ("C2", epoch_time),
            ("D2", 12345678901234567),
            ("E2", 42.0),
        ):
            with self.subTest(cell=coordinate):
                actual = restored.active[coordinate].value
                self.assertIs(type(actual), type(value))
                self.assertEqual(actual, value)

    def test_all_cells_rejects_values_outside_the_xlsx_grid_without_saving(self):
        self.sheet["XFE2"] = "Outside the grid"
        with self.assertRaisesRegex(ValueError, "outside the XLSX grid"):
            xlsx.veil(_serialize(self.workbook), self.store, mode="all_cells")
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )

    def test_numbers_cover_text_and_native_numeric_cells_in_scope(self):
        self.sheet.append([12, "Header 2026"])
        self.sheet.append([42.5, "총액 42.5", 75])
        self.sheet.append([False, "=2+2"])
        data = _serialize(self.workbook)
        result = xlsx.veil(data, self.store, numbers=True, columns=(1, 2))
        with self.assertRaisesRegex(ValueError, "requires the openpyxl engine"):
            xlsx.veil(data, self.store, mode="all_cells", engine="umya")
        with self.assertRaisesRegex(ValueError, "require the openpyxl engine"):
            xlsx.unveil(result.data, result.keyset_id, self.store, engine="umya")
        with (
            patch.object(xlsx_bulk, "_backend"),
            self.assertRaisesRegex(ValueError, "require the openpyxl engine"),
        ):
            xlsx_bulk.unveil(result.data, result.keyset_id, self.store)

        legacy = xlsx.pseudonymize(data, self.store, mode="all", numbers=True)
        legacy_workbook = load_workbook(BytesIO(legacy.data))
        self.addCleanup(legacy_workbook.close)
        self.assertEqual(legacy_workbook.active["A2"].value, 42.5)

        masked = load_workbook(BytesIO(result.data))
        self.addCleanup(masked.close)
        self.assertEqual(masked.active["A1"].value, 12)
        self.assertEqual(masked.active["B1"].value, "Header 2026")
        self.assertTrue(masked.active["A2"].value.startswith("[[veilkit:"))
        self.assertTrue(masked.active["B2"].value.startswith("총액 [[veilkit:"))
        self.assertEqual(masked.active["C2"].value, 75)
        self.assertIs(masked.active["A3"].value, False)
        self.assertEqual(masked.active["B3"].value, "=2+2")

        token = masked.active["A2"].value
        altered = token.replace(":cell:", ":")
        self.assertEqual(unveil(altered, result.keyset_id, self.store), altered)
        masked.active["A2"].value = CellRichText(
            [TextBlock(InlineFont(b=True), token[:12]), token[12:]]
        )
        masked.active["D2"] = altered
        restored = load_workbook(
            BytesIO(xlsx.restore(_serialize(masked), result.keyset_id, self.store))
        )
        self.addCleanup(restored.close)
        self.assertEqual(restored.active["A2"].value, 42.5)
        self.assertEqual(restored.active["A2"].data_type, "n")
        self.assertEqual(restored.active["B2"].value, "총액 42.5")
        self.assertEqual(restored.active["D2"].value, altered)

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
                    patch.object(_xlsx_validation, "_MAX_MERGED_CELLS", 2),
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
            patch.object(_xlsx_validation, "_MAX_MERGED_CELLS", 5),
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
