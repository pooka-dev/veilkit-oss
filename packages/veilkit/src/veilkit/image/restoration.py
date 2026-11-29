"""Recover the original image associated with a veiled PNG."""

from base64 import b64decode
from hashlib import sha256
from hmac import compare_digest

from .._keyset_store import KeysetNotFoundError, KeysetReader, _validate_keyset_id
from .._tokens import (
    _artifact_keyset_digest,
    _image_pixel_value_prefix,
    _image_value_prefix,
)
from ._pixels import _PATCH_LIMIT, _restore_patch
from .parsing import _FILE_LIMIT

__all__ = ["unveil"]

_ENCODED_LIMIT = 4 * ((_FILE_LIMIT + 2) // 3)
_ENCODED_PATCH_LIMIT = 4 * ((_PATCH_LIMIT + 2) // 3)
_INVALID_RECORD = "Invalid image keyset record"


def _unveil_pixels(data: bytes, record: str, digest: str) -> bytes:
    end = len(digest) * 2
    if (
        not record.startswith(digest)
        or not end <= len(record) <= end + _ENCODED_PATCH_LIMIT
        or memoryview(data).nbytes > _PATCH_LIMIT
    ):
        raise ValueError(_INVALID_RECORD)
    try:
        patch = b64decode(record[end:], validate=True)
    except ValueError:
        raise ValueError(_INVALID_RECORD) from None
    if (
        len(patch) > _PATCH_LIMIT
        or record[len(digest) : end] != sha256(patch).hexdigest()
    ):
        raise ValueError(_INVALID_RECORD)
    return _restore_patch(data, patch)


def unveil(data: bytes, keyset_id: str, store: KeysetReader) -> bytes:
    """Return the source file or restore the covered pixels in a normalized PNG."""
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

    pixel_prefix = _image_pixel_value_prefix(storage_id)
    if record.startswith(pixel_prefix):
        return _unveil_pixels(data, record[len(pixel_prefix) :], digest)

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
