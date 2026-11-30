"""Visit user text in serialized Office copies for repeat edits and verification."""

import re
from collections.abc import Callable
from functools import lru_cache
from io import BytesIO
from itertools import chain
from typing import TYPE_CHECKING
from zipfile import ZipFile

from lxml import etree

from .._detection import _untokenized_ranges
from .._edits import EditText, TextEdit, apply_edits
from ..known_values import KnownValueMatcher
from . import _office_links
from ._shared import (
    MAX_EXPANDED_BYTES,
    MAX_ZIP_ENTRIES,
    check_zip,
    rewrite_text_nodes,
    text_groups,
)

if TYPE_CHECKING:
    from ..masking import _Pseudonymizer

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
_HH = "{http://www.hancom.co.kr/hwpml/2011/head}"
_OPF = "{http://www.idpf.org/2007/opf/}"
_CORE = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_EXT = "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}"
_VT = "{http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes}"
_PROPERTY_TEXT = (
    {_CORE + field for field in ("keywords", "lastModifiedBy", "category", "contentStatus")}
    | {
        _DC + field
        for field in (
            "title",
            "subject",
            "creator",
            "description",
            "identifier",
            "language",
        )
    }
    | {_EXT + field for field in ("Manager", "Company", "HyperlinkBase")}
    | {_VT + field for field in ("lpstr", "lpwstr", "bstr")}
)
_WORD_WRAPPERS = {
    _W + local
    for local in (
        "r",
        "hyperlink",
        "del",
        "ins",
        "moveFrom",
        "moveTo",
        "sdt",
        "sdtContent",
        "smartTag",
        "customXml",
        "fldSimple",
    )
}
_HEADER_FOOTER = {
    _S + role
    for role in (
        "oddHeader",
        "oddFooter",
        "evenHeader",
        "evenFooter",
        "firstHeader",
        "firstFooter",
    )
}
_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_CUSTOM = "{http://schemas.openxmlformats.org/officeDocument/2006/custom-properties}"
_USER_TEXT = _PROPERTY_TEXT | {
    _W + "t",
    _W + "delText",
    _A + "t",
    _S + "t",
    _S + "author",
    _HP + "stringParam",
    _HP + "shapeComment",
    _OPF + "title",
    _OPF + "meta",
}
# These values can affect references or executable expressions. A known
# original in one of them must fail verification instead of breaking the file.
_REFERENCE_TEXT = {
    _S + "f",
    _S + "formula1",
    _S + "formula2",
    _S + "definedName",
    _W + "instrText",
    _C + "f",
}
_REFERENCE_ATTRIBUTES = {
    (_S + "sheet", "name"),
    (_W + "fldSimple", _W + "instr"),
    (_CUSTOM + "property", "name"),
}
_HEADER_CODE = re.compile(r'&(?:"[^"]*"|K[0-9a-fA-F]{6}|[0-9]+|[A-Za-z&])?')


def _replace(text: str, edit: EditText) -> str:
    edits = edit(text, False)
    return apply_edits(text, edits) if edits else text


def _word(root, edit, grouped):
    from .docx import _MARKUP, _NO_BREAK_HYPHEN, _SOFT_HYPHEN, _read_runs, _write_group

    def inline(parent):
        for child in parent:
            if child.tag in {_W + "t", _W + "delText", _NO_BREAK_HYPHEN, _SOFT_HYPHEN}:
                yield child
            elif child.tag in _WORD_WRAPPERS:
                yield from inline(child)
            elif child.tag not in _MARKUP:
                yield None

    changed = False
    for paragraph in root.iter(_W + "p"):
        if (
            len(paragraph) == 1
            and paragraph[0].tag == _W + "r"
            and len(paragraph[0]) == 1
            and paragraph[0][0].tag == _W + "t"
        ):
            node = paragraph[0][0]
            grouped.add(node)
            if node.text and (edits := edit(node.text, False)):
                _write_group([node], [node], node.text, edits)
                changed = True
            continue
        for nodes in text_groups(inline(paragraph)):
            grouped.update(nodes)
            runs = _read_runs(nodes)
            text = "".join(run.text or "" for run in runs)
            if edits := edit(text, False):
                _write_group(nodes, runs, text, edits)
                changed = True
    return changed


def _rich_strings(root, edit, grouped):
    changed = False
    for node in root.iter(_S + "si", _S + "is", _S + "text"):
        # Phonetic annotations have their own text and coordinate system.
        if len(node) == 1 and node[0].tag == _S + "t":
            nodes = [node[0]]
        else:
            nodes = node.xpath("./s:t|./s:r/s:t", namespaces={"s": _S[1:-1]})
        grouped.update(nodes)
        if nodes and rewrite_text_nodes(nodes, edit):
            if len("".join(child.text or "" for child in nodes).encode("utf-16-le")) > 65534:
                raise ValueError("Rewritten XLSX text exceeds the cell limit")
            if node.find(_S + "rPh") is not None:
                raise ValueError("Cannot update repeated values in a phonetic XLSX string")
            changed = True
    return changed


def _hwpx(root, edit, _grouped):
    from .hwpx import _paragraphs

    changed = False
    for _, paragraph, groups in _paragraphs(root):
        paragraph_changed = False
        for nodes in groups:
            paragraph_changed |= rewrite_text_nodes(nodes, edit)
        if paragraph_changed:
            for cache in paragraph.findall(_HP + "linesegarray"):
                paragraph.remove(cache)
            changed = True
    return changed


def _header_footer(text, edit):
    # Keep formatting switches in place. A page/date field or a change of
    # header section breaks a visible text unit; a style switch does not.
    class Segment:
        def __init__(self, text, raw=None):
            self.text = self.original = text
            self.raw = text if raw is None else raw

        def encoded(self):
            return self.raw if self.text == self.original else self.text.replace("&", "&&")

    output = []
    group = []
    offset = 0
    for code in _HEADER_CODE.finditer(text):
        piece = Segment(text[offset : code.start()])
        output.append(piece)
        group.append(piece)
        if code[0] in {"&", "&&"}:
            literal = Segment("&", code[0])
            group.append(literal)
            output.append(literal)
        else:
            output.append(code[0])
        if code[0] in {"&L", "&C", "&R", "&P", "&N", "&D", "&T", "&A", "&Z", "&F"}:
            rewrite_text_nodes(group, edit)
            group = []
        offset = code.end()
    piece = Segment(text[offset:])
    output.append(piece)
    rewrite_text_nodes([*group, piece], edit)
    return "".join(piece if isinstance(piece, str) else piece.encoded() for piece in output)


_ATTRIBUTE_OWNERS = etree.XPath(
    "//*[@w:author or @w:initials or @w:tooltip]",
    namespaces={"w": _W[1:-1]},
)
_SCALARS = (
    _USER_TEXT
    | _HEADER_FOOTER
    | _REFERENCE_TEXT
    | {tag for tag, _ in _REFERENCE_ATTRIBUTES}
    | {_S + "v", _C + "v", _S + "hyperlink", _S + "dataValidation", _HH + "trackChangeAuthor"}
)


def _edit_xml(root, kind, edit, check_reference, custom_data):
    grouped = set()
    changed = {"docx": _word, "xlsx": _rich_strings, "hwpx": _hwpx}[kind](root, edit, grouped)
    for paragraph in root.iter(_A + "p"):
        for nodes in text_groups(
            child.find(_A + "t") if child.tag == _A + "r" else None for child in paragraph
        ):
            grouped.update(nodes)
            changed |= rewrite_text_nodes(nodes, edit)
    if custom_data and check_reference:
        nodes = root.iter()
    else:
        # The parsers have already handled grouped runs. Select scalar user
        # text and attribute owners without walking every style and row in Python.
        attribute_owners = chain(_ATTRIBUTE_OWNERS(root), root.iter("{*}docPr", "{*}cNvPr"))
        nodes = chain(
            (node for node in root.iter(*_SCALARS) if node not in grouped),
            (node for node in attribute_owners if node.tag not in _SCALARS or node in grouped),
        )
    for node in nodes:
        tag = node.tag
        if not isinstance(tag, str):
            continue
        parent = node.getparent()
        textual = tag in _USER_TEXT or (
            parent is not None
            and (
                (tag == _S + "v" and parent.get("t") == "str")
                or (
                    tag == _C + "v"
                    and parent.getparent() is not None
                    and parent.getparent().tag in {_C + "strCache", _C + "strLit"}
                )
            )
        )
        if node.text:
            if check_reference and (
                tag in _REFERENCE_TEXT
                or custom_data
                or (tag == _S + "v" and parent is not None and parent.get("t", "n") == "n")
            ):
                check_reference(node.text)
            if tag in _HEADER_FOOTER:
                updated = _header_footer(node.text, edit)
            elif textual and node not in grouped:
                updated = _replace(node.text, edit)
            else:
                updated = node.text
            if updated != node.text:
                node.text = updated
                changed = True
        for attr in tuple(node.attrib):
            if check_reference and ((tag, attr) in _REFERENCE_ATTRIBUTES or custom_data):
                check_reference(node.attrib[attr])
            user_value = (
                attr in {_W + "author", _W + "initials", _W + "tooltip"}
                or (tag == _S + "hyperlink" and attr in {"display", "tooltip"})
                or (
                    tag == _S + "dataValidation"
                    and attr in {"prompt", "promptTitle", "error", "errorTitle"}
                )
                or (tag == _OPF + "meta" and attr == "content")
                or (tag == _HH + "trackChangeAuthor" and attr == "name")
                or (
                    etree.QName(tag).localname in {"docPr", "cNvPr"}
                    and attr in {"name", "descr", "title"}
                )
            )
            if user_value and (updated := _replace(node.attrib[attr], edit)) != node.attrib[attr]:
                node.set(attr, updated)
                changed = True
    return changed


def visit(
    data: bytes,
    kind: str,
    edit: EditText | None,
    *,
    edit_target: Callable[[str, str, str], str] | None = None,
    check_reference: Callable[[str], None] | None = None,
    inspect_embeddings: bool = False,
) -> bytes:
    entries, expanded = check_zip(data)
    updates = {}
    with ZipFile(BytesIO(data)) as source:
        for name in source.namelist():
            if kind == "hwpx" and name.casefold().startswith("preview/"):
                raise ValueError("Stale HWPX preview in candidate copy")
            lower = name.lower()
            if (
                inspect_embeddings
                and lower.endswith(".xlsx")
                and "embeddings" in lower.split("/")[:-1]
            ):
                # Nested XML inspection is read-only, one level deep, with
                # the same total inflation budget as a single Office package.
                workbook = source.read(name)
                inner_entries, inner_size = check_zip(workbook)
                entries += inner_entries
                expanded += inner_size
                if entries > MAX_ZIP_ENTRIES or expanded > MAX_EXPANDED_BYTES:
                    raise ValueError("Embedded workbooks exceed Office package expansion limits")
                visit(
                    workbook, "xlsx", edit, edit_target=edit_target, check_reference=check_reference
                )
                continue
            relationship = lower.endswith(".rels")
            if relationship and edit_target is None:
                continue
            if not relationship and (edit is None or not name.lower().endswith((".xml", ".hpf"))):
                continue
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            root = etree.fromstring(source.read(name), parser=parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError("Cannot inspect Office text with a DTD")
            if relationship:
                changed = False
                for rel in root.iter(
                    "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
                ):
                    if rel.get("TargetMode") == "External":
                        target = rel.get("Target", "")
                        updated = edit_target(target, name, rel.get("Id", ""))
                        if updated != target:
                            rel.set("Target", updated)
                            changed = True
            else:
                changed = _edit_xml(
                    root, kind, edit, check_reference, name.startswith("customXml/")
                )
            if changed:
                updates[name] = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
        if not updates:
            return data
        buffer = BytesIO()
        with ZipFile(buffer, "w") as target:
            for info in source.infolist():
                raw = updates.get(info.filename)
                target.writestr(info, source.read(info) if raw is None else raw)
            target.comment = source.comment
    result = buffer.getvalue()
    check_zip(result)
    return result


def protect(
    source: bytes,
    kind: str,
    rewrite: Callable[[bytes, EditText], bytes],
    veiler: "_Pseudonymizer",
) -> bytes:
    # A detector may be stateful. Retain its decisions from a single scan,
    # including partial spans which can overlap a longer known original.
    detected: dict[str, set[tuple[int, int]]] = {}
    originals: set[str] = set()
    veiler.document_values = originals

    def collect(text: str, whole: bool) -> list[TextEdit]:
        edits = veiler.edits(text, whole)
        if edits:
            detected.setdefault(text, set()).update((start, end) for start, end, _ in edits)
        return edits

    candidate = rewrite(source, collect)
    if not originals:
        return candidate
    matcher = KnownValueMatcher(originals)

    # Prefixes, labels and token gaps recur across thousands of rows. Bound
    # both retained text size and lifetime to this one document.
    @lru_cache(maxsize=512)
    def short_matches(text):
        return matcher.residues(text)

    def matches(text):
        return short_matches(text) if len(text) <= 256 else matcher.residues(text)

    def repeats(text):
        for offset, limit in _untokenized_ranges(text):
            for start, end in matches(text[offset:limit]):
                yield offset + start, offset + end

    # Expand a direct detection only when an overlapping known value reaches
    # outside it. Disjoint occurrences belong to the document-wide pass.
    replay_needed = False
    effective = set()
    for text, direct in detected.items():
        expanded = sorted(direct)
        # A space-free original cannot overlap across whitespace on either
        # side. In that common case the initial writer already has full spans.
        if any(
            (start and (matcher._has_space_key or not text[start - 1].isspace()))
            or (end < len(text) and (matcher._has_space_key or not text[end].isspace()))
            for start, end in expanded
        ):
            found = iter(repeats(text))
            repeat = next(found, None)
            for index, (start, end) in enumerate(expanded):
                while repeat and repeat[1] <= start:
                    repeat = next(found, None)
                while repeat and repeat[0] < end:
                    start = min(start, repeat[0])
                    end = max(end, repeat[1])
                    if repeat[1] >= expanded[index][1]:
                        break
                    repeat = next(found, None)
                expanded[index] = (start, end)
        merged = []
        for start, end in expanded:
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        effective.update(
            text[start:end]
            for start, end in merged
            if (start, end) not in direct or text[start:end] in originals
        )
        if set(merged) != direct:
            replay_needed = True
            detected[text] = set(merged)

    if replay_needed:
        originals = effective
        matcher = KnownValueMatcher(originals)
        short_matches.cache_clear()
        veiler.ordinals.clear()

        def replay(text: str, _: bool) -> list[TextEdit]:
            return [
                (start, end, veiler.token(text[start:end]))
                for start, end in sorted(detected.get(text, ()))
            ]

        candidate = rewrite(source, replay)

    additional = set()

    def replace(text: str, _: bool) -> list[TextEdit]:
        edits = []
        for start, end in repeats(text):
            value = text[start:end]
            if value not in originals:
                additional.add(value)
            edits.append((start, end, veiler.token(value)))
        return edits

    def mask_link(target, member, identifier):
        return _office_links.mask_target(target, member, identifier, repeats, veiler)

    candidate = visit(candidate, kind, replace, edit_target=mask_link)
    if additional:
        matcher = KnownValueMatcher(originals | additional)
        short_matches.cache_clear()

    def verify(text: str, _: bool) -> list[TextEdit]:
        for start, end in _untokenized_ranges(text):
            if matches(text[start:end]):
                raise ValueError("Document contains a residual original value")
        return []

    def verify_link(target, member, identifier):
        _office_links.check_target(target, verify)
        return target

    visit(
        candidate,
        kind,
        verify,
        check_reference=matcher.reject_residue,
        edit_target=verify_link,
        inspect_embeddings=True,
    )
    return candidate


def restore_links(data, kind, keyset_id, originals):
    restore = _office_links.restorer(keyset_id, originals)
    return visit(data, kind, None, edit_target=restore) if restore else data
