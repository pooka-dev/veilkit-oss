import sqlite3
import unittest
from contextlib import closing
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from veilkit import Policy, SQLiteKeysetStore

# These samples use South Korean phone numbers.
KR = Policy.kr()

try:
    from veilkit import pptx
except ModuleNotFoundError as exc:
    if exc.name != "lxml":
        raise
    raise unittest.SkipTest("Install veilkit[pptx]") from exc


P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
TYPE = "application/vnd.openxmlformats-officedocument.presentationml."
TABLE = "http://schemas.openxmlformats.org/drawingml/2006/table"
SLIDE = "ppt/slides/custom.xml"
NOTES = "ppt/notesSlides/notesSlide1.xml"
MEDIA = "ppt/media/image1.png"
THUMB = "docProps/thumbnail.png"


def package(parts):
    out = BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as archive:
        for name, raw in parts.items():
            archive.writestr(name, raw)
    return out.getvalue()


def rels(*targets):
    entries = "".join(
        f'<Relationship Id="rId{i}" Type="{kind}" Target="{path}"/>'
        for i, (kind, path) in enumerate(targets, start=1)
    )
    return f'<Relationships xmlns="{RELS}">{entries}</Relationships>'


def paragraph(*runs):
    return "<a:p>" + "".join(f'<a:r><a:rPr b="1"/><a:t>{t}</a:t></a:r>' for t in runs) + "</a:p>"


def shape(*paragraphs):
    return "<p:sp><p:txBody><a:bodyPr/><a:lstStyle/>" + "".join(paragraphs) + "</p:txBody></p:sp>"


def story(tag, content):
    return (f'<p:{tag} xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"><p:cSld><p:spTree>'
            f'{content}</p:spTree></p:cSld></p:{tag}>')


def fixture():
    props = "docProps/app.xml"
    types = {
        "ppt/presentation.xml": TYPE + "presentation.main+xml",
        SLIDE: TYPE + "slide+xml", NOTES: TYPE + "notesSlide+xml",
        "ppt/layout.xml": TYPE + "slideLayout+xml", "ppt/master.xml": TYPE + "slideMaster+xml",
        props: "application/vnd.openxmlformats-officedocument.extended-properties+xml",
    }
    overrides = "".join(f'<Override PartName="/{k}" ContentType="{v}"/>' for k, v in types.items())
    cell = f"<a:tc><a:txBody>{paragraph('table@', 'example.org')}</a:txBody></a:tc>"
    table = (f'<p:graphicFrame><a:graphic><a:graphicData uri="{TABLE}"><a:tbl><a:tr>'
             f'{cell}</a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
    return {
        "[Content_Types].xml": f'<Types xmlns="{CT}"><Default Extension="png" ContentType="image/png"/>{overrides}</Types>',
        "_rels/.rels": rels((R + "/officeDocument", "ppt/presentation.xml"),
                            (RELS + "/metadata/thumbnail", THUMB), (R + "/extended-properties", props)),
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{P}" xmlns:r="{R}"><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": rels((R + "/slide", "slides/custom.xml")),
        "ppt/slides/_rels/custom.xml.rels": rels(
            (R + "/notesSlide", "../notesSlides/notesSlide1.xml"),
            (R + "/image", "../media/image1.png"),
        ),
        SLIDE: story("sld", "<p:grpSp>" + shape(paragraph("🙂 contact ex", "ample@", "example.org now"))
                     + '</p:grpSp><p:pic><p:blipFill><a:blip r:embed="rId2"/></p:blipFill></p:pic>' + table),
        NOTES: story("notes", shape(paragraph("call 010-", "0000-0000 now"))),
        "ppt/layout.xml": story("sldLayout", shape(paragraph("layout@example.org"))),
        "ppt/master.xml": story("sldMaster", shape(paragraph("master@example.org"))),
        props: f'<Properties xmlns="{EP}"><TitlesOfParts>example@example.org</TitlesOfParts><HeadingPairs/></Properties>',
        MEDIA: b"synthetic untouched picture bytes", THUMB: b"synthetic preview",
    }


def paragraphs(archive, name):
    root = ET.fromstring(archive.read(name))
    return ["".join(t.text or "" for t in p.iter(f"{{{A}}}t")) for p in root.iter(f"{{{A}}}p")]


class PptxTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "keys.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)

    def test_split_runs_notes_groups_tables_masters_images_and_cached_title(self):
        parts = fixture()
        source = package(parts)
        result = pptx.veil(source, self.store, policy=KR)
        with ZipFile(BytesIO(result.data)) as out:
            texts = paragraphs(out, SLIDE) + paragraphs(out, NOTES)
            self.assertEqual(texts[0], f"🙂 contact [[veilkit:{result.keyset_id}:1]] now")
            self.assertEqual(texts[1], f"[[veilkit:{result.keyset_id}:2]]")
            self.assertEqual(texts[2], f"call [[veilkit:{result.keyset_id}:3]] now")
            self.assertEqual(out.read(MEDIA), parts[MEDIA])
            self.assertNotIn(THUMB, out.namelist())
            self.assertNotIn(b"thumbnail", out.read("_rels/.rels"))
            self.assertNotIn(b"TitlesOfParts", out.read("docProps/app.xml"))
            self.assertFalse(any(b"example.org" in out.read(n) for n in out.namelist()))
            self.assertEqual(out.read(SLIDE).count(b'b="1"'), parts[SLIDE].count('b="1"'))
        restored = pptx.unveil(result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True))
        with ZipFile(BytesIO(restored)) as out, ZipFile(BytesIO(source)) as original:
            for name in (SLIDE, NOTES, "ppt/master.xml", "ppt/layout.xml"):
                self.assertEqual(paragraphs(out, name), paragraphs(original, name))
            self.assertEqual(out.read(MEDIA), parts[MEDIA])

    def test_hard_break_and_shape_boundaries(self):
        parts = fixture()
        broken = "<a:p><a:r><a:t>word@</a:t></a:r><a:br/><a:r><a:t>example.org</a:t></a:r></a:p>"
        parts[SLIDE] = story("sld", shape(broken) + shape(paragraph("a@")) + shape(paragraph("example.org")))
        with ZipFile(BytesIO(pptx.veil(package(parts), self.store).data)) as out:
            self.assertEqual(out.read(SLIDE), parts[SLIDE].encode())

    def test_shared_preview_and_slide_picture_survives(self):
        parts = fixture()
        parts["_rels/.rels"] = parts["_rels/.rels"].replace(THUMB, MEDIA.upper())
        with ZipFile(BytesIO(pptx.veil(package(parts), self.store).data)) as out:
            self.assertEqual(out.read(MEDIA), parts[MEDIA])
            self.assertNotIn(THUMB, out.namelist())

    def test_invisible_xml_markup_does_not_split_visible_text(self):
        parts = fixture()
        para = ("<a:p><a:r><a:t>user<!--creator-->@</a:t></a:r>"
                "<!--layout--><?editor ignore?><a:r><a:t>example.org</a:t></a:r></a:p>")
        parts[SLIDE] = story("sld", shape(para))
        result = pptx.veil(package(parts), self.store)
        with ZipFile(BytesIO(result.data)) as out:
            self.assertEqual(paragraphs(out, SLIDE), [f"[[veilkit:{result.keyset_id}:1]]"])
        with ZipFile(BytesIO(pptx.unveil(result.data, result.keyset_id, self.store))) as out:
            self.assertEqual(paragraphs(out, SLIDE), ["user@example.org"])

    @unittest.skipUnless(find_spec("pptx"), "Install python-pptx for the independent reader test")
    def test_round_trip_in_an_independent_presentation_reader(self):
        from PIL import Image
        from pptx import Presentation
        from pptx.util import Inches

        picture = BytesIO()
        Image.new("RGB", (20, 10), "navy").save(picture, format="PNG")
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        box = slide.shapes.add_textbox(0, 0, Inches(3), Inches(1))
        para = box.text_frame.paragraphs[0]
        para.add_run().text = "Contact user"
        bold = para.add_run()
        bold.font.bold = True
        bold.text = "@example.org"
        slide.shapes.add_table(1, 1, 0, Inches(1), Inches(3), Inches(1)).table.cell(0, 0).text = "192.0.2.1"
        slide.shapes.add_picture(picture, 0, Inches(2))
        notes = slide.notes_slide.notes_text_frame.paragraphs[0]
        notes.add_run().text = "Phone 010-"
        notes.add_run().text = "0000-0000"
        source = BytesIO()
        deck.save(source)

        result = pptx.veil(source.getvalue(), self.store, policy=KR)
        restored = pptx.unveil(result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True))
        originals = ["Contact user@example.org", "192.0.2.1", "Phone 010-0000-0000"]
        for data, masked in ((result.data, True), (restored, False)):
            slide = Presentation(BytesIO(data)).slides[0]
            box, grid, pic = slide.shapes
            self.assertEqual(pic.image.blob, picture.getvalue())
            self.assertEqual(box.width, Inches(3))
            self.assertTrue(box.text_frame.paragraphs[0].runs[1].font.bold)
            values = [box.text, grid.table.cell(0, 0).text, slide.notes_slide.notes_text_frame.text]
            if masked:
                for value, original in zip(values, originals):
                    self.assertIn(f"[[veilkit:{result.keyset_id}:", value)
                    self.assertNotIn(original, value)
            else:
                self.assertEqual(values, originals)

    def test_invalid_input_never_saves_a_keyset(self):
        for defect in ("wrong-type", "missing-part", "missing-picture", "unknown-picture-id",
                       "unknown-slide-id", "ambiguous-part", "chart", "math", "doctype"):
            with self.subTest(defect=defect):
                parts = fixture()
                if defect == "wrong-type":
                    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace("presentation.main", "template.main")
                elif defect == "missing-part":
                    del parts[NOTES]
                elif defect == "missing-picture":
                    del parts[MEDIA]
                elif defect == "unknown-picture-id":
                    parts[SLIDE] = parts[SLIDE].replace('r:embed="rId2"', 'r:embed="rId99"')
                elif defect == "unknown-slide-id":
                    parts["ppt/presentation.xml"] = parts["ppt/presentation.xml"].replace("rId1", "rId99")
                elif defect == "ambiguous-part":
                    parts[MEDIA.upper()] = b"second picture"
                elif defect == "chart":
                    parts[SLIDE] = parts[SLIDE].replace(TABLE, "http://schemas.openxmlformats.org/drawingml/2006/chart")
                elif defect == "math":
                    math = ('<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
                            '<m:r><m:t>private@example.org</m:t></m:r></m:oMath>')
                    parts[NOTES] = story("notes", shape("<a:p>" + math + "</a:p>"))
                else:
                    parts[NOTES] = "<!DOCTYPE notes>" + parts[NOTES]
                with self.assertRaises(ValueError):
                    pptx.veil(package(parts), self.store)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM keysets").fetchone()[0], 0)
