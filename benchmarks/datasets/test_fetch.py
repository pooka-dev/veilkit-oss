"""Offline tests for the benchmark dataset fetcher.

Run from this directory:  python3 -m unittest -v test_fetch
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import fetch


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, link: str = ""):
        super().__init__(data)
        self.headers = {"Link": link} if link else {}


def blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


class RegistryTest(unittest.TestCase):
    def test_committed_registry_is_valid(self):
        entries = fetch.load_registry()
        self.assertTrue(entries)
        for entry in entries:
            self.assertIn(entry["license"], fetch.ALLOWED_LICENSES)

    def test_disallowed_license_is_rejected(self):
        entry = copy.deepcopy(fetch.load_registry()[0])
        entry["license"] = "CC-BY-NC-4.0"
        self.assertTrue(
            any("not allowed" in problem for problem in fetch.validate_entry(entry))
        )

    def test_unpinned_revision_is_rejected(self):
        entry = next(e for e in fetch.load_registry() if e["kind"] == "huggingface")
        entry = {**entry, "revision": "main"}
        self.assertTrue(
            any("full commit SHA" in problem for problem in fetch.validate_entry(entry))
        )

    def test_missing_attribution_is_rejected(self):
        entry = {**fetch.load_registry()[0], "attribution": ""}
        self.assertIn(
            f"{entry['name']}: missing attribution", fetch.validate_entry(entry)
        )

    def test_unsafe_paths_are_rejected(self):
        for path in ("../x", "/etc/passwd", "a/../b", ""):
            with self.assertRaises(fetch.FetchError):
                fetch.safe_relative(path)


class HuggingFacePlanTest(unittest.TestCase):
    def setUp(self):
        self.csv = "filename,license,source_url,attribution\nok.pdf,제1,https://s/1,기관 A\nno.pdf,제4,https://s/2,\n".encode()
        self.files = {
            "licenses.csv": self.csv,
            "pdfs/ok.pdf": b"%PDF-ok",
            "pdfs/no.pdf": b"%PDF-no",
            "pdfs/missing.pdf": b"%PDF-x",
            "README.md": b"readme",
            ".DS_Store": b"x",
        }
        page1 = [
            {"type": "file", "path": p, "size": len(d), "oid": blob_sha1(d)}
            for p, d in list(self.files.items())[:3]
        ]
        page2 = [
            {"type": "file", "path": p, "size": len(d), "oid": blob_sha1(d)}
            for p, d in list(self.files.items())[3:]
        ]
        self.entry = {
            "name": "demo",
            "repo": "org/demo",
            "revision": "a" * 40,
            "kind": "huggingface",
            "include": ["README.md", "licenses.csv", "pdfs/*"],
            "per_file_license": {
                "manifest": "licenses.csv",
                "prefix": "pdfs/",
                "filename_column": "filename",
                "license_column": "license",
                "source_column": "source_url",
                "attribution_column": "attribution",
                "allowed_licenses": {"제1": "KOGL-Type1"},
            },
        }
        tree = f"{fetch.HF}/api/datasets/org/demo/tree/{'a' * 40}?recursive=true&expand=false"

        def opener(url):
            if url == tree:
                return FakeResponse(
                    json.dumps(page1).encode(), '<https://next>; rel="next"'
                )
            if url == "https://next":
                return FakeResponse(json.dumps(page2).encode())
            path = url.split(f"/resolve/{'a' * 40}/", 1)[1]
            return FakeResponse(self.files[path])

        self.opener = opener

    def test_pagination_filter_and_per_file_license(self):
        remotes = fetch.plan_huggingface(self.entry, self.opener)
        paths = [remote.path for remote in remotes]
        self.assertEqual(paths, ["README.md", "licenses.csv", "pdfs/ok.pdf"])
        ok = remotes[-1]
        self.assertEqual(
            (ok.license, ok.attribution, ok.source_url),
            ("KOGL-Type1", "기관 A", "https://s/1"),
        )

    def test_fetch_verifies_and_writes_attribution(self):
        entry = {
            **self.entry,
            "title": "Demo",
            "creators": "Org",
            "source_url": "https://hf/demo",
            "license": "CC-BY-4.0",
            "license_url": "https://cc",
            "attribution": "Demo by Org",
            "citation": "Org (2026)",
            "group": "document",
        }
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            fetch.fetch(entry, dest, 1, None, [], self.opener, log=lambda *_: None)
            self.assertEqual((dest / "demo/pdfs/ok.pdf").read_bytes(), b"%PDF-ok")
            self.assertFalse((dest / "demo/pdfs/no.pdf").exists())
            notice = (dest / "ATTRIBUTION.md").read_text(encoding="utf-8")
            self.assertIn("Demo by Org", notice)
            self.assertIn("| pdfs/ok.pdf | KOGL-Type1 | 기관 A | https://s/1 |", notice)
            record = json.loads((dest / "demo/SOURCE.json").read_text(encoding="utf-8"))
            self.assertEqual(record["revision"], "a" * 40)

    def test_license_metadata_must_match_the_pinned_hash(self):
        def changed_license(url):
            if url.endswith("/licenses.csv"):
                with self.opener(url) as response:
                    return FakeResponse(response.read().replace(b"ok.pdf", b"no.pdf"))
            return self.opener(url)

        with self.assertRaisesRegex(
            fetch.FetchError, "hash mismatch while reading licenses"
        ):
            fetch.plan_huggingface(self.entry, changed_license)

    def test_selection_cannot_add_unapproved_asset_patterns(self):
        with self.assertRaisesRegex(fetch.FetchError, "approved registry patterns"):
            fetch.plan_huggingface(self.entry, self.opener, extra_include=["*"])

    def test_nested_symlink_is_rejected_before_writes(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as outside,
        ):
            dest = Path(directory)
            (dest / "demo").mkdir()
            (dest / "demo/pdfs").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(fetch.FetchError, "symbolic link"):
                fetch.fetch(
                    {**self.entry, "license": "CC-BY-4.0"},
                    dest,
                    1,
                    None,
                    [],
                    self.opener,
                    log=lambda *_: None,
                )
            self.assertEqual(list(Path(outside).iterdir()), [])
            self.assertFalse((dest / "demo/README.md").exists())

    def test_changed_selection_keeps_previous_records(self):
        entry = {
            **self.entry,
            "title": "Demo",
            "creators": "Org",
            "source_url": "https://hf/demo",
            "license": "CC-BY-4.0",
            "license_url": "https://cc",
            "attribution": "Demo by Org",
            "citation": "Org (2026)",
            "group": "document",
        }
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            fetch.fetch(entry, dest, 1, None, [], self.opener, log=lambda *_: None)
            record = dest / "demo/SOURCE.json"
            previous = record.read_bytes()
            with self.assertRaisesRegex(
                fetch.FetchError, "selection or revision changed"
            ):
                fetch.fetch(entry, dest, 1, 0, [], self.opener, log=lambda *_: None)
            self.assertEqual(record.read_bytes(), previous)
            self.assertTrue((dest / "demo/pdfs/ok.pdf").is_file())

    def test_repeated_partial_fetches_keep_attribution_for_every_verified_file(self):
        entry = {
            **self.entry,
            "title": "Demo",
            "creators": "Org",
            "source_url": "https://hf/demo",
            "license": "CC-BY-4.0",
            "license_url": "https://cc",
            "attribution": "Demo by Org",
            "citation": "Org (2026)",
            "group": "document",
        }
        self.files["pdfs/p.pdf"] = b"%PDF-b"
        self.files["pdfs/q.pdf"] = b"%PDF-c"
        self.files["licenses.csv"] += (
            "p.pdf,제1,https://s/b,Org B\nq.pdf,제1,https://s/c,Org C\n".encode()
        )
        self.setUp_tree_again()

        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            for broken in ("p.pdf", "q.pdf"):

                def opener(url, broken=broken):
                    return (
                        FakeResponse(b"%PDF-X")
                        if url.endswith("/" + broken)
                        else self.opener(url)
                    )

                with self.assertRaisesRegex(fetch.FetchError, "hash mismatch"):
                    fetch.fetch(entry, dest, 1, None, [], opener, log=lambda *_: None)
            notice = (dest / "demo/ATTRIBUTION.md").read_text(encoding="utf-8")
            record = json.loads((dest / "demo/SOURCE.json").read_bytes())
            self.assertEqual(
                {item["path"] for item in record["files"]},
                {"README.md", "licenses.csv", "pdfs/ok.pdf", "pdfs/p.pdf"},
            )
            self.assertIn("| pdfs/p.pdf | KOGL-Type1 | Org B |", notice)
            self.assertNotIn("| pdfs/q.pdf |", notice)
            fetch.fetch(entry, dest, 1, None, [], self.opener, log=lambda *_: None)
            self.assertTrue((dest / "demo/pdfs/q.pdf").is_file())

    def test_limit_caps_licensed_documents_only(self):
        self.files["pdfs/zz.pdf"] = b"%PDF-zz"
        self.csv += "zz.pdf,제1,https://s/3,기관 B\n".encode()
        self.files["licenses.csv"] = self.csv
        self.setUp_tree_again()
        remotes = fetch.plan_huggingface(self.entry, self.opener, limit=1)
        self.assertEqual(
            [r.path for r in remotes], ["README.md", "licenses.csv", "pdfs/ok.pdf"]
        )

    def setUp_tree_again(self):
        items = [
            {"type": "file", "path": p, "size": len(d), "oid": blob_sha1(d)}
            for p, d in self.files.items()
        ]
        tree = f"{fetch.HF}/api/datasets/org/demo/tree/{'a' * 40}?recursive=true&expand=false"
        files = self.files

        def opener(url):
            if url == tree:
                return FakeResponse(json.dumps(items).encode())
            return FakeResponse(files[url.split(f"/resolve/{'a' * 40}/", 1)[1]])

        self.opener = opener

    def test_corrupt_download_is_not_kept(self):
        remote = fetch.RemoteFile(
            path="x.bin",
            url="https://x",
            size=3,
            sha256=hashlib.sha256(b"abc").hexdigest(),
        )
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "x.bin"
            with self.assertRaises(fetch.FetchError):
                fetch.download(remote, target, lambda url: FakeResponse(b"abd"))
            self.assertFalse(target.exists())
            self.assertEqual([p.name for p in Path(directory).iterdir()], [])

    def test_budget_is_enforced(self):
        entry = {
            "name": "big",
            "kind": "files",
            "license": "MIT",
            "files": [
                {"path": "a", "url": "https://a", "size": 2_000_000, "sha256": "0" * 64}
            ],
        }
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaises(fetch.FetchError),
        ):
            fetch.fetch(
                entry,
                Path(directory),
                1,
                None,
                [],
                lambda url: None,
                log=lambda *_: None,
            )

    def test_nonfinite_budgets_do_not_contact_source(self):
        for cap in (float("nan"), float("inf")):
            with (
                self.subTest(cap=cap),
                tempfile.TemporaryDirectory() as directory,
                self.assertRaisesRegex(fetch.FetchError, "positive finite"),
            ):
                fetch.fetch(
                    self.entry,
                    Path(directory),
                    cap,
                    None,
                    [],
                    lambda _: self.fail("opened source"),
                )


class CliTest(unittest.TestCase):
    def test_unknown_dataset_is_refused(self):
        with self.assertRaises(SystemExit):
            fetch.main(["fetch", "ai4privacy-500k", "--dest", tempfile.gettempdir()])

    def test_destination_inside_repository_is_refused(self):
        with self.assertRaises(SystemExit):
            fetch.main(["fetch", "tab", "--dest", str(fetch.HERE)])


if __name__ == "__main__":
    unittest.main()
