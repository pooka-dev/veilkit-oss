"""Authenticate keyset payloads before they reach persistent storage."""

from __future__ import annotations

import json
import os
import re
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_KEY_BYTES = 32
_KEY_SALT_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16
_MAX_ORDINAL = (1 << 63) - 1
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


def _validated_entries(entries: object) -> tuple[tuple[int, str], ...]:
    if not isinstance(entries, (list, tuple)):
        raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)

    previous = 0
    validated: list[tuple[int, str]] = []
    for entry in entries:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
        ordinal, original = entry
        if (
            type(ordinal) is not int
            or not previous < ordinal <= _MAX_ORDINAL
            or not isinstance(original, str)
            or _SURROGATE.search(original) is not None
        ):
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
        previous = ordinal
        validated.append((ordinal, original))
    return tuple(validated)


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

    def seal(self, keyset_id: str, entries: tuple[tuple[int, str], ...]) -> bytes:
        valid_entries = _validated_entries(entries)
        data = json.dumps(valid_entries, ensure_ascii=False, separators=(",", ":"))
        return self._encrypt(data.encode("utf-8"), self._keyset_aad(keyset_id))

    def open(self, keyset_id: str, payload: bytes) -> tuple[tuple[int, str], ...]:
        plaintext = self._decrypt(payload, self._keyset_aad(keyset_id))
        try:
            entries = json.loads(plaintext.decode("utf-8"))
        except (ValueError, RecursionError):
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None
        return _validated_entries(entries)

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
