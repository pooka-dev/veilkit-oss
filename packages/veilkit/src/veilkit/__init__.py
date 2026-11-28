"""Detect, pseudonymize, and restore sensitive text locally."""

from ._detection import DictionaryMatcher, PiiMatch, detect_pii
from ._files import PseudonymizedFile
from ._keyset_crypto import KeysetAuthenticationError
from ._keyset_migration import migrate_keyset_store
from ._keyset_store import KeysetNotFoundError, KeysetStore
from ._rocks_store import RocksDBKeysetStore
from ._store import SQLiteKeysetStore
from ._text import (
    PseudonymizedText,
    RestoredSpan,
    RestoredText,
    pseudonymize,
    restore,
    restore_with_spans,
)

__all__ = [
    "DictionaryMatcher",
    "KeysetAuthenticationError",
    "KeysetNotFoundError",
    "KeysetStore",
    "PiiMatch",
    "PseudonymizedFile",
    "PseudonymizedText",
    "RestoredSpan",
    "RestoredText",
    "RocksDBKeysetStore",
    "SQLiteKeysetStore",
    "detect_pii",
    "migrate_keyset_store",
    "pseudonymize",
    "restore",
    "restore_with_spans",
]
