"""Shared token syntax, token profiles, and artifact digests for keysets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

TokenMode = Literal["key", "length", "semantic"]
TokenProfileMode = Literal["key", "semantic"]

_PREFIX_NAME = re.compile(r"[A-Z][A-Z0-9]{1,7}")
_KIND_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_SEMANTIC_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_])VK_([0-9a-f]{8})_([A-Z][A-Z0-9_]{0,63})_([1-9][0-9]*)(?![A-Za-z0-9_])"
)
_SEMANTIC_MARK = "VK_"


def _is_ascii_ident(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char == "_")


def _preceded_by_json_escape(text: str, pos: int) -> bool:
    """Return True if text[:pos] ends with an unescaped JSON escape sequence."""
    if pos >= 2 and text[pos - 1] in "nrtbf":
        slashes = 0
        idx = pos - 2
        while idx >= 0 and text[idx] == "\\":
            slashes += 1
            idx -= 1
        if slashes % 2 == 1:
            return True
    if pos >= 6 and text[pos - 5] == "u":
        hex_part = text[pos - 4 : pos]
        if all(c in "0123456789abcdefABCDEF" for c in hex_part):
            slashes = 0
            idx = pos - 6
            while idx >= 0 and text[idx] == "\\":
                slashes += 1
                idx -= 1
            if slashes % 2 == 1:
                return not _is_ascii_ident(chr(int(hex_part, 16)))
    return False


def _valid_semantic_left(text: str, pos: int, *, escaped: bool = False) -> bool:
    if pos <= 0:
        return True
    if not _is_ascii_ident(text[pos - 1]):
        return True
    return escaped and _preceded_by_json_escape(text, pos)


@dataclass(frozen=True, slots=True)
class TokenProfile:
    """Configure key-token or syntax-safe semantic token emission.

    ``TokenProfile.key()`` emits ``[[veilkit:<32-hex>:<n>]]``.
    ``TokenProfile.semantic()`` emits ``VK_<8-hex>_<KIND>_<n>``, which stays
    safe across YAML, JSON, TOML, CommonMark, URLs, and code identifiers.
    """

    mode: TokenProfileMode = "key"
    prefix: str = "VK"

    def __post_init__(self) -> None:
        if self.mode not in ("key", "semantic"):
            raise ValueError("TokenProfile.mode must be 'key' or 'semantic'")
        if type(self.prefix) is not str or _PREFIX_NAME.fullmatch(self.prefix) is None:
            raise ValueError(
                "TokenProfile.prefix must be 2 to 8 uppercase ASCII letters or digits "
                "starting with a letter"
            )

    @classmethod
    def key(cls) -> "TokenProfile":
        return cls(mode="key")

    @classmethod
    def semantic(cls, prefix: str = "VK") -> "TokenProfile":
        return cls(mode="semantic", prefix=prefix)


def _validate_token_mode(token_mode: TokenMode) -> None:
    if token_mode not in ("key", "length", "semantic"):
        raise ValueError("token_mode must be 'key', 'length', or 'semantic'")


def _resolve_token_profile(
    token_mode: TokenMode, token_profile: TokenProfile | None
) -> tuple[TokenMode, TokenProfile | None]:
    _validate_token_mode(token_mode)
    if token_profile is None:
        if token_mode == "semantic":
            return "semantic", TokenProfile.semantic()
        return token_mode, None
    if not isinstance(token_profile, TokenProfile):
        raise TypeError("token_profile must be a TokenProfile or None")
    if token_mode == "length":
        raise ValueError("token_profile cannot be combined with token_mode='length'")
    if token_mode == "key" and token_profile.mode == "semantic":
        return "semantic", token_profile
    if token_mode == "semantic" and token_profile.mode != "semantic":
        raise ValueError("token_mode='semantic' requires a semantic TokenProfile")
    return token_profile.mode, token_profile


def _token_prefix(keyset_id: str) -> str:
    return f"[[veilkit:{keyset_id}:"


def _semantic_scope(keyset_id: str) -> str:
    return keyset_id[:8]


def _semantic_kind(kind: str | None) -> str:
    if isinstance(kind, str):
        normalized = kind.strip().upper()
        if _KIND_NAME.fullmatch(normalized):
            return normalized
    return "VALUE"


def _semantic_token(
    keyset_id: str, kind: str | None, ordinal: int, *, prefix: str = "VK"
) -> str:
    return f"{prefix}_{_semantic_scope(keyset_id)}_{_semantic_kind(kind)}_{ordinal}"


def _semantic_pattern(prefix: str = "VK") -> re.Pattern[str]:
    if prefix == "VK":
        return _SEMANTIC_TOKEN
    escaped = re.escape(prefix)
    return re.compile(
        rf"(?<![A-Za-z0-9_]){escaped}_([0-9a-f]{{8}})_([A-Z][A-Z0-9_]{{0,63}})_([1-9][0-9]*)(?![A-Za-z0-9_])"
    )


def _semantic_escaped_pattern(prefix: str = "VK") -> re.Pattern[str]:
    """Match semantic tokens without left lookbehind so JSON escapes can be checked."""
    escaped = re.escape(prefix)
    return re.compile(
        rf"{escaped}_([0-9a-f]{{8}})_([A-Z][A-Z0-9_]{{0,63}})_([1-9][0-9]*)(?![A-Za-z0-9_])"
    )


def _semantic_damaged_pattern(prefix: str, scope: str) -> re.Pattern[str]:
    """Match genuinely damaged/truncated semantic tokens without hitting normal code identifiers."""
    esc = re.escape(prefix)
    esc_scope = re.escape(scope)
    return re.compile(
        rf"(?<![A-Za-z0-9_]){esc}_(?:"
        rf"{esc_scope}(?:_[A-Za-z0-9_]{{0,80}})?"
        rf"|[0-9a-f]{{8}}_[A-Z][A-Za-z0-9_]{{0,80}}"
        rf"|[0-9A-Za-z]{{6,10}}_[A-Z][A-Z0-9_]{{0,63}}_[0-9]+"
        rf")"
    )


def _artifact_keyset_digest(keyset_id: str, data: bytes, *, kind: str) -> str:
    # Keep the masked artifact part of the lookup for non-token keysets.
    domain = f"veilkit/{kind}-keyset/v1\x00".encode("ascii")
    digest = sha256(domain + bytes.fromhex(keyset_id))
    digest.update(data)
    return digest.hexdigest()
