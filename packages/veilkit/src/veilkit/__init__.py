"""Detect, veil, and unveil local content."""

from ._custom_rules import Allowlist, GlossaryMatcher, RegexMatcher, RegexRule
from ._detection import Detector, DictionaryMatcher, Match, detect
from ._filenames import veil_filename
from ._keyset_copy import copy_keysets
from ._keyset_crypto import KeysetAuthenticationError
from ._keyset_store import (
    KeysetEntry,
    KeysetNotFoundError,
    KeysetReader,
    KeysetStore,
    KeysetWriter,
)
from ._packs import PACK_NAMES
from ._phone import PhoneMatcher
from ._policy import BUILTIN_KINDS, Policy
from ._review_plan import (
    ReviewAddition,
    ReviewApproval,
    ReviewCandidate,
    ReviewOutcome,
    ReviewPlan,
    ReviewRegion,
    ReviewResult,
)
from ._rocks_store import RocksDBKeysetStore
from ._store import SQLiteKeysetStore
from ._surfaces import SurfaceReport
from ._tokens import TokenProfile
from .keyset_session import KeysetClosedError, LocalKeysetSession
from .known_values import KnownValueMatcher, ValueNormalization
from .masking import VeiledFile, VeiledText, redact, veil
from .restoration import (
    RestoredSpan,
    RestoredText,
    UnrestoredToken,
    UnveilReport,
    unveil,
    unveil_with_spans,
)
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
from .session import VeilSession

__all__ = [
    "Allowlist",
    "ApprovedTextReview",
    "BUILTIN_KINDS",
    "Detector",
    "DictionaryMatcher",
    "GlossaryMatcher",
    "KeysetAuthenticationError",
    "KeysetClosedError",
    "KeysetEntry",
    "KeysetNotFoundError",
    "KeysetReader",
    "KeysetStore",
    "KeysetWriter",
    "KnownValueMatcher",
    "LocalKeysetSession",
    "Match",
    "PACK_NAMES",
    "PhoneMatcher",
    "Policy",
    "RegexMatcher",
    "RegexRule",
    "RestoredSpan",
    "RestoredText",
    "ReviewAddition",
    "ReviewApproval",
    "ReviewCandidate",
    "ReviewOutcome",
    "ReviewPlan",
    "ReviewRegion",
    "ReviewResult",
    "RocksDBKeysetStore",
    "SQLiteKeysetStore",
    "SurfaceReport",
    "TextReviewCandidate",
    "TextReviewPlan",
    "TextReviewProjection",
    "TextReviewResult",
    "TextReviewSpan",
    "TextReviewValidationError",
    "TokenProfile",
    "UnrestoredToken",
    "UnveilReport",
    "ValueNormalization",
    "VeilSession",
    "VeiledFile",
    "VeiledText",
    "analyze_text",
    "apply_text_review",
    "approve_text_review",
    "copy_keysets",
    "detect",
    "project_text_review",
    "redact",
    "unveil",
    "unveil_with_spans",
    "veil",
    "veil_filename",
]
