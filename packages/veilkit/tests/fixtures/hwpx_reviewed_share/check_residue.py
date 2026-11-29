"""Check a HWPX package for known markers independently of Veilkit."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from unicodedata import normalize
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

_PARAGRAPH = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
_SECTION = "{http://www.hancom.co.kr/hwpml/2011/section}sec"
_CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
_PACKAGE = "Contents/content.hpf"
_ROOTS = {
    "META-INF/container.xml": _CONTAINER + "container",
    _PACKAGE: "{http://www.idpf.org/2007/opf/}package",
}
_ENCRYPTED_XML = {
    "{http://www.w3.org/2001/04/xmlenc#}EncryptedData",
    "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}encryption-data",
}
_SECTION_PATH = re.compile(r"Contents/section[0-9]+\.xml")
_XML_EXTENSIONS = {".xml", ".hpf", ".rdf", ".rels"}
_MAX_PACKAGE = 64 * 1024 * 1024
_MAX_MEMBER = 16 * 1024 * 1024
_MAX_MEMBERS = 2048


class InvalidInput(ValueError):
    pass


def _canonical(value):
    return normalize("NFKC", value).casefold()


def read_markers(path):
    def unique_object(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise InvalidInput("Duplicate marker ID")
        return data

    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise InvalidInput("Marker manifest exceeds size limit")
        markers = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise InvalidInput("Cannot read marker manifest as UTF-8 JSON") from None
    if not isinstance(markers, dict) or not 1 <= len(markers) <= 128:
        raise InvalidInput("Expected 1 to 128 marker IDs and values")
    for identifier, value in markers.items():
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", identifier)
            or not isinstance(value, str)
            or not _canonical(value).strip()
            or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
        ):
            raise InvalidInput("Invalid marker ID or value")
    return markers


class XMLTree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.annotations = []
        self.depth = 0

    def start(self, tag, attrs):
        self.depth += 1
        if self.depth > 80:
            raise InvalidInput("XML exceeds depth limit")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, public_id, system_id):
        raise InvalidInput("XML DTD is unsupported")

    def comment(self, text):
        self.annotations.append(("comment", text))

    def pi(self, target, text):
        self.annotations.append(("processing-instruction", f"{target} {text}"))

    def start_ns(self, prefix, uri):
        self.annotations.append(("namespace", f"{prefix} {uri}"))


def _run_text(paragraph):
    group = []
    for run in paragraph:
        if run.tag != _PARAGRAPH + "run":
            yield group
            group = []
            continue
        for text in run:
            if text.tag == _PARAGRAPH + "t":
                group.append(text.text or "")
                for control in text:
                    yield group
                    group = [control.tail or ""]
            else:
                yield group
                group = []
    yield group


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _xml_fields(element, path):
    if element.tag in _ENCRYPTED_XML:
        raise InvalidInput("Encrypted package XML is unsupported")
    yield path, "element-name", element.tag
    yield path, "text", element.text or ""
    yield path, "tail", element.tail or ""
    for name, value in element.attrib.items():
        yield path, "attribute-name", name
        yield f"{path}/@{_local(name)}", "attribute", value
    if element.tag == _PARAGRAPH + "p":
        for group in _run_text(element):
            if sum(bool(fragment) for fragment in group) > 1:
                yield path, "joined-runs", "".join(group)
    counts = Counter()
    for child in element:
        name = _local(child.tag)
        counts[name] += 1
        yield from _xml_fields(child, f"{path}/{name}[{counts[name]}]")


def _fields(name, raw):
    if Path(name).suffix.casefold() in _XML_EXTENSIONS:
        tree = XMLTree()
        try:
            root = ET.fromstring(raw, parser=ET.XMLParser(target=tree))
        except InvalidInput:
            raise
        except (ET.ParseError, UnicodeError, LookupError, ValueError):
            raise InvalidInput("Invalid package XML") from None
        expected = _SECTION if _SECTION_PATH.fullmatch(name) else _ROOTS.get(name)
        if expected and root.tag != expected:
            raise InvalidInput("Unexpected package XML root")
        if name == "META-INF/container.xml" and not any(
            element.get("full-path") == _PACKAGE for element in root.iter(_CONTAINER + "rootfile")
        ):
            raise InvalidInput("Missing container root reference")
        yield from _xml_fields(root, f"/{_local(root.tag)}[1]")
        for index, (surface, value) in enumerate(tree.annotations, 1):
            yield f"declaration[{index}]", surface, value
    elif name.casefold().endswith(".txt"):
        try:
            encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            value = raw.decode(encoding)
        except UnicodeError:
            return
        if "\0" not in value:
            yield "", "plain-text", value


class Inspection:
    def __init__(self, markers):
        self.markers = {identifier: _canonical(value) for identifier, value in markers.items()}
        self.encoded = {
            identifier: tuple(value.encode(encoding) for encoding in ("utf-8", "utf-16-le", "utf-16-be"))
            for identifier, value in markers.items()
        }
        self.findings = []
        self.uninspected = []

    def matching(self, value):
        canonical = _canonical(value)
        return [identifier for identifier, needle in self.markers.items() if needle in canonical]

    def add(self, identifiers, member, surface, location=""):
        for index, identifier in enumerate(identifiers):
            if index == 0 and location and self.matching(location):
                location = "[redacted XML path]"
            self.findings.append({
                "marker": identifier, "member": member, "surface": surface, "location": location,
            })

    def raw(self, value, member, surface):
        self.add(
            (identifier for identifier, variants in self.encoded.items() if any(v in value for v in variants)),
            member, surface,
        )

    def comment(self, value, member, surface):
        try:
            decoded = value.decode("utf-8-sig")
        except UnicodeError:
            decoded = value.decode("cp437")
        self.add(self.matching(decoded), member, surface)

    def inspect_member(self, archive, info, index):
        name = info.filename
        identifiers = sorted(set(self.matching(name)) | set(self.matching(unquote(name))))
        member = f"[ZIP member {index}]" if identifiers else name
        self.add(identifiers, member, "zip-name")
        self.comment(info.comment, member, "member-comment")
        if info.extra:
            self.raw(info.extra, member, "zip-extra")
            self.uninspected.append({"member": member, "surface": "zip-extra"})
        raw = archive.read(info)
        if name == "mimetype":
            if raw != b"application/hwp+zip":
                raise InvalidInput("Incorrect HWPX mimetype")
            return
        inspected = False
        for location, surface, value in _fields(name, raw):
            inspected = True
            identifiers = self.matching(value)
            if surface == "attribute" and "%" in value:
                identifiers = sorted(set(identifiers) | set(self.matching(unquote(value))))
            self.add(identifiers, member, surface, location)
        if not inspected and not (info.is_dir() and not raw):
            self.raw(raw, member, "raw-bytes")
            self.uninspected.append({"member": member, "surface": "member-content"})


def check_package(path, markers):
    inspection = Inspection(markers)
    try:
        with path.open("rb") as stream:
            if stream.seek(0, 2) > _MAX_PACKAGE:
                raise InvalidInput("Package exceeds size limit")
            with ZipFile(stream) as archive:
                infos = archive.infolist()
                names = {info.filename for info in infos}
                if not (set(_ROOTS) | {"mimetype"}) <= names or not any(
                    _SECTION_PATH.fullmatch(name) for name in names
                ):
                    raise InvalidInput("Missing required HWPX members")
                if len(names) != len(infos) or len(infos) > _MAX_MEMBERS:
                    raise InvalidInput("Duplicate members or too many members")
                if sum(info.file_size for info in infos) > _MAX_PACKAGE:
                    raise InvalidInput("Package exceeds expanded size limit")
                inspection.comment(archive.comment, "[archive]", "archive-comment")
                for index, info in enumerate(infos, 1):
                    name = info.orig_filename
                    if (
                        "\0" in name or "\\" in name
                        or any(part in {"", ".", ".."} for part in name.removesuffix("/").split("/"))
                        or info.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                        or info.file_size > _MAX_MEMBER or info.flag_bits & 1
                    ):
                        raise InvalidInput("Unsupported ZIP member path, size, encryption or compression")
                    inspection.inspect_member(archive, info, index)
    except (OSError, BadZipFile, EOFError, RuntimeError, ZlibError, UnicodeError):
        raise InvalidInput("Cannot read HWPX ZIP package") from None

    if inspection.findings:
        status = "residue"
    elif inspection.uninspected:
        status = "uninspected"
    else:
        status = "clean"
    return {"status": status, "findings": inspection.findings, "uninspected": inspection.uninspected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("markers", type=Path, help="UTF-8 JSON object mapping IDs to marker values")
    args = parser.parse_args()
    try:
        report = check_package(args.candidate, read_markers(args.markers))
    except InvalidInput as error:
        print(json.dumps({"status": "error", "error": str(error)}))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "clean" else 1


if __name__ == "__main__":
    raise SystemExit(main())
