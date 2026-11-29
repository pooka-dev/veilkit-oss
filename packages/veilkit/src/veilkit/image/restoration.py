"""Recover the original image associated with a veiled PNG."""

from base64 import b64decode
from hmac import compare_digest

from .._keyset_store import KeysetNotFoundError, KeysetStore, _validate_keyset_id
from .._tokens import _artifact_keyset_digest, _image_value_prefix
from .parsing import _FILE_LIMIT

__all__ = ["unveil"]

_ENCODED_LIMIT = 4 * ((_FILE_LIMIT + 2) // 3)
_INVALID_RECORD = "Invalid image keyset record"


def unveil(data: bytes, keyset_id: str, store: KeysetStore) -> bytes:
    """Return the exact original bytes for the matching veiled PNG and keyset."""
    if not isinstance(data, bytes):
        raise TypeError("Image data must be bytes")
    _validate_keyset_id(keyset_id)
    digest = _artifact_keyset_digest(keyset_id, data, kind="image")
    storage_id = digest[:32]
    try:
        originals = store._load(storage_id)
    except (KeysetNotFoundError, KeyError):
        raise KeysetNotFoundError(
            "No image keyset matches the supplied PNG and keyset ID."
        ) from None
    record = originals.get("1")
    prefix = _image_value_prefix(storage_id)
    if (
        len(originals) != 1
        or not isinstance(record, str)
        or not record.startswith(prefix)
    ):
        raise ValueError("The keyset does not contain an image")

    end = len(prefix) + len(digest)
    if not end < len(record) <= end + _ENCODED_LIMIT:
        raise ValueError(_INVALID_RECORD)
    saved_digest = record[len(prefix) : end]
    if not saved_digest.isascii():
        raise ValueError(_INVALID_RECORD)
    if not compare_digest(saved_digest, digest):
        raise ValueError("Image does not match the saved keyset")

    try:
        original = b64decode(record[end:], validate=True)
    except ValueError:
        raise ValueError(_INVALID_RECORD) from None
    if not 0 < len(original) <= _FILE_LIMIT:
        raise ValueError(_INVALID_RECORD)
    return original
