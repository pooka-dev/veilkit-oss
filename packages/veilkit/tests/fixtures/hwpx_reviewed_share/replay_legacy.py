"""Measure the existing HWPX key-mode adapter against the synthetic probes."""

import argparse
import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from veilkit import SQLiteKeysetStore
from veilkit.documents import hwpx

from check_residue import check_package, read_markers
from generate import HP, PUBLIC_TEXT

_PREVIEW_REFERENCE_PARTS = (
    "META-INF/container.xml", "META-INF/manifest.xml", "Contents/content.hpf",
)


def observe_package(data):
    with ZipFile(BytesIO(data)) as archive:
        section = ET.fromstring(archive.read("Contents/section0.xml"))
        namespaces = {"hp": HP}
        body = section.find("hp:p", namespaces)
        text = "".join(node.text or "" for node in body.findall("hp:run/hp:t", namespaces))
        preview_references = {}
        for part in _PREVIEW_REFERENCE_PARTS:
            root = ET.fromstring(archive.read(part))
            preview_references[part] = sum(
                "preview/" in value.casefold() or (key == "idref" and value == "preview")
                for node in root.iter()
                for key, value in node.attrib.items()
            )
        images = {
            name: sha256(archive.read(name)).hexdigest()
            for name in archive.namelist() if name.startswith("BinData/")
        }
        return {
            "public_text_present": PUBLIC_TEXT in text,
            "body_styles": [body.get("paraPrIDRef"), [
                run.get("charPrIDRef") for run in body.findall("hp:run", namespaces)
            ]],
            "table_cells": [
                [cell.get("colAddr"), cell.get("rowAddr")]
                for cell in section.findall(".//hp:tbl/hp:tr/hp:tc/hp:cellAddr", namespaces)
            ],
            "preview_members": [name for name in archive.namelist() if name.startswith("Preview/")],
            "preview_references_in_fixture": preview_references,
            "archive_comment_present": bool(archive.comment),
            "member_comments": sum(bool(info.comment) for info in archive.infolist()),
            "embedded_file_sha256": images,
        }


def replay(directory, markers, store, case):
    path = directory / f"{case}.hwpx"
    source = path.read_bytes()
    veiled = hwpx.veil(source, store, mode="detect", token_mode="key")
    restored = hwpx.unveil(veiled.data, veiled.keyset_id, store, token_mode="key")
    veiled_path = directory / f"{case}.legacy-veiled.hwpx"
    restored_path = directory / f"{case}.legacy-restored.hwpx"
    veiled_path.write_bytes(veiled.data)
    restored_path.write_bytes(restored)
    return {
        "source_unchanged": path.read_bytes() == source,
        "source_sha256": sha256(source).hexdigest(),
        "source": {"scan": check_package(path, markers), "structure": observe_package(source)},
        "legacy_veiled": {
            "scan": check_package(veiled_path, markers), "structure": observe_package(veiled.data),
        },
        "legacy_restored": {
            "scan": check_package(restored_path, markers), "structure": observe_package(restored),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture_directory", type=Path)
    directory = parser.parse_args().fixture_directory
    markers = read_markers(directory / "markers.json")
    with TemporaryDirectory() as temp:
        store = SQLiteKeysetStore(Path(temp) / "synthetic.sqlite3", plaintext=True)
        report = {
            case: replay(directory, markers, store, case)
            for case in ("seeded-surfaces", "embedded-image")
        }
    (directory / "legacy-baseline.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
