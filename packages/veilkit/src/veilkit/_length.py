"""Store text offsets or document originals for length-preserving masks."""

from base64 import b64decode, b64encode
from hashlib import sha256
from json import dumps, loads
from typing import Any, Literal
from unicodedata import east_asian_width

from ._edits import TextEdit
from ._keyset_store import (
    KeysetEntry,
    KeysetNotFoundError,
    KeysetReader,
    KeysetRecord,
    KeysetWriter,
    _load_typed_record,
    _save_typed_record,
    _validate_keyset_id,
)
from ._tokens import _artifact_keyset_digest

_DOCUMENT_LIMIT = 16 * 1024 * 1024
_ENCODED_LIMIT = 4 * ((_DOCUMENT_LIMIT + 2) // 3)
_CHECKSUM_LENGTH = 64
_INVALID = "Invalid length keyset record"
LengthWidth = Literal["codepoint", "visual"]


def _validate_length_options(preserve_newlines: bool, width: LengthWidth) -> None:
    if type(preserve_newlines) is not bool:
        raise TypeError("preserve_newlines must be a boolean")
    if width not in ("codepoint", "visual"):
        raise ValueError("width must be 'codepoint' or 'visual'")


def _length_mask(
    original: str,
    *,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
) -> str:
    if width == "codepoint" and (
        not preserve_newlines or ("\n" not in original and "\r" not in original)
    ):
        return "X" * len(original)
    chars: list[str] = []
    for char in original:
        if preserve_newlines and char in ("\r", "\n"):
            chars.append(char)
        elif width == "visual" and east_asian_width(char) in ("W", "F"):
            chars.append("Ｘ")
        else:
            chars.append("X")
    return "".join(chars)


def _save_record(
    masked: bytes,
    keyset_id: str,
    store: KeysetWriter,
    kind: str,
    source: bytes,
    *,
    transform: dict[str, Any] | None = None,
) -> None:
    digest = _artifact_keyset_digest(keyset_id, masked, kind=f"length-{kind}")
    storage_id = digest[:32]
    data_type = "length_text" if kind == "text" else "length_document"
    checksum = sha256(source).hexdigest()
    payload = digest + checksum + b64encode(source).decode("ascii")
    record = KeysetRecord(
        keyset_id=storage_id,
        entries=(
            KeysetEntry(
                ordinal=1,
                original=payload,
                kind=kind,
                data_type=data_type,
                transform=transform,
            ),
        ),
        token_mode="length",
    )
    _save_typed_record(store, record)


def _load_record_with_transform(
    masked: bytes,
    keyset_id: str,
    store: KeysetReader,
    kind: str,
    *,
    encoded_limit: int | None = None,
) -> tuple[bytes, dict[str, Any] | None]:
    _validate_keyset_id(keyset_id)
    digest = _artifact_keyset_digest(keyset_id, masked, kind=f"length-{kind}")
    storage_id = digest[:32]
    expected_type = "length_text" if kind == "text" else "length_document"
    try:
        saved = _load_typed_record(store, storage_id)
    except (KeysetNotFoundError, KeyError):
        raise KeysetNotFoundError(
            "No length keyset matches the supplied artifact and keyset ID."
        ) from None

    if len(saved.entries) != 1:
        raise ValueError(_INVALID)
    entry = saved.entries[0]
    record = entry.original
    if (
        entry.ordinal != 1
        or entry.data_type != expected_type
        or (entry.kind is not None and entry.kind != kind)
        or not isinstance(record, str)
    ):
        raise ValueError(_INVALID)
    payload_start = len(digest) + _CHECKSUM_LENGTH
    if (
        not record.startswith(digest)
        or len(record) < payload_start
        or (encoded_limit is not None and len(record) - payload_start > encoded_limit)
    ):
        raise ValueError(_INVALID)

    try:
        source = b64decode(record[payload_start:], validate=True)
    except ValueError:
        raise ValueError(_INVALID) from None
    if record[len(digest) : payload_start] != sha256(source).hexdigest():
        raise ValueError(_INVALID)
    return source, entry.transform


def _load_record(
    masked: bytes,
    keyset_id: str,
    store: KeysetReader,
    kind: str,
    *,
    encoded_limit: int | None = None,
) -> bytes:
    source, _ = _load_record_with_transform(
        masked, keyset_id, store, kind, encoded_limit=encoded_limit
    )
    return source


def _save_length_text(
    source: str,
    masked: str,
    edits: list[TextEdit],
    keyset_id: str,
    store: KeysetWriter,
    *,
    preserve_newlines: bool = True,
    width: LengthWidth = "codepoint",
) -> None:
    _validate_length_options(preserve_newlines, width)
    spans = dumps(
        [(start, source[start:end]) for start, end, _ in edits],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    _save_record(
        masked.encode("utf-8", "surrogatepass"),
        keyset_id,
        store,
        "text",
        spans.encode("utf-8", "surrogatepass"),
        transform={"preserve_newlines": preserve_newlines, "width": width},
    )


def _load_length_text(text: str, keyset_id: str, store: KeysetReader) -> list[TextEdit]:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    payload, transform = _load_record_with_transform(
        text.encode("utf-8", "surrogatepass"), keyset_id, store, "text"
    )
    preserve_newlines = True
    width: LengthWidth = "codepoint"
    if transform is not None:
        if not isinstance(transform, dict):
            raise ValueError(_INVALID)
        pn = transform.get("preserve_newlines", True)
        w = transform.get("width", "codepoint")
        if type(pn) is not bool or w not in ("codepoint", "visual"):
            raise ValueError(_INVALID)
        preserve_newlines = pn
        width = w
    try:
        records = loads(payload.decode("utf-8", "surrogatepass"))
    except (ValueError, RecursionError):
        raise ValueError(_INVALID) from None
    if not isinstance(records, list) or len(records) > len(text):
        raise ValueError(_INVALID)

    edits: list[TextEdit] = []
    previous_end = 0
    for record in records:
        if not isinstance(record, list) or len(record) != 2:
            raise ValueError(_INVALID)
        start, original = record
        if (
            type(start) is not int
            or start < previous_end
            or not isinstance(original, str)
        ):
            raise ValueError(_INVALID)
        end = start + len(original)
        expected_mask = _length_mask(
            original, preserve_newlines=preserve_newlines, width=width
        )
        if not original or end > len(text) or not text.startswith(expected_mask, start):
            raise ValueError(_INVALID)
        edits.append((start, end, original))
        previous_end = end
    return edits


def _prepare_length_document(data: bytes) -> bytes:
    buffer = memoryview(data)
    if buffer.nbytes > _DOCUMENT_LIMIT:
        raise ValueError("Document exceeds the 16 MiB input limit")
    return data if type(data) is bytes else buffer.tobytes()


def _save_length_document(
    source: bytes, masked: bytes, keyset_id: str, store: KeysetWriter, kind: str
) -> None:
    _save_record(masked, keyset_id, store, kind, source)


def _load_length_document(
    masked: bytes, keyset_id: str, store: KeysetReader, kind: str
) -> bytes:
    source = _load_record(
        _prepare_length_document(masked),
        keyset_id,
        store,
        kind,
        encoded_limit=_ENCODED_LIMIT,
    )
    if len(source) > _DOCUMENT_LIMIT:
        raise ValueError(_INVALID)
    return source
