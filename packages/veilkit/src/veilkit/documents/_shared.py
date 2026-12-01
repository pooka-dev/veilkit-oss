"""Container validation and text-run editing for document parsers."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import PurePosixPath
from stat import S_ISLNK
from struct import unpack_from
from typing import Protocol, TypeVar
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from .._edits import EditText, TextEdit

_T = TypeVar("_T")


MAX_ZIP_ENTRIES = 2048
_UNSAFE_NAME_BYTES = (b"\\", b"\x00")
MAX_EXPANDED_BYTES = 64 * 1024 * 1024


def _unicode_path(extra: bytes) -> bytes:
    """Return the raw Info-ZIP Unicode Path name, which zipfile may rewrite."""
    offset = 0
    while offset + 4 <= len(extra):
        tag, size = unpack_from("<HH", extra, offset)
        if tag == 0x7075:
            return extra[offset + 9 : offset + 4 + size]
        offset += 4 + size
    return b""


@contextmanager
def open_checked_zip(data: bytes) -> Iterator[tuple[ZipFile, tuple[int, int]]]:
    """Open a validated Office ZIP and report its member count and expanded size."""
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("Office package exceeds the 16 MiB input limit")

    try:
        archive = ZipFile(BytesIO(data))
    except BadZipFile:
        raise ValueError("Invalid Office ZIP package") from None

    with archive:
        items = archive.infolist()
        expanded = sum(item.file_size for item in items)
        if len(items) > MAX_ZIP_ENTRIES or expanded > MAX_EXPANDED_BYTES:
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
                # zipfile turns backslashes into slashes on Windows and cuts names at NUL.
                or "\\" in item.orig_filename
                or "\x00" in item.orig_filename
                or any(byte in _unicode_path(item.extra) for byte in _UNSAFE_NAME_BYTES)
            ):
                raise ValueError("Unsupported Office ZIP member")
        yield archive, (len(items), expanded)


def check_zip(data: bytes) -> tuple[int, int]:
    """Validate the archive and report its member count and expanded size."""
    with open_checked_zip(data) as (_, totals):
        return totals


class _TextNode(Protocol):
    text: str | None


def text_groups(nodes: Iterable[_T | None]) -> Iterator[list[_T]]:
    """Group editable runs separated by a non-text control."""
    group: list[_T] = []
    for node in nodes:
        if node is not None:
            group.append(node)
        elif group:
            yield group
            group = []
    if group:
        yield group


def rewrite_text_nodes(nodes: list[_TextNode], edit: EditText) -> bool:
    """Assign replacements to their first run and preserve unaffected runs."""
    original = "".join(node.text or "" for node in nodes)
    edits = edit(original, False)
    if not edits:
        return False
    apply_text_node_edits(nodes, original, edits)
    return True


def apply_text_node_edits(
    nodes: list[_TextNode], original: str, edits: list[TextEdit]
) -> None:
    """Distribute known text edits across their original runs."""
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
