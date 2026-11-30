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

    def test_external_relationship_preserves_spelling_and_uses_body_token(self):
        from urllib.parse import unquote
        from xml.etree import ElementTree
        from zipfile import ZipFile

        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from openpyxl import Workbook, load_workbook
        from veilkit import docx, xlsx

        email = "jane@example.test"
        targets = (
            "mailto:" + email,
            "https://sample.test/path/jane%40example.test?copy=jane@example.test&untouched=%2f",
            "https://sample.test/path/%6aane%40example.test?copy=jane%40example.test&untouched=%2f",
        )

        def links(data):
            with ZipFile(BytesIO(data)) as archive:
                return [
                    rel.get("Target")
                    for name in archive.namelist()
                    if name.endswith(".rels")
                    for rel in ElementTree.fromstring(archive.read(name))
                    if rel.get("TargetMode") == "External"
                ]

        doc = Document()
        doc.add_paragraph(email)
        book = Workbook()
        book.active.append(["header"])
        for target in targets:
            link = OxmlElement("w:hyperlink")
            link.set(
                qn("r:id"),
                doc.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True),
            )
            run = OxmlElement("w:r")
            text = OxmlElement("w:t")
            text.text = email
            run.append(text)
            link.append(run)
            doc.add_paragraph()._p.append(link)
            book.active.append([email])
            book.active.cell(book.active.max_row, 1).hyperlink = target
        for adapter, document in ((docx, doc), (xlsx, book)):
            with self.subTest(adapter=adapter.__name__):
                source = BytesIO()
                document.save(source)
                result = adapter.veil(source.getvalue(), self.store)
                token = (
                    Document(BytesIO(result.data)).paragraphs[0].text
                    if adapter is docx
                    else load_workbook(BytesIO(result.data)).active["A2"].value
                )
                masked = links(result.data)
                self.assertEqual(
                    [unquote(t) for t in masked],
                    [unquote(t).replace(email, token) for t in targets],
                )
                self.assertTrue(all(t.endswith("&untouched=%2f") for t in masked[1:]))
                restored = adapter.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(links(restored), list(targets))

    def test_unsupported_external_target_with_identity_fails_without_leaking_value(self):
        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from veilkit import docx

        for target, error in (
            ("file:///jane@example.test", "Unsupported external link scheme"),
            ("https://jane@example.test/path", "external link scheme or authority"),
        ):
            doc = Document()
            doc.add_paragraph("jane@example.test")
            doc.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
            data = BytesIO()
            doc.save(data)
            with self.assertRaisesRegex(ValueError, error) as raised:
                docx.veil(data.getvalue(), self.store)
            self.assertNotIn("jane", str(raised.exception))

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

        endings = [
            "이가",
            "와의",
            "였다",
            "입니다",
            "야",
            "랑은",
            "조차",
            "마저",
            "뿐",
            "한테서",
            "더러",
            "라는",
            "다",
            "에게",
            "로",
            "까지",
            "도",
            "는",
            "만",
            "께서",
        ]
        grammar = KnownValueMatcher(["김구"])
        for ending in endings:
            self.assertEqual(grammar.spans("김구" + ending), ((0, 2),), ending)
        self.assertFalse(grammar.spans("김구미지어미"))
        self.assertEqual(grammar.residues("김구미지어미"), ((0, 2),))
        self.assertEqual(grammar.residues("김구ㄴ"), ((0, 2),))
        rows = ["성명 김구", "김구미지어미", "박김구", "김구" + endings[0]]
        document = Document()
        for text in rows:
            document.add_paragraph(text)
        data = BytesIO()
        document.save(data)
        result = docx.veil(
            data.getvalue(),
            self.store,
            detector=lambda t: [PiiMatch(3, 5, "PER")] if t == rows[0] else [],
        )
        masked = [p.text for p in Document(BytesIO(result.data)).paragraphs]
        token = masked[0][3:]
        self.assertEqual(masked[1:], [token + "미지어미", "박" + token, token + "이가"])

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

    def test_missed_link_rewrite_is_rejected_on_serialized_candidate(self):
        from unittest.mock import patch

        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from veilkit import docx
        from veilkit.documents import _office_links

        doc = Document()
        doc.add_paragraph("jane@example.test")
        doc.part.relate_to(
            "https://sample.test/jane%40example.test", RELATIONSHIP_TYPE.HYPERLINK, is_external=True
        )
        data = BytesIO()
        doc.save(data)
        with (
            patch.object(_office_links, "mask_target", side_effect=lambda target, *args: target),
            patch.object(self.store, "_save") as save,
            self.assertRaisesRegex(ValueError, "residual original"),
        ):
            docx.veil(data.getvalue(), self.store)
        save.assert_not_called()

    def _document_with_workbooks(self, workbooks):
        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from docx.opc.packuri import PackURI
        from docx.opc.part import Part

        doc = Document()
        doc.add_paragraph("jane@example.test")
        for index, book in enumerate(workbooks):
            xbuf = BytesIO()
            book.save(xbuf)
            part = Part(
                PackURI(f"/word/embeddings/chart-{index}.xlsx"),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                xbuf.getvalue(),
                doc.part.package,
            )
            doc.part.relate_to(part, RELATIONSHIP_TYPE.PACKAGE)
        data = BytesIO()
        doc.save(data)
        return data.getvalue()

    def test_direct_chart_workbook_checks_cells_and_external_targets(self):
        from openpyxl import Workbook
        from veilkit import docx

        for cell, target in (
            ("일반", None),
            ("jane@example.test", None),
            ("일반", "mailto:jane%2540example.test"),
        ):
            with self.subTest(cell=cell, target=target):
                book = Workbook()
                book.active["C1"] = cell
                if target:
                    book.active["C1"].hyperlink = target
                data = self._document_with_workbooks([book])
                if cell == "일반" and target is None:
                    self.assertTrue(docx.veil(data, self.store).data)
                else:
                    with self.assertRaisesRegex(ValueError, "residual original"):
                        docx.veil(data, self.store)

    def test_embedded_workbooks_share_entry_and_expansion_budgets(self):
        from unittest.mock import patch
        from zipfile import ZipFile

        from openpyxl import Workbook
        from veilkit import docx
        from veilkit.documents import _office_values

        data = self._document_with_workbooks([Workbook(), Workbook()])
        candidate = docx.veil(data, self.store).data
        entries, size = _office_values.check_zip(candidate)
        with ZipFile(BytesIO(candidate)) as archive:
            for name in archive.namelist():
                if name.endswith(".xlsx"):
                    inner_entries, inner_size = _office_values.check_zip(archive.read(name))
                    entries += inner_entries
                    size += inner_size
        def verify_candidate():
            return _office_values.visit(candidate, "docx", None, inspect_embeddings=True)

        for limit, total in (("MAX_ZIP_ENTRIES", entries), ("MAX_EXPANDED_BYTES", size)):
            with self.subTest(limit=limit):
                with patch.object(_office_values, limit, total):
                    self.assertEqual(verify_candidate(), candidate)
                with (
                    patch.object(_office_values, limit, total - 1),
                    self.assertRaisesRegex(ValueError, "expansion limits"),
                ):
                    verify_candidate()

    def test_merged_new_original_cannot_remain_in_sheet_reference(self):
        from openpyxl import Workbook
        from veilkit import xlsx

        book = Workbook()
        # A protected two-syllable value also matches inside the sheet title.
        book.active.title = "앞가나 A 다중"
        for text in ("가나 A", "A 다", "가나 A 다"):
            book.active.append([text])
        data = BytesIO()
        book.save(data)
        with self.assertRaisesRegex(ValueError, "residual original"):
            xlsx.veil(
                data.getvalue(),
                self.store,
                header_rows=0,
                detector=lambda t: [PiiMatch(0, len(t), "PER")] if t in {"가나 A", "A 다"} else [],
            )

    def test_overlapping_link_views_add_the_issued_original_to_verification(self):
        from openpyxl import Workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.title = "Ann John+Smith"
        seeds = ("Ann%20John", "John Smith")
        for value in seeds:
            book.active.append([value])
        book.active["B1"] = "Directory"
        book.active["B1"].hyperlink = "https://sample.test/?q=Ann%20John+Smith"
        source = BytesIO()
        book.save(source)

        def detect(text):
            return [PiiMatch(0, len(text), "NAME")] if text in seeds else []

        # The raw spelling and the query-space interpretation overlap. The
        # issued value "Ann John+Smith" appears verbatim in the sheet title.
        with self.assertRaisesRegex(ValueError, "residual original"):
            xlsx.veil(source.getvalue(), self.store, header_rows=0, detector=detect)

    def test_percent_encoded_mailbox_and_nested_local_part_use_mailbox_token(self):
        from urllib.parse import unquote

        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from veilkit import docx

        doc = Document()
        for text in ("jane@example.test", "jane"):
            doc.add_paragraph(text)
        rel = doc.part.relate_to(
            "mailto:jane%40example.test", RELATIONSHIP_TYPE.HYPERLINK, is_external=True
        )
        data = BytesIO()
        doc.save(data)
        result = docx.veil(
            data.getvalue(),
            self.store,
            detector=lambda text: [PiiMatch(0, 4, "PER")] if text == "jane" else [],
        )
        masked = Document(BytesIO(result.data))
        target = masked.part.rels[rel].target_ref
        self.assertEqual(unquote(target), "mailto:" + masked.paragraphs[0].text)

    def test_common_words_starting_with_a_known_name_are_conservatively_masked(self):
        from docx import Document
        from veilkit import KnownValueMatcher, docx

        ordinary = ("이사회", "이사장", "이사철", "이사비")
        left_attached = ("상임이사", "부이사")
        matcher = KnownValueMatcher(["이사"])
        self.assertEqual(sum(bool(matcher.spans(w)) for w in ordinary), 0)
        self.assertEqual(sum(bool(matcher.residues(w)) for w in ordinary), len(ordinary))
        doc = Document()
        for text in ("성명 이사", *ordinary, *left_attached):
            doc.add_paragraph(text)
        data = BytesIO()
        doc.save(data)
        result = docx.veil(
            data.getvalue(),
            self.store,
            detector=lambda t: [PiiMatch(3, 5, "PER")] if t == "성명 이사" else [],
        )
        masked = [p.text for p in Document(BytesIO(result.data)).paragraphs]
        token = masked[0][3:]
        self.assertEqual(
            masked[1:],
            [*(token + w[2:] for w in ordinary), *(w[:-2] + token for w in left_attached)],
        )

    def test_korean_values_adjacent_to_labels_and_identifiers(self):
        from docx import Document
        from veilkit import KnownValueMatcher, docx

        matcher = KnownValueMatcher(["김구"])
        forms = (
            "담당자김구에게",
            "팀장김구",
            "故김구",
            "前김구",
            "김구1",
            "김구先生",
            "김구Jr",
            "김구_old",
        )
        document = Document()
        document.add_paragraph("이름 김구")
        for text in forms:
            self.assertEqual(matcher.spans(text), ())
            start = text.index("김구")
            self.assertEqual(matcher.residues(text), ((start, start + 2),))
            document.add_paragraph(text)
        data = BytesIO()
        document.save(data)
        result = docx.veil(
            data.getvalue(),
            self.store,
            detector=lambda t: [PiiMatch(3, 5, "PER")] if t == "이름 김구" else [],
        )
        rows = [p.text for p in Document(BytesIO(result.data)).paragraphs]
        self.assertEqual(rows[1:], [t.replace("김구", rows[0][3:]) for t in forms])
