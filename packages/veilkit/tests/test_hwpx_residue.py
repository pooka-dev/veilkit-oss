import json
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fixtures.hwpx_reviewed_share import check_residue, generate


class HwpxResidueTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.candidate = self.directory / "candidate.hwpx"
        self.markers = self.directory / "markers.json"
        self.markers.write_text(json.dumps(generate.MARKERS), encoding="utf-8")

    def run_checker(self, data, status, exit_code):
        self.candidate.write_bytes(data)
        result = subprocess.run(
            [sys.executable, "-I", "-S", check_residue.__file__, self.candidate, self.markers],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        for value in generate.MARKERS.values():
            self.assertNotIn(value, result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], status)
        return report

    def with_members(self, members):
        buffer = BytesIO()
        with ZipFile(BytesIO(generate.package("clean-control"))) as source, ZipFile(buffer, "w") as target:
            for info in source.infolist():
                target.writestr(info, members.pop(info.filename, source.read(info)))
            for name, content in members.items():
                target.writestr(name, content)
        return buffer.getvalue()

    def test_clean_candidate(self):
        self.assertEqual(
            self.run_checker(generate.package("clean-control"), "clean", 0),
            {"status": "clean", "findings": [], "uninspected": []},
        )

    def test_source_seeds_are_detected_at_their_locations(self):
        report = self.run_checker(generate.package("seeded-surfaces"), "residue", 1)
        findings = {finding["marker"]: finding for finding in report["findings"]}
        self.assertEqual(set(findings), set(generate.MARKERS) - {"embedded-image"})
        expected = {
            "body": ("joined-runs", "/sec[1]/p[1]"),
            "header": ("text", "/header[1]/subList[1]/"),
            "footer": ("text", "/footer[1]/subList[1]/"),
            "footnote": ("text", "/footNote[1]/subList[1]/"),
            "table": ("text", "/tbl[1]/tr[1]/tc[1]/"),
            "memo": ("text", "/fieldBegin[1]/subList[1]/"),
            "memo-property": ("text", "/fieldBegin[1]/parameters[1]/"),
            "deleted-text": ("tail", "/deleteBegin[1]"),
            "revision-author": ("attribute", "/trackChangeAuthor[1]/@name"),
            "author": ("text", "/metadata[1]/meta[1]"),
            "normalized-metadata": ("attribute", "/metadata[1]/meta[2]/@content"),
            "preview-text": ("plain-text", ""),
            "preview-image": ("raw-bytes", ""),
            "archive-comment": ("archive-comment", ""),
            "member-comment": ("member-comment", ""),
        }
        for marker, (surface, location) in expected.items():
            with self.subTest(marker=marker):
                self.assertEqual(findings[marker]["surface"], surface)
                self.assertIn(location, findings[marker]["location"])
        self.assertEqual(report["uninspected"], [
            {"member": "Preview/PrvImage.png", "surface": "member-content"},
        ])

    def test_opaque_member_blocks_even_without_byte_match(self):
        self.assertEqual(self.run_checker(
            self.with_members({"BinData/object.bin": b"opaque bytes"}), "uninspected", 1,
        )["uninspected"], [{"member": "BinData/object.bin", "surface": "member-content"}])
        report = self.run_checker(generate.package("embedded-image"), "residue", 1)
        self.assertEqual([item["marker"] for item in report["findings"]], ["embedded-image"])
        self.assertEqual(report["uninspected"][0]["member"], "BinData/image1.png")

    def test_marker_moved_to_another_member_or_zip_name_fails(self):
        marker = generate.MARKERS["body"]
        escaped = marker.upper().replace("@", "%40")
        xml = f'<!--{marker}--><other href="mailto:{escaped}"/><?note {marker}?>'
        report = self.run_checker(self.with_members({
            "other.xml": xml.encode("utf-16"), f"private/{escaped}.xml": "<other/>",
        }), "residue", 1)
        self.assertEqual({item["surface"] for item in report["findings"]}, {
            "attribute", "comment", "processing-instruction", "zip-name",
        })
        self.assertNotIn(escaped, json.dumps(report))
        self.assertEqual({item["member"] for item in report["findings"]}, {
            "other.xml", "[ZIP member 8]",
        })

    def test_does_not_join_across_paragraphs_or_visible_controls(self):
        local, domain = generate.MARKERS["body"].split("@")
        section = (
            f'<hs:sec xmlns:hs="{generate.HS}" xmlns:hp="{generate.HP}">'
            + generate.paragraph(generate.run(f"{local}@"))
            + generate.paragraph(generate.run(domain))
            + generate.paragraph(generate.run(f"{local}@<hp:tab/>{domain}"))
            + '</hs:sec>'
        )
        self.run_checker(self.with_members({"Contents/section0.xml": section}), "clean", 0)

    def test_bad_zip_crc_empty_file_and_empty_zip(self):
        empty_zip = BytesIO()
        with ZipFile(empty_zip, "w"):
            pass
        good = generate.package("clean-control")
        public = generate.PUBLIC_TEXT.encode()
        corrupt = good.replace(public, b"X" * len(public), 1)
        for data in (b"not a zip", good[:-1], corrupt, b"", empty_zip.getvalue()):
            with self.subTest(length=len(data)):
                self.run_checker(data, "error", 2)

    def test_bad_xml_and_dtd_fail_in_any_xml_member(self):
        for xml in ("<broken>", "<!DOCTYPE x [<!ENTITY sample 'value'>]><x>&sample;</x>"):
            with self.subTest(xml=xml):
                self.run_checker(self.with_members({"extra.hpf": xml}), "error", 2)

    def test_empty_or_invalid_marker_manifest_fails(self):
        for manifest in ("", "{}", '{"id":" "}', '{"id":"one","id":"two"}', '{"id":"\\ud800"}'):
            with self.subTest(manifest=manifest):
                self.markers.write_text(manifest, encoding="utf-8")
                self.run_checker(generate.package("clean-control"), "error", 2)
