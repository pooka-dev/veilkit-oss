"""Veil native OWPML text in a HWPX package."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from posixpath import join, normpath
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

from lxml import etree

from .._detection import Detector, DictionaryMatcher
from .._edits import EditText
from .._keyset_store import KeysetReader, KeysetWriter
from .._policy import DetectionPolicy, MaskMode, _whole_mode
from .._tokens import TokenMode
from ..masking import PseudonymizedFile, _Pseudonymizer, _veil_file
from ..restoration import _unveil_file
from ._shared import check_zip, rewrite_text_nodes

_HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
_SEC = "{http://www.hancom.co.kr/hwpml/2011/section}sec"
_OCF = "{urn:oasis:names:tc:opendocument:xmlns:container}"
_OPF = "{http://www.idpf.org/2007/opf/}"
_MANIFEST = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"
_XMLENC = "{http://www.w3.org/2001/04/xmlenc#}EncryptedData"
_MIMETYPE = b"application/hwp+zip"
_PACKAGE = "Contents/content.hpf"
_CONTAINER = "META-INF/container.xml"
_FILE_MANIFEST = "META-INF/manifest.xml"
_SECTION_PART = re.compile(r"Contents/section[0-9]+\.xml")


@dataclass(slots=True)
class _TextSlot:
    element: etree._Element
    tail: bool = False

    @property
    def text(self) -> str | None:
        return self.element.tail if self.tail else self.element.text

    @text.setter
    def text(self, value: str | None) -> None:
        if self.tail:
            self.element.tail = value
        else:
            self.element.text = value


def _parse(raw: bytes, expected: str) -> etree._Element:
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True
    )
    try:
        root = etree.fromstring(raw, parser)
    except etree.XMLSyntaxError:
        raise ValueError("Invalid HWPX XML") from None
    if root.getroottree().docinfo.doctype:
        raise ValueError("HWPX XML with a DTD is unsupported")
    if root.tag != expected:
        raise ValueError("Invalid HWPX XML root")
    if next(root.iter(_XMLENC), None) is not None:
        raise ValueError("Encrypted HWPX content is unsupported")
    return root


def _serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


def _text_slots(paragraph: etree._Element) -> Iterator[_TextSlot | None]:
    for run in paragraph:
        if run.tag != _HP + "run":
            yield None
            continue
        for element in run:
            if element.tag != _HP + "t":
                yield None
                continue
            if element.text:
                yield _TextSlot(element)
            for control in element:
                yield None
                if control.tail:
                    yield _TextSlot(control, tail=True)


def _rewrite_section(raw: bytes, edit: EditText) -> bytes:
    root = _parse(raw, _SEC)
    for paragraph in root.iter(_HP + "p"):
        group: list[_TextSlot] = []
        changed = False
        for slot in _text_slots(paragraph):
            if slot is None:
                if group:
                    changed = rewrite_text_nodes(group, edit) or changed
                    group.clear()
            else:
                group.append(slot)
        if group:
            changed = rewrite_text_nodes(group, edit) or changed
        if changed:
            for cache in paragraph.findall(_HP + "linesegarray"):
                paragraph.remove(cache)
    return _serialize(root)


def _preview_member(path: str) -> bool:
    normalized = normpath(path.lstrip("/")).casefold()
    return normalized == "preview" or normalized.startswith("preview/")


def _preview_reference(value: str, base: str = "") -> bool:
    reference = urlsplit(value)
    if reference.scheme or reference.netloc:
        return False
    path = unquote(reference.path)
    return _preview_member(path) or _preview_member(join(base, path))


def _rewrite_container(raw: bytes) -> bytes:
    root = _parse(raw, _OCF + "container")
    rootfiles = list(root.iter(_OCF + "rootfile"))
    if not any(part.get("full-path") == _PACKAGE for part in rootfiles):
        raise ValueError("Missing HWPX package root reference")
    for part in rootfiles:
        if _preview_reference(part.get("full-path", "")):
            part.getparent().remove(part)
    return _serialize(root)


def _rewrite_package(raw: bytes) -> bytes:
    root = _parse(raw, _OPF + "package")
    removed_ids: set[str] = set()
    for item in list(root.iter(_OPF + "item")):
        if _preview_reference(item.get("href", ""), "Contents"):
            if identifier := item.get("id"):
                removed_ids.add(identifier)
            item.getparent().remove(item)
    for item in list(root.iter(_OPF + "itemref")):
        if item.get("idref") in removed_ids:
            item.getparent().remove(item)
    return _serialize(root)


def _rewrite_file_manifest(raw: bytes) -> bytes:
    root = _parse(raw, _MANIFEST + "manifest")
    if next(root.iter(_MANIFEST + "encryption-data"), None) is not None:
        raise ValueError("Encrypted HWPX content is unsupported")
    for entry in list(root.iter(_MANIFEST + "file-entry")):
        if _preview_reference(entry.get(_MANIFEST + "full-path", "")):
            entry.getparent().remove(entry)
    return _serialize(root)


def _rewrite(data: bytes, edit: EditText) -> bytes:
    check_zip(data)
    output = BytesIO()
    try:
        with (
            ZipFile(BytesIO(data)) as source,
            ZipFile(output, "w", compression=ZIP_DEFLATED) as target,
        ):
            names = source.namelist()
            if not {"mimetype", _PACKAGE, _CONTAINER}.issubset(names) or not any(
                _SECTION_PART.fullmatch(name) for name in names
            ):
                raise ValueError("HWPX package is missing required parts")
            if any(normpath(name) != name.rstrip("/") for name in names):
                raise ValueError("HWPX package contains an ambiguous member name")
            if source.read("mimetype") != _MIMETYPE:
                raise ValueError("Invalid HWPX media type")

            container = _rewrite_container(source.read(_CONTAINER))
            package = _rewrite_package(source.read(_PACKAGE))
            manifest = (
                _rewrite_file_manifest(source.read(_FILE_MANIFEST))
                if _FILE_MANIFEST in names
                else None
            )

            target.writestr("mimetype", _MIMETYPE, compress_type=ZIP_STORED)
            for name in names:
                if name == "mimetype" or _preview_member(name):
                    continue
                if _SECTION_PART.fullmatch(name):
                    raw = _rewrite_section(source.read(name), edit)
                elif name == _CONTAINER:
                    raw = container
                elif name == _PACKAGE:
                    raw = package
                elif name == _FILE_MANIFEST and manifest is not None:
                    raw = manifest
                else:
                    raw = source.read(name)
                target.writestr(name, raw)
    except (BadZipFile, ZlibError):
        raise ValueError("Invalid or unsupported HWPX package") from None

    result = output.getvalue()
    check_zip(result)
    return result


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    mode: MaskMode = "pii",
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Replace detected text in HWPX sections using one persisted keyset."""
    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
        token_mode=token_mode,
        detector=detector,
    )
    return _veil_file(data, store, _rewrite, veiler, kind="hwpx")


def unveil(
    data: bytes, keyset_id: str, store: KeysetReader, *, token_mode: TokenMode = "key"
) -> bytes:
    """Restore HWPX section tokens or recover the original file in length mode."""
    return _unveil_file(
        data, keyset_id, store, _rewrite, kind="hwpx", token_mode=token_mode
    )


pseudonymize = veil
restore = unveil
