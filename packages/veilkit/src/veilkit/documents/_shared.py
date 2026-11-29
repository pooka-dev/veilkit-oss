"""Container validation and text-run editing for document parsers."""

from io import BytesIO
from pathlib import PurePosixPath
from stat import S_ISLNK
from typing import Protocol
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from .._edits import EditText


def check_zip(data: bytes) -> None:
    """Reject ambiguous or oversized Office ZIP packages before parsing."""
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("Office package exceeds the 16 MiB input limit")

    try:
        with ZipFile(BytesIO(data)) as archive:
            items = archive.infolist()
    except BadZipFile:
        raise ValueError("Invalid Office ZIP package") from None

    if len(items) > 2048 or sum(item.file_size for item in items) > 64 * 1024 * 1024:
        raise ValueError("Office package exceeds expansion limits")
    if len({item.filename for item in items}) != len(items):
        raise ValueError("Duplicate ZIP member")
    for item in items:
        name = item.filename
        path = PurePosixPath(name)
        if (
            item.flag_bits & 1
            or item.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
            or S_ISLNK(item.external_attr >> 16)
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in name
        ):
            raise ValueError("Unsupported Office ZIP member")


class _TextNode(Protocol):
    text: str | None


def rewrite_text_nodes(nodes: list[_TextNode], edit: EditText) -> bool:
    """Assign replacements to their first run and preserve unaffected runs."""
    original = "".join(node.text or "" for node in nodes)
    edits = edit(original, False)
    if not edits:
        return False

    index = 0
    offset = 0
    for node in nodes:
        limit = offset + len(node.text or "")
        cursor = offset
        parts: list[str] = []
        while index < len(edits) and edits[index][0] < limit:
            start, end, replacement = edits[index]
            if start >= offset:
                parts.extend((original[cursor:start], replacement))
            cursor = end
            if end > limit:
                break
            index += 1
        parts.append(original[cursor:limit])
        node.text = "".join(parts)
        offset = limit
    return True
