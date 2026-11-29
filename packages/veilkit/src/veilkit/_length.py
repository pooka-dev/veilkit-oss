"""Store text offsets or document originals for length-preserving masks."""

from base64 import b64decode, b64encode
from hashlib import sha256
from json import dumps, loads

from ._edits import TextEdit
from ._keyset_store import (
    KeysetNotFoundError,
    KeysetReader,
    KeysetWriter,
    _validate_keyset_id,
)
from ._tokens import (
    _artifact_keyset_digest,
    _legacy_length_value_prefix,
    _length_document_value_prefix,
    _length_text_value_prefix,
)

_DOCUMENT_LIMIT = 16 * 1024 * 1024
_ENCODED_LIMIT = 4 * ((_DOCUMENT_LIMIT + 2) // 3)
_CHECKSUM_LENGTH = 64
_INVALID = "Invalid length keyset record"


def _length_mask(original: str) -> str:
    return "X" * len(original)


def _record_prefix(storage_id: str, kind: str) -> str:
    if kind == "text":
        return _length_text_value_prefix(storage_id)
    return _length_document_value_prefix(storage_id)


def _save_record(
    masked: bytes, keyset_id: str, store: KeysetWriter, kind: str, source: bytes
) -> None:
    digest = _artifact_keyset_digest(keyset_id, masked, kind=f"length-{kind}")
    storage_id = digest[:32]
    prefix = _record_prefix(storage_id, kind)
    checksum = sha256(source).hexdigest()
    record = prefix + digest + checksum + b64encode(source).decode("ascii")
    store._save(storage_id, (record,))


def _load_record(
    masked: bytes,
    keyset_id: str,
    store: KeysetReader,
    kind: str,
    *,
    encoded_limit: int | None = None,
) -> bytes:
    _validate_keyset_id(keyset_id)
    digest = _artifact_keyset_digest(keyset_id, masked, kind=f"length-{kind}")
    storage_id = digest[:32]
    try:
        originals = store._load(storage_id)
    except (KeysetNotFoundError, KeyError):
        raise KeysetNotFoundError(
            "No length keyset matches the supplied artifact and keyset ID."
        ) from None

    record = originals.get("1")
    if len(originals) != 1 or not isinstance(record, str):
        raise ValueError(_INVALID)
    prefix = _record_prefix(storage_id, kind) + digest
    if not record.startswith(prefix):
        prefix = _legacy_length_value_prefix(storage_id) + digest
    payload_start = len(prefix) + _CHECKSUM_LENGTH
    if (
        not record.startswith(prefix)
        or len(record) < payload_start
        or (encoded_limit is not None and len(record) - payload_start > encoded_limit)
    ):
        raise ValueError(_INVALID)

    try:
        source = b64decode(record[payload_start:], validate=True)
    except ValueError:
        raise ValueError(_INVALID) from None
    if record[len(prefix) : payload_start] != sha256(source).hexdigest():
        raise ValueError(_INVALID)
    return source


def _save_length_text(
    source: str, masked: str, edits: list[TextEdit], keyset_id: str, store: KeysetWriter
) -> None:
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
    )


def _load_length_text(text: str, keyset_id: str, store: KeysetReader) -> list[TextEdit]:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    payload = _load_record(
        text.encode("utf-8", "surrogatepass"), keyset_id, store, "text"
    )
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
        if (
            not original
            or end > len(text)
            or not text.startswith(_length_mask(original), start)
        ):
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
