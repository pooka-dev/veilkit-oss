import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import PiiMatch, SQLiteKeysetStore


@unittest.skipUnless(all(find_spec(dep) for dep in ("docx", "openpyxl")), "Office extras required")
class RepeatScopeTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteKeysetStore(
            Path(self.enterContext(TemporaryDirectory())) / "keys", plaintext=True
        )

    def test_xlsx_selected_values_are_local(self):
        from openpyxl import Workbook, load_workbook
        from openpyxl.worksheet.datavalidation import DataValidation
        from veilkit import xlsx

        book = Workbook()
        ws = book.active
        ws.title = "2"
        ws.append(["Total amount", "2024 매출", "=1+1"])
        ws.append(["Total", 2024, 1])
        ws.append(["Item 2", 2, 3])
        ws.append(["=SUM(B2:C3)"])
        ws.add_data_validation(DataValidation(type="whole", formula1="3"))
        book.create_sheet("Other").append(["Total", 2024])
        data = BytesIO()
        book.save(data)
        for token_mode in ("key", "length"):
            for options in ({"numbers": True}, {"mode": "all_cells"}, {"mode": "all"}):
                with self.subTest(options=options, token_mode=token_mode):
                    result = xlsx.veil(
                        data.getvalue(), self.store, sheet="2", token_mode=token_mode, **options
                    )
                    with BytesIO(result.data) as output:
                        masked = load_workbook(output)
                        self.assertEqual(
                            next(iter(masked.active.values)), ("Total amount", "2024 매출", "=1+1")
                        )
                        self.assertEqual(list(masked["Other"].values), [("Total", 2024)])
                        self.assertNotEqual(masked.active["A3"].value, "Item 2")
                        masked.close()

    def test_docx_numeric_selection_does_not_reject_toc(self):
        from docx import Document
        from docx.oxml import OxmlElement
        from veilkit import docx

        doc = Document()
        p = doc.add_paragraph("Item 1")
        field = OxmlElement("w:instrText")
        field.text = ' TOC \\o "1-3" '
        p.add_run()._r.append(field)
        source = BytesIO()
        doc.save(source)
        result = docx.veil(source.getvalue(), self.store, numbers=True)
        self.assertNotIn("Item 1", Document(BytesIO(result.data)).paragraphs[0].text)

    def test_custom_numeric_identity_survives_generic_number_overlap(self):
        from openpyxl import Workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.append([123456])
        book.active.append(["private 123456"])
        buf = BytesIO()
        book.save(buf)
        with self.assertRaisesRegex(ValueError, "residual original"):
            xlsx.veil(
                buf.getvalue(),
                self.store,
                numbers=True,
                detector=lambda text: (
                    [PiiMatch(8, 14, "ID")] if text.startswith("private ") else []
                ),
            )

    def test_external_relationship_rejects_literal_and_uri_encoded_residue(self):
        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from veilkit import docx

        for target in ("mailto:jane@example.test", "https://example.test/jane%40example.test"):
            with self.subTest(target=target):
                document = Document()
                document.add_paragraph("jane@example.test")
                document.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
                buf = BytesIO()
                document.save(buf)
                with self.assertRaisesRegex(ValueError, "residual original"):
                    docx.veil(buf.getvalue(), self.store)

    def test_identifying_value_in_formula_rejects_candidate(self):
        from openpyxl import Workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.append(['="jane@example.test"'])
        book.active.append(["jane@example.test"])
        buf = BytesIO()
        book.save(buf)
        with self.assertRaisesRegex(ValueError, "residual original"):
            xlsx.veil(buf.getvalue(), self.store)

    def test_hwpx_candidate_containing_preview_rejected(self):
        from unittest.mock import patch
        from zipfile import ZipFile

        from test_hwpx import _make_hwpx, _section
        from veilkit.documents import hwpx

        source = _make_hwpx(
            _section("<hp:p><hp:run><hp:t>jane@example.test</hp:t></hp:run></hp:p>")
        )
        rewrite = hwpx._rewrite

        def stale(data, edit):
            output = BytesIO(rewrite(data, edit))
            with ZipFile(output, "a") as archive:
                archive.writestr("Preview/PrvText.txt", "jane@example.test")
            return output.getvalue()

        with (
            patch.object(hwpx, "_rewrite", stale),
            self.assertRaisesRegex(ValueError, "Stale HWPX preview"),
        ):
            hwpx.veil(source, self.store)
