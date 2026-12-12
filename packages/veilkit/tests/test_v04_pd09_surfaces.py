"""PD-09 B: opt-in repeat propagation for whole Office units and file name veiling."""

import re
import unittest
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import veilkit
from veilkit import Match, SQLiteKeysetStore, TokenProfile, VeilSession, veil_filename

_FIXED = UUID("0123456789abcdef0123456789abcdef")
_OFFICE = all(find_spec(dep) for dep in ("docx", "openpyxl", "pptx"))


def _person(text):
    return [Match(m.start(), m.end(), "PERSON") for m in re.finditer("Kim Minsu", text)]


def _xlsx_values(data):
    from openpyxl import load_workbook

    book = load_workbook(BytesIO(data))
    try:
        return {sheet.title: list(sheet.values) for sheet in book.worksheets}
    finally:
        book.close()


def _workbook(*, other_title="Other", formula=None):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["Name", "Note"])
    sheet.append(["Kim Minsu", "Met Kim Minsu today"])
    sheet.append(["ann@example.org", "cc ann@example.org"])
    if formula is not None:
        sheet["C2"] = formula
    book.create_sheet(other_title).append(["Kim Minsu", 3])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _hwpx(body, title):
    hp = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    hs = "http://www.hancom.co.kr/hwpml/2011/section"
    opf = "http://www.idpf.org/2007/opf/"
    ocf = "urn:oasis:names:tc:opendocument:xmlns:container"
    members = {
        "META-INF/container.xml": (
            f'<ocf:container xmlns:ocf="{ocf}"><ocf:rootfiles>'
            '<ocf:rootfile full-path="Contents/content.hpf"/></ocf:rootfiles></ocf:container>'
        ),
        "Contents/content.hpf": (
            f'<opf:package xmlns:opf="{opf}"><opf:metadata><opf:title>{title}</opf:title>'
            '</opf:metadata><opf:manifest><opf:item id="section0" href="section0.xml"/>'
            '</opf:manifest><opf:spine><opf:itemref idref="section0"/></opf:spine></opf:package>'
        ),
        "Contents/section0.xml": (
            f'<hs:sec xmlns:hs="{hs}" xmlns:hp="{hp}"><hp:p><hp:run><hp:t>{body}</hp:t>'
            "</hp:run></hp:p></hs:sec>"
        ),
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("mimetype", b"application/hwp+zip", compress_type=ZIP_STORED)
        for name, text in members.items():
            archive.writestr(name, text, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def _members(data):
    # python-docx stamps ZIP entries with the current time; compare the parts.
    with ZipFile(BytesIO(data)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def _member(data, name):
    with ZipFile(BytesIO(data)) as archive:
        return archive.read(name).decode("utf-8")



def _pivot_workbook(value):
    from openpyxl import Workbook
    from openpyxl.pivot.cache import (
        CacheDefinition,
        CacheField,
        CacheSource,
        SharedItems,
        WorksheetSource,
    )
    from openpyxl.pivot.fields import Text
    from openpyxl.pivot.record import RecordList
    from openpyxl.pivot.table import Location, PivotField, TableDefinition

    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["Name"])
    sheet.append([value])
    cache = CacheDefinition(
        cacheSource=CacheSource(
            type="worksheet", worksheetSource=WorksheetSource(ref="A1:A2", sheet="Data")
        ),
        cacheFields=[CacheField(name="Name", sharedItems=SharedItems(_fields=[Text(v=value)]))],
        refreshOnLoad=True,
    )
    cache.records = RecordList(r=[])
    cache.cacheId = 1
    table = TableDefinition(
        name="PT1",
        cacheId=1,
        dataCaption="Values",
        location=Location(ref="C3:C4", firstHeaderRow=1, firstDataRow=1, firstDataCol=1),
        pivotFields=[PivotField(axis="axisRow", showAll=False, items=[])],
    )
    table.cache = cache
    sheet._pivots.append(table)
    output = BytesIO()
    book.save(output)
    return output.getvalue()

class _StoreCase(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "keys"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)


@unittest.skipUnless(_OFFICE, "Office extras required")
class RepeatAllTests(_StoreCase):
    def test_xlsx_columns_and_cells_propagate_only_when_requested(self):
        from veilkit import xlsx

        source = _workbook()
        for selection in ({"columns": ["Name"]}, {"cells": ["A2", "A3"]}):
            with self.subTest(**selection):
                off = _xlsx_values(xlsx.veil(source, self.store, mode="all", **selection).data)
                self.assertEqual(off["Data"][1][1], "Met Kim Minsu today")
                self.assertEqual(off["Other"], [("Kim Minsu", 3)])

                result = xlsx.veil(
                    source,
                    self.store,
                    mode="all",
                    token_mode="semantic",
                    repeat_all=True,
                    **selection,
                )
                masked = _xlsx_values(result.data)
                name, email = masked["Data"][1][0], masked["Data"][2][0]
                self.assertRegex(name, r"\AVK_[0-9a-f]{8}_ALL_1\Z")
                self.assertEqual(masked["Data"][1][1], f"Met {name} today")
                self.assertEqual(masked["Data"][2][1], f"cc {email}")
                self.assertEqual(masked["Other"], [(name, 3)])
                self.assertEqual(
                    _xlsx_values(xlsx.unveil(result.data, result.keyset_id, self.store)),
                    _xlsx_values(source),
                )

    def test_xlsx_length_tokens_and_redaction_cover_repeats(self):
        from veilkit import xlsx

        source = _workbook()
        result = xlsx.veil(
            source, self.store, columns=["Name"], mode="all", token_mode="length", repeat_all=True
        )
        masked = _xlsx_values(result.data)
        self.assertEqual(masked["Data"][1][1], "Met XXXXXXXXX today")
        self.assertEqual(masked["Other"], [("XXXXXXXXX", 3)])
        self.assertEqual(xlsx.unveil(result.data, result.keyset_id, self.store, token_mode="length"), source)

        for style, expected in (("label", "Met [ALL] today"), ("length", "Met XXXXXXXXX today")):
            with self.subTest(style=style):
                redacted = _xlsx_values(
                    xlsx.redact(source, columns=["Name"], mode="all", style=style, repeat_all=True)
                )
                self.assertEqual(redacted["Data"][1][1], expected)
                self.assertNotIn("Kim Minsu", str(redacted))
                self.assertNotIn("ann@example.org", str(redacted))

    @unittest.skipUnless(find_spec("veilkit_native_xlsx"), "Install veilkit-native-xlsx")
    def test_xlsx_umya_range_propagates_to_unselected_cells(self):
        from veilkit import xlsx

        source = _workbook()
        off = xlsx.veil(source, self.store, columns=(1, 1), mode="all", engine="umya")
        self.assertEqual(_xlsx_values(off.data)["Data"][1][1], "Met Kim Minsu today")
        result = xlsx.veil(
            source, self.store, columns=(1, 1), mode="all", engine="umya", repeat_all=True
        )
        masked = _xlsx_values(result.data)
        self.assertEqual(masked["Data"][1][1], f"Met {masked['Data'][1][0]} today")
        self.assertEqual(masked["Other"], [(masked["Data"][1][0], 3)])
        self.assertEqual(
            _xlsx_values(xlsx.unveil(result.data, result.keyset_id, self.store, engine="umya")),
            _xlsx_values(source),
        )

    def test_xlsx_formula_literal_and_sheet_name_still_fail_closed(self):
        from veilkit import xlsx

        for label, source in (
            ("formula", _workbook(formula='="Kim Minsu"&" ok"')),
            ("sheet", _workbook(other_title="Kim Minsu")),
        ):
            with self.subTest(label):
                default = xlsx.veil(source, self.store, columns=["Name"], mode="all")
                if label == "formula":
                    self.assertIn("formulas", default.surface_report.unsupported)
                else:
                    self.assertIn("Kim Minsu", _xlsx_values(default.data))
                with self.assertRaisesRegex(ValueError, "residual original") as raised:
                    xlsx.veil(source, self.store, columns=["Name"], mode="all", repeat_all=True)
                self.assertNotIn("Kim Minsu", str(raised.exception))
                with self.assertRaisesRegex(ValueError, "residual original"):
                    xlsx.redact(source, columns=["Name"], mode="all", repeat_all=True)

    def test_units_without_two_letters_or_digits_do_not_propagate(self):
        from openpyxl import Workbook
        from veilkit import xlsx

        book = Workbook()
        book.active.append(["Name", "Note"])
        for name in ("Kim Minsu", "-", "7", " "):
            book.active.append([name, "7 - Kim Minsu"])
        output = BytesIO()
        book.save(output)
        result = xlsx.veil(output.getvalue(), self.store, columns=["Name"], mode="all", repeat_all=True)
        rows = _xlsx_values(result.data)["Sheet"]
        self.assertEqual({row[1] for row in rows[1:]}, {f"7 - {rows[1][0]}"})
        self.assertEqual(
            _xlsx_values(xlsx.unveil(result.data, result.keyset_id, self.store)),
            _xlsx_values(output.getvalue()),
        )

    def test_docx_field_instruction_with_the_value_still_fails_closed(self):
        from docx import Document
        from docx.oxml import OxmlElement
        from veilkit import docx

        document = Document()
        document.add_paragraph("ann@example.org")
        field = OxmlElement("w:instrText")
        field.text = ' HYPERLINK "mailto:ann@example.org" '
        document.add_paragraph().add_run()._r.append(field)
        output = BytesIO()
        document.save(output)
        self.assertTrue(docx.veil(output.getvalue(), self.store, mode="all").data)
        with self.assertRaisesRegex(ValueError, "residual original") as raised:
            docx.veil(output.getvalue(), self.store, mode="all", repeat_all=True)
        self.assertNotIn("ann@example.org", str(raised.exception))

    def test_pptx_slides_selection_propagates_to_other_slides(self):
        from pptx import Presentation
        from pptx.util import Inches
        from veilkit import pptx

        deck = Presentation()
        for text in ("Kim Minsu", "Owner: Kim Minsu"):
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            slide.shapes.add_textbox(0, 0, Inches(3), Inches(1)).text_frame.text = text
        output = BytesIO()
        deck.save(output)
        source = output.getvalue()

        def texts(data):
            return [s.shapes[0].text_frame.text for s in Presentation(BytesIO(data)).slides]

        off = pptx.veil(source, self.store, slides=[1], mode="all")
        self.assertEqual(texts(off.data)[1], "Owner: Kim Minsu")
        result = pptx.veil(source, self.store, slides=[1], mode="all", repeat_all=True)
        first, second = texts(result.data)
        self.assertEqual(first, f"[[veilkit:{result.keyset_id}:1]]")
        self.assertEqual(second, f"Owner: {first}")
        self.assertIn("unselected_slides", result.surface_report.omitted)
        self.assertEqual(
            texts(pptx.unveil(result.data, result.keyset_id, self.store)),
            ["Kim Minsu", "Owner: Kim Minsu"],
        )
        redacted = pptx.redact(source, slides=[1], mode="all", style="label", repeat_all=True)
        self.assertEqual(texts(redacted), ["[ALL]", "Owner: [ALL]"])

    def test_docx_comments_and_properties_receive_the_body_token(self):
        from docx import Document
        from veilkit import docx

        document = Document()
        paragraph = document.add_paragraph("Kim Minsu")
        document.add_comment(paragraph.runs, text="Ask Kim Minsu", author="Reviewer")
        document.core_properties.title = "Kim Minsu"
        output = BytesIO()
        document.save(output)
        source = output.getvalue()

        off = docx.veil(source, self.store, mode="all")
        self.assertIn("Ask Kim Minsu", _member(off.data, "word/comments.xml"))
        result = docx.veil(
            source, self.store, mode="all", token_mode="semantic", repeat_all=True
        )
        token = Document(BytesIO(result.data)).paragraphs[0].text
        self.assertRegex(token, r"\AVK_[0-9a-f]{8}_ALL_1\Z")
        self.assertIn(f"Ask {token}", _member(result.data, "word/comments.xml"))
        self.assertEqual(Document(BytesIO(result.data)).core_properties.title, token)
        for name in ("word/comments.xml", "word/document.xml", "docProps/core.xml"):
            self.assertNotIn("Kim Minsu", _member(result.data, name))

        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(Document(BytesIO(restored)).paragraphs[0].text, "Kim Minsu")
        self.assertIn("Ask Kim Minsu", _member(restored, "word/comments.xml"))
        self.assertEqual(Document(BytesIO(restored)).core_properties.title, "Kim Minsu")
        self.assertNotIn("Kim Minsu", _member(docx.redact(source, mode="all", repeat_all=True), "word/comments.xml"))

    def test_whole_unit_whitespace_is_kept_so_repeats_share_its_token(self):
        from docx import Document
        from veilkit import docx

        document = Document()
        paragraph = document.add_paragraph("Kim Minsu ")
        document.add_comment(paragraph.runs, text="Ask Kim Minsu", author="Reviewer")
        output = BytesIO()
        document.save(output)
        source = output.getvalue()

        result = docx.veil(
            source, self.store, mode="all", token_mode="semantic", repeat_all=True
        )
        body = Document(BytesIO(result.data)).paragraphs[0].text
        self.assertRegex(body, r"\AVK_[0-9a-f]{8}_ALL_1 \Z")
        self.assertIn(f"Ask {body.strip()}", _member(result.data, "word/comments.xml"))
        restored = docx.unveil(result.data, result.keyset_id, self.store)
        self.assertEqual(Document(BytesIO(restored)).paragraphs[0].text, "Kim Minsu ")

    def test_xlsx_conditional_formats_and_pivot_caches_fail_closed(self):
        from openpyxl import Workbook
        from openpyxl.formatting.rule import FormulaRule
        from veilkit import xlsx

        book = Workbook()
        sheet = book.active
        sheet.title = "Data"
        sheet.append(["Name", "Note"])
        sheet.append(["Kim Minsu", "ann@example.org"])
        sheet.conditional_formatting.add("B2:B3", FormulaRule(formula=['A2="Kim Minsu"']))
        output = BytesIO()
        book.save(output)
        with self.assertRaisesRegex(ValueError, "residual original") as raised:
            xlsx.veil(output.getvalue(), self.store, columns=["Name"], mode="all", repeat_all=True)
        self.assertNotIn("Kim Minsu", str(raised.exception))

        from openpyxl.worksheet.table import Table, TableFormula

        book = Workbook()
        sheet = book.active
        sheet.append(["Name", "Flag"])
        sheet.append(["ann@example.org", 1])
        table = Table(displayName="People", ref="A1:B2")
        table._initialise_columns()
        table.tableColumns[1].calculatedColumnFormula = TableFormula(
            attr_text='IF([@Name]="ann@example.org",1,0)'
        )
        sheet.add_table(table)
        output = BytesIO()
        book.save(output)
        with self.assertRaisesRegex(ValueError, "residual original"):
            xlsx.veil(output.getvalue(), self.store)

        self.assertNotIn("pivot_caches", xlsx.veil(_workbook(), self.store).surface_report.unsupported)
        pivot = _pivot_workbook("ann@example.org")
        with self.assertRaisesRegex(ValueError, "residual original"):
            xlsx.veil(pivot, self.store)
        report = xlsx.veil(_pivot_workbook("Lee Jiwon"), self.store).surface_report
        self.assertIn("pivot_caches", report.unsupported)

    def test_hwpx_package_title_receives_the_section_token(self):
        from veilkit import hwpx

        source = _hwpx("Kim Minsu", "Kim Minsu")
        off = hwpx.veil(source, self.store, mode="all")
        self.assertIn("<opf:title>Kim Minsu</opf:title>", _member(off.data, "Contents/content.hpf"))
        result = hwpx.veil(source, self.store, mode="all", repeat_all=True)
        token = f"[[veilkit:{result.keyset_id}:1]]"
        self.assertIn(f"<opf:title>{token}</opf:title>", _member(result.data, "Contents/content.hpf"))
        self.assertIn(token, _member(result.data, "Contents/section0.xml"))
        restored = hwpx.unveil(result.data, result.keyset_id, self.store)
        self.assertIn("<opf:title>Kim Minsu</opf:title>", _member(restored, "Contents/content.hpf"))
        self.assertIn("Kim Minsu", _member(restored, "Contents/section0.xml"))
        redacted = hwpx.redact(source, mode="all", repeat_all=True)
        self.assertNotIn("Kim Minsu", _member(redacted, "Contents/content.hpf"))

    def test_repeat_all_requires_mode_all_and_a_boolean(self):
        from docx import Document
        from veilkit import docx, hwpx, pptx, xlsx, xlsx_bulk

        output = BytesIO()
        Document().save(output)
        sources = {docx: output.getvalue(), hwpx: _hwpx("x", "y"), xlsx: _workbook()}
        from pptx import Presentation

        output = BytesIO()
        Presentation().save(output)
        sources[pptx] = output.getvalue()
        for module, source in sources.items():
            modes = ("detect", "all_cells") if module is xlsx else ("detect",)
            for mode in modes:
                with self.subTest(module=module.__name__, mode=mode):
                    with self.assertRaisesRegex(ValueError, "repeat_all requires mode='all'"):
                        module.veil(source, self.store, mode=mode, repeat_all=True)
                    with self.assertRaisesRegex(ValueError, "repeat_all requires mode='all'"):
                        module.redact(source, mode=mode, repeat_all=True)
            with self.subTest(module=module.__name__, value="non-bool"):
                with self.assertRaisesRegex(ValueError, "repeat_all must be a boolean"):
                    module.veil(source, self.store, mode="all", repeat_all=1)
        with self.assertRaisesRegex(ValueError, "do not support repeat_all"):
            xlsx_bulk.veil(sources[xlsx], self.store, repeat_all=True)

    def test_default_output_is_unchanged_by_the_new_option(self):
        from docx import Document
        from veilkit import docx, xlsx

        document = Document()
        document.add_paragraph("Kim Minsu")
        document.core_properties.title = "Kim Minsu"
        output = BytesIO()
        document.save(output)
        cases = (
            (docx, output.getvalue(), {}),
            (xlsx, _workbook(), {"columns": ["Name"]}),
        )
        for module, source, options in cases:
            with self.subTest(module=module.__name__):
                stores = [
                    SQLiteKeysetStore(self.path.with_name(f"{module.__name__}-{n}"), plaintext=True)
                    for n in range(2)
                ]
                with patch("veilkit.masking.uuid4", return_value=_FIXED):
                    omitted = module.veil(source, stores[0], mode="all", **options)
                    explicit = module.veil(
                        source, stores[1], mode="all", repeat_all=False, **options
                    )
                self.assertEqual(_members(omitted.data), _members(explicit.data))
                self.assertEqual(omitted.surface_report, explicit.surface_report)


class VeilFilenameTests(_StoreCase):
    def _round_trip(self, name, **options):
        result = veil_filename(name, self.store, **options)
        self.assertEqual(veilkit.unveil(result.text, result.keyset_id, self.store), name)
        self.assertLessEqual(len(result.text.encode("utf-8")), 255)
        self.assertIsNone(re.search(r'[<>:"/\\|?*\x00-\x1f]', result.text))
        return result

    def test_extension_is_kept_and_underscores_separate_words(self):
        cases = (
            ("Minutes ann@example.org.pdf", r"Minutes VK_[0-9a-f]{8}_EMAIL_1\.pdf"),
            ("report_ann@example.org.pdf", r"VK_[0-9a-f]{8}_EMAIL_1\.pdf"),
            ("backup ann@example.org.tar.gz", r"backup VK_[0-9a-f]{8}_EMAIL_1\.tar\.gz"),
            ("Kim Minsu - notes.docx", r"VK_[0-9a-f]{8}_PERSON_1 - notes\.docx"),
            ("Kim_Minsu_contract.docx", r"VK_[0-9a-f]{8}_PERSON_1\.docx"),
            ("plain notes.docx", r"plain notes\.docx"),
            (".env", r"\.env"),
        )
        for name, expected in cases:
            with self.subTest(name=name):
                result = self._round_trip(name, detector=_person)
                self.assertRegex(result.text, rf"\A{expected}\Z")

    def test_value_reaching_into_a_false_extension_is_masked(self):
        result = self._round_trip("contact ann@example.org")
        self.assertRegex(result.text, r"\Acontact VK_[0-9a-f]{8}_EMAIL_1\Z")

    def test_invalid_names_are_rejected_without_echo(self):
        for name in ("", ".", "..", "a/ann@example.org", "a\\ann@example.org",
                     "ann@example.org\x00.pdf", "ann@example.org\n.pdf",
                     "ann@example.org\x7f.pdf", "ann@example.org .pdf", "\ud800.pdf"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as raised:
                    veil_filename(name, self.store)
                self.assertNotIn("ann@example.org", str(raised.exception))
        with self.assertRaises(TypeError):
            veil_filename(b"ann@example.org.pdf", self.store)

    def test_result_longer_than_255_bytes_is_rejected_without_echo(self):
        name = "가" * 78 + " a@example.org.txt"
        self.assertLessEqual(len(name.encode("utf-8")), 255)
        with self.assertRaisesRegex(ValueError, "255 UTF-8 bytes") as raised:
            veil_filename(name, self.store)
        self.assertNotIn("example", str(raised.exception))

    def test_only_semantic_tokens_are_accepted(self):
        with self.assertRaisesRegex(ValueError, "semantic TokenProfile"):
            veil_filename("ann@example.org.pdf", self.store, token_profile=TokenProfile.key())
        with self.assertRaisesRegex(ValueError, "token_mode='semantic'"):
            veil_filename("ann@example.org.pdf", VeilSession(self.store))
        result = self._round_trip(
            "ann@example.org.pdf", token_profile=TokenProfile.semantic("ACME")
        )
        self.assertRegex(result.text, r"\AACME_[0-9a-f]{8}_EMAIL_1\.pdf\Z")

    @unittest.skipUnless(find_spec("docx"), "Install python-docx")
    def test_session_shares_the_document_token(self):
        from docx import Document
        from veilkit import docx

        session = VeilSession(self.store, token_mode="semantic")
        document = Document()
        document.add_paragraph("Send to ann@example.org")
        output = BytesIO()
        document.save(output)
        veiled = docx.veil(output.getvalue(), session)
        body = Document(BytesIO(veiled.data)).paragraphs[0].text
        token = body.removeprefix("Send to ")

        result = veil_filename("Minutes ann@example.org.docx", session)
        self.assertEqual(result.keyset_id, veiled.keyset_id)
        self.assertEqual(result.text, f"Minutes {token}.docx")
        self.assertEqual(
            veilkit.unveil(result.text, result.keyset_id, self.store),
            "Minutes ann@example.org.docx",
        )
        self.assertEqual(session.unveil(result.text), "Minutes ann@example.org.docx")


if __name__ == "__main__":
    unittest.main()
