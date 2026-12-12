import secrets
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date, timedelta
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from veilkit import KeysetEntry, Policy, SQLiteKeysetStore

try:
    from openpyxl import Workbook, load_workbook
except ModuleNotFoundError as exc:
    raise unittest.SkipTest("Install the xlsx extra") from exc

from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Font
from veilkit.documents import xlsx, xlsx_bulk

# These samples use South Korean phone numbers.
KR = Policy.kr()

_NATIVE_WHEEL = find_spec("veilkit_native_xlsx")
_EMAIL = "bulk-pseudonymization-marker@example.invalid"
_ALIASED_EMAIL = "aliased-fixture@example.invalid"
_SHEET_PART = "xl/worksheets/sheet1.xml"


def _serialize(workbook):
    target = BytesIO()
    workbook.save(target)
    return target.getvalue()


def _archive_parts(data):
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _replace_part(data, part, replacement):
    output = BytesIO()
    with ZipFile(output, "w") as target:
        for name, value in _archive_parts(data).items():
            target.writestr(name, replacement(value) if name == part else value)
    return output.getvalue()


def _shared_string_workbook(data):
    parts = _archive_parts(data)
    parts[_SHEET_PART] = (
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row r="2"><c r="A2" t="s"><v>0</v></c>'
        b'<c r="B2" t="s"><v>1</v></c></row>'
        b'<row r="3"><c r="A3" t="s"><v>0</v></c></row></sheetData></worksheet>'
    )
    parts["xl/sharedStrings.xml"] = (
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="3" uniqueCount="2"><si><t>{_ALIASED_EMAIL}</t></si>'
        f"<si><t>{_EMAIL}</t></si></sst>"
    ).encode()
    types = "[Content_Types].xml"
    parts[types] = parts[types].replace(
        b"</Types>",
        b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/'
        b'vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
    )
    relationships = "xl/_rels/workbook.xml.rels"
    parts[relationships] = parts[relationships].replace(
        b"</Relationships>",
        b'<Relationship Id="rId999" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        b"</Relationships>",
    )
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, part in parts.items():
            archive.writestr(name, part)
    return output.getvalue()


def _token(keyset_id, ordinal):
    return f"[[veilkit:{keyset_id}:{ordinal}]]"


class BulkWheelBoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)
        workbook = Workbook()
        self.addCleanup(workbook.close)
        workbook.active["A2"] = _EMAIL
        self.data = _serialize(workbook)

    def _assert_empty_store(self):
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )

    def test_missing_native_wheel_does_not_break_default_xlsx(self):
        with patch.dict(sys.modules, {"veilkit_native_xlsx": None}):
            with self.assertRaisesRegex(
                ImportError,
                r"download the veilkit-native-xlsx wheel for v\S+ from "
                r"https://github\.com/pooka-dev/veilkit-oss/releases/tag/v\S+",
            ):
                xlsx_bulk.veil(self.data, self.store)
            self._assert_empty_store()
            result = xlsx.veil(self.data, self.store)
        self.assertEqual(self.store._load(result.keyset_id), {"1": _EMAIL})

    def test_numeric_masking_requests_fail_before_native_read(self):
        from veilkit import Policy

        backend = SimpleNamespace(mask=lambda *_args: self.fail("native read"))
        requests = (
            {"numbers": True},
            {"numbers": True, "mode": "detect"},
            {"policy": Policy(numbers=True)},
        )
        with patch.object(xlsx_bulk, "_backend", return_value=backend):
            for options in requests:
                with (
                    self.subTest(options=options),
                    self.assertRaisesRegex(ValueError, "numeric cells"),
                ):
                    xlsx_bulk.veil(self.data, self.store, **options)
        self._assert_empty_store()
        for options, error in (
            ({"policy": {}}, TypeError),
            ({"numbers": 1}, TypeError),
            ({"numbers": True, "policy": Policy(builtins=False)}, ValueError),
        ):
            with self.subTest(options=options), self.assertRaises(error):
                xlsx_bulk.veil(self.data, self.store, **options)
        builtins_off = {"numbers": True, "policy": Policy(builtins=False)}
        with self.assertRaisesRegex(ValueError, "builtins"):
            xlsx.veil(self.data, self.store, **builtins_off)
        with self.assertRaisesRegex(ValueError, "builtins"):
            xlsx.preview(self.data, **builtins_off)
        self._assert_empty_store()
        policy = Policy(numbers=True, kinds=("EMAIL",))
        with patch.object(xlsx_bulk, "_backend", side_effect=ImportError("stop")):
            with self.assertRaisesRegex(ImportError, "stop"):
                xlsx_bulk.veil(self.data, self.store, policy=policy, mode="detect")

    def test_image_keyset_is_not_forwarded_to_the_text_engine(self):
        keyset_id = "a" * 32
        self.store._save(
            keyset_id, (KeysetEntry(1, "snapshot", data_type="image_original"),)
        )
        with (
            patch.object(xlsx_bulk, "_backend", return_value=SimpleNamespace()),
            self.assertRaisesRegex(ValueError, r"require image\.unveil"),
        ):
            xlsx_bulk.unveil(self.data, keyset_id, self.store)
        with self.assertRaisesRegex(ValueError, r"require image\.unveil"):
            xlsx.unveil(self.data, keyset_id, self.store)

    def test_invalid_native_output_leaves_no_keyset(self):
        def malformed_output(*_args):
            return b"malformed output", [_EMAIL]

        native = SimpleNamespace(mask=malformed_output)
        with (
            patch.object(xlsx_bulk, "_backend", return_value=native),
            self.assertRaises(ValueError),
        ):
            xlsx_bulk.veil(self.data, self.store)
        self._assert_empty_store()

    def test_malformed_dimensions_and_shared_string_table_fail_before_native_read(self):
        descending = _replace_part(
            self.data,
            _SHEET_PART,
            lambda part: part.replace(b'ref="A2:A2"', b'ref="B3:A2"'),
        )
        huge_shared_table = _replace_part(
            _shared_string_workbook(self.data),
            "xl/sharedStrings.xml",
            lambda part: part.replace(b'uniqueCount="2"', b'uniqueCount="1000001"'),
        )
        for data, error in (
            (descending, "dimension coordinates are reversed"),
            (huge_shared_table, "shared-string table size"),
        ):
            with (
                self.subTest(error=error),
                patch.object(xlsx_bulk, "_backend", return_value=SimpleNamespace()),
                self.assertRaisesRegex(ValueError, error),
            ):
                xlsx_bulk.veil(data, self.store)
        self._assert_empty_store()

    def test_scalar_markup_fails_before_native_read(self):
        workbook = Workbook()
        self.addCleanup(workbook.close)
        workbook.active["A2"] = 42
        data = _serialize(workbook)
        for encoded in (b"4&#50;", b"<![CDATA[42]]>", b"4<!--comment-->2"):
            changed = _replace_part(
                data,
                _SHEET_PART,
                lambda part, encoded=encoded: part.replace(
                    b">42</v>", b">" + encoded + b"</v>"
                ),
            )
            with (
                self.subTest(encoded=encoded),
                patch.object(xlsx_bulk, "_backend", return_value=SimpleNamespace()),
                self.assertRaisesRegex(ValueError, "scalar value encoding"),
            ):
                xlsx_bulk.veil(changed, self.store)
        self._assert_empty_store()

    def test_inconsistent_workbook_relationships_fail_before_native_read(self):
        extra_document = _replace_part(
            self.data,
            "_rels/.rels",
            lambda part: part.replace(
                b"</Relationships>",
                b'<Relationship Id="rId999" Type="http://schemas.openxmlformats.org/'
                b'officeDocument/2006/relationships/officeDocument" Target="some.xlsx" '
                b'TargetMode="External"/></Relationships>',
            ),
        )
        relocated_styles = _replace_part(
            self.data,
            "xl/_rels/workbook.xml.rels",
            lambda part: part.replace(
                b'Target="styles.xml"', b'Target="custom-styles.xml"'
            ),
        )
        for data, message in (
            (extra_document, "relationships disagree"),
            (relocated_styles, "styles or shared-string relationship"),
        ):
            with (
                self.subTest(message=message),
                patch.object(xlsx_bulk, "_backend", return_value=SimpleNamespace()),
                self.assertRaisesRegex(ValueError, message),
            ):
                xlsx_bulk.veil(data, self.store)
        self._assert_empty_store()

    def test_default_date_style_fails_before_native_read(self):
        def default_format(part, fmt, strict):
            part = part.replace(
                b'<cellXfs count="1"><xf numFmtId="0"',
                b'<cellXfs count="1"><xf numFmtId="' + fmt + b'"',
            )
            if strict:
                part = part.replace(
                    b"http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                    b"http://purl.oclc.org/ooxml/spreadsheetml/main",
                )
            return part

        for fmt, strict in ((b"14", False), (b"27", False), (b"14", True)):
            styled = _replace_part(
                self.data,
                "xl/styles.xml",
                lambda part, fmt=fmt, strict=strict: default_format(part, fmt, strict),
            )
            with (
                self.subTest(fmt=fmt, strict=strict),
                patch.object(xlsx_bulk, "_backend", return_value=SimpleNamespace()),
                self.assertRaisesRegex(ValueError, "default date or duration style"),
            ):
                xlsx_bulk.veil(styled, self.store)
        self._assert_empty_store()

    def test_date_style_with_noncanonical_numeric_attributes_is_rejected(self):
        book = Workbook()
        self.addCleanup(book.close)
        cell = book.active["A2"]
        cell.value = 45365
        cell.number_format = "mm-dd-yy"
        data = _serialize(book)
        for part, before, after in (
            ("xl/styles.xml", b'numFmtId="14"', b'numFmtId="014"'),
            ("xl/styles.xml", b'numFmtId="14"', b'numFmtId="&#49;4"'),
            (_SHEET_PART, b's="1"', b's="&#49;"'),
        ):
            styled = _replace_part(
                data,
                part,
                lambda value, before=before, after=after: value.replace(before, after),
            )
            with (
                self.subTest(after=after),
                patch.object(xlsx_bulk, "_backend", return_value=SimpleNamespace()),
                self.assertRaisesRegex(ValueError, "without dates or durations"),
            ):
                xlsx_bulk.veil(styled, self.store)
        self._assert_empty_store()


@unittest.skipUnless(_NATIVE_WHEEL, "Install the native XLSX wheel")
class XlsxBulkTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)
        self.source = Workbook()
        self.addCleanup(self.source.close)
        self.sheet = self.source.active
        self.sheet.title = "Contacts"

    def _open_result(self, data):
        workbook = load_workbook(BytesIO(data), data_only=False, rich_text=True)
        self.addCleanup(workbook.close)
        return workbook

    def _keyset_count(self):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute("SELECT count(*) FROM keysets").fetchone()[0]

    def test_length_masks_selected_text_fields_and_recovers_the_original(self):
        self.sheet.append(["Header", "Amount"])
        self.sheet.append(["연락 " + _EMAIL, 42])
        source = _serialize(self.source)
        for mode in ("all", "detect"):
            with self.subTest(mode=mode):
                result = xlsx_bulk.veil(
                    source, self.store, mode=mode, token_mode="length"
                )
                masked = self._open_result(result.data).active
                prefix = "XXX" if mode == "all" else "연락 "
                expected = prefix + "X" * len(_EMAIL)
                self.assertEqual(
                    list(masked.values), [("Header", "Amount"), (expected, 42)]
                )
                self.assertEqual(
                    xlsx_bulk.unveil(
                        result.data, result.keyset_id, self.store, token_mode="length"
                    ),
                    source,
                )

    def test_all_masks_scoped_sparse_values_and_deduplicates(self):
        self.sheet["A1"] = "Header"
        self.sheet["A2"] = _EMAIL
        self.sheet["A2"].font = Font(bold=True)
        self.sheet["B2"] = "Unselected text"
        self.sheet["A4"] = 42.5
        self.sheet["A5"] = True
        self.sheet["A1048576"] = _EMAIL
        self.sheet["XFD1048576"] = "Grid endpoint"
        archive = self.source.create_sheet("Archive")
        archive["A2"] = "Unselected sheet text"
        archive.sheet_state = "hidden"
        self.source.create_sheet("Empty")
        data = _serialize(self.source)

        result = xlsx_bulk.veil(
            data,
            self.store,
            sheet="Contacts",
            rows=(1, 1048576),
            columns=(1, 1),
        )
        protected = self._open_result(result.data)
        contacts = protected["Contacts"]
        first_token = _token(result.keyset_id, 1)
        self.assertEqual(protected.sheetnames, ["Contacts", "Archive", "Empty"])
        self.assertEqual(protected["Archive"].sheet_state, "hidden")
        self.assertIsNone(protected["Empty"]["A1"].value)
        self.assertEqual(protected["Archive"]["A2"].value, "Unselected sheet text")
        self.assertEqual(contacts["A1"].value, "Header")
        self.assertEqual(contacts["A2"].value, first_token)
        self.assertFalse(contacts["A2"].font.bold)
        self.assertEqual(contacts["B2"].value, "Unselected text")
        self.assertIsNone(contacts["A3"].value)
        self.assertEqual(contacts["A4"].value, 42.5)
        self.assertIs(contacts["A5"].value, True)
        self.assertEqual(contacts["A1048576"].value, first_token)
        self.assertEqual(contacts["XFD1048576"].value, "Grid endpoint")
        self.assertEqual(self.store._load(result.keyset_id), {"1": _EMAIL})
        self.assertEqual(self._keyset_count(), 1)

        self.assertTrue(
            any(_EMAIL.encode() in p for p in _archive_parts(data).values())
        )
        self.assertTrue(
            all(_EMAIL.encode() not in p for p in _archive_parts(result.data).values())
        )
        restored = xlsx_bulk.unveil(result.data, result.keyset_id, self.store)
        contacts = self._open_result(restored)["Contacts"]
        self.assertEqual(contacts["A2"].value, _EMAIL)
        self.assertEqual(contacts["A1048576"].value, _EMAIL)
        self.assertEqual(contacts["XFD1048576"].value, "Grid endpoint")

    def test_pii_uses_same_spans_and_ordinals_across_batches(self):
        self.sheet["A1"] = "Header"
        self.sheet["A2"] = CellRichText(
            ["접수 🧪 ", TextBlock(InlineFont(b=True), _EMAIL[:12]), _EMAIL[12:]]
        )
        for row in range(3, 1030):
            self.sheet.cell(row, 1, "공개 안내")
        self.sheet["A1030"] = f"반복 {_EMAIL} 및 010-0000-0000"
        data = _serialize(self.source)

        result = xlsx_bulk.veil(data, self.store, mode="detect", policy=KR)
        masked = self._open_result(result.data).active
        email = _token(result.keyset_id, 1)
        phone = _token(result.keyset_id, 2)
        self.assertEqual(masked["A2"].value, f"접수 🧪 {email}")
        self.assertEqual(masked["A700"].value, "공개 안내")
        self.assertEqual(masked["A1030"].value, f"반복 {email} 및 {phone}")
        self.assertEqual(
            self.store._load(result.keyset_id), {"1": _EMAIL, "2": "010-0000-0000"}
        )

        restored = xlsx_bulk.unveil(result.data, result.keyset_id, self.store)
        contacts = self._open_result(restored).active
        self.assertEqual(contacts["A2"].value, f"접수 🧪 {_EMAIL}")
        self.assertEqual(contacts["A1030"].value, f"반복 {_EMAIL} 및 010-0000-0000")

    def test_shared_string_alias_can_be_masked_at_one_coordinate(self):
        data = _shared_string_workbook(_serialize(self.source))
        sample = self._open_result(data).active
        self.assertEqual(sample["A2"].value, _ALIASED_EMAIL)
        self.assertEqual(sample["A3"].value, _ALIASED_EMAIL)
        self.assertEqual(sample["B2"].value, _EMAIL)

        result = xlsx_bulk.veil(data, self.store, rows=(2, 2))
        protected = self._open_result(result.data).active
        self.assertEqual(protected["A2"].value, _token(result.keyset_id, 1))
        self.assertEqual(protected["B2"].value, _token(result.keyset_id, 2))
        self.assertEqual(protected["A3"].value, _ALIASED_EMAIL)
        self.assertTrue(
            all(
                _EMAIL.encode() not in part
                for part in _archive_parts(result.data).values()
            )
        )
        restored = xlsx_bulk.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(self._open_result(restored).active["B2"].value, _EMAIL)

    def test_malformed_shared_string_index_leaves_no_keyset(self):
        data = _shared_string_workbook(_serialize(self.source))
        malformed = _replace_part(
            data,
            _SHEET_PART,
            lambda part: part.replace(b"<v>1</v>", b"<v>999</v>"),
        )
        with self.assertRaises(ValueError):
            xlsx_bulk.veil(malformed, self.store)
        self.assertEqual(self._keyset_count(), 0)

    def test_empty_inline_string_is_exported_as_a_blank(self):
        data = _shared_string_workbook(_serialize(self.source))
        data = _replace_part(
            data,
            _SHEET_PART,
            lambda part: part.replace(
                b'<c r="B2" t="s"><v>1</v></c>',
                b'<c r="B2" t="inlineStr"><is><t></t></is></c>',
            ),
        )
        result = xlsx_bulk.veil(data, self.store)
        self.assertIsNone(self._open_result(result.data).active["B2"].value)

    def test_rejects_text_that_could_not_be_restored_to_an_xlsx_cell(self):
        self.sheet["A2"] = "😀" * 16_384
        with self.assertRaisesRegex(ValueError, "text limit"):
            xlsx_bulk.veil(_serialize(self.source), self.store)
        self.assertEqual(self._keyset_count(), 0)

    @unittest.skipUnless(find_spec("cryptography"), "Install the encryption extra")
    def test_reopens_encrypted_store_with_literal_formula_like_text(self):
        self.sheet["A2"] = _EMAIL
        self.sheet["B2"] = "=literal"
        self.sheet["C2"] = "#REF!"
        self.sheet["D2"] = 'literal <value> & "quoted" text'
        for coordinate in ("B2", "C2"):
            self.sheet[coordinate].data_type = "s"
        key = secrets.token_bytes(32)
        encrypted_path = self.path.with_name("encrypted.sqlite3")
        encrypted = SQLiteKeysetStore(encrypted_path, key=key)

        result = xlsx_bulk.veil(_serialize(self.source), encrypted)
        self.assertNotIn(_EMAIL.encode(), encrypted_path.read_bytes())
        reopened = SQLiteKeysetStore(encrypted_path, key=key)
        recovered = xlsx_bulk.unveil(result.data, result.keyset_id, reopened)
        sheet = self._open_result(recovered).active
        self.assertEqual(sheet["A2"].value, _EMAIL)
        self.assertEqual((sheet["B2"].value, sheet["B2"].data_type), ("=literal", "s"))
        self.assertEqual((sheet["C2"].value, sheet["C2"].data_type), ("#REF!", "s"))
        self.assertEqual(sheet["D2"].value, 'literal <value> & "quoted" text')

        default_recovered = xlsx.unveil(result.data, result.keyset_id, reopened)
        default_sheet = self._open_result(default_recovered).active
        self.assertEqual(default_sheet["A2"].value, _EMAIL)
        self.assertEqual(default_sheet["B2"].data_type, "s")
        self.assertEqual(default_sheet["C2"].data_type, "s")

    def test_restores_only_exact_tokens_in_a_single_pass(self):
        keyset_id = "3" * 32
        nested = _token(keyset_id, 2)
        self.store._save(keyset_id, (nested, "text"))
        unknown = " ".join(
            (
                _token(keyset_id, "01"),
                _token(keyset_id, 999),
                _token("4" * 32, 1),
            )
        )
        self.sheet["A1"] = f"prefix {_token(keyset_id, 1)} tail {nested}"
        self.sheet["A2"] = unknown
        self.source.create_sheet("Archive")["A1"] = nested

        restored = xlsx_bulk.unveil(_serialize(self.source), keyset_id, self.store)
        workbook = self._open_result(restored)
        self.assertEqual(workbook.active["A1"].value, f"prefix {nested} tail text")
        self.assertEqual(workbook.active["A2"].value, unknown)
        self.assertEqual(workbook["Archive"]["A1"].value, "text")

    def test_unsupported_cell_types_leave_no_keyset(self):
        self.sheet["A2"] = _EMAIL
        archive = self.source.create_sheet("Archive")
        for content in ("=2+2", "#REF!", date(2025, 1, 2), timedelta(minutes=30)):
            with self.subTest(content_type=type(content).__name__):
                archive["B2"].number_format = "General"
                archive["B2"] = content
                with self.assertRaises(ValueError) as error:
                    xlsx_bulk.veil(
                        _serialize(self.source), self.store, sheet="Contacts"
                    )
                self.assertNotIn(_EMAIL, str(error.exception))
        self.assertEqual(self._keyset_count(), 0)

    def test_invalid_scope_and_input_are_rejected_before_persistence(self):
        self.sheet["A2"] = _EMAIL
        data = _serialize(self.source)
        for options in (
            {"sheet": "Missing"},
            {"rows": (0, 2)},
            {"columns": (1, 16385)},
            {"header_rows": -1},
            {"mode": "unknown"},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                xlsx_bulk.veil(data, self.store, **options)

        dtd = _replace_part(
            data,
            _SHEET_PART,
            lambda part: b"<!DOCTYPE worksheet>" + part,
        )
        for invalid in (b"invalid zip", dtd):
            with self.assertRaises(ValueError):
                xlsx_bulk.veil(invalid, self.store)
        self.assertEqual(self._keyset_count(), 0)

    def test_failed_output_write_leaves_no_keyset(self):
        self.sheet["A2"] = "a" * (32767 - len(_EMAIL) - 1) + " " + _EMAIL
        with self.assertRaises(ValueError) as error:
            xlsx_bulk.veil(_serialize(self.source), self.store, mode="detect")
        self.assertNotIn(_EMAIL, str(error.exception))
        self.assertEqual(self._keyset_count(), 0)
