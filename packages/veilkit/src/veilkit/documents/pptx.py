"""Reversible masking of editable DrawingML text in PowerPoint presentations."""

from io import BytesIO
from posixpath import basename, dirname, join, normpath
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
from zlib import error as ZlibError

from lxml import etree

from .._detection import Detector, DictionaryMatcher
from .._edits import EditText
from .._keyset_store import KeysetReader, KeysetWriter
from .._policy import DetectionPolicy
from ..masking import PseudonymizedFile, _Pseudonymizer, _veil_file
from ..restoration import _unveil_file
from ._shared import check_zip, rewrite_text_nodes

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


def _parse(raw: bytes, expected: str) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True)
    root = etree.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype or root.tag != expected:
        raise ValueError("Unexpected or unsupported PPTX XML")
    return root


def _serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)


def _story(raw: bytes, expected_root: str, edit: EditText, relationships: dict[str, str]) -> bytes:
    root = _parse(raw, expected_root)
    if next(root.iter(_MATH + "oMath", _MATH + "oMathPara"), None) is not None:
        raise ValueError("PPTX Office Math equations are unsupported")
    for graphic in root.iter(_A + "graphicData"):
        if graphic.get("uri") != _TABLE_URI:
            raise ValueError("PPTX supports text shapes, pictures and tables; unsupported graphic object")
    for blip in root.iter(_A + "blip"):
        for attribute in (_R + "embed", _R + "link"):
            if attribute in blip.attrib and relationships.get(blip.get(attribute)) != _OFFICE_REL + "image":
                raise ValueError("Invalid PPTX picture reference")
    for node in root.iter(_A + "t"):
        run = node.getparent()
        if (run.tag not in (_A + "r", _A + "fld") or run.getparent().tag != _A + "p"
                or run.find(_A + "t") is not node or len(node)):
            raise ValueError("Unsupported PPTX text structure")

    changed = False
    for paragraph in root.iter(_A + "p"):
        nodes = []
        for child in paragraph:
            if child.tag in (_A + "r", _A + "fld"):
                node = child.find(_A + "t")
                if node is not None:
                    nodes.append(node)
            elif child.tag not in (_A + "pPr", _A + "endParaRPr"):
                if nodes:
                    changed |= rewrite_text_nodes(nodes, edit)
                    nodes.clear()
        if nodes:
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
    relations = {}
    for name in names:
        if not name.lower().endswith(".rels"):
            continue
        rels = _parse(source.read(name), _REL + "Relationships")
        base = dirname(dirname(name))
        owner = join(base, basename(name)[:-5])
        if owner:
            owner = _part_name(owner, index)
        relations[owner] = {}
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
    for kind in ("slide", "slideMaster", "notesMaster", "handoutMaster"):
        tag = {"slide": "sld", "slideMaster": "sldMaster"}.get(kind, kind) + "Id"
        for node in presentation.iter(_P + tag):
            identifier = node.get(_R + "id")
            if main_rels.get(identifier) != _OFFICE_REL + kind:
                raise ValueError("Invalid PPTX presentation reference")
    return previews - retained, rewritten, relations


def _rewrite(data: bytes, edit: EditText) -> bytes:
    check_zip(data)
    output = BytesIO()
    try:
        with ZipFile(BytesIO(data)) as source, ZipFile(output, "w", ZIP_DEFLATED) as target:
            index = _part_index(source.namelist())
            manifest = _parse(source.read("[Content_Types].xml"), _CT + "Types")
            types = _part_types(manifest, index)
            removed, rewritten, relations = _relationships(source, types, index)
            for item in list(manifest):
                if item.tag == _CT + "Override" and _part_name(item.attrib["PartName"], index) in removed:
                    manifest.remove(item)
                    rewritten["[Content_Types].xml"] = manifest
            for name in source.namelist():
                if name in removed:
                    continue
                raw = source.read(name)
                if name in rewritten:
                    raw = _serialize(rewritten[name])
                elif types[name] in _STORIES:
                    raw = _story(raw, _STORIES[types[name]], edit, relations.get(name, {}))
                elif types[name] == _EXTENDED:
                    props = _parse(raw, _EP + "Properties")
                    for key in ("HeadingPairs", "TitlesOfParts"):
                        for child in props.findall(_EP + key):
                            props.remove(child)
                    raw = _serialize(props)
                target.writestr(name, raw)
    except (BadZipFile, KeyError, etree.XMLSyntaxError, ZlibError) as exc:
        raise ValueError("Invalid PPTX package") from exc

    result = output.getvalue()
    check_zip(result)
    return result


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    dictionary: DictionaryMatcher | None = None,
    policy: DetectionPolicy | None = None,
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Replace detected PII in editable presentation text and save its keyset."""
    veiler = _Pseudonymizer(dictionary=dictionary, policy=policy, detector=detector)
    return _veil_file(data, store, _rewrite, veiler, kind="pptx")


def unveil(data: bytes, keyset_id: str, store: KeysetReader) -> bytes:
    """Restore known tokens in editable presentation text."""
    return _unveil_file(data, keyset_id, store, _rewrite, kind="pptx", token_mode="key")


pseudonymize = veil
restore = unveil
