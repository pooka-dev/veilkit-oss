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

    def test_two_syllable_endings_and_compound_tradeoff(self):
        from docx import Document
        from veilkit import KnownValueMatcher, docx

        endings = "이가 와의 였다 입니다 야 랑은 조차 마저 뿐 한테서 더러 라는 다 에게 로 까지 도 는 만 께서".split()
        grammar = KnownValueMatcher(["김구"])
        for ending in endings:
            self.assertEqual(grammar.spans("김구" + ending), ((0, 2),), ending)
        self.assertFalse(grammar.spans("김구미지어미"))
        self.assertEqual(grammar.residues("김구미지어미"), ((0, 2),))
        rows = ["성명 김구", "김구미지어미", "박김구", "김구" + endings[0]]
        document = Document()
        for text in rows:
            document.add_paragraph(text)
        data = BytesIO()
        document.save(data)
        result = docx.veil(data.getvalue(), self.store,
                           detector=lambda t: [PiiMatch(3, 5, "PER")] if t == rows[0] else [])
        masked = [p.text for p in Document(BytesIO(result.data)).paragraphs]
        token = masked[0][3:]
        self.assertEqual(masked[1:], [token + "미지어미", "박김구", token + "이가"])

    def test_superseded_three_syllable_seed_does_not_propagate(self):
        from docx import Document
        from veilkit import docx

        document = Document()
        for text in ("담당 남궁하늘", "결재 남궁하늘", "남궁하 선생 별도"):
            document.add_paragraph(text)
        data = BytesIO()
        document.save(data)

        def detector(text):
            if text.startswith("담당"):
                return [PiiMatch(3, 7, "PER")]
            if text.startswith("결재"):
                return [PiiMatch(3, 6, "PER")]
            return []

        result = docx.veil(data.getvalue(), self.store, detector=detector)
        masked = Document(BytesIO(result.data)).paragraphs
        self.assertEqual(masked[0].text[3:], masked[1].text[3:])
        self.assertEqual(masked[2].text, "남궁하 선생 별도")

    def test_typed_cell_branch_restores_header(self):
        from openpyxl import Workbook, load_workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.append(["header"])
        book.active.append(["jane@example.test", 42])
        book.active.oddHeader.center.text = "작성 jane@example.test"
        data = BytesIO()
        book.save(data)
        result = xlsx.veil(data.getvalue(), self.store, numbers=True)
        header = load_workbook(BytesIO(result.data)).active.oddHeader.center.text
        self.assertNotIn("jane@", header)
        restored = load_workbook(BytesIO(xlsx.unveil(result.data, result.keyset_id, self.store)))
        self.assertEqual(restored.active["B2"].value, 42)
        self.assertEqual(restored.active.oddHeader.center.text, "작성 jane@example.test")
