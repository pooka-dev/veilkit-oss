"""Veil text runs in a Word document."""

from collections.abc import Iterator
from dataclasses import replace
from io import BytesIO
from typing import Literal
from zipfile import BadZipFile

from docx import Document
from docx.document import Document as WordDocument
from docx.opc.exceptions import OpcError
from docx.oxml.exceptions import InvalidXmlError
from docx.parts.hdrftr import FooterPart, HeaderPart
from lxml.etree import XMLSyntaxError, _Element

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, TextEdit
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
from ._shared import apply_text_node_edits, check_zip, text_groups

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_P = _W + "p"
_T = _W + "t"
_NO_BREAK_HYPHEN = _W + "noBreakHyphen"
_SOFT_HYPHEN = _W + "softHyphen"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_INLINE = {_W + name for name in ("r", "hyperlink")}
_MARKUP = {
    _W + name
    for name in (
        "pPr",
        "rPr",
        "bookmarkStart",
        "bookmarkEnd",
        "commentRangeStart",
        "commentRangeEnd",
        "proofErr",
    )
}
_UNSUPPORTED_ANCESTORS = {
    _W + name
    for name in (
        "del",
        "ins",
        "moveFrom",
        "moveTo",
        "fldSimple",
        "txbxContent",
        "drawing",
        "object",
    )
} | {"{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"}


class _InlineHyphen:
    def __init__(self, text: str) -> None:
        self.text: str | None = text


def _inline_text(element: _Element) -> Iterator[_Element | None]:
    for child in element:
        if child.tag in (_T, _NO_BREAK_HYPHEN, _SOFT_HYPHEN):
            yield child
        elif child.tag in _INLINE:
            yield from _inline_text(child)
        elif child.tag not in _MARKUP:
            yield None


def _remove_covered_soft_hyphens(
    nodes: list[_Element],
    previous: list[str | None],
    edits: list[TextEdit],
) -> None:
    offset = 0
    index = 0
    for node, value in zip(nodes, previous, strict=True):
        if node.tag == _SOFT_HYPHEN:
            while index < len(edits) and edits[index][1] <= offset:
                index += 1
            if index < len(edits) and edits[index][0] < offset < edits[index][1]:
                node.getparent().remove(node)
        offset += len(value or "")


def _read_runs(nodes: list[_Element]) -> list[_Element | _InlineHyphen]:
    editable: list[_Element | _InlineHyphen] = []
    for node in nodes:
        if node.tag == _NO_BREAK_HYPHEN:
            editable.append(_InlineHyphen("-"))
        elif node.tag == _SOFT_HYPHEN:
            editable.append(_InlineHyphen(""))
        else:
            editable.append(node)
    return editable


def _write_group(
    nodes: list[_Element],
    editable: list[_Element | _InlineHyphen],
    text: str,
    edits: list[TextEdit],
) -> None:
    previous = [part.text for part in editable]
    _remove_covered_soft_hyphens(nodes, previous, edits)
    apply_text_node_edits(editable, text, edits)
    for node, part, original in zip(nodes, editable, previous, strict=True):
        text = part.text
        if text == original:
            continue
        if node.tag == _NO_BREAK_HYPHEN:
            if not text:
                node.getparent().remove(node)
                continue
            node.tag = _T
            node.text = text
        if text and (text[0].isspace() or text[-1].isspace()):
            node.set(_XML_SPACE, "preserve")


def _paragraphs(root: _Element) -> Iterator[tuple[str, list[_Element]]]:
    if root.getroottree().docinfo.doctype:
        raise ValueError("DOCX text parts with DTDs are unsupported")
    for number, paragraph in enumerate(root.iter(_P), 1):
        if any(
            parent.tag in _UNSUPPORTED_ANCESTORS for parent in paragraph.iterancestors()
        ):
            continue
        for index, group in enumerate(text_groups(_inline_text(paragraph)), 1):
            yield f"p{number}.{index}", group


def _load(data: bytes) -> WordDocument:
    check_zip(data)
    try:
        return Document(BytesIO(data))
    except (
        BadZipFile,
        InvalidXmlError,
        KeyError,
        OpcError,
        XMLSyntaxError,
        ValueError,
    ):
        raise ValueError("Invalid or unsupported DOCX document") from None


def _stories(document: WordDocument) -> Iterator[tuple[str, _Element]]:
    root = document.element
    bodies = root.findall(_W + "body")
    if root.tag != _W + "document" or len(bodies) != 1:
        raise ValueError("DOCX document must contain one body")
    yield "body", bodies[0]
    counts = {"header": 0, "footer": 0}
    for part in document.part.package.parts:
        if isinstance(part, (HeaderPart, FooterPart)):
            role = "header" if isinstance(part, HeaderPart) else "footer"
            expected = _W + ("hdr" if role == "header" else "ftr")
            if part.element.tag != expected:
                raise ValueError("Invalid DOCX header or footer")
            counts[role] += 1
            yield f"{role}:{counts[role]}", part.element


def _groups(document: WordDocument) -> Iterator[tuple[str, str, list[_Element]]]:
    for name, story in _stories(document):
        for unit, nodes in _paragraphs(story):
            yield name, unit, nodes


def _save(document: WordDocument) -> bytes:
    output = BytesIO()
    document.save(output)
    result = output.getvalue()
    check_zip(result)
    return result


def _rewrite(data: bytes, edit: EditText) -> bytes:
    document = _load(data)
    for _, _, nodes in _groups(document):
        runs = _read_runs(nodes)
        text = "".join(run.text or "" for run in runs)
        if edits := edit(text, False):
            _write_group(nodes, runs, text, edits)
    return _save(document)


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
    """Find matches in supported Word text units without writing a document."""
    detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    units = (
        (part, unit, "".join(run.text or "" for run in _read_runs(nodes)))
        for part, unit, nodes in _groups(_load(data))
    )
    return preview_units(units, detect)


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    engine: Literal["python-docx"] = "python-docx",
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
    """Replace detected text in the document body, headers, and footers."""
    if engine != "python-docx":
        raise ValueError("DOCX engine must be python-docx")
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
    result = _veil_file(data, store, _rewrite, veiler, kind="docx")
    report = inspect_surfaces(
        data,
        "docx",
        covered=("body", "headers", "footers", "links", "properties"),
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    engine: Literal["python-docx"] = "python-docx",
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
    """One-way redact detected text in a DOCX document without a keyset store."""
    if engine != "python-docx":
        raise ValueError("DOCX engine must be python-docx")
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
    return _redact_file(data, _rewrite, redactor, kind="docx")


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    engine: Literal["python-docx"] = "python-docx",
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore Word text tokens or recover the original file in length mode."""
    if engine != "python-docx":
        raise ValueError("DOCX engine must be python-docx")
    return _unveil_file(
        data,
        keyset_id,
        store,
        _rewrite,
        kind="docx",
        token_mode=token_mode,
        token_profile=token_profile,
    )
