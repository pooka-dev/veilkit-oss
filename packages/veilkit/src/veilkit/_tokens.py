"""Shared token syntax and identifiers for format-specific keysets."""

from hashlib import sha256


def _token_prefix(keyset_id: str) -> str:
    return f"[[veilkit:{keyset_id}:"


def _stored_value_prefix(keyset_id: str) -> str:
    # A regular original cannot contain the token prefix of its own keyset.
    return "\x00" + _token_prefix(keyset_id)


def _xlsx_cell_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "xlsx-cell-v1:"


def _image_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "image-v1:"


def _image_keyset_digest(keyset_id: str, data: bytes) -> str:
    # Bind the storage lookup to the public ID and exact masked PNG bytes.
    digest = sha256(b"veilkit/image-keyset/v1\x00" + bytes.fromhex(keyset_id))
    digest.update(data)
    return digest.hexdigest()
