import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    import pymupdf
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen.canvas import Canvas
except ImportError as error:
    raise unittest.SkipTest("Install veilkit[pdf]") from error

from veilkit import SQLiteKeysetStore, pdf

_SCAN_PII = "scan-secret@example.org"
_SCAN_BOX = pymupdf.Rect(25, 36, 185, 58)


def _scan(*, text_layer: bool, pages: int = 1) -> bytes:
    with pymupdf.open() as image:
        base = image.new_page(width=240, height=110)
        base.insert_text((30, 50), _SCAN_PII)
        base.draw_rect((205, 67, 225, 86), color=(0, 0, 1), fill=(0, 0, 1))
        pixels = base.get_pixmap(matrix=pymupdf.Matrix(2, 2))
    with pymupdf.open() as doc:
        image_xref = 0
        for _ in range(pages):
            page = doc.new_page(width=240, height=110)
            if not image_xref:
                image_xref = page.insert_image(page.rect, pixmap=pixels)
            else:
                page.insert_image(page.rect, xref=image_xref)
            if text_layer:
                page.insert_text((30, 50), _SCAN_PII, render_mode=3)
        return doc.tobytes(deflate=True)


def _rasters(data: bytes) -> set[bytes]:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return {
            sha256(doc.xref_stream(xref)).digest()
            for xref in range(1, doc.xref_length())
            if doc.xref_get_key(xref, "Subtype") == ("name", "/Image")
        }


def make_pdf(*pages: str, font: str = "Helvetica") -> bytes:
    output = BytesIO()
    canvas = Canvas(output)
    canvas.setAuthor("metadata@example.org")
    for page in pages:
        canvas.setFont(font, 11)
        canvas.drawString(36, 740, page)
        canvas.linkURL("https://example.org/private", (36, 700, 120, 720))
        canvas.showPage()
    canvas.save()
    return output.getvalue()


class PdfTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)

    def test_rebuilt_pdf_round_trip_omits_source_metadata_and_annotations(self):
        line = "Public label " * 20 + "demo@example.org"
        source = make_pdf(line, "Call 010-0000-0000")
        result = pdf.pseudonymize(source, self.store)
        redacted = PdfReader(BytesIO(result.data))
        self.assertEqual(len(redacted.pages), 2)
        self.assertIn(
            f"[[veilkit:{result.keyset_id}:1]]", redacted.pages[0].extract_text()
        )
        self.assertNotIn("demo@example.org", redacted.pages[0].extract_text())
        self.assertNotIn("010-0000-0000", redacted.pages[1].extract_text())
        self.assertNotIn("metadata@example.org", str(redacted.metadata))
        self.assertTrue(all("/Annots" not in page for page in redacted.pages))
        restored = pdf.restore(
            result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
        )
        self.assertEqual(
            [
                page.extract_text().strip()
                for page in PdfReader(BytesIO(restored)).pages
            ],
            [line, "Call 010-0000-0000"],
        )

    def test_rejects_blank_and_encrypted_pdfs(self):
        with self.assertRaisesRegex(ValueError, "no extractable text"):
            pdf.pseudonymize(make_pdf(""), self.store)
        reader = PdfReader(BytesIO(make_pdf("demo@example.org")))
        writer = PdfWriter()
        writer.append_pages_from_reader(reader)
        writer.encrypt("synthetic")
        output = BytesIO()
        writer.write(output)
        with self.assertRaisesRegex(ValueError, "Encrypted"):
            pdf.pseudonymize(output.getvalue(), self.store)

    def test_unicode_requires_font_coverage(self):
        font = "HYSMyeongJo-Medium"
        pdfmetrics.registerFont(UnicodeCIDFont(font))
        source = make_pdf("연락처 demo@example.org", font=font)
        with self.assertRaisesRegex(ValueError, "TrueType"):
            pdf.pseudonymize(source, self.store)

    def test_rejects_non_bmp_text_that_cannot_be_extracted_after_rewrite(self):
        writer = PdfWriter(clone_from=BytesIO(make_pdf("X demo@example.org")))
        font = writer.pages[0]["/Resources"]["/Font"]["/F1"]
        cmap = DecodedStreamObject()
        cmap.set_data(b"1 beginbfchar\n<58> <D83CDD30>\nendbfchar\n")
        font[NameObject("/ToUnicode")] = writer._add_object(cmap)
        output = BytesIO()
        writer.write(output)
        source = output.getvalue()
        self.assertIn(chr(0x1F130), PdfReader(BytesIO(source)).pages[0].extract_text())
        with self.assertRaisesRegex(ValueError, "BMP"):
            pdf.pseudonymize(source, self.store)

    def test_scrub_removes_catalog_page_and_attachment_streams(self):
        with pymupdf.open(stream=make_pdf("demo@example.org")) as doc:
            secret = doc.get_new_xref()
            doc.update_object(secret, "<< /Type /EmbeddedFile >>")
            doc.update_stream(secret, b"only-in-the-associated-file")
            spec = doc.get_new_xref()
            doc.update_object(
                spec, f"<< /Type /Filespec /F (source.txt) /EF << /F {secret} 0 R >> >>"
            )
            for owner in (doc.pdf_catalog(), doc[0].xref):
                doc.xref_set_key(owner, "AF", f"[{spec} 0 R]")
            doc.embfile_add("extra.txt", b"only-in-the-embedded-file")
            source = doc.tobytes()
            self.assertEqual(doc.xref_stream(secret), b"only-in-the-associated-file")
        result = pdf.pseudonymize(source, self.store)
        with pymupdf.open(stream=result.data) as doc:
            self.assertEqual(doc.embfile_names(), [])
            for xref in range(1, doc.xref_length()):
                self.assertEqual(doc.xref_get_key(xref, "AF")[0], "null")
                if doc.xref_is_stream(xref):
                    self.assertNotIn(b"only-in-the-", doc.xref_stream(xref))

    def test_mixed_spans_and_actual_text_leave_no_original_streams(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((20, 50), "BIG ", fontsize=20)
            page.insert_text((63, 51), "mixed@example.org", fontsize=5)
            page.insert_text((20, 100), "Display text")
            xref = page.get_contents()[-1]
            data = doc.xref_stream(xref)
            doc.update_stream(
                xref,
                b"/Span << /ActualText (tagged@example.org) >> BDC\n" + data + b"\nEMC",
            )
            source = doc.tobytes()
            self.assertIn("tagged@example.org", page.get_text())
        result = pdf.pseudonymize(source, self.store)
        with pymupdf.open(stream=result.data) as doc:
            protected = doc[0].get_text()
            self.assertEqual(protected.count("[[veilkit:"), 2)
            self.assertNotIn("mixed@example.org", protected)
            self.assertNotIn("tagged@example.org", protected)
            self.assertNotIn(b"/ActualText", doc[0].read_contents())
        restored = pdf.restore(result.data, result.keyset_id, self.store)
        with pymupdf.open(stream=restored) as doc:
            self.assertIn("mixed@example.org", doc[0].get_text())
            self.assertIn("tagged@example.org", doc[0].get_text())

    def test_preserves_supported_punctuation_and_text_from_a_form(self):
        with (
            pymupdf.open(stream=make_pdf("Public € “quote”")) as form,
            pymupdf.open() as doc,
        ):
            page = doc.new_page(width=form[0].rect.width, height=form[0].rect.height)
            page.show_pdf_page(page.rect, form, 0)
            page = doc.new_page()
            page.insert_text((40, 80), "private@example.org")
            source = doc.tobytes()
        result = pdf.pseudonymize(source, self.store)
        restored = pdf.restore(result.data, result.keyset_id, self.store)
        with pymupdf.open(stream=restored) as doc:
            self.assertEqual(
                [page.get_text().strip() for page in doc],
                ["Public € “quote”", "private@example.org"],
            )

    def test_rotated_digital_and_scan_pages_keep_reversible_tokens(self):
        for raster in (False, True):
            with self.subTest(raster=raster), pymupdf.open() as doc:
                for rotation in (90, 270):
                    if raster:
                        with pymupdf.open(stream=_scan(text_layer=True)) as source:
                            source[0].set_rotation(rotation)
                            doc.insert_pdf(source)
                    else:
                        page = doc.new_page(width=240, height=110)
                        point = pymupdf.Point(44, 51)
                        page.insert_text(
                            point, "a@b.co", morph=(point, pymupdf.Matrix(0.4, 1))
                        )
                        page.set_rotation(rotation)
                data = doc.tobytes()
                result = pdf.pseudonymize(
                    data, self.store, trust_scan_text_layer=raster
                )
                restored = pdf.restore(result.data, result.keyset_id, self.store)
                with pymupdf.open(stream=restored) as recovered:
                    self.assertEqual([page.rotation for page in recovered], [90, 270])
                    original = _SCAN_PII if raster else "a@b.co"
                    self.assertEqual(
                        [page.get_text().strip() for page in recovered], [original] * 2
                    )

    def test_scan_with_hidden_ocr_text_replaces_shared_raster_and_restores_text(self):
        source = _scan(text_layer=True, pages=2)
        self.assertEqual(len(_rasters(source)), 1)
        with self.assertRaisesRegex(ValueError, "Unverified"):
            pdf.pseudonymize(source, self.store)
        result = pdf.pseudonymize(source, self.store, trust_scan_text_layer=True)
        self.assertTrue(_rasters(source).isdisjoint(_rasters(result.data)))
        token = f"[[veilkit:{result.keyset_id}:1]]"
        with pymupdf.open(stream=result.data) as doc:
            self.assertEqual([page.get_text().strip() for page in doc], [token] * 2)
        restored = pdf.restore(result.data, result.keyset_id, self.store)
        self.assertTrue(_rasters(source).isdisjoint(_rasters(restored)))
        with pymupdf.open(stream=restored) as doc:
            self.assertEqual([page.get_text().strip() for page in doc], [_SCAN_PII] * 2)

    def test_scan_without_ocr_requires_regions_and_paints_pixels(self):
        source = _scan(text_layer=False)
        with self.assertRaisesRegex(ValueError, "Supply regions"):
            pdf.pseudonymize(source, self.store)
        with pymupdf.open(stream=source) as doc:
            doc[0].insert_text((30, 26), "Digital heading")
            mixed = doc.tobytes()
        with self.assertRaisesRegex(ValueError, "Unverified"):
            pdf.pseudonymize(mixed, self.store, trust_scan_text_layer=True)

        region = pdf.Region(0, *_SCAN_BOX)
        result = pdf.redact(source, [region])
        self.assertTrue(_rasters(source).isdisjoint(_rasters(result)))
        with pymupdf.open(stream=result) as doc:
            pixmap = doc[0].get_pixmap()
            self.assertTrue(
                all(
                    pixmap.pixel(x, y) == (255, 255, 255)
                    for y in range(36, 58)
                    for x in range(25, 185)
                )
            )
            self.assertEqual(pixmap.pixel(210, 75), (0, 0, 255))

    def test_scan_ink_overhang_is_removed_from_embedded_pixels(self):
        pii = "j@example.org"
        with pymupdf.open() as doc:
            page = doc.new_page(width=700, height=240)
            page.insert_text((65, 150), pii, fontsize=80, fontname="tibi")
            original = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
        with pymupdf.open() as doc:
            page = doc.new_page(width=700, height=240)
            page.insert_image(page.rect, pixmap=original)
            page.insert_text(
                (65, 150), pii, fontsize=80, fontname="tibi", render_mode=3
            )
            source = doc.tobytes(deflate=True)
        result = pdf.pseudonymize(source, self.store, trust_scan_text_layer=True)
        with pymupdf.open(stream=result.data) as doc:
            (image,) = doc[0].get_images()
            self.assertEqual(set(pymupdf.Pixmap(doc, image[0]).samples), {255})
