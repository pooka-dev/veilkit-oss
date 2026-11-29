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


def _artifact_keyset_digest(keyset_id: str, data: bytes, *, kind: str) -> str:
    # Keep the masked artifact part of the lookup for non-token keysets.
    domain = f"veilkit/{kind}-keyset/v1\x00".encode("ascii")
    digest = sha256(domain + bytes.fromhex(keyset_id))
    digest.update(data)
    return digest.hexdigest()
