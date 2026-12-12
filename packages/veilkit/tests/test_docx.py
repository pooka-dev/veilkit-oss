import sqlite3
import unittest
from base64 import b64encode
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from veilkit import Policy, SQLiteKeysetStore

try:
    from docx import Document
except ModuleNotFoundError as exc:
    raise unittest.SkipTest("Install the docx extra") from exc

from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from veilkit import docx
from veilkit.documents import TextMatch

# These samples use South Korean phone numbers.
KR = Policy.kr()


def _serialize(document):
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _replace_body_xml(data, edit):
    result = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(result, "w") as output:
        for member in source.infolist():
            value = source.read(member)
            if member.filename == "word/document.xml":
                value = edit(value)
            output.writestr(member, value)
    return result.getvalue()


class DocxTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = directory / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)
        self.document = Document()

    def test_preview_reads_shared_runs_and_parts_without_saving(self):
        paragraph = self.document.add_paragraph("Contact ")
        paragraph.add_run("sample@").bold = True
        paragraph.add_run("example.org")
        self.document.sections[0].header.paragraphs[0].text = "help@example.org"
        source = _serialize(self.document)
        with patch("veilkit.documents.docx._save", side_effect=AssertionError):
            matches = docx.preview(source)
        self.assertEqual(
            matches,
            (
                TextMatch("body", "p1.1", 8, 26, "EMAIL"),
                TextMatch("header:1", "p1.1", 0, 16, "EMAIL"),
            ),
        )
        self.assertNotIn("example.org", repr(matches))

    def test_output_failure_does_not_persist_a_document_keyset(self):
        self.document.add_paragraph("sample@example.org")
        source = _serialize(self.document)
        with (
            patch("veilkit.documents.docx._save", side_effect=OSError("write failed")),
            patch.object(self.store, "_save") as persist,
            patch.object(self.store, "_save_record") as persist_record,
            self.assertRaisesRegex(OSError, "write failed"),
        ):
            docx.veil(source, self.store)
        persist.assert_not_called()
        persist_record.assert_not_called()

    def test_unicode_mailbox_across_runs_with_korean_prose(self):
        original = "연락 e\u0301lise@bücher.de로 보냈습니다"
        paragraph = self.document.add_paragraph()
        paragraph.add_run("연락 e")
        paragraph.add_run("\u0301lise@bü")
        paragraph.add_run("cher.de로 보냈습니다")

        result = docx.veil(_serialize(self.document), self.store)
        masked = Document(BytesIO(result.data)).paragraphs[0]
        self.assertEqual(masked.text, f"연락 [[veilkit:{result.keyset_id}:1]]로 보냈습니다")
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(Document(BytesIO(restored)).paragraphs[0].text, original)


    def test_length_masks_cross_run_text_and_restore_the_original_package(self):
        paragraph = self.document.add_paragraph("Name: ")
        paragraph.add_run("홍")
        paragraph.add_run("예시; Amount: 42").bold = True
        source = _serialize(self.document)
        policy = Policy(kinds=["NAME"])
        result = docx.veil(source, self.store, policy=policy, token_mode="length")
        self.assertEqual(
            Document(BytesIO(result.data)).paragraphs[0].text, "Name: XXX; Amount: 42"
        )
        self.assertEqual(
            docx.unveil(result.data, result.keyset_id, self.store, token_mode="length"),
            source,
        )

    def test_length_rejects_a_truncated_document_record(self):
        self.document.add_paragraph("contact aa@example.org")
        source = _serialize(self.document)
        result = docx.veil(source, self.store, token_mode="length")
        payload = b64encode(source).decode("ascii")
        with closing(sqlite3.connect(self.path)) as connection, connection:
            (record,) = connection.execute("SELECT original FROM keyset_entries").fetchone()
            self.assertTrue(record.endswith(payload))
            connection.execute(
                "UPDATE keyset_entries SET original = ?", (record.removesuffix(payload),)
            )
        with self.assertRaisesRegex(ValueError, "Invalid length keyset record"):
            docx.unveil(result.data, result.keyset_id, self.store, token_mode="length")

    def test_policy_and_full_text_scope_round_trip(self):
        text = "Name: Avery Example; Amount: 42"
        paragraph = self.document.add_paragraph("Name: ")
        paragraph.add_run("Avery Example; Amount: 42")
        source = _serialize(self.document)
        policy = Policy(regions=["EU"], kinds=["NAME"])
        for mode in ("detect", "all"):
            with self.subTest(mode=mode):
                result = docx.veil(source, self.store, policy=policy, mode=mode)
                token = f"[[veilkit:{result.keyset_id}:1]]"
                masked = Document(BytesIO(result.data)).paragraphs[0].text
                self.assertEqual(masked, f"Name: {token}; Amount: 42" if mode == "detect" else token)
                restored = docx.unveil(result.data, result.keyset_id, self.store)
                self.assertEqual(Document(BytesIO(restored)).paragraphs[0].text, text)

    def test_edits_across_runs_and_preserves_formatting_and_whitespace(self):
        paragraph = self.document.add_paragraph()
        paragraph.add_run("연락 ")
        paragraph.add_run("user").bold = True
        paragraph.add_run("@example.org today").italic = True

        result = docx.veil(_serialize(self.document), self.store)
        masked = Document(BytesIO(result.data)).paragraphs[0]
        token = f"[[veilkit:{result.keyset_id}:1]]"
        self.assertEqual(masked.text, f"연락 {token} today")
        self.assertEqual(masked.runs[1].text, token)
        self.assertTrue(masked.runs[1].bold)
        self.assertEqual(masked.runs[2].text, " today")
        self.assertTrue(masked.runs[2].italic)
        self.assertEqual(masked.runs[2]._r[1].get(qn("xml:space")), "preserve")

        restored = docx.unveil(
            result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
        )
        reopened = Document(BytesIO(restored)).paragraphs[0]
        self.assertEqual(reopened.text, paragraph.text)
        self.assertEqual(reopened.runs[1].text, "user@example.org")
        self.assertTrue(reopened.runs[1].bold)
        self.assertTrue(reopened.runs[2].italic)

    def test_one_keyset_covers_nested_tables_headers_and_footers(self):
        value = "user@example.org"
        cell = self.document.add_table(1, 1).cell(0, 0)
        cell.add_table(1, 1).cell(0, 0).text = value
        section = self.document.sections[0]
        section.header.paragraphs[0].text = value
        section.footer.paragraphs[0].text = "010-0000-0000"
        result = docx.veil(_serialize(self.document), self.store, policy=KR)
        masked = Document(BytesIO(result.data))
        token = f"[[veilkit:{result.keyset_id}:1]]"
        self.assertEqual(masked.tables[0].cell(0, 0).tables[0].cell(0, 0).text, token)
        self.assertEqual(masked.sections[0].header.paragraphs[0].text, token)
        self.assertEqual(
            masked.sections[0].footer.paragraphs[0].text,
            f"[[veilkit:{result.keyset_id}:2]]",
        )
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        reopened = Document(BytesIO(restored))
        self.assertEqual(reopened.tables[0].cell(0, 0).tables[0].cell(0, 0).text, value)
        self.assertEqual(reopened.sections[0].header.paragraphs[0].text, value)
        self.assertEqual(
            reopened.sections[0].footer.paragraphs[0].text, "010-0000-0000"
        )

    def test_visible_hyperlink_labels_are_edited_without_altering_the_target(self):
        paragraph = self.document.add_paragraph()
        target = "https://example.org/contact"
        relation = paragraph.part.relate_to(
            target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True
        )
        link = OxmlElement("w:hyperlink")
        link.set(qn("r:id"), relation)
        for value in ("user", "@example.org"):
            run = OxmlElement("w:r")
            text = OxmlElement("w:t")
            text.text = value
            run.append(text)
            link.append(run)
        paragraph._p.append(link)

        result = docx.veil(_serialize(self.document), self.store)
        masked = Document(BytesIO(result.data)).paragraphs[0].hyperlinks[0]
        self.assertEqual(masked.text, f"[[veilkit:{result.keyset_id}:1]]")
        self.assertEqual(masked.url, target)
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        reopened = Document(BytesIO(restored)).paragraphs[0].hyperlinks[0]
        self.assertEqual(reopened.text, "user@example.org")
        self.assertEqual(reopened.url, target)

    def test_tabs_and_line_breaks_block_cross_run_matches(self):
        paragraph = self.document.add_paragraph()
        paragraph.add_run("user\t")
        paragraph.add_run("@example.org\n")
        paragraph.add_run("second").add_break()
        paragraph.add_run("@example.org")
        result = docx.veil(_serialize(self.document), self.store)
        self.assertEqual(
            Document(BytesIO(result.data)).paragraphs[0].text, paragraph.text
        )

    def test_nonbreaking_hyphens_are_detected_inside_phone_numbers(self):
        paragraph = self.document.add_paragraph()
        label = paragraph.add_run("follow")
        label._r.append(OxmlElement("w:noBreakHyphen"))
        label.add_text("up ")
        first = paragraph.add_run("010")
        first.bold = True
        first._r.append(OxmlElement("w:noBreakHyphen"))
        middle = paragraph.add_run("0000")
        middle._r.append(OxmlElement("w:noBreakHyphen"))
        paragraph.add_run("0000")

        result = docx.veil(_serialize(self.document), self.store, policy=KR)
        masked = Document(BytesIO(result.data)).paragraphs[0]
        token = f"[[veilkit:{result.keyset_id}:1]]"
        self.assertEqual(masked.text, f"follow-up {token}")
        self.assertEqual(masked.runs[1].text, token)
        self.assertEqual(len(list(masked._p.iter(qn("w:noBreakHyphen")))), 1)

        data = docx.unveil(
            result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
        )
        restored = Document(BytesIO(data)).paragraphs[0]
        self.assertEqual(restored.text, "follow-up 010-0000-0000")
        self.assertTrue(restored.runs[1].bold)
        self.assertEqual(restored.runs[1].text, "010-0000-0000")
        self.assertEqual(len(list(restored._p.iter(qn("w:noBreakHyphen")))), 1)

    def test_optional_hyphens_join_text_at_zero_width(self):
        def marker_offsets(paragraph):
            offset = 0
            offsets = []
            for node in paragraph._p.iter():
                if node.tag == qn("w:t"):
                    offset += len(node.text or "")
                elif node.tag == qn("w:softHyphen"):
                    offsets.append(offset)
            return offsets

        paragraph = self.document.add_paragraph()
        first = paragraph.add_run("Label [")
        first.bold = True
        first._r.append(OxmlElement("w:softHyphen"))
        first.add_text("hold")
        first._r.append(OxmlElement("w:softHyphen"))
        first.add_text("out")
        second = paragraph.add_run()
        second._r.append(OxmlElement("w:softHyphen"))
        second.add_text("@example.test")
        second._r.append(OxmlElement("w:softHyphen"))
        second.add_text("] public")
        original = "Label [holdout@example.test] public"
        self.assertEqual(paragraph.text, original)

        result = docx.veil(_serialize(self.document), self.store)
        token = f"[[veilkit:{result.keyset_id}:1]]"
        masked = Document(BytesIO(result.data)).paragraphs[0]
        self.assertEqual(masked.text, f"Label [{token}] public")
        self.assertTrue(masked.runs[0].bold)
        self.assertEqual(
            marker_offsets(masked), [len("Label ["), len("Label [") + len(token)]
        )
        restored = docx.unveil(
            result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
        )
        reopened = Document(BytesIO(restored)).paragraphs[0]
        self.assertEqual(reopened.text, original)
        self.assertEqual(
            marker_offsets(reopened), [len("Label ["), original.index("]")]
        )

    def test_rejects_invalid_parts_without_saving_a_keyset(self):
        self.document.add_paragraph("user@example.org")
        source = _serialize(self.document)
        with_dtd = _replace_body_xml(
            source, lambda data: data.replace(b"?>", b"?><!DOCTYPE w:document>", 1)
        )
        no_body = _replace_body_xml(
            source,
            lambda data: data.replace(b"<w:body>", b"<w:invalid>").replace(
                b"</w:body>", b"</w:invalid>"
            ),
        )

        with self.assertRaisesRegex(ValueError, "ZIP"):
            docx.veil(b"not a ZIP", self.store)
        with self.assertRaisesRegex(ValueError, "DTDs"):
            docx.veil(with_dtd, self.store)
        with self.assertRaisesRegex(ValueError, "one body"):
            docx.veil(no_body, self.store)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM keysets").fetchone(), (0,)
            )
