"""Wave 3 tests: length/redact, SurfaceReport, PPTX parity, XLSX type-preserving, vector PDF, image styles."""

from __future__ import annotations

import datetime as dt
import unittest
import warnings
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from veilkit import (
    Allowlist,
    GlossaryMatcher,
    Policy,
    SQLiteKeysetStore,
    SurfaceReport,
    TokenProfile,
    VeilSession,
    csv,
    docx,
    hwpx,
    markdown,
    pptx,
    redact,
    unveil,
    veil,
    xlsx,
)
from veilkit._type_preserving import DateShiftConfig, DateShifter, NumericBijection

try:
    from openpyxl import Workbook, load_workbook
except ModuleNotFoundError:
    Workbook = None
    load_workbook = None

try:
    from PIL import Image, ImageChops
except ModuleNotFoundError:
    Image = None
    ImageChops = None

try:
    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas
    from veilkit import image as veilkit_image
    from veilkit.documents import pdf
except ModuleNotFoundError:
    PdfReader = None
    PdfWriter = None
    Canvas = None
    veilkit_image = None
    pdf = None


def _build_minimal_docx(body_xml: str, *, extra_rels: str = "") -> bytes:
    out = BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<w:body>{body_xml}</w:body></w:document>",
        )
        if extra_rels:
            zf.writestr("word/_rels/document.xml.rels", extra_rels)
    return out.getvalue()


def _build_two_slide_pptx(
    slide1_text: str,
    slide2_text: str,
    *,
    extra_slide1_xml: str = "",
    external_link: str | None = None,
) -> bytes:
    P = "http://schemas.openxmlformats.org/presentationml/2006/main"
    A = "http://schemas.openxmlformats.org/drawingml/2006/main"
    R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
    CT = "http://schemas.openxmlformats.org/package/2006/content-types"
    EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
    TYPE = "application/vnd.openxmlformats-officedocument.presentationml."
    M = "http://schemas.openxmlformats.org/officeDocument/2006/math"

    def make_slide(text: str, extra: str = "") -> str:
        return (
            f'<p:sld xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}" xmlns:m="{M}">'
            f"<p:cSld><p:spTree>"
            f"<p:sp><p:txBody><a:bodyPr/><a:lstStyle/>"
            f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p>"
            f"</p:txBody></p:sp>{extra}</p:spTree></p:cSld></p:sld>"
        )

    overrides = "".join(
        f'<Override PartName="/{k}" ContentType="{v}"/>'
        for k, v in {
            "ppt/presentation.xml": TYPE + "presentation.main+xml",
            "ppt/slides/slide1.xml": TYPE + "slide+xml",
            "ppt/slides/slide2.xml": TYPE + "slide+xml",
            "docProps/app.xml": "application/vnd.openxmlformats-officedocument.extended-properties+xml",
        }.items()
    )
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{CT}">{overrides}</Types>',
        "_rels/.rels": (
            f'<Relationships xmlns="{RELS}">'
            f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="ppt/presentation.xml"/>'
            f'<Relationship Id="rId2" Type="{R}/extended-properties" Target="docProps/app.xml"/>'
            "</Relationships>"
        ),
        "ppt/presentation.xml": (
            f'<p:presentation xmlns:p="{P}" xmlns:r="{R}">'
            f'<p:sldIdLst><p:sldId id="256" r:id="rId1"/><p:sldId id="257" r:id="rId2"/></p:sldIdLst>'
            "</p:presentation>"
        ),
        "ppt/_rels/presentation.xml.rels": (
            f'<Relationships xmlns="{RELS}">'
            f'<Relationship Id="rId1" Type="{R}/slide" Target="slides/slide1.xml"/>'
            f'<Relationship Id="rId2" Type="{R}/slide" Target="slides/slide2.xml"/>'
            "</Relationships>"
        ),
        "ppt/slides/slide1.xml": make_slide(slide1_text, extra_slide1_xml),
        "ppt/slides/slide2.xml": make_slide(slide2_text),
        "docProps/app.xml": f'<Properties xmlns="{EP}"><TitlesOfParts>Deck</TitlesOfParts></Properties>',
    }
    if external_link is not None:
        parts["ppt/slides/_rels/slide1.xml.rels"] = (
            f'<Relationships xmlns="{RELS}">'
            f'<Relationship Id="rId9" Type="{R}/hyperlink" Target="{external_link}" TargetMode="External"/>'
            "</Relationships>"
        )
    out = BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(k, v)
    return out.getvalue()


class LengthAndRedactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = SQLiteKeysetStore(
            Path(self.tmpdir.name) / "keys.sqlite3", plaintext=True
        )

    def test_text_length_preserve_newlines_and_visual_width_round_trip(self) -> None:
        src = "홍길동\nabc"
        # Default preserve_newlines=True, width="codepoint"
        m1 = veil(src, self.store, mode="all", token_mode="length")
        self.assertEqual(m1.text, "XXX\nXXX")
        self.assertEqual(unveil(m1.text, m1.keyset_id, self.store, token_mode="length"), src)

        # Visual width uses fullwidth Ｘ for East Asian Wide chars
        m2 = veil(src, self.store, mode="all", token_mode="length", width="visual")
        self.assertEqual(m2.text, "ＸＸＸ\nXXX")
        self.assertEqual(unveil(m2.text, m2.keyset_id, self.store, token_mode="length"), src)

        # preserve_newlines=False replaces newlines too
        m3 = veil(
            src,
            self.store,
            mode="all",
            token_mode="length",
            preserve_newlines=False,
            width="visual",
        )
        self.assertEqual(m3.text, "ＸＸＸXXXX")
        self.assertEqual(unveil(m3.text, m3.keyset_id, self.store, token_mode="length"), src)

    def test_text_one_way_redact_styles_without_store(self) -> None:
        src = "Email alice@example.org or bob@example.org"
        r_len = redact(src)
        self.assertEqual(
            r_len, f"Email {'X' * len('alice@example.org')} or {'X' * len('bob@example.org')}"
        )
        r_label = redact(src, style="label")
        self.assertEqual(r_label, "Email [EMAIL] or [EMAIL]")
        r_custom = redact(src, style="label", label="<MASKED>")
        self.assertEqual(r_custom, "Email <MASKED> or <MASKED>")
        with self.assertRaises(ValueError):
            redact(src, style="length", label="BAD")

    def test_csv_and_markdown_one_way_redact(self) -> None:
        csv_in = b"name,email\nAlice,alice@example.org\n"
        csv_out = csv.redact(csv_in, style="label")
        self.assertIn(b"[EMAIL]", csv_out)
        self.assertNotIn(b"alice@example.org", csv_out)

        md_in = b"Contact alice@example.org\n\n```\nalice@example.org\n```\n"
        md_out = markdown.redact(md_in, style="label")
        self.assertIn(b"Contact [EMAIL]", md_out)
        # Default markdown leaves fenced code block untouched
        self.assertIn(b"```\nalice@example.org\n```", md_out)

    def test_office_pass2_self_collision_prevented_in_length_and_redact(self) -> None:
        # Both "XXXX" and "abcd" are glossary targets; masking "abcd" -> "XXXX"
        # must NOT collide with Pass 2/3 verification for original "XXXX"!
        glossary = GlossaryMatcher({"CODE": ["XXXX", "abcd"]})
        body = (
            "<w:p><w:r><w:t>First XXXX and second abcd</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Repeat abcd again</w:t></w:r></w:p>"
        )
        link_rels = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            'Target="https://example.org/item/abcd" TargetMode="External"/>'
            "</Relationships>"
        )
        doc_bytes = _build_minimal_docx(body, extra_rels=link_rels)

        # Length mode with keyset store
        veiled = docx.veil(
            doc_bytes, self.store, detector=glossary, token_mode="length"
        )
        self.assertIsInstance(veiled.surface_report, SurfaceReport)
        self.assertIn("body", veiled.surface_report.covered)
        with ZipFile(BytesIO(veiled.data)) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertNotIn("\ue000", doc_xml)
            self.assertNotIn("\ue000", rels_xml)
            self.assertNotIn("abcd", doc_xml)
            self.assertNotIn("abcd", rels_xml)
            self.assertIn("First XXXX and second XXXX", doc_xml)
            self.assertIn("https://example.org/item/XXXX", rels_xml)
        self.assertEqual(
            docx.unveil(veiled.data, veiled.keyset_id, self.store, token_mode="length"),
            doc_bytes,
        )

        # One-way redact with label style (colliding with literal "[CODE]")
        glossary2 = GlossaryMatcher({"CODE": ["[CODE]", "abcd"]})
        body2 = "<w:p><w:r><w:t>Literal [CODE] and secret abcd</w:t></w:r></w:p>"
        redacted = docx.redact(
            _build_minimal_docx(body2), detector=glossary2, style="label"
        )
        with ZipFile(BytesIO(redacted)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8")
            self.assertNotIn("\ue000", xml)
            self.assertNotIn("abcd", xml)
            self.assertIn("Literal [CODE] and secret [CODE]", xml)

    def test_hwpx_redact_and_surface_report(self) -> None:
        from test_hwpx import _make_hwpx, _section

        src = _make_hwpx(
            _section("<hp:p><hp:run><hp:t>Contact alice@example.org</hp:t></hp:run></hp:p>")
        )
        veiled = hwpx.veil(src, self.store)
        self.assertIsInstance(veiled.surface_report, SurfaceReport)
        self.assertIn("Preview/", veiled.surface_report.stripped)
        self.assertIn("sections", veiled.surface_report.covered)
        red = hwpx.redact(src, style="label")
        with ZipFile(BytesIO(red)) as zf:
            self.assertNotIn("Preview/PrvText.txt", zf.namelist())
            sec = zf.read("Contents/section0.xml").decode("utf-8")
            self.assertIn("[EMAIL]", sec)
            self.assertNotIn("alice@example.org", sec)


class PptxParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = SQLiteKeysetStore(
            Path(self.tmpdir.name) / "keys.sqlite3", plaintext=True
        )

    def test_pptx_preview_slides_mode_all_length_semantic_and_redact(self) -> None:
        deck = _build_two_slide_pptx(
            "Contact alice@example.org ref 12345",
            "Contact bob@example.org ref 67890",
            external_link="https://example.org/user/alice@example.org",
        )
        # preview with slides=[1] and numbers=True
        hits = pptx.preview(deck, slides=[1], numbers=True)
        self.assertEqual([h.kind for h in hits], ["EMAIL", "NUMBER"])

        # veil slides=[1] with semantic token mode + link masking + SurfaceReport
        veiled = pptx.veil(
            deck,
            self.store,
            slides=[1],
            token_mode="semantic",
            token_profile=TokenProfile.semantic(prefix="SLIDE"),
        )
        self.assertIsNotNone(veiled.surface_report)
        self.assertIn("unselected_slides", veiled.surface_report.omitted)
        self.assertIn("TitlesOfParts", veiled.surface_report.stripped)
        with ZipFile(BytesIO(veiled.data)) as zf:
            s1 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
            s2 = zf.read("ppt/slides/slide2.xml").decode("utf-8")
            rels = zf.read("ppt/slides/_rels/slide1.xml.rels").decode("utf-8")
            self.assertNotIn("alice@example.org", s1)
            self.assertNotIn("alice@example.org", rels)
            self.assertIn("SLIDE_", s1)
            self.assertIn("bob@example.org", s2)
        restored = pptx.unveil(veiled.data, veiled.keyset_id, self.store, token_mode="semantic")
        with ZipFile(BytesIO(restored)) as zf:
            self.assertIn("alice@example.org", zf.read("ppt/slides/slide1.xml").decode("utf-8"))
            self.assertIn(
                "alice@example.org",
                zf.read("ppt/slides/_rels/slide1.xml.rels").decode("utf-8"),
            )

        # mode="all" + token_mode="length"
        full = pptx.veil(deck, self.store, mode="all", token_mode="length")
        with ZipFile(BytesIO(full.data)) as zf:
            self.assertNotIn("alice@example.org", zf.read("ppt/slides/slide1.xml").decode("utf-8"))
        self.assertEqual(
            pptx.unveil(full.data, full.keyset_id, self.store, token_mode="length"),
            deck,
        )

        # one-way redact
        red = pptx.redact(deck, style="label")
        with ZipFile(BytesIO(red)) as zf:
            s1 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
            self.assertIn("[EMAIL]", s1)
            self.assertNotIn("alice@example.org", s1)

    def test_pptx_on_unsupported_error_vs_report(self) -> None:
        chart_xml = (
            '<p:graphicFrame><a:graphic>'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"/>'
            "</a:graphic></p:graphicFrame>"
        )
        math_xml = "<m:oMath><m:r><m:t>x+1</m:t></m:r></m:oMath>"
        deck = _build_two_slide_pptx(
            "Contact alice@example.org",
            "Public text",
            extra_slide1_xml=chart_xml + math_xml,
        )
        with self.assertRaises(ValueError):
            pptx.veil(deck, self.store)
        with self.assertRaises(ValueError):
            pptx.preview(deck)

        res = pptx.veil(deck, self.store, on_unsupported="report")
        self.assertIsNotNone(res.surface_report)
        self.assertIn("charts", res.surface_report.unsupported)
        self.assertIn("math", res.surface_report.unsupported)
        restored = pptx.unveil(
            res.data, res.keyset_id, self.store, on_unsupported="report"
        )
        with ZipFile(BytesIO(restored)) as zf:
            self.assertIn("alice@example.org", zf.read("ppt/slides/slide1.xml").decode("utf-8"))


class TypePreservingXlsxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = SQLiteKeysetStore(
            Path(self.tmpdir.name) / "keys.sqlite3", plaintext=True
        )

    def test_numeric_bijection_and_date_shifter_invariants(self) -> None:
        bij = NumericBijection()
        samples = [0, 1, -1, 42, -98765, 0.0, 12.34, -0.567, 1e305, 1e-8]
        seen = set()
        for value in samples:
            fake = bij.mask(value)
            self.assertIs(type(fake), type(value))
            if value > 0:
                self.assertGreater(fake, 0)
            elif value < 0:
                self.assertLess(fake, 0)
            self.assertNotEqual(fake, value)
            self.assertEqual(bij.mask(value), fake)
            self.assertEqual(bij.restore(fake), value)
            key = (type(fake).__name__, fake)
            self.assertNotIn(key, seen)
            seen.add(key)

        for bad in (True, False, float("nan"), float("inf"), float("-inf")):
            with self.assertRaises((TypeError, ValueError)):
                bij.mask(bad)

        shifter = DateShifter(DateShiftConfig(days=45, clock_seconds=3600, time_seconds=1200))
        d = dt.date(2026, 3, 15)
        self.assertEqual(shifter.mask_date(d), dt.date(2026, 4, 29))
        t = dt.time(10, 30, 0)
        self.assertEqual(shifter.mask_time(t), dt.time(10, 50, 0))

    @unittest.skipIf(Workbook is None, "openpyxl not installed")
    def test_xlsx_preserve_type_keeps_formulas_and_round_trips(self) -> None:
        wb = Workbook()
        ws = wb.active
        ws.title = "Financials"
        ws.append(["Contact", "Amount", "Rate", "StartDate", "UpdatedAt", "Cutoff"])
        ws.append(
            [
                "alice@example.org",
                150000,
                12.75,
                dt.date(2026, 3, 15),
                dt.datetime(2026, 3, 15, 14, 30, 0),
                dt.time(9, 15, 0),
            ]
        )
        ws.append(
            [
                "bob@example.org",
                -25000,
                0.25,
                dt.date(2026, 4, 1),
                dt.datetime(2026, 4, 1, 0, 0, 0),
                dt.time(18, 45, 0),
            ]
        )
        ws.append(["Total", "=SUM(B2:B3)", None, None, None, None])
        buf = BytesIO()
        wb.save(buf)
        src = buf.getvalue()

        veiled = xlsx.veil(
            src,
            self.store,
            numeric_mode="preserve_type",
            date_mode="preserve_type",
        )
        self.assertIsNotNone(veiled.surface_report)
        self.assertIn("formulas", veiled.surface_report.unsupported)

        # Verify masked workbook keeps types, shifts dates/numbers, and keeps formula live
        wb_m = load_workbook(BytesIO(veiled.data), data_only=False)
        ws_m = wb_m["Financials"]
        self.assertNotIn("alice@example.org", str(ws_m["A2"].value))
        self.assertEqual(ws_m["B2"].data_type, "n")
        self.assertIs(type(ws_m["B2"].value), int)
        self.assertGreater(ws_m["B2"].value, 0)
        self.assertNotEqual(ws_m["B2"].value, 150000)
        self.assertEqual(ws_m["B3"].data_type, "n")
        self.assertLess(ws_m["B3"].value, 0)
        self.assertEqual(ws_m["C2"].data_type, "n")
        self.assertIsInstance(ws_m["C2"].value, float)
        self.assertEqual(ws_m["B4"].data_type, "f")
        self.assertEqual(ws_m["B4"].value, "=SUM(B2:B3)")
        self.assertNotEqual(ws_m["D2"].value, dt.datetime(2026, 3, 15, 0, 0))
        self.assertNotEqual(ws_m["E2"].value, dt.datetime(2026, 3, 15, 14, 30, 0))
        self.assertNotEqual(ws_m["F2"].value, dt.time(9, 15, 0))
        wb_m.close()

        # Round-trip restoration
        restored = xlsx.unveil(veiled.data, veiled.keyset_id, self.store)
        wb_r = load_workbook(BytesIO(restored), data_only=False)
        ws_r = wb_r["Financials"]
        self.assertEqual(ws_r["A2"].value, "alice@example.org")
        self.assertEqual(ws_r["A3"].value, "bob@example.org")
        self.assertEqual(ws_r["B2"].value, 150000)
        self.assertEqual(ws_r["B3"].value, -25000)
        self.assertAlmostEqual(ws_r["C2"].value, 12.75)
        self.assertAlmostEqual(ws_r["C3"].value, 0.25)
        self.assertEqual(ws_r["B4"].value, "=SUM(B2:B3)")
        self.assertEqual(ws_r["E2"].value, dt.datetime(2026, 3, 15, 14, 30, 0))
        self.assertEqual(ws_r["F2"].value, dt.time(9, 15, 0))
        wb_r.close()

        # Tampered numeric cell fails closed on unveil
        wb_t = load_workbook(BytesIO(veiled.data), data_only=False)
        wb_t["Financials"]["B2"].value = 999999999
        tampered = BytesIO()
        wb_t.save(tampered)
        wb_t.close()
        with self.assertRaisesRegex(ValueError, "does not match keyset"):
            xlsx.unveil(tampered.getvalue(), veiled.keyset_id, self.store)

        # Shared VeilSession rejected for preserve_type
        session = VeilSession(self.store)
        with self.assertRaisesRegex(ValueError, "VeilSession"):
            xlsx.veil(src, session, numeric_mode="preserve_type")

        # One-way redact works with preserve_type
        red = xlsx.redact(src, numeric_mode="preserve_type", date_mode="preserve_type", style="label")
        wb_red = load_workbook(BytesIO(red), data_only=False)
        self.assertEqual(wb_red["Financials"]["A2"].value, "[EMAIL]")
        self.assertEqual(wb_red["Financials"]["B4"].value, "=SUM(B2:B3)")
        wb_red.close()


@unittest.skipIf(pdf is None or Canvas is None, "Install veilkit[pdf] and dev group")
class VectorPdfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = SQLiteKeysetStore(
            Path(self.tmpdir.name) / "keys.sqlite3", plaintext=True
        )

    def _make_pdf(
        self,
        pages: list[str],
        *,
        with_attachment: bool = False,
        with_bookmark: bool = False,
        rotated_page: int | None = None,
    ) -> bytes:
        buf = BytesIO()
        c = Canvas(buf, pagesize=(320, 180), invariant=1)
        c.setAuthor("secret-author@example.org")
        c.setTitle("Confidential Title")
        for idx, kind in enumerate(pages):
            if with_bookmark and idx == 0:
                c.bookmarkPage("p0")
                c.addOutlineEntry("Secret Bookmark", "p0", level=0)
            if kind == "text":
                if rotated_page == idx:
                    c.saveState()
                    c.translate(100, 90)
                    c.rotate(30)
                    c.drawString(0, 0, "Rotated alice@example.org end")
                    c.restoreState()
                else:
                    c.drawString(24, 110, "Contact: alice@example.org ref 110 end")
                    c.linkURL("https://example.org/alice@example.org", (20, 100, 200, 125))
            elif kind == "image":
                img = Image.new("RGB", (180, 24), (240, 100, 40))
                c.drawImage(ImageReader(img), 30, 65, 180, 24)
            c.showPage()
        c.save()
        raw_bytes = buf.getvalue()
        if with_attachment:
            writer = PdfWriter(clone_from=BytesIO(raw_bytes))
            writer.add_attachment("secret.txt", b"alice@example.org")
            out = BytesIO()
            writer.write(out)
            raw_bytes = out.getvalue()
        return raw_bytes

    def test_vector_pdf_six_invariants_and_searchable_text(self) -> None:
        src = self._make_pdf(["text"], with_attachment=True, with_bookmark=True)
        out = pdf.redact(src, output_mode="vector", overlay="label")
        reader = PdfReader(BytesIO(out))
        self.assertEqual(len(reader.pages), 1)
        extracted = reader.pages[0].extract_text()
        # Invariant #1: public text preserved & replacement searchable
        self.assertIn("Contact:", extracted)
        self.assertIn("[EMAIL]", extracted)
        self.assertIn("end", extracted)
        self.assertEqual(len(reader.pages[0].images), 0)
        # Invariant #2 & #3: no residual raw bytes, metadata, annots, outlines, attachments
        self.assertNotIn(b"alice@example.org", out)
        self.assertNotIn(b"secret-author", out)
        self.assertNotIn(b"Secret Bookmark", out)
        self.assertEqual(len(reader.pages[0].get("/Annots", [])), 0)
        self.assertNotIn(b"https://example.org", out)
        self.assertFalse(reader.attachments)
        self.assertFalse(reader.outline)

        # Also verify numbers=True with number "110" matching y-coordinate 110 does NOT false-fail
        out_num = pdf.redact(
            src,
            policy=Policy(numbers=True),
            output_mode="vector",
            overlay="label",
        )
        extracted_num = PdfReader(BytesIO(out_num)).pages[0].extract_text()
        self.assertIn("[EMAIL]", extracted_num)
        self.assertIn("[NUMBER]", extracted_num)

        # Raster overlay="length" and overlay="label" render visibly onto raster PDF
        for ov in ("length", "label"):
            with self.subTest(overlay=ov):
                ras = pdf.redact(src, output_mode="raster", overlay=ov)
                self.assertNotIn(b"alice@example.org", ras)
                r_reader = PdfReader(BytesIO(ras))
                self.assertEqual(len(r_reader.pages[0].images), 1)
                self.assertEqual(r_reader.pages[0].extract_text(), "")

    def test_vector_pdf_fallback_and_mixed_auto_manual_regions(self) -> None:
        # Rotated text fails with fallback="error", falls back safely with fallback="raster"
        rot = self._make_pdf(["text"], rotated_page=0)
        with self.assertRaisesRegex(ValueError, "Rotated"):
            pdf.redact(rot, output_mode="vector", fallback="error")
        veiled_rot = pdf.veil(
            rot, self.store, output_mode="vector", fallback="raster", overlay="label"
        )
        self.assertEqual(len(veiled_rot.page_reports), 1)
        self.assertEqual(veiled_rot.page_reports[0].mode, "raster")
        self.assertEqual(veiled_rot.page_reports[0].fallback_reason, "transformed_text")
        self.assertNotIn(b"alice@example.org", veiled_rot.data)
        self.assertEqual(pdf.unveil(veiled_rot.data, veiled_rot.keyset_id, self.store), rot)

        # Mixed multi-page PDF: page 0 searchable vector, page 1 manual raster region
        mixed_src = self._make_pdf(["text", "image"])
        veiled_mix = pdf.veil(
            mixed_src,
            self.store,
            regions=[pdf.Region(1, 30, 80, 120, 120)],
            policy=Policy(),
            output_mode="vector",
            fallback="raster",
        )
        self.assertEqual(
            [(r.page, r.mode, r.fallback_reason) for r in veiled_mix.page_reports],
            [(0, "vector", None), (1, "raster", "manual_region")],
        )
        reader = PdfReader(BytesIO(veiled_mix.data))
        self.assertIn("Contact:", reader.pages[0].extract_text())
        self.assertEqual(len(reader.pages[0].images), 0)
        self.assertEqual(len(reader.pages[1].images), 1)
        self.assertEqual(pdf.unveil(veiled_mix.data, veiled_mix.keyset_id, self.store), mixed_src)

    def test_vector_pdf_veil_restore_mode_tokens_round_trip(self) -> None:
        src = self._make_pdf(["text"])
        veiled = pdf.veil(
            src,
            self.store,
            output_mode="vector",
            restore_mode="tokens",
            token_mode="semantic",
            token_profile=TokenProfile.semantic(prefix="PDF"),
        )
        masked_text = PdfReader(BytesIO(veiled.data)).pages[0].extract_text()
        self.assertIn("PDF_", masked_text)
        self.assertNotIn("alice@example.org", masked_text)
        restored = pdf.unveil(
            veiled.data, veiled.keyset_id, self.store, token_mode="semantic"
        )
        restored_text = PdfReader(BytesIO(restored)).pages[0].extract_text()
        self.assertIn("alice@example.org", restored_text)
        self.assertIn("Contact:", restored_text)

        # Non-ASCII original rejected up front for restore_mode="tokens"
        with self.assertRaisesRegex(ValueError, "ASCII"):
            buf = BytesIO()
            c = Canvas(buf, pagesize=(300, 180))
            c.drawString(20, 100, "Contact alice@example.org")
            c.showPage()
            c.save()
            # Use a custom detector returning a non-ASCII span? Simulate via non-ASCII email?
            # Standard Helvetica PDF only encodes ASCII/Latin-1, e.g. 'café@example.org'
            buf2 = BytesIO()
            c2 = Canvas(buf2, pagesize=(300, 180))
            c2.drawString(20, 100, "Contact caf\u00e9@example.org")
            c2.showPage()
            c2.save()
            pdf.veil(
                buf2.getvalue(),
                self.store,
                output_mode="vector",
                restore_mode="tokens",
                detector=GlossaryMatcher({"EMAIL": ["caf\u00e9@example.org"]}),
            )


@unittest.skipIf(veilkit_image is None or Image is None, "Install veilkit[image]")
class ImageStyleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = SQLiteKeysetStore(
            Path(self.tmpdir.name) / "keys.sqlite3", plaintext=True
        )
        # Build a non-uniform RGB image so blur and mosaic measurably alter pixels
        img = Image.new("RGB", (120, 80), (240, 240, 240))
        for y in range(20, 60):
            for x in range(20, 100):
                color = (220, 20, 20) if ((x // 4 + y // 4) % 2 == 0) else (20, 20, 220)
                img.putpixel((x, y), color)
        buf = BytesIO()
        img.save(buf, "PNG")
        self.png = buf.getvalue()
        self.region = veilkit_image.Region(20, 20, 100, 60)

    def test_all_styles_warning_floors_and_pixel_original_restoration(self) -> None:
        # Reject floors < 12 and bad label combinations
        with self.assertRaises(ValueError):
            veilkit_image.redact(self.png, [self.region], style="blur", blur_radius=8)
        with self.assertRaises(ValueError):
            veilkit_image.redact(self.png, [self.region], style="mosaic", block_size=6)
        with self.assertRaises(ValueError):
            veilkit_image.redact(self.png, [self.region], style="box", label="NOPE")

        for style, kwargs, expect_warn in (
            ("box", {}, False),
            ("labeled_box", {"label": "PII"}, False),
            ("blur", {"blur_radius": 14}, True),
            ("mosaic", {"block_size": 14}, True),
        ):
            for restore_mode in ("pixels", "original"):
                with self.subTest(style=style, restore_mode=restore_mode):
                    with warnings.catch_warnings(record=True) as caught:
                        warnings.simplefilter("always")
                        veiled = veilkit_image.veil(
                            self.png,
                            self.store,
                            regions=[self.region],
                            padding=0,
                            restore_mode=restore_mode,
                            style=style,
                            **kwargs,
                        )
                    if expect_warn:
                        self.assertTrue(
                            any(issubclass(w.category, UserWarning) for w in caught),
                            f"Expected UserWarning for style={style}",
                        )
                    else:
                        self.assertEqual(len(caught), 0)

                    # Pixels inside region changed, pixels outside untouched
                    with (
                        Image.open(BytesIO(self.png)) as orig_im,
                        Image.open(BytesIO(veiled.data)) as mask_im,
                    ):
                        diff = ImageChops.difference(orig_im, mask_im)
                        bbox = diff.getbbox()
                        self.assertIsNotNone(bbox)
                        self.assertGreaterEqual(bbox[0], 20)
                        self.assertGreaterEqual(bbox[1], 20)
                        self.assertLessEqual(bbox[2], 100)
                        self.assertLessEqual(bbox[3], 60)

                    restored = veilkit_image.unveil(
                        veiled.data, veiled.keyset_id, self.store
                    )
                    if restore_mode == "original":
                        self.assertEqual(restored, self.png)
                    else:
                        with (
                            Image.open(BytesIO(self.png)) as orig_im,
                            Image.open(BytesIO(restored)) as rest_im,
                        ):
                            self.assertIsNone(ImageChops.difference(orig_im, rest_im).getbbox())

    def test_labeled_box_unicode_label_and_no_spurious_warning_on_bad_or_empty(self) -> None:
        # Korean label must not crash with UnicodeEncodeError
        out = veilkit_image.redact(
            self.png, [self.region], padding=0, style="labeled_box", label="개인정보"
        )
        self.assertTrue(out.startswith(b"\x89PNG"))

        # No spurious UserWarning on invalid bytes or empty regions
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with self.assertRaises(ValueError):
                veilkit_image.redact(b"not-a-png", [self.region], style="blur")
            veilkit_image.redact(self.png, [], style="blur")
            veilkit_image.redact(self.png, [], style="mosaic")
        self.assertEqual(len(caught), 0)


class Wave3Round1RegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = SQLiteKeysetStore(
            Path(self.tmpdir.name) / "keys.sqlite3", plaintext=True
        )

    def test_office_external_link_ascii_sentinel_with_80_EE_1_and_pass2_label_kind(self) -> None:
        # Must NOT collide with "80", "EE", "1" in external link percent-views,
        # and Pass 2 repeat in redact(style="label") must keep "[EMAIL]".
        glossary = GlossaryMatcher({"CODE": ["80", "EE", "1"]})
        body = (
            "<w:p><w:r><w:t>Vals 80 EE 1 and alice@example.org</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Repeat alice@example.org</w:t></w:r></w:p>"
        )
        link_rels = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            'Target="https://example.org/u/alice@example.org" TargetMode="External"/>'
            "</Relationships>"
        )
        doc = _build_minimal_docx(body, extra_rels=link_rels)
        veiled = docx.veil(doc, self.store, detector=glossary, token_mode="length")
        with ZipFile(BytesIO(veiled.data)) as zf:
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertNotIn("alice@example.org", rels_xml)
            self.assertNotIn("__VKS_", rels_xml)
        self.assertEqual(
            docx.unveil(veiled.data, veiled.keyset_id, self.store, token_mode="length"),
            doc,
        )

        # Pass 2 repeat in link keeps "[EMAIL]" rather than falling back to "[REDACTED]"
        red = docx.redact(doc, detector=glossary, style="label")
        with ZipFile(BytesIO(red)) as zf:
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertIn("%5BEMAIL%5D", rels_xml)
            self.assertNotIn("REDACTED", rels_xml)

    def test_csv_and_markdown_surface_reports(self) -> None:
        c = csv.veil(b"name,email\nAlice,alice@example.org\n", self.store, columns=(2, 2))
        self.assertIsNotNone(c.surface_report)
        self.assertEqual(c.surface_report.covered, ("cells",))
        self.assertIn("header_row", c.surface_report.omitted)
        self.assertIn("unselected_columns", c.surface_report.omitted)

        m = markdown.veil(b"Contact alice@example.org\n", self.store)
        self.assertIsNotNone(m.surface_report)
        self.assertEqual(m.surface_report.covered, ("prose",))
        self.assertIn("code_blocks", m.surface_report.omitted)

    def test_pptx_comments_authors_and_generator_slides_under_replay(self) -> None:
        P = "http://schemas.openxmlformats.org/presentationml/2006/main"
        R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
        CT = "http://schemas.openxmlformats.org/package/2006/content-types"
        TYPE = "application/vnd.openxmlformats-officedocument.presentationml."
        base = _build_two_slide_pptx(
            "Contact alice@example.org", "Public slide 2"
        )
        # Inject ppt/comments/comment1.xml and ppt/commentAuthors.xml into the deck
        buf = BytesIO()
        with ZipFile(BytesIO(base)) as src, ZipFile(buf, "w", ZIP_DEFLATED) as dst:
            for item in src.infolist():
                raw_part = src.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    raw_part = raw_part.replace(
                        b"</Types>",
                        (
                            f'<Override PartName="/ppt/comments/comment1.xml" ContentType="{TYPE}comments+xml"/>'
                            f'<Override PartName="/ppt/commentAuthors.xml" ContentType="{TYPE}commentAuthors+xml"/>'
                            "</Types>"
                        ).encode("utf-8"),
                    )
                dst.writestr(item, raw_part)
            dst.writestr(
                "ppt/slides/_rels/slide1.xml.rels",
                f'<Relationships xmlns="{RELS}">'
                f'<Relationship Id="rId8" Type="{R}/comments" Target="../comments/comment1.xml"/>'
                "</Relationships>",
            )
            dst.writestr(
                "ppt/comments/comment1.xml",
                f'<p:cmLst xmlns:p="{P}"><p:cm authorId="0"><p:text>Note for comment@example.org</p:text></p:cm></p:cmLst>',
            )
            dst.writestr(
                "ppt/commentAuthors.xml",
                f'<p:cmAuthorLst xmlns:p="{P}"><p:cmAuthor id="0" name="author@example.org" initials="AE"/></p:cmAuthorLst>',
            )
        deck = buf.getvalue()

        hits = pptx.preview(deck)
        self.assertEqual(len(hits), 3)

        veiled = pptx.veil(deck, self.store, slides=(i for i in [1]))
        self.assertIn("comments", veiled.surface_report.covered)
        with ZipFile(BytesIO(veiled.data)) as zf:
            cm = zf.read("ppt/comments/comment1.xml").decode("utf-8")
            ca = zf.read("ppt/commentAuthors.xml").decode("utf-8")
            self.assertNotIn("comment@example.org", cm)
            self.assertNotIn("author@example.org", ca)
        restored = pptx.unveil(veiled.data, veiled.keyset_id, self.store)
        with ZipFile(BytesIO(restored)) as zf:
            self.assertIn("comment@example.org", zf.read("ppt/comments/comment1.xml").decode("utf-8"))
            self.assertIn("author@example.org", zf.read("ppt/commentAuthors.xml").decode("utf-8"))

        # Single-use generator slides under Pass 1 replay
        replay_deck = _build_two_slide_pptx("Prefix abcd and full xabcdy", "Slide 2")
        glossary = GlossaryMatcher({"CODE": ["abcd", "xabcdy"]})
        r = pptx.veil(replay_deck, self.store, slides=(i for i in [1]), detector=glossary)
        self.assertNotIn(b"xabcdy", ZipFile(BytesIO(r.data)).read("ppt/slides/slide1.xml"))

    @unittest.skipIf(Workbook is None, "openpyxl not installed")
    def test_xlsx_microseconds_boundaries_1904_tamper_deletion_subnormal_and_ratios(self) -> None:
        # Subnormal float & 10 ratios in [0.0, 0.9]
        bij = NumericBijection()
        sub = bij.mask(5e-324)
        self.assertGreater(sub, 0.0)
        self.assertNotEqual(sub, 5e-324)
        self.assertEqual(bij.restore(sub), 5e-324)
        for tenth in range(10):
            v = tenth / 10.0
            masked_v = bij.mask(v)
            self.assertGreater(masked_v, 0.0)
            self.assertLess(masked_v, 1.0)
            self.assertEqual(bij.restore(masked_v), v)

        # Boundary dates (1900 / 9999) + 1904 epoch
        shifter_neg = DateShifter(DateShiftConfig(days=-200, clock_seconds=100, time_seconds=100))
        self.assertGreaterEqual(shifter_neg.mask_date(dt.date(1900, 3, 1)), dt.date(1900, 1, 2))
        self.assertGreaterEqual(
            shifter_neg.mask_datetime(dt.datetime(1900, 3, 1, 12, 0)).date(), dt.date(1900, 1, 2)
        )
        shifter_pos = DateShifter(DateShiftConfig(days=200, clock_seconds=100, time_seconds=100))
        self.assertLessEqual(shifter_pos.mask_date(dt.date(9999, 12, 1)), dt.date(9999, 12, 31))
        self.assertGreaterEqual(
            shifter_neg.mask_date(dt.date(1904, 2, 1), min_date=dt.date(1904, 1, 2)),
            dt.date(1904, 1, 2),
        )

        # Microsecond datetime without any date/time cells + tiny float + cell deletion tamper check
        wb = Workbook()
        ws = wb.active
        ws.title = "S1"
        ws.append(["Timestamp", "Tiny"])
        ws.append([dt.datetime(2026, 3, 15, 14, 30, 0, 123456), 1e-15])
        buf = BytesIO()
        wb.save(buf)
        src = buf.getvalue()
        orig_loaded_ts = load_workbook(BytesIO(src), data_only=False)["S1"]["A2"].value

        veiled = xlsx.veil(
            src, self.store, numeric_mode="preserve_type", date_mode="preserve_type"
        )
        restored = xlsx.unveil(veiled.data, veiled.keyset_id, self.store)
        wb_r = load_workbook(BytesIO(restored), data_only=False)
        self.assertEqual(wb_r["S1"]["A2"].value, orig_loaded_ts)
        self.assertAlmostEqual(wb_r["S1"]["B2"].value, 1e-15, places=25)
        wb_r.close()

        # Also verify raw sub-millisecond ISO XML datetime (2026-03-15T14:30:00.123456)
        # masks and unveils cleanly without rounding-drift false rejection
        wb_iso = Workbook()
        wb_iso.iso_dates = True
        ws_iso = wb_iso.active
        ws_iso.title = "S1"
        ws_iso.append(["Timestamp"])
        ws_iso.append([dt.datetime(2026, 3, 15, 14, 30, 0, 123000)])
        iso_buf = BytesIO()
        wb_iso.save(iso_buf)
        # Patch sheet1.xml so the input cell genuinely carries .123456 microseconds
        patched_iso = BytesIO()
        with ZipFile(BytesIO(iso_buf.getvalue())) as zsrc, ZipFile(patched_iso, "w", ZIP_DEFLATED) as zdst:
            for item in zsrc.infolist():
                raw_part = zsrc.read(item.filename)
                if item.filename == "xl/worksheets/sheet1.xml":
                    raw_part = raw_part.replace(b".123<", b".123456<")
                zdst.writestr(item, raw_part)
        veiled_iso = xlsx.veil(patched_iso.getvalue(), self.store, date_mode="preserve_type")
        restored_iso = xlsx.unveil(veiled_iso.data, veiled_iso.keyset_id, self.store)
        wb_iso_r = load_workbook(BytesIO(restored_iso), data_only=False)
        self.assertEqual(
            wb_iso_r["S1"]["A2"].value, dt.datetime(2026, 3, 15, 14, 30, 0, 123000)
        )
        wb_iso_r.close()

        # Tampering tiny float to 0.0 fails closed (abs_tol=0.0)
        wb_t = load_workbook(BytesIO(veiled.data), data_only=False)
        wb_t["S1"]["B2"].value = 0.0
        tbuf = BytesIO()
        wb_t.save(tbuf)
        wb_t.close()
        with self.assertRaisesRegex(ValueError, "does not match keyset"):
            xlsx.unveil(tbuf.getvalue(), veiled.keyset_id, self.store)

        # Deleting a type-preserving cell fails closed
        wb_d = load_workbook(BytesIO(veiled.data), data_only=False)
        wb_d["S1"]["B2"].value = None
        dbuf = BytesIO()
        wb_d.save(dbuf)
        wb_d.close()
        with self.assertRaisesRegex(ValueError, "missing from workbook"):
            xlsx.unveil(dbuf.getvalue(), veiled.keyset_id, self.store)

        # Renaming the worksheet fails closed
        wb_rn = load_workbook(BytesIO(veiled.data), data_only=False)
        wb_rn["S1"].title = "Renamed"
        rnbuf = BytesIO()
        wb_rn.save(rnbuf)
        wb_rn.close()
        with self.assertRaisesRegex(ValueError, "missing from workbook"):
            xlsx.unveil(rnbuf.getvalue(), veiled.keyset_id, self.store)

    @unittest.skipIf(pdf is None or Canvas is None, "Install veilkit[pdf] and dev group")
    def test_vector_pdf_round1_security_regressions(self) -> None:
        import zlib

        # 1. Context-dependent repeat across pages: fallback="error" rejects, fallback="raster"
        # masks page 1's repeated value via KnownValueMatcher (never leaves unmasked pixels!)
        buf = BytesIO()
        c = Canvas(buf, pagesize=(320, 180), invariant=1)
        c.drawString(24, 110, "Account: 1234567890")
        c.showPage()
        c.drawString(24, 110, "1234567890")
        c.showPage()
        c.save()
        repeat_pdf = buf.getvalue()
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf.redact(repeat_pdf, output_mode="vector", fallback="error")
        fb = pdf.veil(repeat_pdf, self.store, output_mode="vector", fallback="raster")
        self.assertEqual([r.mode for r in fb.page_reports], ["raster", "raster"])
        # Verify page 1 actually got a black box covering "1234567890" (not blank/unmasked)
        self.assertGreaterEqual(fb.page_reports[1].replacements, 1)

        # 2. Single-use generator regions survives verification retry without dropping regions
        buf2 = BytesIO()
        c2 = Canvas(buf2, pagesize=(320, 180), invariant=1)
        c2.drawString(24, 110, "Account: 1234567890")
        c2.showPage()
        c2.drawString(24, 110, "1234567890")
        c2.showPage()
        img = Image.new("RGB", (180, 24), (240, 100, 40))
        c2.drawImage(ImageReader(img), 30, 65, 180, 24)
        c2.showPage()
        c2.save()
        gen_regions = (r for r in [pdf.Region(2, 30, 80, 120, 120)])
        fb2 = pdf.veil(
            buf2.getvalue(),
            self.store,
            regions=gen_regions,
            policy=Policy(),
            output_mode="vector",
            fallback="raster",
        )
        self.assertEqual(fb2.page_reports[2].fallback_reason, "manual_region")
        self.assertEqual(fb2.page_reports[2].replacements, 1)

        # 3. Stream scanner: 3-chunk TJ split, optional-EOL endstream, UTF-16BE literal,
        # line continuation, % comment, 3-char Korean original, Flate bomb cap, /Thumb, public "/Metadata"
        stream_body = b"BT [(al) -5 (ic) -5 (e@ex\\\nampl) (e.org)] TJ ET"
        fake_pdf = b"%PDF-1.4\n1 0 obj << >> stream\n" + stream_body + b"endstream\nendobj\n"
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(fake_pdf, {"alice@example.org"})

        utf16_lit = b"%PDF-1.4\n1 0 obj << >> stream\n(" + b"\xfe\xff" + "김철수".encode("utf-16-be") + b") Tj\nendstream\nendobj\n"
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(utf16_lit, {"김철수"})

        bomb = zlib.compress(b"A" * (17 * 1024 * 1024))
        bomb_pdf = b"%PDF-1.4\n1 0 obj << >> stream\n" + bomb + b"\nendstream\nendobj\n"
        with self.assertRaisesRegex(ValueError, "decompressed verification limit"):
            pdf._scan_raw_pdf_streams(bomb_pdf, {"secret@example.org"})

        # Public text containing "/Metadata" must NOT false-fail vector PDF!
        buf3 = BytesIO()
        c3 = Canvas(buf3, pagesize=(320, 180), invariant=1)
        c3.drawString(24, 110, "Docs /Metadata contact alice@example.org")
        c3.showPage()
        c3.save()
        ok_meta = pdf.redact(buf3.getvalue(), output_mode="vector", overlay="label")
        self.assertIn("/Metadata", PdfReader(BytesIO(ok_meta)).pages[0].extract_text())

        # 4. VeilSession(token_mode="semantic") + prior non-ASCII entry works cleanly on ASCII PDF
        sem_session = VeilSession(self.store, token_mode="semantic")
        veil("홍길동", sem_session, mode="all")  # prior non-ASCII entry in session
        buf4 = BytesIO()
        c4 = Canvas(buf4, pagesize=(320, 180), invariant=1)
        c4.drawString(24, 110, "Contact alice@example.org")
        c4.showPage()
        c4.save()
        v_sem = pdf.veil(
            buf4.getvalue(),
            sem_session,
            output_mode="vector",
            restore_mode="tokens",
        )
        self.assertEqual(v_sem.keyset_id, sem_session.session_id)
        restored_sem = pdf.unveil(v_sem.data, v_sem.keyset_id, self.store, token_mode="semantic")
        self.assertIn("alice@example.org", PdfReader(BytesIO(restored_sem)).pages[0].extract_text())

        # 5. Hybrid page (selectable text + image) fails closed instead of silently skipping auto-detect
        buf5 = BytesIO()
        c5 = Canvas(buf5, pagesize=(320, 180), invariant=1)
        c5.drawString(24, 110, "Contact alice@example.org")
        c5.drawImage(ImageReader(img), 30, 30, 100, 20)
        c5.showPage()
        c5.save()
        with self.assertRaisesRegex(ValueError, "non-text graphics"):
            pdf.redact(
                buf5.getvalue(),
                regions=[pdf.Region(0, 30, 130, 130, 150)],
                policy=Policy(),
            )

        # 6. pdf.unveil(..., token_mode="length") refuses falling through to token keyset
        with self.assertRaises(Exception):
            pdf.unveil(v_sem.data, v_sem.keyset_id, self.store, token_mode="length")

    @unittest.skipIf(pdf is None or Canvas is None, "Install veilkit[pdf] and dev group")
    def test_vector_pdf_round2_regressions(self) -> None:
        from veilkit import Match

        # 1A. Cross-page KnownValueMatcher: rotated Page 0 discovers "1234567890",
        # upright vector Page 1 repeats bare "1234567890" -> must NOT leak in vector text!
        buf_a = BytesIO()
        ca = Canvas(buf_a, pagesize=(320, 180), invariant=1)
        ca.saveState()
        ca.translate(60, 90)
        ca.rotate(20)
        ca.drawString(0, 0, "Account: 1234567890")
        ca.restoreState()
        ca.showPage()
        ca.drawString(24, 110, "1234567890")
        ca.showPage()
        ca.save()
        out_a = pdf.veil(buf_a.getvalue(), self.store, output_mode="vector", fallback="raster")
        self.assertNotIn(b"1234567890", out_a.data)
        self.assertEqual([r.mode for r in out_a.page_reports], ["raster", "raster"])
        self.assertGreaterEqual(out_a.page_reports[1].replacements, 1)

        # 1B. Cross-page KnownValueMatcher reverse direction: rotated Page 0 has bare
        # "1234567890", vector Page 1 has "Account: 1234567890" -> Page 0 re-renders with
        # KnownValueMatcher and masks BOTH "alice@example.org" and "1234567890"!
        buf_b = BytesIO()
        cb = Canvas(buf_b, pagesize=(320, 180), invariant=1)
        cb.saveState()
        cb.translate(40, 90)
        cb.rotate(15)
        cb.drawString(0, 0, "Contact alice@example.org and 1234567890")
        cb.restoreState()
        cb.showPage()
        cb.drawString(24, 110, "Account: 1234567890")
        cb.showPage()
        cb.save()
        out_b = pdf.veil(buf_b.getvalue(), self.store, output_mode="vector", fallback="raster")
        self.assertEqual([r.mode for r in out_b.page_reports], ["raster", "vector"])
        self.assertGreaterEqual(out_b.page_reports[0].replacements, 2)
        self.assertNotIn(b"1234567890", out_b.data)

        # 2. BOM-less Hangul UTF-16BE hex string and TJ-split chunks caught by stream scanner
        bomless_hex = b"%PDF-1.4\n1 0 obj << >> stream\n<AE40CCA0C218> Tj\nendstream\nendobj\n"
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(bomless_hex, {"김철수"})
        bomless_tj = b"%PDF-1.4\n1 0 obj << >> stream\nBT [(\xae@) -5 (\xcc\xa0) -5 (\xc2\x18)] TJ ET\nendstream\nendobj\n"
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(bomless_tj, {"김철수"})

        # 3. Semantic token + Policy(numbers=True) adjacent to word run does NOT false-fail
        buf_s = BytesIO()
        cs = Canvas(buf_s, pagesize=(320, 180), invariant=1)
        cs.drawString(24, 130, "Summary")
        cs.drawString(24, 100, "1")
        cs.showPage()
        cs.save()
        v_num = pdf.veil(
            buf_s.getvalue(),
            self.store,
            policy=Policy(numbers=True),
            output_mode="vector",
            restore_mode="tokens",
            token_mode="semantic",
        )
        self.assertEqual(v_num.page_reports[0].mode, "vector")

        # 4. Multi-file VeilSession (DOCX external link + vector PDF) unveils cleanly
        link_rels = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            'Target="https://example.org/u/alice@example.org" TargetMode="External"/>'
            "</Relationships>"
        )
        shared_sess = VeilSession(self.store, policy=Policy.kr())
        docx.veil(
            _build_minimal_docx("<w:p><w:r><w:t>alice@example.org</w:t></w:r></w:p>", extra_rels=link_rels),
            shared_sess,
        )
        buf_p = BytesIO()
        cp = Canvas(buf_p, pagesize=(320, 180), invariant=1)
        cp.drawString(24, 110, "Contact alice@example.org")
        cp.showPage()
        cp.save()
        pdf_bytes = buf_p.getvalue()
        v_shared = pdf.veil(
            pdf_bytes,
            shared_sess,
            regions=[],
            output_mode="vector",
            restore_mode="tokens",
        )
        restored_shared = pdf.unveil(v_shared.data, v_shared.keyset_id, self.store)
        self.assertIn("alice@example.org", PdfReader(BytesIO(restored_shared)).pages[0].extract_text())

        # 5. restore_mode="original" + token_mode="semantic" unveils cleanly with token_mode="semantic"
        v_orig_sem = pdf.veil(
            pdf_bytes,
            self.store,
            output_mode="vector",
            restore_mode="original",
            token_mode="semantic",
        )
        self.assertEqual(
            pdf.unveil(v_orig_sem.data, v_orig_sem.keyset_id, self.store, token_mode="semantic"),
            pdf_bytes,
        )

        # 6. Non-Latin-1 custom kind in raster overlay="label" does not crash with UnicodeEncodeError
        def korean_kind_detector(text: str):
            idx = text.find("alice@example.org")
            return [Match(idx, idx + len("alice@example.org"), "이메일")] if idx >= 0 else []

        ras_ko = pdf.redact(
            pdf_bytes,
            output_mode="raster",
            overlay="label",
            detector=korean_kind_detector,
        )
        self.assertTrue(ras_ko.startswith(b"%PDF-"))

    def test_pptx_unselected_slide_comments_not_claimed_covered(self) -> None:
        P = "http://schemas.openxmlformats.org/presentationml/2006/main"
        R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
        TYPE = "application/vnd.openxmlformats-officedocument.presentationml."
        base = _build_two_slide_pptx("Contact alice@example.org", "Slide 2")
        buf = BytesIO()
        with ZipFile(BytesIO(base)) as src, ZipFile(buf, "w", ZIP_DEFLATED) as dst:
            for item in src.infolist():
                raw_part = src.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    raw_part = raw_part.replace(
                        b"</Types>",
                        f'<Override PartName="/ppt/comments/comment2.xml" ContentType="{TYPE}comments+xml"/></Types>'.encode("utf-8"),
                    )
                dst.writestr(item, raw_part)
            dst.writestr(
                "ppt/slides/_rels/slide2.xml.rels",
                f'<Relationships xmlns="{RELS}">'
                f'<Relationship Id="rId8" Type="{R}/comments" Target="../comments/comment2.xml"/>'
                "</Relationships>",
            )
            dst.writestr(
                "ppt/comments/comment2.xml",
                f'<p:cmLst xmlns:p="{P}"><p:cm authorId="0"><p:text>Only on slide 2</p:text></p:cm></p:cmLst>',
            )
            dst.writestr(
                "ppt/comments/_rels/comment2.xml.rels",
                f'<Relationships xmlns="{RELS}"/>',
            )
            dst.writestr(
                "ppt/commentAuthors.xml",
                f'<p:cmAuthorLst xmlns:p="{P}"><p:cmAuthor id="0" name="Public Author" initials="PA"/></p:cmAuthorLst>',
            )
        deck = buf.getvalue()
        # comment .rels part must not crash preview/veil/redact/unveil
        self.assertGreaterEqual(len(pptx.preview(deck)), 1)
        veiled = pptx.veil(deck, self.store, slides=[1])
        self.assertNotIn("comments", veiled.surface_report.covered)
        self.assertIn("comment_authors", veiled.surface_report.covered)
        self.assertIn("unselected_comments", veiled.surface_report.omitted)
        self.assertTrue(pptx.redact(deck, slides=[1]).startswith(b"PK"))
        self.assertTrue(pptx.unveil(veiled.data, veiled.keyset_id, self.store).startswith(b"PK"))

    @unittest.skipIf(pdf is None or Canvas is None, "Install veilkit[pdf] and dev group")
    def test_vector_pdf_round3_regressions(self) -> None:
        from veilkit import DictionaryMatcher

        # 1. Dark-gray RGB (40, 49, 41) = b"(1)" pixel page + vector page with "1" under numbers=True
        buf_rgb = BytesIO()
        cr = Canvas(buf_rgb, pagesize=(300, 180), invariant=1)
        cr.drawString(24, 110, "Value 1 end")
        cr.showPage()
        gray_img = Image.new("RGB", (100, 40), (40, 49, 41))
        cr.drawImage(ImageReader(gray_img), 20, 40, 100, 40)
        cr.showPage()
        cr.save()
        mixed_rgb = pdf.veil(
            buf_rgb.getvalue(),
            self.store,
            regions=[pdf.Region(1, 20, 100, 80, 130)],
            policy=Policy(numbers=True),
            output_mode="vector",
            fallback="raster",
        )
        self.assertEqual([r.mode for r in mixed_rgb.page_reports], ["vector", "raster"])

        # 2. 6-page Letter PDF (34.9 MiB raw RGB > 32 MiB stream cap) succeeds on raster fallback
        buf_let = BytesIO()
        cl = Canvas(buf_let, pagesize=(612, 792), invariant=1)
        for idx in range(6):
            cl.saveState()
            cl.translate(100, 400)
            cl.rotate(15)
            cl.drawString(0, 0, f"Page {idx} alice@example.org")
            cl.restoreState()
            cl.showPage()
        cl.save()
        let_out = pdf.redact(buf_let.getvalue(), output_mode="vector", fallback="raster")
        self.assertTrue(let_out.startswith(b"%PDF-"))
        self.assertNotIn(b"alice@example.org", let_out)

        # 3. BOM-less CJK/Hiragana UTF-16BE hex & TJ-split chunks with all-ASCII bytes
        for payload, target in (
            (b"%PDF-1.4\n1 0 obj << >> stream\n<5C717530592A> Tj\nendstream\nendobj\n", "山田太"),
            (b"%PDF-1.4\n1 0 obj << >> stream\n<305F306A304B> Tj\nendstream\nendobj\n", "たなか"),
            (b"%PDF-1.4\n1 0 obj << >> stream\nBT [<5C71> -5 <7530> -5 <592A> -5 <90CE>] TJ ET\nendstream\nendobj\n", "山田太郎"),
        ):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "residual"):
                pdf._scan_raw_pdf_streams(payload, {target})

        # 4. VeilSession with dictionary only + regions=[] works on vector PDF
        dict_session = VeilSession(
            self.store, dictionary=DictionaryMatcher(["SecretProject"])
        )
        buf_d = BytesIO()
        cd = Canvas(buf_d, pagesize=(320, 180), invariant=1)
        cd.drawString(24, 110, "Launch SecretProject today")
        cd.showPage()
        cd.save()
        v_dict = pdf.veil(
            buf_d.getvalue(),
            dict_session,
            regions=[],
            output_mode="vector",
            restore_mode="tokens",
        )
        self.assertNotIn("SecretProject", PdfReader(BytesIO(v_dict.data)).pages[0].extract_text())
        restored_d = pdf.unveil(v_dict.data, v_dict.keyset_id, self.store)
        self.assertIn("SecretProject", PdfReader(BytesIO(restored_d)).pages[0].extract_text())

        # Round 4 regressions:
        # 5. Preceding Tj word / ASCII bytes must not defeat TJ-split ASCII or BOM-less CJK
        for payload, target in (
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT (Summary) Tj ET\nBT [(al) -5 (ic) -5 (e@ex) (ample.org)] TJ ET\nendstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT (Hello ) Tj [<5C71> -5 <7530> -5 <592A>] TJ ET\nendstream\nendobj\n",
                "山田太",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n<305530935C717530592A> Tj\nendstream\nendobj\n",
                "山田太",
            ),
        ):
            with self.subTest(r4_target=target), self.assertRaisesRegex(ValueError, "residual"):
                pdf._scan_raw_pdf_streams(payload, {target})

        # 6. Unspaced CJK residual on a clean PDF stream is caught by _cjk_spans/_check_extracted_channels
        unspaced_cjk_stream = (
            b"%PDF-1.4\n1 0 obj << >> stream\n("
            + "担当者山田太様".encode("utf-8")
            + b") Tj\nendstream\nendobj\n"
        )
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(unspaced_cjk_stream, {"山田太"})

        # 7. Clean vector PDFs with "Name: Page" or "Name: John / Manager: Johnson" do NOT false-fail
        for text_lines, masked_word in (
            (["Name: Page"], "Page"),
            (["Name: John", "Manager: Johnson"], "John"),
        ):
            buf_w = BytesIO()
            cw = Canvas(buf_w, pagesize=(320, 180), invariant=1)
            for idx_line, line in enumerate(text_lines):
                cw.drawString(24, 130 - idx_line * 24, line)
            cw.showPage()
            cw.save()
            v_w = pdf.veil(
                buf_w.getvalue(),
                self.store,
                output_mode="vector",
                restore_mode="tokens",
            )
            self.assertEqual(v_w.page_reports[0].mode, "vector")
            restored_w = pdf.unveil(v_w.data, v_w.keyset_id, self.store)
            self.assertIn(masked_word, PdfReader(BytesIO(restored_w)).pages[0].extract_text())

        # 8. VeilSession + output_mode="raster" fails fast with ValueError
        with self.assertRaisesRegex(ValueError, "VeilSession"):
            pdf.veil(buf_d.getvalue(), dict_session, output_mode="raster")

        # Round 5 regressions:
        # 9. Non-stream arrays, word-spaced TJ arrays (-250), multi-block split Tj, and stray '<'
        for payload, target in (
            (
                b"%PDF-1.4\n1 0 obj << /Custom [(Summary) (alice@example.org)] >> endobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT [(Summary) -250 (alice@example.org)] TJ ET\nendstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT [(Summary) -250 (al) -5 (ic) -5 (e@ex) (ample.org)] TJ ET\nendstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT [(Ref 9) -250 (1234567890)] TJ ET\nendstream\nendobj\n",
                "1234567890",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT (Summary) Tj ET\nBT (al) Tj (ic) Tj (e@ex) Tj (ample.org) Tj ET\nendstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\nBT (Ref 9) Tj ET\nBT (12345) Tj (67890) Tj ET\nendstream\nendobj\n",
                "1234567890",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n<not-hex (alice@example.org) >\nendstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n<not-hex (alice@example.org)\nendstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n(" + "担当者𠮷田様".encode("utf-8") + b") Tj\nendstream\nendobj\n",
                "𠮷田",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n(" + "担当者奈々様".encode("utf-8") + b") Tj\nendstream\nendobj\n",
                "奈々",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n(" + "担当者ﾀﾅｶ様".encode("utf-8") + b") Tj\nendstream\nendobj\n",
                "ﾀﾅｶ",
            ),
        ):
            with self.subTest(r5_target=target), self.assertRaisesRegex(ValueError, "residual"):
                pdf._scan_raw_pdf_streams(payload, {target})

        # Non-regression: kerning pair [(John) -5 (son)] TJ stays glued as "Johnson" (no false hit on "John")
        pdf._scan_raw_pdf_streams(
            b"%PDF-1.4\n1 0 obj << >> stream\nBT [(John) -5 (son)] TJ ET\nendstream\nendobj\n",
            {"John"},
        )

        # 10. Public text containing "endstream /Metadata" does not false-fail vector PDF
        buf_es = BytesIO()
        ces = Canvas(buf_es, pagesize=(320, 180), invariant=1)
        ces.drawString(24, 110, "PDF endstream /Metadata alice@example.org")
        ces.showPage()
        ces.save()
        out_es = pdf.redact(buf_es.getvalue(), output_mode="vector", overlay="label")
        self.assertIn("endstream", PdfReader(BytesIO(out_es)).pages[0].extract_text())

        # 11. Scaled text matrix (1 Tf + 12 0 0 12 Tm) vector veil + semantic unveil round-trip
        buf_tm = BytesIO()
        ctm = Canvas(buf_tm, pagesize=(360, 180), invariant=1)
        ctm.saveState()
        ctm.translate(24, 110)
        ctm.scale(12, 12)
        ctm.setFont("Helvetica", 1)
        ctm.drawString(0, 0, "Contact alice@example.org end")
        ctm.restoreState()
        ctm.showPage()
        ctm.save()
        v_tm = pdf.veil(
            buf_tm.getvalue(),
            self.store,
            output_mode="vector",
            restore_mode="tokens",
            token_mode="semantic",
        )
        self.assertEqual(v_tm.page_reports[0].mode, "vector")
        r_tm = pdf.unveil(v_tm.data, v_tm.keyset_id, self.store, token_mode="semantic")
        self.assertIn("alice@example.org", PdfReader(BytesIO(r_tm)).pages[0].extract_text())

        # Round 6 regressions:
        # 12. O(n) numeric scan inside '[' array (must finish fast, not O(n^2))
        import time as _time
        import zlib as _zlib

        t0 = _time.monotonic()
        pdf._extract_pdf_stream_strings(b"[" + b"0" * 50_000 + b"x]")
        self.assertLess(_time.monotonic() - t0, 0.2)

        # 13. Public text containing "endstream endobj /Metadata" passes vector PDF cleanly
        buf_eo = BytesIO()
        ceo = Canvas(buf_eo, pagesize=(380, 180), invariant=1)
        ceo.drawString(24, 110, "PDF endstream endobj /Metadata alice@example.org")
        ceo.showPage()
        ceo.save()
        out_eo = pdf.redact(buf_eo.getvalue(), output_mode="vector", overlay="label")
        self.assertIn("endstream endobj", PdfReader(BytesIO(out_eo)).pages[0].extract_text())

        # 14. Synthetic stream with inner "(note endstream endobj)" still scans post-text TJ array
        tricky_stream = (
            b"%PDF-1.4\n1 0 obj << >> stream\n"
            b"BT (note endstream endobj) Tj ET\n"
            b"BT (Summary) Tj ET\n"
            b"BT [(al) -5 (ic) -5 (e@ex) (ample.org)] TJ ET\n"
            b"endstream\nendobj\n"
        )
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(tricky_stream, {"alice@example.org"})

        # 15. Non-stream "(upstream\n)" before /OpenAction and Flate-compressed secret stream
        flate_secret = _zlib.compress(b"BT (alice@example.org) Tj ET")
        sneaky_pdf = (
            b"%PDF-1.4\n1 0 obj << /Note (upstream\n) /OpenAction 2 0 R >> endobj\n"
            b"2 0 obj << /Length " + str(len(flate_secret)).encode() + b" >> stream\n"
            + flate_secret
            + b"\nendstream\nendobj\n"
        )
        non_s, s_list = pdf._split_pdf_streams(sneaky_pdf)
        self.assertIn(b"/OpenAction", non_s)
        self.assertEqual(s_list, [flate_secret])
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(sneaky_pdf, {"alice@example.org"})

        # 16. Strict /CreationDate rejects PII RRN/SSN while allowing ISO date & trailer /ID
        for bad_cd, secret in (
            (b"%PDF-1.4\n1 0 obj << /CreationDate (D:900101-1234567) >> endobj\n", "900101-1234567"),
            (b"%PDF-1.4\n1 0 obj << /CreationDate (D:123-45-6789) >> endobj\n", "123-45-6789"),
        ):
            with self.subTest(bad_cd=secret), self.assertRaisesRegex(ValueError, "residual"):
                pdf._scan_raw_pdf_streams(bad_cd, {secret})
        ok_cd = (
            b"%PDF-1.4\n1 0 obj << /CreationDate (D:20261211101500Z) >> endobj\n"
            b"trailer << /ID [<31313131313131313131313131313131> <31313131313131313131313131313131>] >>\n"
        )
        pdf._scan_raw_pdf_streams(ok_cd, {"2026", "1111111111111111"})

        # 17. Same-BT...ET multi-line Tj splits separated by Td / T*
        for multiline_stream, target in (
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT /F1 12 Tf 24 130 Td (Summary) Tj 0 -24 Td (al) Tj (ic) Tj (e@ex) Tj (ample.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Ref 9) Tj T* (12345) Tj (67890) Tj ET\n"
                b"endstream\nendobj\n",
                "1234567890",
            ),
            # Round 7 regressions:
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Summary) Tj (al) ' (ic) Tj (e@ex) Tj (ample.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Summary) Tj 0 0 (al) \" (ic) Tj (e@ex) Tj (ample.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Ref 9) Tj (12345) ' (67890) Tj ET\n"
                b"endstream\nendobj\n",
                "1234567890",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (al) ' (ic) Tj (e@ex) Tj (ample.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT [(Summary) -250 (al) -5 (ic)] TJ [(e@ex) -5 (ample.org)] TJ ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Summary) Tj 0 -24 Td (al) Tj /Td 12 Tf (ice@example.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            # NUL whitespace inside hex string (ISO 32000-1) must not crash and must catch residual
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"<61\x006c696365406578616d706c652e6f7267> Tj\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            # Round 8 regressions: mixed UTF-16BE + non-UTF-16 '/' operand & empty/NUL hex with '
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT <FEFF00530075006D006D006100720079> Tj (To:) ' "
                b"<FEFF0061006C> Tj <FEFF0069006300650040006500780061006D0070006C0065002E006F00720067> Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Summary) Tj <> ' (al) Tj (ice@example.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
            (
                b"%PDF-1.4\n1 0 obj << >> stream\n"
                b"BT (Header) Tj (Summary) Tj <\x00> ' (al) Tj (ice@example.org) Tj ET\n"
                b"endstream\nendobj\n",
                "alice@example.org",
            ),
        ):
            with self.subTest(ml=target), self.assertRaisesRegex(ValueError, "residual"):
                pdf._scan_raw_pdf_streams(multiline_stream, {target})

        # Empty NUL-only hex string <\x00> must not crash fromhex()
        pdf._scan_raw_pdf_streams(
            b"%PDF-1.4\n1 0 obj << >> stream\n<\x00> Tj\nendstream\nendobj\n",
            {"alice@example.org"},
        )

        # Stream dict ending in <hex>>> without space still extracts & scans Flate stream
        hex_dict_pdf = (
            b"%PDF-1.4\n1 0 obj << /Length " + str(len(flate_secret)).encode()
            + b" /ID <0123456789ABCDEF>>>\nstream\n"
            + flate_secret
            + b"\nendstream\nendobj\n"
        )
        _, hex_streams = pdf._split_pdf_streams(hex_dict_pdf)
        self.assertEqual(hex_streams, [flate_secret])
        with self.assertRaisesRegex(ValueError, "residual"):
            pdf._scan_raw_pdf_streams(hex_dict_pdf, {"alice@example.org"})


if __name__ == "__main__":
    unittest.main()
