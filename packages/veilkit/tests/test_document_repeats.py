import hashlib
import json
import os
import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from veilkit import PiiMatch, SQLiteKeysetStore

NAME = "정하늘"
SEED = "담당자 정하늘에게 연락하세요."


def context_detector(text):
    if text == SEED:
        yield PiiMatch(4, 7, "PER")


def pinned_detector(manifest):
    import numpy
    import onnxruntime
    from tokenizers import Tokenizer

    raw = manifest.read_bytes()
    if (
        hashlib.sha256(raw).hexdigest()
        != "61b55b92854ab1742bb3770ba47caf073ec20db1e2177020d09e9c809544a2c0"
    ):
        raise ValueError("Unexpected NER manifest")
    config = json.loads(raw)
    for file, key in (
        ("model.onnx", "model_sha256"),
        ("tokenizer.json", "tokenizer_sha256"),
    ):
        with manifest.with_name(file).open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != config[key]:
                raise ValueError("Unexpected NER artifact")
    session = onnxruntime.InferenceSession(
        str(manifest.with_name("model.onnx")), providers=["CPUExecutionProvider"]
    )
    tokenizer = Tokenizer.from_file(str(manifest.with_name("tokenizer.json")))

    def detect(text):
        encoding = tokenizer.encode(text)
        (scores,) = session.run(
            None,
            {
                "input_ids": numpy.array([encoding.ids], dtype="int64"),
                "attention_mask": numpy.array([encoding.attention_mask], dtype="int64"),
            },
        )
        spans = []
        for label, (start, end) in zip(scores[0].argmax(-1), encoding.offsets, strict=True):
            tag = config["labels"][label]
            if end > start and tag == "B-PER":
                spans.append([start, end])
            elif tag == "I-PER" and spans and spans[-1][1] == start:
                spans[-1][1] = end
        return [PiiMatch(start, end, "PER") for start, end in spans]

    return detect


class MatcherTests(unittest.TestCase):
    def test_boundaries_normalized_offsets_and_collisions(self):
        from veilkit import KnownValueMatcher

        matcher = KnownValueMatcher(["하늘", "Ann", "Q", "서", "AB"])
        for text in ("Annual", "Joanna", "Ann_1", "QA", "서류", "ABCD"):
            self.assertEqual(matcher.spans(text), (), text)
        for text, original in (
            ("작성 하\u200b늘님에게", "하\u200b늘"),
            ("(ＡＮＮ)", "ＡＮＮ"),
        ):
            ((start, end),) = matcher.spans(text)
            self.assertEqual(text[start:end], original)
            self.assertEqual(matcher.residues(text), ((start, end),))
        self.assertEqual(KnownValueMatcher(["정김수"]).spans("정김숙"), ())
        self.assertEqual(KnownValueMatcher(["정하늘f"]).spans("정하늘ﬃ"), ())
        for spaced in ("John  Smith", "John\nSmith", "John\u00a0Smith"):
            self.assertEqual(KnownValueMatcher(["John Smith"]).spans(spaced), ((0, len(spaced)),))
        short = KnownValueMatcher(["김수", "이사", "Li"])
        for text in ("김수현", "이사회", "김숙", "Linden"):
            self.assertEqual(short.spans(text), (), text)
        for text in ("김수님께서", "이사가", "Li 2024"):
            self.assertEqual(short.residues(text), ((0, 2),), text)
        for text in ("김수현", "이사회"):
            self.assertEqual(short.residues(text), ((0, 2),))
        for text in ("부이사", "박김수님"):
            self.assertEqual(short.spans(text), ())
            self.assertEqual(short.residues(text), ((1, 3),))
        # The complete Korean value may coincide with a common noun.
        self.assertEqual(matcher.spans("하늘이 맑다"), ((0, 2),))

    def test_normalization_choices_and_numeric_boundaries(self):
        from unicodedata import normalize

        from veilkit import KnownValueMatcher, ValueNormalization

        matcher = KnownValueMatcher(
            ["하늘", "Anna", "123", "AB"],
            normalization=ValueNormalization(ignored_characters="|"),
        )
        for value in ("An|na", normalize("NFD", "하늘"), "１|２３"):
            with self.subTest(value=value):
                self.assertEqual(matcher.spans(value), ((0, len(value)),))
        for value in ("Zanna", "1234", "1.123", "123e2", "Annabelle"):
            self.assertEqual(matcher.residues(value), ())
        self.assertEqual(matcher.spans("작성 AB"), ((3, 5),))
        self.assertEqual(matcher.residues("작성 AB"), ((3, 5),))


@unittest.skipUnless(
    all(find_spec(dep) for dep in ("docx", "openpyxl", "lxml")),
    "Install Office adapter extras",
)
class OfficeRepeatTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteKeysetStore(
            Path(self.enterContext(TemporaryDirectory())) / "store", plaintext=True
        )

    def exercise(self, detector, mode="key"):
        from docx import Document
        from openpyxl import Workbook, load_workbook
        from openpyxl.comments import Comment
        from test_hwpx import _make_hwpx, _section
        from veilkit import docx, hwpx, xlsx

        rows = ("결재 정하늘", SEED, "작성 정\u200b하늘")
        document = Document()
        for text in rows:
            document.add_paragraph(text)
        document.sections[0].header.paragraphs[0].text = "작성 정하늘"
        document.sections[0].footer.paragraphs[0].text = NAME
        document.core_properties.subject = NAME
        document.add_comment(document.paragraphs[0].runs, NAME, author=NAME)
        word = BytesIO()
        document.save(word)
        sheet = Workbook()
        for text in rows:
            sheet.active.append([text])
        sheet.active["A3"].comment = Comment(NAME, NAME)
        sheet.properties.subject = NAME
        sheet.active.oddHeader.center.text = "작성 " + NAME
        sheet.active.evenFooter.left.text = "A & B"
        sheet.active.firstFooter.right.text = "결재 " + NAME
        excel = BytesIO()
        sheet.save(excel)
        han = _make_hwpx(
            _section(
                "".join(f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>" for text in rows)
            ),
            **{"Preview/PrvText.txt": NAME},
        )
        for adapter, data in (
            (docx, word.getvalue()),
            (hwpx, han),
            (xlsx, excel.getvalue()),
        ):
            with self.subTest(adapter=adapter.__name__, mode=mode):
                result = adapter.veil(data, self.store, detector=detector, token_mode=mode)
                with ZipFile(BytesIO(result.data)) as archive:
                    from lxml import etree

                    for path in archive.namelist():
                        if path.endswith((".xml", ".hpf")):
                            root = etree.fromstring(archive.read(path))
                            visible = " ".join(root.itertext()) + str(root.xpath("//@*"))
                            self.assertNotIn(NAME, visible.replace("\u200b", ""), path)
                    self.assertNotIn("Preview/PrvText.txt", archive.namelist())
                restored = adapter.unveil(
                    result.data, result.keyset_id, self.store, token_mode=mode
                )
                if adapter is docx:
                    back = Document(BytesIO(restored))
                    self.assertEqual([p.text for p in back.paragraphs], list(rows))
                    self.assertEqual(back.comments.get(0).text, NAME)
                    self.assertEqual(back.core_properties.subject, NAME)
                elif adapter is xlsx:
                    back = load_workbook(BytesIO(restored))
                    self.assertEqual([row[0] for row in back.active.values], list(rows))
                    self.assertEqual(back.active["A3"].comment.text, NAME)
                    self.assertEqual(back.properties.subject, NAME)
                    self.assertEqual(back.active.oddHeader.center.text, "작성 " + NAME)
                    self.assertEqual(back.active.firstFooter.right.text, "결재 " + NAME)
                    self.assertEqual(back.active.evenFooter.left.text, "A & B")
                else:
                    with ZipFile(BytesIO(restored)) as archive:
                        for text in rows:
                            self.assertIn(text.encode(), archive.read("Contents/section0.xml"))

    def test_residual_copy_is_rejected_before_keyset_commit(self):
        from docx import Document
        from veilkit import docx
        from veilkit.documents import _office_values

        source = Document()
        source.add_paragraph(SEED)
        source.core_properties.subject = "정\u200b하늘"
        buf = BytesIO()
        source.save(buf)
        visit = _office_values.visit

        def missed_write(data, kind, edit, **kwargs):
            return visit(data, kind, edit, **kwargs) if "check_reference" in kwargs else data

        with (
            patch.object(_office_values, "visit", missed_write),
            patch.object(self.store, "_save") as save,
        ):
            with self.assertRaisesRegex(ValueError, "residual original"):
                docx.veil(buf.getvalue(), self.store, detector=context_detector)
            save.assert_not_called()

    def test_word_footnote_split_runs_and_partial_detector_overlap(self):
        from docx import Document
        from docx.opc.constants import RELATIONSHIP_TYPE
        from docx.opc.packuri import PackURI
        from docx.opc.part import Part
        from lxml import etree
        from veilkit import docx

        doc = Document()
        doc.add_paragraph(SEED)
        doc.add_paragraph("결재 정하늘")
        doc.add_paragraph("회의에서 규정하고 결정하였다")
        ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        footnote = (
            f'<w:footnotes xmlns:w="{ns}"><w:footnote w:id="1"><w:p>'
            "<w:r><w:t>작성 정</w:t></w:r><w:r><w:t>하늘</w:t></w:r>"
            "</w:p></w:footnote></w:footnotes>"
        )
        part = Part(
            PackURI("/word/footnotes.xml"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
            footnote.encode(),
            doc.part.package,
        )
        doc.part.relate_to(part, RELATIONSHIP_TYPE.FOOTNOTES)
        source = BytesIO()
        doc.save(source)

        def partial_detector(text):
            yield from context_detector(text)
            if text.startswith("결재"):
                yield PiiMatch(3, 5, "PER")

        result = docx.veil(source.getvalue(), self.store, detector=partial_detector)
        masked = Document(BytesIO(result.data))
        token = masked.paragraphs[0].text.removeprefix("담당자 ").removesuffix("에게 연락하세요.")
        self.assertEqual(masked.paragraphs[1].text, "결재 " + token)
        self.assertEqual(masked.paragraphs[2].text, "회의에서 규정하고 결정하였다")
        self.assertNotIn("정하", self.store._load(result.keyset_id).values())
        for data, expected in (
            (result.data, token),
            (docx.unveil(result.data, result.keyset_id, self.store), NAME),
        ):
            with ZipFile(BytesIO(data)) as archive:
                root = etree.fromstring(archive.read("word/footnotes.xml"))
                self.assertEqual("".join(root.itertext()), "작성 " + expected)

    @unittest.skipUnless(find_spec("veilkit_native_xlsx"), "native XLSX wheel required")
    def test_shared_string_on_unselected_sheet(self):
        from openpyxl import Workbook, load_workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.append([SEED])
        book.create_sheet("Second").append(["결재 " + NAME])
        buf = BytesIO()
        book.save(buf)
        result = xlsx.veil(
            buf.getvalue(),
            self.store,
            engine="umya",
            sheet="Sheet",
            header_rows=0,
            detector=context_detector,
        )
        with ZipFile(BytesIO(result.data)) as archive:
            self.assertNotIn(NAME.encode(), archive.read("xl/sharedStrings.xml"))
        restored = xlsx.unveil(result.data, result.keyset_id, self.store, engine="umya")
        self.assertEqual(load_workbook(BytesIO(restored))["Second"]["A1"].value, "결재 " + NAME)

    def test_all_adapters(self):
        for mode in ("key", "length"):
            self.exercise(context_detector, mode)

    @unittest.skipUnless(
        os.getenv("VEILKIT_NER_MANIFEST")
        and all(find_spec(p) for p in ("numpy", "onnxruntime", "tokenizers")),
        "local pinned CPU NER fixture, numpy, onnxruntime and tokenizers required",
    )
    def test_pinned_cpu_ner(self):
        detector = pinned_detector(Path(os.environ["VEILKIT_NER_MANIFEST"]))
        self.assertEqual(detector(SEED), [PiiMatch(4, 7, "PER")])
        self.exercise(detector)
