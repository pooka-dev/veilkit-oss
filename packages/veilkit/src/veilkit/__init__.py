"""Detect, veil, and unveil local content."""

from ._detection import Detector, DictionaryMatcher, PiiMatch, detect, detect_pii
from ._keyset_crypto import KeysetAuthenticationError
from ._keyset_migration import migrate_keyset_store
from ._keyset_store import KeysetNotFoundError, KeysetReader, KeysetStore, KeysetWriter
from ._phone import PhoneMatcher
from ._policy import PII_KINDS, DetectionPolicy
from ._rocks_store import RocksDBKeysetStore
from ._store import SQLiteKeysetStore
from .keyset_session import KeysetClosedError, LocalKeysetSession
from .known_values import KnownValueMatcher, ValueNormalization
from .masking import PseudonymizedFile, PseudonymizedText, veil
from .restoration import RestoredSpan, RestoredText, unveil, unveil_with_spans
from .review import (
    ApprovedTextReview,
    TextReviewCandidate,
    TextReviewPlan,
    TextReviewProjection,
    TextReviewResult,
    TextReviewSpan,
    TextReviewValidationError,
    analyze_text,
    apply_text_review,
    approve_text_review,
    project_text_review,
)

pseudonymize = veil
restore = unveil
restore_with_spans = unveil_with_spans

__all__ = [
    "PII_KINDS",
    "ApprovedTextReview",
    "DetectionPolicy",
    "Detector",
    "DictionaryMatcher",
    "KeysetAuthenticationError",
    "KeysetClosedError",
    "KeysetNotFoundError",
    "KeysetReader",
    "KeysetStore",
    "KeysetWriter",
    "LocalKeysetSession",
    "KnownValueMatcher",
    "ValueNormalization",
    "PhoneMatcher",
    "PiiMatch",
    "PseudonymizedFile",
    "PseudonymizedText",
    "RestoredSpan",
    "RestoredText",
    "RocksDBKeysetStore",
    "SQLiteKeysetStore",
    "TextReviewCandidate",
    "TextReviewPlan",
    "TextReviewProjection",
    "TextReviewResult",
    "TextReviewSpan",
    "TextReviewValidationError",
    "analyze_text",
    "apply_text_review",
    "approve_text_review",
    "detect",
    "detect_pii",
    "migrate_keyset_store",
    "project_text_review",
    "pseudonymize",
    "restore",
    "restore_with_spans",
    "unveil",
    "unveil_with_spans",
    "veil",
]
