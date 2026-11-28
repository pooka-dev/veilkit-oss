"""Regression coverage for the optional engines and their public APIs."""

import csv as std_csv
import unittest
from codecs import BOM_UTF8
from importlib.util import find_spec
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import (
    DictionaryMatcher,
    SQLiteKeysetStore,
    csv,
    detect_pii,
    markdown,
    pseudonymize,
    restore,
)


class OptionalTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.store = SQLiteKeysetStore(Path(directory) / "keys.sqlite3", plaintext=True)


@unittest.skipUnless(find_spec("ahocorasick"), "Install veilkit[dictionary]")
class DictionaryTests(OptionalTests):
    def test_exact_unicode_overlap_and_rules_restore(self):
        source = "김예시이름 / user@example.org / PUBLIC"
        matcher = DictionaryMatcher(["김예시", "예시이름", "ample.org", "public"])
        spans = [
            (source[match.start : match.end], match.kind)
            for match in detect_pii(source, dictionary=matcher)
        ]
        self.assertEqual(
            spans, [("김예시이름", "DICTIONARY"), ("user@example.org", "EMAIL")]
        )
        masked = pseudonymize(source, self.store, dictionary=matcher)
        self.assertNotIn("김예시", masked.text)
        self.assertIn("PUBLIC", masked.text)
        self.assertEqual(restore(masked.text, masked.keyset_id, self.store), source)

    def test_dictionary_overlap_joins_two_rule_spans_with_rule_priority(self):
        source = "user@example.org 010-0000-7319"
        matcher = DictionaryMatcher(["org 010"])
        spans = detect_pii(source, dictionary=matcher)
        self.assertEqual(
            [(match.start, match.end, match.kind) for match in spans],
            [(0, len(source), "EMAIL")],
        )


@unittest.skipUnless(
    find_spec("veilkit_native_formats"), "Install the optional native-format wheel"
)
class NativeFormatTests(OptionalTests):
    def test_csv_scopes_quoted_utf8_fields_and_keeps_the_header(self):
        source = (
            BOM_UTF8
            + 'a@example.org,note\r\n"김 user@example.org","one,\r\ntwo"\r\n'.encode()
        )
        masked = csv.pseudonymize(source, self.store, columns=(1, 1))
        records = list(std_csv.reader(StringIO(masked.data.decode("utf-8-sig"))))
        self.assertEqual(records[0], ["a@example.org", "note"])
        self.assertEqual(records[1][1], "one,\r\ntwo")
        self.assertNotIn(b"user@example.org", masked.data)
        restored = csv.restore(masked.data, masked.keyset_id, self.store)
        self.assertTrue(restored.startswith(BOM_UTF8))
        self.assertEqual(
            list(std_csv.reader(StringIO(restored.decode("utf-8-sig")))),
            list(std_csv.reader(StringIO(source.decode("utf-8-sig")))),
        )
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            csv.pseudonymize(b"one,two\none", self.store)
        for malformed in (b'one,two\n"a@example.org"suffix,public\n', b'"unterminated'):
            with (
                self.subTest(malformed=malformed),
                self.assertRaisesRegex(ValueError, "quoting|Unclosed CSV field"),
            ):
                csv.pseudonymize(malformed, self.store)

    def test_markdown_roundtrip_keeps_code_and_link_markup(self):
        source = "## 메일 user@example.org\r\n\r\n**support@example.org**\r\n\r\n`code@example.org` [link](mailto:link@example.org)\r\n".encode()
        output = markdown.pseudonymize(source, self.store)
        self.assertNotIn(b"user@example.org", output.data)
        self.assertNotIn(b"support@example.org", output.data)
        self.assertIn(
            b"`code@example.org` [link](mailto:link@example.org)", output.data
        )
        self.assertEqual(
            markdown.restore(output.data, output.keyset_id, self.store), source
        )

    def test_csv_distinguishes_a_file_bom_from_a_literal_leading_bom(self):
        rows = "\ufeffheader,email\r\npublic,user@example.org\r\n"
        for encoded in (
            BOM_UTF8 + rows.encode(),
            b'"' + BOM_UTF8 + b'header",email\r\npublic,user@example.org\r\n',
        ):
            with self.subTest(transport_bom=encoded.startswith(BOM_UTF8)):
                output = csv.pseudonymize(encoded, self.store)
                restored = csv.restore(output.data, output.keyset_id, self.store)
                self.assertEqual(
                    restored.startswith(BOM_UTF8), encoded.startswith(BOM_UTF8)
                )
                self.assertEqual(
                    list(std_csv.reader(StringIO(restored.decode("utf-8-sig")))),
                    [["\ufeffheader", "email"], ["public", "user@example.org"]],
                )

    def test_csv_rejects_inputs_whose_restored_records_would_exceed_the_limit(self):
        near_limit = b"x" * (16 * 1024 * 1024 - 1) + b"\n"
        with self.assertRaisesRegex(ValueError, "16 MiB output limit"):
            csv.pseudonymize(near_limit, self.store, header=False, mode="all")

    def test_markdown_tight_list_masks_literal_text(self):
        source = b"- user@example.org\n- `code@example.org`\n"
        output = markdown.pseudonymize(source, self.store)
        self.assertNotIn(b"user@example.org", output.data)
        self.assertIn(b"`code@example.org`", output.data)
        self.assertEqual(
            markdown.restore(output.data, output.keyset_id, self.store), source
        )

    def test_markdown_inline_emphasis_stays_delimited_in_mid_word(self):
        source = b"prefix*user@example.org*suffix\n"
        output = markdown.pseudonymize(source, self.store)
        self.assertEqual(
            output.data, f"prefix*veilkit-{output.keyset_id}-1-token*suffix\n".encode()
        )
        self.assertEqual(
            markdown.restore(output.data, output.keyset_id, self.store), source
        )

    @unittest.skipUnless(find_spec("PIL"), "Install veilkit[image]")
    def test_native_png_matches_the_rotated_alpha_and_padding_oracle(self):
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
        from veilkit import image

        source = Image.new("RGBA", (12, 8), (10, 61, 244, 130))
        source.putpixel((1, 1), (110, 130, 150, 255))
        exif = source.getexif()
        exif[274] = 6
        info = PngInfo()
        info.add_text("Author", "metadata@example.org")
        data = BytesIO()
        source.save(data, "PNG", exif=exif, pnginfo=info)
        regions = [image.Region(1, 2, 6, 3)]
        native = image.redact(data.getvalue(), regions, padding=1, pixel_engine="rust")
        expected = image.redact(data.getvalue(), regions, padding=1)
        with (
            Image.open(BytesIO(native)) as output,
            Image.open(BytesIO(expected)) as reference,
        ):
            self.assertEqual(output.size, (8, 12))
            self.assertEqual(output.tobytes(), reference.tobytes())
            self.assertEqual(output.info, {})
        with self.assertRaisesRegex(ValueError, "requires explicit"):
            image.redact(data.getvalue(), pixel_engine="rust")
        animation = BytesIO()
        source.save(
            animation,
            "PNG",
            save_all=True,
            append_images=[Image.new("RGBA", source.size, "red")],
        )
        with self.assertRaisesRegex(ValueError, "single-frame"):
            image.redact(animation.getvalue(), regions, pixel_engine="rust")

    @unittest.skipUnless(find_spec("PIL"), "Install veilkit[image]")
    def test_native_png_rejects_ambiguous_orientation_and_non_rgb_inputs(self):
        from struct import pack

        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
        from veilkit import image

        pixels = Image.new("RGB", (8, 6), "white")
        pixels.putpixel((1, 2), (255, 0, 0))
        regions = [image.Region(6, 2, 7, 3)]
        xmp = PngInfo()
        xmp.add_itxt("XML:com.adobe.xmp", '<rdf:Description tiff:Orientation="2"/>')
        source = BytesIO()
        pixels.save(source, "PNG", pnginfo=xmp)
        with self.assertRaisesRegex(ValueError, "orientation metadata"):
            image.redact(source.getvalue(), regions, padding=0, pixel_engine="rust")

        for entries in (
            (pack(">HHIHxx", 274, 3, 1, 1), pack(">HHIHxx", 274, 3, 1, 2)),
            (pack(">HHII", 274, 4, 1, 2),),
            (pack(">HHII", 256, 4, 2, 4000), pack(">HHIHxx", 274, 3, 1, 2)),
        ):
            tiff = b"MM\x00*\x00\x00\x00\x08" + pack(">H", len(entries))
            source = BytesIO()
            pixels.save(source, "PNG", exif=tiff + b"".join(entries) + b"\x00" * 4)
            with self.assertRaisesRegex(ValueError, "orientation metadata"):
                image.redact(source.getvalue(), regions, padding=0, pixel_engine="rust")

        grayscale = BytesIO()
        Image.new("I;16", (8, 6), 1024).save(grayscale, "PNG")
        with self.assertRaisesRegex(ValueError, "8-bit RGB or RGBA"):
            image.redact(grayscale.getvalue(), regions, padding=0, pixel_engine="rust")


@unittest.skipUnless(
    find_spec("office_oxide") and find_spec("docx"), "Install veilkit[docx-oxide]"
)
class OfficeOxideTests(OptionalTests):
    def test_split_runs_restore_with_the_first_style(self):
        from docx import Document
        from veilkit import docx

        document = Document()
        paragraph = document.add_paragraph("Mail ")
        paragraph.add_run("user@").bold = True
        paragraph.add_run("example.org")
        output = BytesIO()
        document.save(output)
        masked = docx.pseudonymize(output.getvalue(), self.store, engine="office-oxide")
        masked_doc = Document(BytesIO(masked.data))
        self.assertNotIn("user@example.org", masked_doc.paragraphs[0].text)
        self.assertTrue(masked_doc.paragraphs[0].runs[1].bold)
        restored = docx.restore(
            masked.data, masked.keyset_id, self.store, engine="office-oxide"
        )
        self.assertEqual(
            Document(BytesIO(restored)).paragraphs[0].text, "Mail user@example.org"
        )

    def test_overlapping_literal_values_remain_distinct(self):
        from docx import Document
        from veilkit import docx

        document = Document()
        expected = ["a@example.org", "aa@example.org"]
        for address in expected:
            document.add_paragraph(address)
        buffer = BytesIO()
        document.save(buffer)
        masked = docx.pseudonymize(buffer.getvalue(), self.store, engine="office-oxide")
        restored = docx.restore(
            masked.data, masked.keyset_id, self.store, engine="office-oxide"
        )
        self.assertEqual(
            [line.text for line in Document(BytesIO(restored)).paragraphs], expected
        )


@unittest.skipUnless(
    all(find_spec(name) for name in ("pdf_oxide", "pikepdf", "pymupdf", "reportlab")),
    "Install veilkit[pdf-oxide] and development PDF fixtures",
)
class PDFOxideTests(OptionalTests):
    def test_rejects_a_token_clipped_by_the_page_edge(self):
        from reportlab.pdfgen.canvas import Canvas
        from veilkit import pdf

        source = BytesIO()
        canvas = Canvas(source, pageCompression=0)
        canvas.drawString(450, 650, "demo@example.org")
        canvas.save()
        with self.assertRaisesRegex(ValueError, "visible page"):
            pdf.pseudonymize(source.getvalue(), self.store, engine="oxide")

    def test_rejects_a_token_obscured_by_page_graphics(self):
        from reportlab.pdfgen.canvas import Canvas
        from veilkit import pdf

        source = BytesIO()
        canvas = Canvas(source, pagesize=(595, 842), pageCompression=0)
        canvas.rect(205, 630, 300, 45, stroke=0, fill=1)
        canvas.drawString(80, 650, "demo@example.org")
        canvas.save()
        with self.assertRaisesRegex(ValueError, "overlaps page graphics"):
            pdf.pseudonymize(source.getvalue(), self.store, engine="oxide")

        long_source = BytesIO()
        canvas = Canvas(long_source, pagesize=(1000, 850), pageCompression=0)
        canvas.drawString(30, 600, "d" * 60 + "@example.org")
        canvas.rect(400, 598, 30, 15, stroke=0, fill=1)
        canvas.save()
        with self.assertRaisesRegex(ValueError, "overlaps page graphics"):
            pdf.pseudonymize(long_source.getvalue(), self.store, engine="oxide")

    def test_rejects_scaled_pages_and_bounds_stream_expansion(self):
        from zlib import compress

        import pikepdf
        from reportlab.pdfgen.canvas import Canvas
        from veilkit import pdf

        source = BytesIO()
        canvas = Canvas(source, pageCompression=0)
        canvas.drawString(80, 650, "user@example.org")
        canvas.save()
        modified = BytesIO()
        with pikepdf.open(source) as original:
            original.pages[0].obj.UserUnit = 2
            original.save(modified)
        with self.assertRaisesRegex(ValueError, "standard PDF page unit"):
            pdf.pseudonymize(modified.getvalue(), self.store, engine="oxide")

        expanded = BytesIO()
        with pikepdf.open(source) as original:
            page = original.pages[0]
            page.Contents.write(
                compress(b" " * (8 * 1024 * 1024 + 1)),
                filter=pikepdf.Name.FlateDecode,
            )
            original.save(expanded)
        with self.assertRaisesRegex(ValueError, "Decoded PDF content exceeds"):
            pdf.pseudonymize(expanded.getvalue(), self.store, engine="oxide")

    def test_digital_projection_removes_linked_streams_and_keeps_text_visible(self):
        import pikepdf
        import pymupdf
        from reportlab.pdfgen.canvas import Canvas
        from veilkit import pdf

        source = BytesIO()
        canvas = Canvas(source, pageCompression=0)
        canvas.drawString(80, 650, "Contact demo@example.org")
        canvas.setFillColorRGB(0, 0, 1)
        canvas.rect(30, 40, 30, 30, stroke=0, fill=1)
        canvas.linkURL("https://annotation.example.org", (20, 20, 43, 43))
        canvas.save()
        with pikepdf.open(source) as original:
            original.attachments["sample.txt"] = b"private preview"
            original.Root.AF = pikepdf.Array([original.attachments["sample.txt"].obj])
            attached = BytesIO()
            original.save(attached)
        masked = pdf.pseudonymize(attached.getvalue(), self.store, engine="oxide")
        with pikepdf.open(BytesIO(masked.data)) as output:
            self.assertFalse(output.attachments)
            self.assertNotIn("/AF", output.Root)
            self.assertNotIn("/Annots", output.pages[0].obj)
            for obj in output.objects:
                if isinstance(obj, pikepdf.Stream):
                    self.assertNotIn(b"demo@example.org", obj.read_bytes())
                    self.assertNotIn(b"private preview", obj.read_bytes())
        with pymupdf.open(stream=masked.data) as output:
            page = output[0]
            self.assertIn("[[veilkit:", page.get_text())
            line = page.get_pixmap(
                clip=pymupdf.Rect(
                    80, page.rect.height - 662, 224, page.rect.height - 644
                )
            )
            self.assertGreater(line.samples.count(255), len(line.samples) * 0.55)
            self.assertLess(line.samples.count(255), len(line.samples))
            self.assertEqual(
                page.get_pixmap().pixel(45, int(page.rect.height - 55)), (0, 0, 255)
            )
        restored = pdf.restore(
            masked.data, masked.keyset_id, self.store, engine="oxide"
        )
        with pymupdf.open(stream=restored) as output:
            self.assertEqual(output[0].get_text().strip(), "Contact demo@example.org")

    def test_tagged_pdf_is_rejected_before_keyset_commit(self):
        import pikepdf
        from reportlab.pdfgen.canvas import Canvas
        from veilkit import pdf

        source = BytesIO()
        canvas = Canvas(source, pageCompression=0)
        canvas.drawString(80, 650, "user@example.org")
        canvas.save()
        tagged = BytesIO()
        with pikepdf.open(source) as original:
            page = original.pages[0]
            stream = page.obj.Contents.read_bytes()
            page.obj.Contents = original.make_stream(
                b"/Span << /ActualText (example) >> BDC\n" + stream + b"\nEMC"
            )
            original.save(tagged)
        with self.assertRaisesRegex(ValueError, "unsupported page instructions"):
            pdf.pseudonymize(tagged.getvalue(), self.store, engine="oxide")
