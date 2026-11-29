"""Detect, veil, and unveil sensitive text locally."""

from ._detection import DictionaryMatcher, PiiMatch, detect, detect_pii
from ._files import PseudonymizedFile
from ._keyset_crypto import KeysetAuthenticationError
from ._keyset_migration import migrate_keyset_store
from ._keyset_store import KeysetNotFoundError, KeysetStore
from ._policy import PII_KINDS, DetectionPolicy
from ._rocks_store import RocksDBKeysetStore
from ._store import SQLiteKeysetStore
from ._text import (
    PseudonymizedText,
    RestoredSpan,
    RestoredText,
    pseudonymize,
    restore,
    restore_with_spans,
    unveil,
    unveil_with_spans,
    veil,
)

__all__ = [
    "DetectionPolicy",
    "DictionaryMatcher",
    "KeysetAuthenticationError",
    "KeysetNotFoundError",
    "KeysetStore",
    "PII_KINDS",
    "PiiMatch",
    "PseudonymizedFile",
    "PseudonymizedText",
    "RestoredSpan",
    "RestoredText",
    "RocksDBKeysetStore",
    "SQLiteKeysetStore",
    "detect",
    "detect_pii",
    "migrate_keyset_store",
    "pseudonymize",
    "restore",
    "restore_with_spans",
    "unveil",
    "unveil_with_spans",
    "veil",
]
