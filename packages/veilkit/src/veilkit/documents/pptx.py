"""Reversible and one-way masking of editable DrawingML text in PowerPoint presentations."""

from collections.abc import Iterable
from dataclasses import replace
from functools import partial
from io import BytesIO
from posixpath import basename, dirname, join, normpath
from typing import Literal
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
from zlib import error as ZlibError

from lxml import etree

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher
from .._edits import EditText, apply_edits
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
from ._shared import check_zip, open_checked_zip, rewrite_text_nodes

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_R = "{" + _OFFICE_REL.rstrip("/") + "}"
_THUMBNAIL = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
_EP = "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}"
_EXTENDED = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
_PREFIX = "application/vnd.openxmlformats-officedocument.presentationml."
_MAIN = _PREFIX + "presentation.main+xml"
_SLIDE_TYPE = _PREFIX + "slide+xml"
_NOTES_TYPE = _PREFIX + "notesSlide+xml"
_COMMENTS_TYPE = _PREFIX + "comments+xml"
_COMMENT_AUTHORS_TYPE = _PREFIX + "commentAuthors+xml"
_STORIES = {
    _PREFIX + kind + "+xml": _P + root
    for kind, root in (
        ("slide", "sld"), ("slideLayout", "sldLayout"), ("slideMaster", "sldMaster"),
        ("notesSlide", "notes"), ("notesMaster", "notesMaster"), ("handoutMaster", "handoutMaster"),
    )
}
_STORY_RELS = {_OFFICE_REL + mime[len(_PREFIX):-4]: mime for mime in _STORIES}
_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_TABLE_URI = "http://schemas.openxmlformats.org/drawingml/2006/table"
UnsupportedAction = Literal["error", "report"]


def _parse(raw: bytes, expected: str) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True)
    root = etree.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype or root.tag != expected:
        raise ValueError("Unexpected or unsupported PPTX XML")
    return root


def _serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


def _story_paragraphs(
    root: etree._Element,
    relationships: dict[str, str],
    *,
    allow_unsupported: bool = False,
    found_unsupported: list[str] | None = None,
) -> list[list[etree._Element]]:
    if next(root.iter(_MATH + "oMath", _MATH + "oMathPara"), None) is not None:
        if not allow_unsupported:
            raise ValueError("PPTX Office Math equations are unsupported")
        if found_unsupported is not None:
            found_unsupported.append("math")
    for graphic in root.iter(_A + "graphicData"):
        uri = graphic.get("uri")
        if uri != _TABLE_URI:
            if not allow_unsupported:
                raise ValueError(
                    "PPTX supports text shapes, pictures and tables; unsupported graphic object"
                )
            if found_unsupported is not None:
                lower = (uri or "").lower()
                if "chart" in lower:
                    found_unsupported.append("charts")
                elif "diagram" in lower:
                    found_unsupported.append("smartart")
                else:
                    found_unsupported.append("graphic_object")
    for blip in root.iter(_A + "blip"):
        for attribute in (_R + "embed", _R + "link"):
            if attribute in blip.attrib and relationships.get(blip.get(attribute)) != _OFFICE_REL + "image":
                raise ValueError("Invalid PPTX picture reference")
    for node in root.iter(_A + "t"):
        run = node.getparent()
        if (run.tag not in (_A + "r", _A + "fld") or run.getparent().tag != _A + "p"
                or run.find(_A + "t") is not node or len(node)):
            raise ValueError("Unsupported PPTX text structure")

    groups: list[list[etree._Element]] = []
    for paragraph in root.iter(_A + "p"):
        nodes: list[etree._Element] = []
        for child in paragraph:
            if child.tag in (_A + "r", _A + "fld"):
                node = child.find(_A + "t")
                if node is not None:
                    nodes.append(node)
            elif child.tag not in (_A + "pPr", _A + "endParaRPr") and nodes:
                groups.append(nodes)
                nodes = []
        if nodes:
            groups.append(nodes)
    return groups


def _story(
    raw: bytes,
    expected_root: str,
    edit: EditText,
    relationships: dict[str, str],
    *,
    allow_unsupported: bool = False,
    found_unsupported: list[str] | None = None,
) -> bytes:
    root = _parse(raw, expected_root)
    groups = _story_paragraphs(
        root,
        relationships,
        allow_unsupported=allow_unsupported,
        found_unsupported=found_unsupported,
    )
    changed = False
    for nodes in groups:
        changed |= rewrite_text_nodes(nodes, edit)
    return _serialize(root) if changed else raw


def _part_index(names: list[str]) -> dict[str, str]:
    index = {}
    for name in names:
        key = name.lower()
        if key in index:
            raise ValueError("Ambiguous PPTX part name")
        index[key] = name
    return index


def _part_name(path: str, index: dict[str, str]) -> str:
    name = normpath(path).lstrip("/")
    encoded = index.get(name.lower())
    decoded = index.get(unquote(name).lower())
    if encoded and decoded and encoded != decoded:
        raise ValueError("Ambiguous PPTX part name")
    if encoded is not None:
        return encoded
    if decoded is not None:
        return decoded
    raise ValueError("Missing PPTX package part")


def _part_types(manifest: etree._Element, index: dict[str, str]) -> dict[str, str]:
    types = {}
    defaults = {}
    for item in manifest:
        if item.tag == _CT + "Override":
            name = _part_name(item.attrib["PartName"], index)
            if name in types:
                raise ValueError("Duplicate PPTX content type override")
            types[name] = item.attrib["ContentType"]
        elif item.tag == _CT + "Default":
            ext = item.attrib["Extension"].lower()
            if ext in defaults:
                raise ValueError("Duplicate PPTX default content type")
            defaults[ext] = item.attrib["ContentType"]
    for name in index.values():
        types.setdefault(name, defaults.get(name.rsplit(".", 1)[-1].lower(), ""))
    return types


def _relationships(source: ZipFile, types: dict[str, str], index: dict[str, str]):
    names = types.keys()
    previews = {name for name in names if name.lower().startswith("docprops/thumbnail.")}
    retained = set()
    main_parts = []
    rewritten = {}
    relations: dict[str, dict[str, str]] = {}
    targets: dict[str, dict[str, str]] = {}
    for name in names:
        if not name.lower().endswith(".rels"):
            continue
        rels = _parse(source.read(name), _REL + "Relationships")
        base = dirname(dirname(name))
        owner = join(base, basename(name)[:-5])
        if owner:
            owner = _part_name(owner, index)
        relations[owner] = {}
        targets[owner] = {}
        for rel in list(rels):
            if rel.tag != _REL + "Relationship":
                continue
            identifier, kind = rel.attrib["Id"], rel.attrib["Type"]
            if identifier in relations[owner]:
                raise ValueError("Duplicate PPTX relationship ID")
            relations[owner][identifier] = kind
            if rel.get("TargetMode") == "External":
                if kind in _STORY_RELS or kind == _OFFICE_REL + "officeDocument":
                    raise ValueError("External PPTX text parts are unsupported")
                if kind == _THUMBNAIL:
                    rels.remove(rel)
                    rewritten[name] = rels
                continue
            path = urlsplit(rel.attrib["Target"]).path
            part = _part_name(join(base, path) if path else owner, index)
            targets[owner][identifier] = part
            if kind == _THUMBNAIL:
                if not types[part].startswith("image/"):
                    raise ValueError("Invalid PPTX thumbnail")
                previews.add(part)
                rels.remove(rel)
                rewritten[name] = rels
                continue
            retained.add(part)
            if kind in _STORY_RELS and types[part] != _STORY_RELS[kind]:
                raise ValueError("Incorrectly typed PPTX text part")
            if not owner and kind == _OFFICE_REL + "officeDocument":
                main_parts.append(part)
    if len(main_parts) != 1 or types[main_parts[0]] != _MAIN:
        raise ValueError("Expected a PPTX presentation")
    main = main_parts[0]
    presentation = _parse(source.read(main), _P + "presentation")
    main_rels = relations.get(main, {})
    main_targets = targets.get(main, {})
    ordered_slides: list[str] = []
    for kind in ("slide", "slideMaster", "notesMaster", "handoutMaster"):
        tag = {"slide": "sld", "slideMaster": "sldMaster"}.get(kind, kind) + "Id"
        for node in presentation.iter(_P + tag):
            identifier = node.get(_R + "id")
            if main_rels.get(identifier) != _OFFICE_REL + kind:
                raise ValueError("Invalid PPTX presentation reference")
            if kind == "slide" and identifier in main_targets:
                ordered_slides.append(main_targets[identifier])
    return previews - retained, rewritten, relations, targets, ordered_slides


def _is_comment_part(name: str, part_type: str) -> bool:
    low = name.lower()
    return part_type == _COMMENTS_TYPE or (
        low.startswith("ppt/comments/")
        and low.endswith(".xml")
        and "/_rels/" not in low
    )


def _edit_comments(raw: bytes, edit: EditText) -> bytes:
    root = _parse(raw, _P + "cmLst")
    changed = False
    for node in root.iter(_P + "text"):
        if node.text and (edits := edit(node.text, False)):
            node.text = apply_edits(node.text, edits)
            changed = True
    return _serialize(root) if changed else raw


def _edit_comment_authors(raw: bytes, edit: EditText) -> bytes:
    root = _parse(raw, _P + "cmAuthorLst")
    changed = False
    for author in root.iter(_P + "cmAuthor"):
        for attr in ("name", "initials"):
            value = author.get(attr)
            if value and (edits := edit(value, False)):
                author.set(attr, apply_edits(value, edits))
                changed = True
    return _serialize(root) if changed else raw


def _selected_parts(
    slides: Iterable[int] | None,
    ordered_slides: list[str],
    targets: dict[str, dict[str, str]],
    relations: dict[str, dict[str, str]],
) -> set[str] | None:
    if slides is None:
        return None
    picked: list[int] = []
    seen: set[int] = set()
    for number in slides:
        if type(number) is not int or not 1 <= number <= len(ordered_slides) or number in seen:
            raise ValueError(
                "PPTX slides must be distinct one-based slide numbers in range"
            )
        seen.add(number)
        picked.append(number)
    if not picked:
        raise ValueError("Supply at least one PPTX slide number")
    selected: set[str] = set()
    for number in picked:
        slide_part = ordered_slides[number - 1]
        selected.add(slide_part)
        slide_rels = relations.get(slide_part, {})
        slide_targets = targets.get(slide_part, {})
        for rel_id, rel_kind in slide_rels.items():
            if (
                rel_kind in (_OFFICE_REL + "notesSlide", _OFFICE_REL + "comments")
                and rel_id in slide_targets
            ):
                selected.add(slide_targets[rel_id])
    return selected


def _validate_unsupported_action(on_unsupported: UnsupportedAction) -> bool:
    if on_unsupported not in ("error", "report"):
        raise ValueError("on_unsupported must be 'error' or 'report'")
    return on_unsupported == "report"


def _rewrite(
    data: bytes,
    edit: EditText,
    *,
    slides: Iterable[int] | None = None,
    allow_unsupported: bool = False,
    found_unsupported: list[str] | None = None,
    stripped_items: list[str] | None = None,
    omitted_items: list[str] | None = None,
    covered_items: list[str] | None = None,
) -> bytes:
    output = BytesIO()
    try:
        with open_checked_zip(data) as (source, _), ZipFile(output, "w", ZIP_DEFLATED) as target:
            names = source.namelist()
            index = _part_index(names)
            manifest = _parse(source.read("[Content_Types].xml"), _CT + "Types")
            types = _part_types(manifest, index)
            removed, rewritten, relations, targets, ordered_slides = _relationships(
                source, types, index
            )
            if removed and stripped_items is not None:
                stripped_items.append("thumbnail")
            selected = _selected_parts(slides, ordered_slides, targets, relations)
            if selected is not None and omitted_items is not None:
                if any(slide not in selected for slide in ordered_slides):
                    omitted_items.append("unselected_slides")
                if any(
                    types[n] in (_PREFIX + "slideLayout+xml", _PREFIX + "slideMaster+xml", _PREFIX + "notesMaster+xml", _PREFIX + "handoutMaster+xml")
                    for n in names
                ):
                    omitted_items.extend(("layouts", "masters"))
            for item in list(manifest):
                if item.tag == _CT + "Override" and _part_name(item.attrib["PartName"], index) in removed:
                    manifest.remove(item)
                    rewritten["[Content_Types].xml"] = manifest
            for name in names:
                if name in removed:
                    continue
                raw = source.read(name)
                if name in rewritten:
                    raw = _serialize(rewritten[name])
                elif types[name] in _STORIES:
                    if selected is None or name in selected:
                        raw = _story(
                            raw,
                            _STORIES[types[name]],
                            edit,
                            relations.get(name, {}),
                            allow_unsupported=allow_unsupported,
                            found_unsupported=found_unsupported,
                        )
                    else:
                        # Still validate package structure even on unselected parts.
                        _story_paragraphs(
                            _parse(raw, _STORIES[types[name]]),
                            relations.get(name, {}),
                            allow_unsupported=allow_unsupported,
                            found_unsupported=found_unsupported,
                        )
                elif _is_comment_part(name, types[name]):
                    if selected is None or name in selected:
                        raw = _edit_comments(raw, edit)
                        if covered_items is not None:
                            covered_items.append("comments")
                    else:
                        _parse(raw, _P + "cmLst")
                        if omitted_items is not None:
                            omitted_items.append("unselected_comments")
                elif types[name] == _COMMENT_AUTHORS_TYPE or name.lower() == "ppt/commentauthors.xml":
                    raw = _edit_comment_authors(raw, edit)
                    if covered_items is not None:
                        covered_items.append("comment_authors")
                elif types[name] == _EXTENDED:
                    props = _parse(raw, _EP + "Properties")
                    for key in ("HeadingPairs", "TitlesOfParts"):
                        for child in props.findall(_EP + key):
                            props.remove(child)
                            if stripped_items is not None:
                                stripped_items.append(key)
                    raw = _serialize(props)
                target.writestr(name, raw)
    except (BadZipFile, KeyError, etree.XMLSyntaxError, ZlibError) as exc:
        raise ValueError("Invalid PPTX package") from exc

    result = output.getvalue()
    check_zip(result)
    return result


def preview(
    data: bytes,
    *,
    slides: Iterable[int] | None = None,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    on_unsupported: UnsupportedAction = "error",
) -> tuple[TextMatch, ...]:
    """Find matches in editable PowerPoint text units without writing a file."""
    allow_unsupported = _validate_unsupported_action(on_unsupported)
    detect = document_detector(
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        allowlist=allowlist,
    )
    units: list[tuple[str, str, str]] = []
    try:
        with open_checked_zip(data) as (source, _):
            names = source.namelist()
            index = _part_index(names)
            manifest = _parse(source.read("[Content_Types].xml"), _CT + "Types")
            types = _part_types(manifest, index)
            _, _, relations, targets, ordered_slides = _relationships(
                source, types, index
            )
            selected = _selected_parts(slides, ordered_slides, targets, relations)
            for name in names:
                if types[name] in _STORIES:
                    root = _parse(source.read(name), _STORIES[types[name]])
                    groups = _story_paragraphs(
                        root,
                        relations.get(name, {}),
                        allow_unsupported=allow_unsupported,
                    )
                    if selected is not None and name not in selected:
                        continue
                    for idx, group in enumerate(groups, 1):
                        units.append((name, f"p{idx}", "".join(node.text or "" for node in group)))
                elif _is_comment_part(name, types[name]):
                    root = _parse(source.read(name), _P + "cmLst")
                    if selected is not None and name not in selected:
                        continue
                    for idx, node in enumerate(root.iter(_P + "text"), 1):
                        if node.text:
                            units.append((name, f"comment:{idx}", node.text))
                elif types[name] == _COMMENT_AUTHORS_TYPE or name.lower() == "ppt/commentauthors.xml":
                    root = _parse(source.read(name), _P + "cmAuthorLst")
                    for idx, author in enumerate(root.iter(_P + "cmAuthor"), 1):
                        for attr in ("name", "initials"):
                            val = author.get(attr)
                            if val:
                                units.append((name, f"author:{idx}:{attr}", val))
    except (BadZipFile, KeyError, etree.XMLSyntaxError, ZlibError) as exc:
        raise ValueError("Invalid PPTX package") from exc
    return preview_units(units, detect)


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    slides: Iterable[int] | None = None,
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
    on_unsupported: UnsupportedAction = "error",
    repeat_all: bool = False,
) -> VeiledFile:
    """Replace detected spans or whole paragraphs in editable presentation text."""
    allow_unsupported = _validate_unsupported_action(on_unsupported)
    slides_tuple = None if slides is None else tuple(slides)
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
    found_unsupported: list[str] = []
    stripped_items: list[str] = []
    omitted_items: list[str] = []
    covered_items: list[str] = []
    writer = partial(
        _rewrite,
        slides=slides_tuple,
        allow_unsupported=allow_unsupported,
        found_unsupported=found_unsupported,
        stripped_items=stripped_items,
        omitted_items=omitted_items,
        covered_items=covered_items,
    )
    result = _veil_file(data, store, writer, veiler, kind="pptx")
    base_covered = (
        ("slides", "notes", "tables", "links", "properties")
        if slides_tuple is not None
        else ("slides", "notes", "tables", "layouts", "masters", "links", "properties")
    )
    report = inspect_surfaces(
        data,
        "pptx",
        covered=(*base_covered, *covered_items),
        stripped=tuple(stripped_items),
        omitted=tuple(omitted_items),
        unsupported=tuple(found_unsupported),
    )
    return replace(result, surface_report=report)


def redact(
    data: bytes,
    *,
    slides: Iterable[int] | None = None,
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
    on_unsupported: UnsupportedAction = "error",
    repeat_all: bool = False,
) -> bytes:
    """One-way redact editable presentation text without a keyset store."""
    allow_unsupported = _validate_unsupported_action(on_unsupported)
    slides_tuple = None if slides is None else tuple(slides)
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
    writer = partial(_rewrite, slides=slides_tuple, allow_unsupported=allow_unsupported)
    return _redact_file(data, writer, redactor, kind="pptx")


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
    on_unsupported: UnsupportedAction = "error",
) -> bytes:
    """Restore known tokens in editable presentation text or recover length snapshots."""
    allow_unsupported = _validate_unsupported_action(on_unsupported)
    return _unveil_file(
        data,
        keyset_id,
        store,
        partial(_rewrite, allow_unsupported=allow_unsupported),
        kind="pptx",
        token_mode=token_mode,
        token_profile=token_profile,
    )
