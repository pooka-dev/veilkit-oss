"""Shared token syntax and identifiers for format-specific keysets."""

from hashlib import sha256
from typing import Literal

TokenMode = Literal["key", "length"]


def _validate_token_mode(token_mode: TokenMode) -> None:
    if token_mode not in ("key", "length"):
        raise ValueError("token_mode must be 'key' or 'length'")


def _token_prefix(keyset_id: str) -> str:
    return f"[[veilkit:{keyset_id}:"


def _stored_value_prefix(keyset_id: str) -> str:
    # A regular original cannot contain the token prefix of its own keyset.
    return "\x00" + _token_prefix(keyset_id)


def _xlsx_cell_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "xlsx-cell-v1:"


def _image_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "image-v1:"


def _image_pixel_value_prefix(keyset_id: str) -> str:
    return _image_value_prefix(keyset_id) + "pixels:"


def _length_text_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "length-text-v1:"


def _length_document_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "length-document-v1:"


def _legacy_length_value_prefix(keyset_id: str) -> str:
    return _stored_value_prefix(keyset_id) + "length-v1:"


def _persistent_keyset_values(
    keyset_id: str, originals: tuple[str, ...]
) -> tuple[str, ...]:
    if len(originals) == 1 and isinstance(originals[0], str):
        value = originals[0]
        for prefix in (
            _length_text_value_prefix(keyset_id),
            _length_document_value_prefix(keyset_id),
        ):
            if str.startswith(value, prefix):
                # Keep persistent rows readable by earlier Veilkit processes.
                return (_legacy_length_value_prefix(keyset_id) + value[len(prefix) :],)
    return originals


def _artifact_keyset_digest(keyset_id: str, data: bytes, *, kind: str) -> str:
    # Keep the masked artifact part of the lookup for non-token keysets.
    domain = f"veilkit/{kind}-keyset/v1\x00".encode("ascii")
    digest = sha256(domain + bytes.fromhex(keyset_id))
    digest.update(data)
    return digest.hexdigest()
