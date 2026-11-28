"""Pseudonymize text runs in a Word document."""

from collections.abc import Iterator
from functools import partial
from io import BytesIO
from typing import Literal
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.exceptions import OpcError
from docx.oxml.exceptions import InvalidXmlError
from docx.parts.hdrftr import FooterPart, HeaderPart
from lxml.etree import XMLParser, XMLSyntaxError, _Element, fromstring, tostring

from ._files import (
    EditText,
    PseudonymizedFile,
    check_zip,
    pseudonymize_file,
    restore_file,
    rewrite_text_nodes,
)
from ._keyset_store import KeysetStore
from ._text import TextEdit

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


def _edit_with_soft_hyphens(
    nodes: list[_Element],
    previous: list[str | None],
    edit: EditText,
    text: str,
    whole: bool,
) -> list[TextEdit]:
    edits = edit(text, whole)
    if not edits:
        return edits
    offset = 0
    index = 0
    for node, value in zip(nodes, previous, strict=True):
        if node.tag == _SOFT_HYPHEN:
            while index < len(edits) and edits[index][1] <= offset:
                index += 1
            if index < len(edits) and edits[index][0] < offset < edits[index][1]:
                node.getparent().remove(node)
        offset += len(value or "")
    return edits


def _edit_group(nodes: list[_Element], edit: EditText) -> None:
    if not nodes:
        return
    editable: list[_Element | _InlineHyphen] = []
    has_soft_hyphen = False
    for node in nodes:
        if node.tag == _NO_BREAK_HYPHEN:
            editable.append(_InlineHyphen("-"))
        elif node.tag == _SOFT_HYPHEN:
            editable.append(_InlineHyphen(""))
            has_soft_hyphen = True
        else:
            editable.append(node)
    previous = [part.text for part in editable]
    if has_soft_hyphen:
        edit = partial(_edit_with_soft_hyphens, nodes, previous, edit)
    if not rewrite_text_nodes(editable, edit):
        return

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


def _edit_story(root: _Element, edit: EditText) -> None:
    if root.getroottree().docinfo.doctype:
        raise ValueError("DOCX text parts with DTDs are unsupported")
    for paragraph in root.iter(_P):
        if any(
            parent.tag in _UNSUPPORTED_ANCESTORS for parent in paragraph.iterancestors()
        ):
            continue
        group: list[_Element] = []
        for node in _inline_text(paragraph):
            if node is None:
                _edit_group(group, edit)
                group.clear()
            else:
                group.append(node)
        _edit_group(group, edit)


def _rewrite(data: bytes, edit: EditText) -> bytes:
    check_zip(data)
    try:
        document = Document(BytesIO(data))
    except (
        BadZipFile,
        InvalidXmlError,
        KeyError,
        OpcError,
        XMLSyntaxError,
        ValueError,
    ):
        raise ValueError("Invalid or unsupported DOCX document") from None

    root = document.element
    bodies = root.findall(_W + "body")
    if root.tag != _W + "document" or len(bodies) != 1:
        raise ValueError("DOCX document must contain one body")
    _edit_story(bodies[0], edit)
    for part in document.part.package.parts:
        if isinstance(part, (HeaderPart, FooterPart)):
            expected = _W + ("hdr" if isinstance(part, HeaderPart) else "ftr")
            if part.element.tag != expected:
                raise ValueError("Invalid DOCX header or footer")
            _edit_story(part.element, edit)

    output = BytesIO()
    document.save(output)
    result = output.getvalue()
    check_zip(result)
    return result


def _rewrite_oxide(data: bytes, edit: EditText) -> bytes:
    try:
        from office_oxide import EditableDocument
    except ImportError:
        raise ImportError(
            "Install veilkit[docx-oxide] to select Office Oxide"
        ) from None

    replacements: dict[str, str] = {}

    def record(text: str, whole: bool) -> list[TextEdit]:
        edits = edit(text, whole)
        for start, stop, changed in edits:
            replacements[text[start:stop]] = changed
        return edits

    expected = _rewrite(data, record)
    try:
        document = EditableDocument.from_bytes(data, "docx")
        for original in sorted(replacements, key=len, reverse=True):
            document.replace_text(original, replacements[original])
        result = document.to_bytes()
    except (RuntimeError, TypeError, ValueError):
        raise ValueError("Office Oxide could not rewrite the DOCX") from None
    check_zip(result)
    with ZipFile(BytesIO(expected)) as reference, ZipFile(BytesIO(result)) as produced:
        if set(reference.namelist()) != set(produced.namelist()):
            raise ValueError("Office Oxide changed the DOCX package scope")
        for name in reference.namelist():
            target, observed = reference.read(name), produced.read(name)
            if target == observed:
                continue
            if name.endswith((".xml", ".rels")):
                try:
                    parser = XMLParser(
                        resolve_entities=False,
                        no_network=True,
                        remove_blank_text=name == "[Content_Types].xml"
                        or name.endswith(".rels"),
                    )
                    roots = [
                        fromstring(payload, parser) for payload in (target, observed)
                    ]
                    if not any(
                        root.getroottree().docinfo.doctype for root in roots
                    ) and tostring(roots[0], method="c14n") == tostring(
                        roots[1], method="c14n"
                    ):
                        continue
                except (XMLSyntaxError, ValueError):
                    pass
            raise ValueError(
                "Office Oxide output differs from the verified DOCX edit scope"
            )
    return result


_Engine = Literal["python-docx", "office-oxide"]


def _writer(engine: _Engine):
    if engine == "python-docx":
        return _rewrite
    if engine == "office-oxide":
        return _rewrite_oxide
    raise ValueError("DOCX engine must be python-docx or office-oxide")


def pseudonymize(
    data: bytes, store: KeysetStore, *, engine: _Engine = "python-docx"
) -> PseudonymizedFile:
    """Replace detected text in the document body, headers, and footers."""
    return pseudonymize_file(store, partial(_writer(engine), data))


def restore(
    data: bytes, keyset_id: str, store: KeysetStore, *, engine: _Engine = "python-docx"
) -> bytes:
    """Restore known tokens in the document body, headers, and footers."""
    return restore_file(keyset_id, store, partial(_writer(engine), data))
