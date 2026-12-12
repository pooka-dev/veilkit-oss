"""Persistence contract and clean 0.4 record model for keyset backends."""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from time import time
from typing import Any, Literal, Protocol

_KEYSET_ID = re.compile(r"[0-9a-f]{32}")
_SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")
_FILE_SNAPSHOT_DENIED = "This keyset writer does not allow whole-file snapshots."
_DESTINATION_NOT_EMPTY = "The destination keyset store must be empty."
_MAX_ORDINAL = (1 << 63) - 1
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_PREFIX_NAME = re.compile(r"[A-Z][A-Z0-9]{1,7}")

EntryDataType = Literal[
    "text",
    "number",
    "date",
    "datetime",
    "time",
    "xlsx_cell",
    "office_link",
    "length_text",
    "length_document",
    "image_original",
    "image_pixels",
]
_VALID_DATA_TYPES = frozenset(
    {
        "text",
        "number",
        "date",
        "datetime",
        "time",
        "xlsx_cell",
        "office_link",
        "length_text",
        "length_document",
        "image_original",
        "image_pixels",
    }
)
_SNAPSHOT_DATA_TYPES = frozenset({"length_document", "image_original"})
_VALID_TOKEN_MODES = frozenset({"key", "length", "semantic"})


class KeysetNotFoundError(LookupError):
    """The requested keyset does not exist or has expired in this store."""


@dataclass(frozen=True, slots=True)
class KeysetEntry:
    """One persisted value and its native 0.4 metadata."""

    ordinal: int
    original: str = field(repr=False)
    kind: str | None = None
    data_type: EntryDataType = "text"
    token: str | None = None
    transform: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class KeysetRecord:
    """A full 0.4 keyset record with native entry metadata and lifecycle fields."""

    keyset_id: str
    entries: tuple[KeysetEntry, ...]
    token_mode: str = "key"
    expires_at: float | None = None
    shared: bool = False
    token_prefix: str = "VK"


class KeysetWriter(Protocol):
    """The keyset capability required for masking."""

    def _save(self, keyset_id: str, originals: tuple[str | KeysetEntry, ...]) -> None:
        """Save an immutable keyset before returning."""
        ...


class KeysetReader(Protocol):
    """The keyset capability required for restoration."""

    def _load(self, keyset_id: str) -> dict[str, str]:
        """Read originals by their decimal token ordinals."""
        ...


class KeysetStore(KeysetWriter, KeysetReader, Protocol):
    """A keyset backend with both capabilities."""


def _copy_source_failed(keyset_id: str) -> str:
    # Keyset IDs are not originals; naming one lets the caller remove a damaged record.
    return f"Keyset {keyset_id} in the copy source failed authentication."


def _require_file_snapshot(store: KeysetWriter) -> None:
    if not getattr(store, "allow_file_snapshots", True):
        raise PermissionError(_FILE_SNAPSHOT_DENIED)


def _validate_keyset_id(keyset_id: str) -> None:
    if not isinstance(keyset_id, str) or _KEYSET_ID.fullmatch(keyset_id) is None:
        raise ValueError(
            "keyset_id must be a 32-character lowercase hexadecimal string"
        )


def _validate_expires_at(expires_at: float | None) -> float | None:
    if expires_at is None:
        return None
    if type(expires_at) not in (int, float) or not math.isfinite(expires_at):
        raise ValueError("expires_at must be a finite Unix timestamp or None")
    return float(expires_at)


def _is_expired(expires_at: float | None, now: float | None = None) -> bool:
    if expires_at is None:
        return False
    current = time() if now is None else now
    return current >= expires_at


def _validate_transform(transform: Any) -> dict[str, Any] | None:
    if transform is None:
        return None
    if not isinstance(transform, dict):
        raise ValueError("Keyset entry transform must be a JSON object or None")
    try:
        encoded = json.dumps(transform, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("Keyset entry transform must be JSON-serializable") from None
    if _SURROGATE.search(encoded) is not None:
        raise ValueError("Keyset entry transform must be valid UTF-8 text")
    return transform


def _validate_entry(entry: KeysetEntry, *, previous_ordinal: int = 0) -> KeysetEntry:
    if not isinstance(entry, KeysetEntry):
        raise ValueError("Expected a KeysetEntry")
    if (
        type(entry.ordinal) is not int
        or not previous_ordinal < entry.ordinal <= _MAX_ORDINAL
    ):
        raise ValueError("Keyset entry ordinals must be strictly increasing positive integers")
    if not isinstance(entry.original, str) or _SURROGATE.search(entry.original) is not None:
        raise ValueError("Keyset values must be valid UTF-8 text.")
    if entry.kind is not None and (
        type(entry.kind) is not str
        or not entry.kind.strip()
        or _SURROGATE.search(entry.kind) is not None
    ):
        raise ValueError("Keyset entry kind must be a nonempty string or None")
    if entry.data_type not in _VALID_DATA_TYPES:
        raise ValueError(f"Unsupported keyset entry data_type: {entry.data_type!r}")
    if entry.token is not None and (
        type(entry.token) is not str
        or not entry.token
        or _SURROGATE.search(entry.token) is not None
    ):
        raise ValueError("Keyset entry token must be a nonempty string or None")
    _validate_transform(entry.transform)
    return entry


def _coerce_entries(
    originals: Sequence[str | KeysetEntry],
) -> tuple[KeysetEntry, ...]:
    entries: list[KeysetEntry] = []
    previous = 0
    for index, item in enumerate(originals, start=1):
        if isinstance(item, KeysetEntry):
            entry = _validate_entry(item, previous_ordinal=previous)
        elif isinstance(item, str):
            entry = _validate_entry(
                KeysetEntry(ordinal=index, original=item), previous_ordinal=previous
            )
        else:
            raise ValueError("Keyset values must be valid UTF-8 text.")
        previous = entry.ordinal
        entries.append(entry)
    return tuple(entries)


def _validate_record(record: KeysetRecord) -> KeysetRecord:
    if not isinstance(record, KeysetRecord):
        raise TypeError("Expected a KeysetRecord")
    _validate_keyset_id(record.keyset_id)
    if record.token_mode not in _VALID_TOKEN_MODES:
        raise ValueError("token_mode must be 'key', 'length', or 'semantic'")
    if type(record.shared) is not bool:
        raise TypeError("shared must be a bool")
    if (
        type(record.token_prefix) is not str
        or _PREFIX_NAME.fullmatch(record.token_prefix) is None
    ):
        raise ValueError("Invalid token_prefix in keyset record")
    _validate_expires_at(record.expires_at)
    previous = 0
    validated: list[KeysetEntry] = []
    for entry in record.entries:
        validated.append(_validate_entry(entry, previous_ordinal=previous))
        previous = entry.ordinal
    return KeysetRecord(
        keyset_id=record.keyset_id,
        entries=tuple(validated),
        token_mode=record.token_mode,
        expires_at=record.expires_at,
        shared=record.shared,
        token_prefix=record.token_prefix,
    )


def _record_from_entries(
    keyset_id: str, entries: tuple[KeysetEntry, ...]
) -> KeysetRecord:
    """Build a KeysetRecord from coerced entries, preserving inferred token metadata."""
    token_mode: Literal["key", "length", "semantic"] = "key"
    token_prefix = "VK"
    if entries and all(
        entry.data_type in ("length_text", "length_document") for entry in entries
    ):
        token_mode = "length"
    else:
        for entry in entries:
            if entry.token is not None and not entry.token.startswith("[[veilkit:"):
                token_mode = "semantic"
                if "_" in entry.token:
                    candidate = entry.token.split("_", 1)[0]
                    if _PREFIX_NAME.fullmatch(candidate):
                        token_prefix = candidate
                break
    return KeysetRecord(
        keyset_id=keyset_id,
        entries=entries,
        token_mode=token_mode,
        token_prefix=token_prefix,
    )


def _save_typed_record(store: KeysetWriter, record: KeysetRecord) -> None:
    """Persist a KeysetRecord via _save_record when available, else _save."""
    save_record = getattr(store, "_save_record", None)
    if callable(save_record):
        save_record(record)
        return
    if record.token_mode == "key" and all(
        entry.data_type == "text" and entry.transform is None
        for entry in record.entries
    ):
        store._save(record.keyset_id, tuple(entry.original for entry in record.entries))
        return
    store._save(record.keyset_id, record.entries)


def _load_typed_record(store: KeysetReader, keyset_id: str) -> KeysetRecord:
    """Load a KeysetRecord via _load_record when available, else wrap _load."""
    _validate_keyset_id(keyset_id)
    load_record = getattr(store, "_load_record", None)
    if callable(load_record):
        return load_record(keyset_id)
    raw = store._load(keyset_id)
    entries = tuple(
        original
        if isinstance(original, KeysetEntry)
        else KeysetEntry(ordinal=int(ordinal), original=original)
        for ordinal, original in sorted(raw.items(), key=lambda pair: int(pair[0]))
    )
    return KeysetRecord(keyset_id=keyset_id, entries=entries)


def _database_path(path: str | os.PathLike[str]) -> Path:
    raw_path = os.fspath(path)
    if raw_path in ("", ":memory:"):
        raise ValueError("The keyset store requires a persistent file path.")
    return Path(raw_path)


def _require_encrypted_path(path: Path) -> None:
    # Win32 can discard trailing spaces and dots when opening the name.
    if path.name.rstrip(" .").lower().endswith(_SQLITE_SIDECAR_SUFFIXES):
        raise ValueError("An encrypted keyset path cannot use a SQLite sidecar suffix.")
