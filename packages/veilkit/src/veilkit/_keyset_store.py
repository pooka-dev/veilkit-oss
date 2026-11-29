"""Persistence contract shared by the text core and document adapters."""

import os
import re
from pathlib import Path
from typing import Protocol

_KEYSET_ID = re.compile(r"[0-9a-f]{32}")
_SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")


class KeysetNotFoundError(LookupError):
    """The requested keyset does not exist in this store."""


class KeysetStore(Protocol):
    """A store accepted by Veilkit's masking and restoration APIs."""

    def _save(self, keyset_id: str, originals: tuple[str, ...]) -> None:
        """Persist an immutable keyset before returning."""
        ...

    def _load(self, keyset_id: str) -> dict[str, str]:
        """Read originals by their decimal token ordinals."""
        ...


def _validate_keyset_id(keyset_id: str) -> None:
    if not isinstance(keyset_id, str) or _KEYSET_ID.fullmatch(keyset_id) is None:
        raise ValueError(
            "keyset_id must be a 32-character lowercase hexadecimal string"
        )


def _database_path(path: str | os.PathLike[str]) -> Path:
    raw_path = os.fspath(path)
    if raw_path in ("", ":memory:"):
        raise ValueError("The keyset store requires a persistent file path.")
    return Path(raw_path)


def _require_encrypted_path(path: Path) -> None:
    # Win32 can discard trailing spaces and dots when opening the name.
    if path.name.rstrip(" .").lower().endswith(_SQLITE_SIDECAR_SUFFIXES):
        raise ValueError("An encrypted keyset path cannot use a SQLite sidecar suffix.")
