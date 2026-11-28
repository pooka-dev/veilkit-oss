"""Shared keyset and container helpers for format adapters."""

from collections.abc import Callable
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import PurePosixPath
from stat import S_ISLNK
from typing import Protocol
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from ._keyset_store import KeysetStore
from ._text import EditText, _Pseudonymizer, _restorer, apply_edits

__all__ = [
    "EditText",
    "PseudonymizedFile",
    "apply_edits",
    "check_zip",
    "pseudonymize_file",
    "restore_file",
    "rewrite_text_nodes",
]


@dataclass(frozen=True, slots=True)
class PseudonymizedFile:
    """An output artifact and the keyset identifier required to restore it."""

    data: bytes = field(repr=False)
    keyset_id: str


def pseudonymize_file(
    store: KeysetStore, rewrite: Callable[[EditText], bytes]
) -> PseudonymizedFile:
    pseudonymizer = _Pseudonymizer()
    data = rewrite(pseudonymizer.edits)
    pseudonymizer.save(store)
    return PseudonymizedFile(data, pseudonymizer.keyset_id)


def restore_file(
    keyset_id: str, store: KeysetStore, rewrite: Callable[[EditText], bytes]
) -> bytes:
    return rewrite(_restorer(keyset_id, store))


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
