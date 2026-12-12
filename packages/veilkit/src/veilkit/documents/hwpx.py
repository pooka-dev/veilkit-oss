"""Veil native OWPML text in a HWPX package."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from io import BytesIO
from posixpath import join, normpath
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

from lxml import etree

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText
from .._keyset_store import KeysetReader, KeysetWriter
from .._length import LengthWidth
from .._policy import MaskMode, Policy, _whole_mode
from .._tokens import TokenMode, TokenProfile
from ..masking import (
    RedactStyle,
    VeiledFile,
    _Pseudonymizer,
    _extract_session,
    _redact_file,
    _repeat_all,
    _veil_file,
)
from ..restoration import _unveil_file
from ._office_values import inspect_surfaces
from ._preview import TextMatch, document_detector, preview_units
from ._shared import check_zip, open_checked_zip, rewrite_text_nodes, text_groups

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


def _paragraphs(
    root: etree._Element,
) -> Iterator[tuple[int, etree._Element, Iterator[list[_TextSlot]]]]:
    for number, paragraph in enumerate(root.iter(_HP + "p"), 1):
        yield number, paragraph, text_groups(_text_slots(paragraph))


def _write_section(root: etree._Element, edit: EditText) -> bytes:
    for _, paragraph, groups in _paragraphs(root):
        changed = False
        for group in groups:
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


def _write_container(root: etree._Element) -> bytes:
    for part in list(root.iter(_OCF + "rootfile")):
        if _preview_reference(part.get("full-path", "")):
            part.getparent().remove(part)
    return _serialize(root)


def _write_package(root: etree._Element) -> bytes:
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


def _write_file_manifest(root: etree._Element) -> bytes:
    for entry in list(root.iter(_MANIFEST + "file-entry")):
        if _preview_reference(entry.get(_MANIFEST + "full-path", "")):
            entry.getparent().remove(entry)
    return _serialize(root)


@contextmanager
def _load_package(
    data: bytes,
) -> Iterator[
    tuple[ZipFile, list[str], etree._Element, etree._Element, etree._Element | None]
]:
    try:
        with open_checked_zip(data) as (source, _):
            names = source.namelist()
            if not {"mimetype", _PACKAGE, _CONTAINER}.issubset(names) or not any(
                _SECTION_PART.fullmatch(name) for name in names
            ):
                raise ValueError("HWPX package is missing required parts")
            if any(normpath(name) != name.rstrip("/") for name in names):
                raise ValueError("HWPX package contains an ambiguous member name")
            if source.read("mimetype") != _MIMETYPE:
                raise ValueError("Invalid HWPX media type")

            container = _parse(source.read(_CONTAINER), _OCF + "container")
            if not any(
                part.get("full-path") == _PACKAGE
                for part in container.iter(_OCF + "rootfile")
            ):
                raise ValueError("Missing HWPX package root reference")
            package = _parse(source.read(_PACKAGE), _OPF + "package")
            manifest = (
                _parse(source.read(_FILE_MANIFEST), _MANIFEST + "manifest")
                if _FILE_MANIFEST in names
                else None
            )
            if (
                manifest is not None
                and next(manifest.iter(_MANIFEST + "encryption-data"), None) is not None
            ):
                raise ValueError("Encrypted HWPX content is unsupported")
            yield source, names, container, package, manifest
    except (BadZipFile, ZlibError):
        raise ValueError("Invalid or unsupported HWPX package") from None


def _rewrite(data: bytes, edit: EditText) -> bytes:
    output = BytesIO()
    with _load_package(data) as (source, names, container, package, manifest):
        metadata = {
            _CONTAINER: _write_container(container),
            _PACKAGE: _write_package(package),
        }
        if manifest is not None:
            metadata[_FILE_MANIFEST] = _write_file_manifest(manifest)
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as target:
            target.writestr("mimetype", _MIMETYPE, compress_type=ZIP_STORED)
            for name in names:
                if name == "mimetype" or _preview_member(name):
                    continue
                if _SECTION_PART.fullmatch(name):
                    raw = _write_section(_parse(source.read(name), _SEC), edit)
                elif name in metadata:
                    raw = metadata[name]
                else:
                    raw = source.read(name)
                target.writestr(name, raw)
    result = output.getvalue()
    check_zip(result)
    return result


def preview(
    data: bytes,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
) -> tuple[TextMatch, ...]:
    """Find matches in OWPML text units without writing a document."""
    detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    with _load_package(data) as (source, names, _, _, _):
        units = (
            (name, f"p{number}.{index}", "".join(slot.text or "" for slot in group))
            for name in names
            if _SECTION_PART.fullmatch(name)
            for number, _, groups in _paragraphs(_parse(source.read(name), _SEC))
            for index, group in enumerate(groups, 1)
        )
        return preview_units(units, detect)


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    token_mode: TokenMode | None = None,
    token_profile: TokenProfile | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    repeat_all: bool = False,
) -> VeiledFile:
    """Replace detected text in HWPX sections using one persisted keyset."""
    veiler = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
        repeat_whole=_repeat_all(mode, repeat_all),
        token_mode=token_mode,
        token_profile=token_profile,
        preserve_newlines=preserve_newlines,
        width=width,
        detector=detector,
        allowlist=allowlist,
        session=_extract_session(store),
    )
    result = _veil_file(data, store, _rewrite, veiler, kind="hwpx")
    report = inspect_surfaces(
        data,
        "hwpx",
        covered=("sections", "links", "properties"),
        stripped=("linesegarray",),
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    style: RedactStyle = "length",
    label: str | None = None,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    repeat_all: bool = False,
) -> bytes:
    """One-way redact detected text in HWPX sections without a keyset store."""
    redactor = _Pseudonymizer(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        whole=_whole_mode(mode),
        repeat_whole=_repeat_all(mode, repeat_all),
        token_mode="length",
        preserve_newlines=preserve_newlines,
        width=width,
        redact_style=style,
        redact_label=label,
        detector=detector,
        allowlist=allowlist,
    )
    return _redact_file(data, _rewrite, redactor, kind="hwpx")


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore HWPX section tokens or recover the original file in length mode."""
    return _unveil_file(
        data,
        keyset_id,
        store,
        _rewrite,
        kind="hwpx",
        token_mode=token_mode,
        token_profile=token_profile,
    )
