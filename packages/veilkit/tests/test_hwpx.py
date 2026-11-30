import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

try:
    from lxml import etree
except ImportError as error:
    raise unittest.SkipTest("Install veilkit[hwpx]") from error

from veilkit import DetectionPolicy, SQLiteKeysetStore, hwpx
from veilkit.documents import TextMatch

_NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
    "ocf": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf/",
    "odf": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
}
_SECTION = "Contents/section0.xml"
_MIMETYPE = b"application/hwp+zip"
_PACKAGE = "Contents/content.hpf"
_CONTAINER = "META-INF/container.xml"
_MANIFEST = "META-INF/manifest.xml"
_HEADER = b'<head xmlns="http://www.hancom.co.kr/hwpml/2011/head"/>'
_CONTAINER_XML = (
    f'<ocf:container xmlns:ocf="{_NS["ocf"]}">'
    '<ocf:rootfiles><ocf:rootfile full-path="Contents/content.hpf"/>'
    '<ocf:rootfile full-path="Preview/PrvText.txt" media-type="text/plain"/></ocf:rootfiles>'
    "</ocf:container>"
)
_PACKAGE_XML = (
    f'<opf:package xmlns:opf="{_NS["opf"]}"><opf:manifest>'
    '<opf:item id="section0" href="section0.xml"/>'
    '<opf:item id="preview" href="../Preview/PrvText.txt"/>'
    '</opf:manifest><opf:spine><opf:itemref idref="section0"/>'
    '<opf:itemref idref="preview"/></opf:spine></opf:package>'
)
_MANIFEST_XML = (
    f'<odf:manifest xmlns:odf="{_NS["odf"]}">'
    '<odf:file-entry odf:full-path="Contents/section0.xml"/>'
    '<odf:file-entry odf:full-path="/Preview/PrvImage.png"/>'
    "</odf:manifest>"
)


def _section(inner: str) -> str:
    return f'<hs:sec xmlns:hs="{_NS["hs"]}" xmlns:hp="{_NS["hp"]}">{inner}</hs:sec>'


def _make_hwpx(section: str, **overrides: bytes | str) -> bytes:
    members = {
        _SECTION: section,
        "mimetype": _MIMETYPE,
        _CONTAINER: _CONTAINER_XML,
        _PACKAGE: _PACKAGE_XML,
        _MANIFEST: _MANIFEST_XML,
        "Contents/header.xml": _HEADER,
        "Preview/PrvText.txt": b"sample@example.org",
        "Preview/PrvImage.png": b"synthetic preview",
    }
    members.update(overrides)
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.comment = b"sample@example.org"
        for name, data in members.items():
            member = ZipInfo(name)
            member.comment = b"sample@example.org"
            archive.writestr(member, data, compress_type=ZIP_DEFLATED)
    return output.getvalue()


class HwpxTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "keysets.sqlite3"
        self.store = SQLiteKeysetStore(self.path, plaintext=True)

    def test_preview_uses_editable_sections_and_preserves_control_boundaries(self):
        source = _make_hwpx(_section(
            "<hp:p><hp:run><hp:t>sample@</hp:t></hp:run>"
            "<hp:run><hp:t>example.org</hp:t></hp:run></hp:p>"
            "<hp:p><hp:run><hp:t>other@<hp:tab/>example.org</hp:t></hp:run></hp:p>"
        ))
        with patch("veilkit.documents.hwpx._write_section", side_effect=AssertionError):
            self.assertEqual(
                hwpx.preview(source), (TextMatch(_SECTION, "p1.1", 0, 18, "EMAIL"),)
            )

    def test_mapped_ipv6_across_runs_preserves_port(self):
        source = _make_hwpx(_section(
            "<hp:p><hp:run><hp:t>서버 [::ffff:192.</hp:t></hp:run>"
            "<hp:run><hp:t>0.2.12]:443</hp:t></hp:run></hp:p>"
        ))
        result = hwpx.pseudonymize(source, self.store)
        restored = hwpx.restore(result.data, result.keyset_id, self.store)
        for data, expected in (
            (result.data, f"서버 [[[veilkit:{result.keyset_id}:1]]]:443"),
            (restored, "서버 [::ffff:192.0.2.12]:443"),
        ):
            with ZipFile(BytesIO(data)) as archive:
                root = etree.fromstring(archive.read(_SECTION))
            self.assertEqual("".join(root.xpath(".//hp:t/text()", namespaces=_NS)), expected)


    def test_length_masks_visible_text_and_keeps_previews_in_the_original_only(self):
        original = "예시 상태"
        text = f"진단명: {original}; 금액: 42"
        source = _make_hwpx(
            _section(f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>")
        )
        policy = DetectionPolicy(regions=["EU"], languages=["ko"])
        result = hwpx.veil(source, self.store, policy=policy, token_mode="length")
        with ZipFile(BytesIO(result.data)) as archive:
            root = etree.fromstring(archive.read(_SECTION))
            self.assertEqual(root.find(".//hp:t", _NS).text, "진단명: XXXXX; 금액: 42")
            self.assertNotIn("Preview/PrvText.txt", archive.namelist())
        self.assertEqual(
            hwpx.unveil(result.data, result.keyset_id, self.store, token_mode="length"),
            source,
        )

    def test_policy_and_full_text_scope_round_trip(self):
        text = "진단명: 예시 상태; 금액: 42"
        data = _make_hwpx(_section(f"<hp:p><hp:run><hp:t>{text}</hp:t></hp:run></hp:p>"))
        policy = DetectionPolicy(regions=["EU"], languages=["ko"])
        for mode in ("pii", "all"):
            with self.subTest(mode=mode):
                result = hwpx.veil(data, self.store, policy=policy, mode=mode)
                token = f"[[veilkit:{result.keyset_id}:1]]"
                expected = f"진단명: {token}; 금액: 42" if mode == "pii" else token
                with ZipFile(BytesIO(result.data)) as archive:
                    root = etree.fromstring(archive.read(_SECTION))
                    self.assertEqual(root.find(".//hp:t", _NS).text, expected)
                restored = hwpx.unveil(result.data, result.keyset_id, self.store)
                with ZipFile(BytesIO(restored)) as archive:
                    root = etree.fromstring(archive.read(_SECTION))
                    self.assertEqual(root.find(".//hp:t", _NS).text, text)

    def test_split_runs_restore_in_first_run_and_drop_previews(self):
        source = _make_hwpx(
            _section(
                '<hp:p paraPrIDRef="2"><hp:run charPrIDRef="4"><hp:t>문의 sample@'
                '</hp:t></hp:run><hp:run charPrIDRef="5"><hp:t>example.org 확인'
                "</hp:t></hp:run><hp:linesegarray/></hp:p>"
                "<hp:p><hp:run><hp:t>일반 문장</hp:t></hp:run><hp:linesegarray/></hp:p>"
            )
        )
        result = hwpx.pseudonymize(source, self.store)
        token = f"[[veilkit:{result.keyset_id}:1]]"
        with ZipFile(BytesIO(result.data)) as archive:
            names = archive.namelist()
            self.assertEqual(names[0], "mimetype")
            self.assertEqual(archive.getinfo("mimetype").compress_type, ZIP_STORED)
            self.assertEqual(archive.read("mimetype"), _MIMETYPE)
            self.assertTrue(all(not name.startswith("Preview/") for name in names))
            self.assertNotIn(b"PrvText", archive.read(_PACKAGE))
            self.assertNotIn(b'itemref idref="preview"', archive.read(_PACKAGE))
            self.assertNotIn(b"PrvImage", archive.read(_MANIFEST))
            container = etree.fromstring(archive.read(_CONTAINER))
            self.assertEqual(
                container.xpath(".//ocf:rootfile/@full-path", namespaces=_NS),
                [_PACKAGE],
            )
            self.assertEqual(archive.read("Contents/header.xml"), _HEADER)
            self.assertFalse(archive.comment)
            self.assertTrue(all(not member.comment for member in archive.infolist()))
            root = etree.fromstring(archive.read(_SECTION))
            changed, unchanged = root.findall("hp:p", _NS)
            self.assertEqual(changed.get("paraPrIDRef"), "2")
            self.assertEqual(
                changed.xpath("hp:run/@charPrIDRef", namespaces=_NS), ["4", "5"]
            )
            self.assertEqual(
                changed.xpath("hp:run/hp:t/text()", namespaces=_NS),
                [f"문의 {token}", " 확인"],
            )
            self.assertIsNone(changed.find("hp:linesegarray", _NS))
            self.assertIsNotNone(unchanged.find("hp:linesegarray", _NS))

        restored = hwpx.restore(
            result.data, result.keyset_id, SQLiteKeysetStore(self.path, plaintext=True)
        )
        with ZipFile(BytesIO(restored)) as archive:
            root = etree.fromstring(archive.read(_SECTION))
            self.assertEqual(
                root.xpath("hp:p[1]/hp:run/hp:t/text()", namespaces=_NS),
                ["문의 sample@example.org", " 확인"],
            )

    def test_tables_sections_and_inline_controls(self):
        source = _make_hwpx(
            _section(
                "<hp:p><hp:run><hp:t>sample@<hp:lineBreak/>example.org</hp:t></hp:run>"
                "<hp:run><hp:tbl><hp:tr><hp:tc><hp:subList><hp:p>"
                "<hp:run><hp:t>010-</hp:t></hp:run><hp:run><hp:t>0000-0000</hp:t></hp:run>"
                "</hp:p></hp:subList></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>"
            ),
            **{
                "Contents/section1.xml": _section(
                    "<hp:p><hp:run><hp:t>전화<hp:tab/>010-0000-0000</hp:t></hp:run></hp:p>"
                )
            },
        )
        result = hwpx.pseudonymize(source, self.store)
        token = f"[[veilkit:{result.keyset_id}:1]]"
        with ZipFile(BytesIO(result.data)) as archive:
            outer = etree.fromstring(archive.read(_SECTION))
            inner = outer.find(".//hp:tc/hp:subList/hp:p", _NS)
            self.assertEqual(
                outer.xpath("hp:p/hp:run/hp:t//text()", namespaces=_NS),
                ["sample@", "example.org"],
            )
            self.assertEqual(
                "".join(inner.xpath(".//hp:t/text()", namespaces=_NS)), token
            )
            following = etree.fromstring(archive.read("Contents/section1.xml"))
            self.assertEqual(following.find(".//hp:tab", _NS).tail, token)

    def test_malformed_xml_does_not_commit_a_partial_keyset(self):
        valid = _section(
            "<hp:p><hp:run><hp:t>sample@example.org</hp:t></hp:run></hp:p>"
        )
        source = _make_hwpx(valid, **{"Contents/section1.xml": "<broken>"})
        with self.assertRaisesRegex(ValueError, "Invalid HWPX XML"):
            hwpx.pseudonymize(source, self.store)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM keysets").fetchone(), (0,)
            )

    def test_rejects_dtd_and_encrypted_manifest(self):
        valid = _section(
            "<hp:p><hp:run><hp:t>sample@example.org</hp:t></hp:run></hp:p>"
        )
        with self.assertRaisesRegex(ValueError, "DTD"):
            hwpx.pseudonymize(
                _make_hwpx("<!DOCTYPE sec [<!ELEMENT sec ANY>]>" + valid), self.store
            )
        encrypted = _MANIFEST_XML.replace(
            "</odf:manifest>",
            '<odf:file-entry odf:full-path="Contents/header.xml">'
            "<odf:encryption-data/></odf:file-entry></odf:manifest>",
        )
        with self.assertRaisesRegex(ValueError, "Encrypted"):
            hwpx.pseudonymize(_make_hwpx(valid, **{_MANIFEST: encrypted}), self.store)

    def test_rejects_oversized_member_count_and_wrong_media_type(self):
        valid = _section("<hp:p/>")
        with self.assertRaisesRegex(ValueError, "expansion limits"):
            hwpx.pseudonymize(
                _make_hwpx(valid, **{f"extra/{index}": b"" for index in range(2049)}),
                self.store,
            )
        with self.assertRaisesRegex(ValueError, "media type"):
            hwpx.pseudonymize(
                _make_hwpx(valid, mimetype=b"application/zip"), self.store
            )
