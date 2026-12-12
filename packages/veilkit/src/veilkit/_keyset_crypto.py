"""Authenticate clean 0.4 keyset payloads before they reach persistent storage."""

from __future__ import annotations

import json
import math
import os
import re
from functools import cache
from typing import TYPE_CHECKING, Any

from ._keyset_store import (
    _MAX_ORDINAL,
    _VALID_DATA_TYPES,
    _VALID_TOKEN_MODES,
    KeysetEntry,
    KeysetRecord,
    _validate_record,
)

if TYPE_CHECKING:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_KEY_BYTES = 32
_KEY_SALT_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16
_RECORD_FORMAT_VERSION = 4
_SQLITE_NAMESPACE = b"veilkit/sqlite-keysets/v2"
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_AUTHENTICATION_FAILED = "Encrypted keyset authentication failed."


class KeysetAuthenticationError(ValueError):
    """The encryption key or authenticated keyset data is invalid."""


@cache
def _crypto_dependencies() -> tuple[
    type[AESGCM], type[HKDF], type[SHA256], type[InvalidTag]
]:
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.hashes import SHA256
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except ImportError:
        raise ImportError(
            "Encrypted keyset storage requires veilkit[encryption]."
        ) from None
    return AESGCM, HKDF, SHA256, InvalidTag


def validate_key(key: bytes) -> None:
    """Require a raw 256-bit key and the optional crypto dependencies."""
    if not isinstance(key, bytes) or len(key) != _KEY_BYTES:
        raise ValueError("The encryption key must be 32 random bytes.")
    _crypto_dependencies()


def _serialize_record(record: KeysetRecord) -> bytes:
    try:
        valid = _validate_record(record)
    except (TypeError, ValueError):
        raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None
    encoded_entries = []
    for entry in valid.entries:
        item: dict[str, Any] = {"o": entry.ordinal, "v": entry.original}
        if entry.kind is not None:
            item["k"] = entry.kind
        if entry.data_type != "text":
            item["dt"] = entry.data_type
        if entry.token is not None:
            item["t"] = entry.token
        if entry.transform is not None:
            item["tr"] = entry.transform
        encoded_entries.append(item)
    payload: dict[str, Any] = {
        "v": _RECORD_FORMAT_VERSION,
        "m": valid.token_mode,
        "s": valid.shared,
        "e": encoded_entries,
    }
    if valid.token_prefix != "VK":
        payload["p"] = valid.token_prefix
    if valid.expires_at is not None:
        payload["x"] = valid.expires_at
    try:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None


def _deserialize_record(keyset_id: str, plaintext: bytes) -> KeysetRecord:
    try:
        data = json.loads(plaintext.decode("utf-8"))
    except (ValueError, RecursionError, UnicodeDecodeError):
        raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None
    if not isinstance(data, dict) or data.get("v") != _RECORD_FORMAT_VERSION:
        raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
    token_mode = data.get("m", "key")
    shared = data.get("s", False)
    token_prefix = data.get("p", "VK")
    expires_at = data.get("x")
    raw_entries = data.get("e")
    if (
        token_mode not in _VALID_TOKEN_MODES
        or type(shared) is not bool
        or type(token_prefix) is not str
        or re.fullmatch(r"[A-Z][A-Z0-9]{1,7}", token_prefix) is None
        or (
            expires_at is not None
            and (type(expires_at) not in (int, float) or not math.isfinite(expires_at))
        )
        or not isinstance(raw_entries, list)
    ):
        raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)

    previous = 0
    entries: list[KeysetEntry] = []
    for item in raw_entries:
        if not isinstance(item, dict):
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
        ordinal = item.get("o")
        original = item.get("v")
        kind = item.get("k")
        data_type = item.get("dt", "text")
        token = item.get("t")
        transform = item.get("tr")
        if (
            type(ordinal) is not int
            or not previous < ordinal <= _MAX_ORDINAL
            or type(original) is not str
            or _SURROGATE.search(original) is not None
            or (
                kind is not None
                and (
                    type(kind) is not str
                    or not kind.strip()
                    or _SURROGATE.search(kind) is not None
                )
            )
            or data_type not in _VALID_DATA_TYPES
            or (
                token is not None
                and (
                    type(token) is not str
                    or not token
                    or _SURROGATE.search(token) is not None
                )
            )
            or (transform is not None and not isinstance(transform, dict))
        ):
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
        previous = ordinal
        entries.append(
            KeysetEntry(
                ordinal=ordinal,
                original=original,
                kind=kind,
                data_type=data_type,
                token=token,
                transform=transform,
            )
        )
    return KeysetRecord(
        keyset_id=keyset_id,
        entries=tuple(entries),
        token_mode=token_mode,
        expires_at=float(expires_at) if expires_at is not None else None,
        shared=shared,
        token_prefix=token_prefix,
    )


class _KeysetCipher:
    def __init__(
        self, key: bytes, salt: bytes, *, namespace: bytes = _SQLITE_NAMESPACE
    ) -> None:
        validate_key(key)
        if not isinstance(salt, bytes) or len(salt) != _KEY_SALT_BYTES:
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)

        aes_gcm, hkdf, sha256, self._invalid_tag = _crypto_dependencies()
        data_key = hkdf(
            algorithm=sha256(),
            length=_KEY_BYTES,
            salt=salt,
            info=namespace + b"/aes-256-gcm",
        ).derive(key)
        self._cipher: AESGCM | None = aes_gcm(data_key)
        self._key_check_aad = namespace + b"/key-check"
        self._keyset_aad_prefix = namespace + b"/keyset:"

    def new_key_check(self) -> bytes:
        return self._encrypt(b"", self._key_check_aad)

    def verify_key_check(self, payload: bytes) -> None:
        if self._decrypt(payload, self._key_check_aad) != b"":
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)

    def seal_record(self, record: KeysetRecord) -> bytes:
        encoded = _serialize_record(record)
        return self._encrypt(encoded, self._keyset_aad(record.keyset_id))

    def open_record(self, keyset_id: str, payload: bytes) -> KeysetRecord:
        plaintext = self._decrypt(payload, self._keyset_aad(keyset_id))
        return _deserialize_record(keyset_id, plaintext)

    def _keyset_aad(self, keyset_id: str) -> bytes:
        try:
            return self._keyset_aad_prefix + keyset_id.encode("ascii")
        except UnicodeEncodeError:
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None

    def _encrypt(self, plaintext: bytes, aad: bytes) -> bytes:
        if self._cipher is None:
            raise KeysetAuthenticationError("This keyset key has been released.")
        nonce = os.urandom(_NONCE_BYTES)
        return nonce + self._cipher.encrypt(nonce, plaintext, aad)

    def _decrypt(self, payload: bytes, aad: bytes) -> bytes:
        if self._cipher is None:
            raise KeysetAuthenticationError("This keyset key has been released.")
        if not isinstance(payload, bytes) or len(payload) < _NONCE_BYTES + _TAG_BYTES:
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)

        nonce, ciphertext = payload[:_NONCE_BYTES], payload[_NONCE_BYTES:]
        try:
            return self._cipher.decrypt(nonce, ciphertext, aad)
        except self._invalid_tag:
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None

    def _destroy(self) -> None:
        self._cipher = None
