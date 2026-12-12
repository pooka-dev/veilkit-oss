import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    from PIL import Image, ImageChops
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        FloatObject,
        NameObject,
        NumberObject,
    )
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas
    from veilkit.documents import pdf
except ModuleNotFoundError as error:
    if error.name not in {"PIL", "pypdf", "reportlab", "pypdfium2"}:
        raise
    raise unittest.SkipTest("Install veilkit[pdf] and the dev group") from error

from veilkit import (
    Policy,
    KeysetNotFoundError,
    LocalKeysetSession,
    SQLiteKeysetStore,
    ocr,
)

_EMAIL = "person@example.org"
_ATTACHMENT = b"private-attachment@example.org"


def _document(*kinds: str, size=(300, 180)) -> bytes:
    output = BytesIO()
    canvas = Canvas(output, pagesize=size, invariant=1)
    canvas.setAuthor("private-metadata@example.org")
    for kind in kinds:
        if kind in ("text", "hybrid", "vector", "duplicate", "marked"):
            if kind == "marked":
                canvas.addLiteral("/Span << /ActualText (Public) >> BDC")
            canvas.drawString(30, 110, "Contact: " + _EMAIL)
            if kind == "duplicate":
                canvas.drawString(30, 110, "Contact: " + _EMAIL)
            if kind == "marked":
                canvas.addLiteral("EMC")
            canvas.linkURL("https://example.org/private", (24, 100, 180, 120))
        if kind in ("image", "hybrid"):
            image = Image.new("RGB", (200, 24), (255, 80, 20))
            canvas.drawImage(ImageReader(image), 30, 65, 200, 24)
        if kind == "vector":
            canvas.rect(30, 65, 200, 24, stroke=0, fill=1)
        canvas.showPage()
    canvas.save()
    return output.getvalue()


def _rewrite(data: bytes, edit) -> bytes:
    writer = PdfWriter(clone_from=BytesIO(data))
    edit(writer)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _type3_pdf() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(300, 200)

    def dictionary(**items):
        return DictionaryObject(
            {NameObject("/" + key): value for key, value in items.items()}
        )

    def stream(data):
        obj = DecodedStreamObject()
        obj.set_data(data)
        return writer._add_object(obj)

    glyph = stream(b"600 0 0 0 500 200 d1\n0 0 500 1000 re f\n")
    font = dictionary(
        Type=NameObject("/Font"),
        Subtype=NameObject("/Type3"),
        FontBBox=ArrayObject(map(NumberObject, (0, 0, 500, 1000))),
        FontMatrix=ArrayObject(map(FloatObject, (0.001, 0, 0, 0.001, 0, 0))),
        CharProcs=dictionary(X=glyph),
        Encoding=dictionary(
            Differences=ArrayObject([NumberObject(88), NameObject("/X")])
        ),
        FirstChar=NumberObject(88),
        LastChar=NumberObject(88),
        Widths=ArrayObject([NumberObject(600)]),
        Resources=dictionary(),
        ToUnicode=stream(
            b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
            b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            b"/CMapName /Fixture def /CMapType 2 def\n"
            b"1 begincodespacerange <00> <FF> endcodespacerange\n"
            b"1 beginbfchar <58> <0058> endbfchar\n"
            b"endcmap CMapName currentdict /CMap defineresource pop end end"
        ),
    )
    page[NameObject("/Resources")] = dictionary(
        Font=dictionary(F1=writer._add_object(font))
    )
    page[NameObject("/Contents")] = stream(b"1 0 0 rg BT /F1 40 Tf 40 60 Td (X) Tj ET")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class PdfTests(unittest.TestCase):
    def test_ocr_pixel_edges_round_trip_on_fractional_pdf_pages(self):
        source = _document("blank", size=(99.38, 60))

        def recognize(_):
            return [ocr.Word(_EMAIL, (17, 12, 18, 13), 0)]

        for options, expected in (
            ({"padding": 0}, (17, 12, 18, 13)),
            ({"padding": 2}, (15, 10, 20, 15)),
            ({}, (13, 8, 22, 17)),
        ):
            with self.subTest(options=options):
                (match,) = pdf.preview_ocr(source, recognizer=recognize, **options)
                output = pdf.redact(source, regions=[match.region])
                with (
                    PdfReader(BytesIO(output)).pages[0].images[0].image as pixels,
                    Image.new("RGB", pixels.size, "white") as white,
                ):
                    masked_bounds = ImageChops.difference(pixels, white).getbbox()
                self.assertEqual(masked_bounds, expected)

    def test_ocr_coordinates_follow_the_displayed_page_and_can_be_redacted(self):
        def layout(document):
            page = document.pages[1]
            page.cropbox.lower_left = (10.5, 10.5)
            page.cropbox.upper_right = (290.5, 169.5)
            page.rotate(90)

        source = _rewrite(_document("blank", "image"), layout)

        def recognize(png):
            with Image.open(BytesIO(png)) as page:
                white = Image.new("RGB", page.size, "white")
                bounds = ImageChops.difference(page.convert("RGB"), white).getbbox()
                self.assertIsNotNone(bounds)
            return [ocr.Word(_EMAIL, bounds, 0, 0.85)]

        matches = pdf.preview_ocr(source, pages=[1], recognizer=recognize)
        self.assertEqual(len(matches), 1)
        self.assertEqual((matches[0].kind, matches[0].region.page), ("EMAIL", 1))
        redacted = pdf.redact(source, regions=[matches[0].region])
        pages = PdfReader(BytesIO(redacted)).pages
        self.assertEqual(len(pages), 2)
        colors = pages[1].images[0].image.convert("RGB").getcolors()
        self.assertEqual({color for _, color in colors}, {(0, 0, 0), (255, 255, 255)})
        with self.assertRaisesRegex(ValueError, "distinct"):
            pdf.preview_ocr(source, pages=[1, 1], recognizer=recognize)

    def test_redaction_discards_original_text_annotations_metadata_and_attachments(
        self,
    ):
        original = _rewrite(
            _document("text"),
            lambda doc: doc.add_attachment("private.txt", _ATTACHMENT),
        )
        protected = pdf.redact(original)
        result = PdfReader(BytesIO(protected))
        self.assertEqual(len(result.pages), 1)
        self.assertEqual(result.pages[0].extract_text(), "")
        self.assertEqual(len(result.pages[0].images), 1)
        self.assertNotIn("/Annots", result.pages[0])
        self.assertFalse(result.attachments)
        self.assertNotIn(_ATTACHMENT, protected)
        self.assertNotIn(_EMAIL.encode(), protected)
        self.assertNotIn("private-metadata", str(result.metadata))

    def test_classifies_mixed_pages_and_rejects_automatic_scan_and_hybrid_redaction(
        self,
    ):
        self.assertEqual(
            pdf.page_kinds(_document("text", "blank", "image")),
            ("text", "no-text", "no-text"),
        )
        for source in ("blank", "image", "hybrid", "vector"):
            with (
                self.subTest(source=source),
                self.assertRaisesRegex(ValueError, "Supply explicit regions"),
            ):
                pdf.redact(_document(source))

    def test_manual_regions_use_top_left_display_coordinates_and_overwrite_pixels(self):
        data = _document("image")
        covered = pdf.redact(data, regions=[pdf.Region(0, 40, 100, 60, 110)])
        bitmap = PdfReader(BytesIO(covered)).pages[0].images[0].image.convert("RGB")
        self.assertEqual(bitmap.getpixel((100, 208)), (0, 0, 0))
        self.assertEqual(bitmap.getpixel((66, 208)), (255, 80, 20))
        self.assertEqual(bitmap.getpixel((100, 40)), (255, 255, 255))

    def test_automatic_mode_rejects_deduplicated_or_marked_content_and_type3_glyphs(
        self,
    ):
        for source, error in (
            (_document("duplicate"), "unmapped text objects"),
            (_document("marked"), "marked content"),
            (_type3_pdf(), "Unsupported PDF font program"),
        ):
            with self.subTest(error=error):
                self.assertEqual(pdf.page_kinds(source), ("text",))
                with self.assertRaisesRegex(ValueError, error):
                    pdf.redact(source)

    def test_invalid_and_encrypted_files_and_bounds_fail(self):
        with self.assertRaises(ValueError):
            pdf.redact(b"%PDF-invalid")
        encrypted = _rewrite(_document("text"), lambda doc: doc.encrypt("synthetic"))
        with self.assertRaisesRegex(ValueError, "[Ee]ncrypted"):
            pdf.page_kinds(encrypted)
        with self.assertRaisesRegex(ValueError, "raster pixel limit"):
            pdf.redact(_document("text", size=(4000, 4000)))
        for regions in (
            [],
            [pdf.Region(2, 0, 0, 1, 1)],
            [pdf.Region(0, 0, 0, 310, 1)],
            [pdf.Region(0, 0, 0, 10**1000, 1)],
        ):
            with self.subTest(regions=regions), self.assertRaises(ValueError):
                pdf.redact(_document("text"), regions=regions)
        # 0.4 allows combining explicit regions with automatic detection (PD-07).
        mixed = pdf.redact(
            _document("text", "image"),
            regions=[pdf.Region(1, 40, 100, 60, 110)],
            policy=Policy(),
        )
        self.assertNotIn(_EMAIL.encode(), mixed)

    def test_keyset_restores_exactly_and_is_bound_to_the_masked_pdf(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "keysets.sqlite3"
        store = SQLiteKeysetStore(path, plaintext=True)
        source = _document("text")
        result = pdf.veil(source, store)
        self.assertEqual(pdf.unveil(result.data, result.keyset_id, store), source)
        with self.assertRaises(KeysetNotFoundError):
            pdf.unveil(result.data + b"\n", result.keyset_id, store)
        with (
            LocalKeysetSession() as session,
            session.task() as task,
            self.assertRaises(PermissionError),
        ):
            pdf.veil(source, task.writer)
