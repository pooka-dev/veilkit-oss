"""Review and apply position-based veiling decisions for plain text."""

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from hashlib import sha256
from hmac import compare_digest, digest
from os import getpid
from secrets import token_bytes
from typing import Literal

from ._detection import (
    _TOKEN,
    Detector,
    DictionaryMatcher,
    Match,
    _detect_custom,
    _merge_matches,
    detect,
)
from ._edits import TextEdit, apply_edits
from ._keyset_store import KeysetWriter
from ._policy import Policy, MaskMode
from ._tokens import TokenMode, _validate_token_mode
from .masking import _Pseudonymizer, _extract_session, _save_text_edits

__all__ = [
    "ApprovedTextReview",
    "ReviewAddition",
    "ReviewApproval",
    "ReviewCandidate",
    "ReviewOutcome",
    "ReviewPlan",
    "ReviewRegion",
    "ReviewResult",
    "TextReviewCandidate",
    "TextReviewPlan",
    "TextReviewProjection",
    "TextReviewResult",
    "TextReviewSpan",
    "TextReviewValidationError",
    "analyze",
    "analyze_text",
    "apply",
    "apply_text_review",
    "approve",
    "approve_text_review",
    "project_text_review",
    "redact",
]
# Serialized review plans live in _review_plan, which imports this module.
_PLAN_NAMES = frozenset(
    {
        "ReviewAddition",
        "ReviewApproval",
        "ReviewCandidate",
        "ReviewOutcome",
        "ReviewPlan",
        "ReviewRegion",
        "ReviewResult",
        "analyze",
        "apply",
        "approve",
        "redact",
    }
)


def __getattr__(name: str):
    if name in _PLAN_NAMES:
        from . import _review_plan

        return getattr(_review_plan, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

_FORMAT_VERSION = 1
_REVIEW_KEY = token_bytes(32)
Source = Literal["builtin", "custom", "whole", "manual"]
Decision = Literal["veil", "keep"]


@dataclass(frozen=True, slots=True)
class TextReviewCandidate:
    """A categorized range in the source text, with contributing origins."""

    start: int
    end: int
    kind: str = field(repr=False)
    sources: tuple[Source, ...]


@dataclass(frozen=True, slots=True)
class TextReviewPlan:
    """Read-only, process-local analysis tied to an input and a policy revision."""

    input_sha256: str = field(repr=False)
    policy_version: str = field(repr=False)
    mode: MaskMode
    token_mode: TokenMode
    candidates: tuple[TextReviewCandidate, ...]
    _seal: bytes = field(repr=False)
    format_version: int = _FORMAT_VERSION


@dataclass(frozen=True, slots=True)
class ApprovedTextReview:
    """Immutable plan and occurrence-specific selections accepted by the caller."""

    plan: TextReviewPlan
    kept: frozenset[tuple[int, int]]
    added: tuple[TextReviewCandidate, ...]
    _seal: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class TextReviewSpan:
    """One reviewed range in the original text and its range in the result."""

    source_start: int
    source_end: int
    output_start: int
    output_end: int
    kind: str = field(repr=False)
    sources: tuple[Source, ...]
    decision: Decision
    ordinal: int | None


@dataclass(frozen=True, slots=True)
class TextReviewResult:
    """Output and reviewed spans in occurrence order."""

    text: str = field(repr=False)
    keyset_id: str | None
    spans: tuple[TextReviewSpan, ...]


@dataclass(frozen=True, slots=True)
class TextReviewProjection:
    """Text with caller-supplied replacements and spans in source order."""

    text: str = field(repr=False)
    spans: tuple[TextReviewSpan, ...]


class TextReviewValidationError(ValueError):
    """The projection's approval does not match the text, policy, or sealed plan."""


def _as_text(text: str) -> str:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    return str.__str__(text)


def _input_digest(text: str) -> str:
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _check_policy_version(policy_version: str) -> None:
    if type(policy_version) is not str or not policy_version.strip():
        raise ValueError("policy_version must be a nonempty string")


def _review_seal(*fields: object) -> bytes:
    # The payload is an ordered tuple of internal primitives.
    return digest(_REVIEW_KEY, repr((getpid(), fields)).encode("utf-8"), "sha256")


def _candidate_fields(
    candidates: tuple[TextReviewCandidate, ...],
) -> tuple[tuple[int, int, str, tuple[Source, ...]], ...]:
    return tuple((s.start, s.end, s.kind, s.sources) for s in candidates)


def _plan_seal(
    version: int,
    input_sha256: str,
    policy_version: str,
    mode: MaskMode,
    token_mode: TokenMode,
    candidates: tuple[TextReviewCandidate, ...],
) -> bytes:
    return _review_seal(
        version, input_sha256, policy_version, mode, token_mode, _candidate_fields(candidates)
    )


def _approval_seal(
    plan: TextReviewPlan,
    kept: frozenset[tuple[int, int]],
    added: tuple[TextReviewCandidate, ...],
) -> bytes:
    return _review_seal(plan._seal, tuple(sorted(kept)), _candidate_fields(added))


def _frozen_candidates(candidates: tuple[TextReviewCandidate, ...]) -> bool:
    return type(candidates) is tuple and all(
        type(span) is TextReviewCandidate
        and type(span.start) is int
        and type(span.end) is int
        and type(span.kind) is str
        and type(span.sources) is tuple
        and all(type(source) is str for source in span.sources)
        for span in candidates
    )


def _check_plan(text: str, plan: TextReviewPlan, policy_version: str) -> None:
    _check_policy_version(policy_version)
    if type(plan.format_version) is not int or plan.format_version != _FORMAT_VERSION:
        raise ValueError("Unsupported text review format version")
    if (
        type(plan.input_sha256) is not str
        or type(plan.policy_version) is not str
        or type(plan.mode) is not str
        or type(plan.token_mode) is not str
        or not _frozen_candidates(plan.candidates)
    ):
        raise ValueError("Invalid text review plan fields")
    seal = _plan_seal(
        plan.format_version, plan.input_sha256, plan.policy_version,
        plan.mode, plan.token_mode, plan.candidates,
    )
    if type(plan._seal) is not bytes or not compare_digest(seal, plan._seal):
        raise ValueError("Text review plan has changed or came from another process")
    if policy_version != plan.policy_version:
        raise ValueError("Text review policy version has changed")
    if _input_digest(text) != plan.input_sha256:
        raise ValueError("Text review input has changed")


def _review_candidates(
    builtins: list[Match],
    custom: list[Match],
    priority: tuple[str, ...] | None = None,
) -> tuple[TextReviewCandidate, ...]:
    if not custom:
        return tuple(
            TextReviewCandidate(m.start, m.end, m.kind, ("builtin",)) for m in builtins
        )
    contributors: tuple[tuple[Source, Iterator[Match]], ...] = (
        ("builtin", iter(builtins)),
        ("custom", iter(custom)),
    )
    pending = [next(matches, None) for _, matches in contributors]
    result = []
    for match in _merge_matches(builtins + custom, priority):
        sources = []
        for i, (source, matches) in enumerate(contributors):
            spans = pending[i]
            if spans is not None and spans.start < match.end:
                sources.append(source)
                while spans is not None and spans.start < match.end:
                    spans = next(matches, None)
                pending[i] = spans
        result.append(
            TextReviewCandidate(match.start, match.end, str.__str__(match.kind), tuple(sources))
        )
    return tuple(result)


def analyze_text(
    text: str,
    *,
    policy_version: str,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
) -> TextReviewPlan:
    """Analyze text without creating a keyset. Use a new revision when rules change."""
    _check_policy_version(policy_version)
    _validate_token_mode(token_mode)
    if type(token_mode) is not str or type(mode) is not str:
        raise ValueError("Text review modes must be strings")
    text = _as_text(text)
    input_sha256 = _input_digest(text)
    builtins_policy = (
        replace(policy, detectors=(), allowlist=None)
        if policy is not None and (policy.detectors or policy.allowlist is not None)
        else policy
    )
    builtins = detect(
        text,
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=builtins_policy,
        mode=mode,
    )
    if mode == "all":
        candidates = tuple(
            TextReviewCandidate(m.start, m.end, m.kind, ("whole",)) for m in builtins
        )
    else:
        kinds = None if policy is None else policy.kinds
        custom = []
        if policy is not None and policy.detectors and (kinds is None or kinds):
            for extra in policy.detectors:
                custom.extend(_detect_custom(text, extra, kinds))
        if detector is not None and (kinds is None or kinds):
            custom.extend(_detect_custom(text, detector, kinds))
        if custom:
            custom.sort(key=lambda hit: hit.start)
        candidates = _review_candidates(
            builtins, custom, None if policy is None else policy.priority
        )
        if policy is not None and policy.allowlist is not None:
            candidates = tuple(
                cand
                for cand in candidates
                if not policy.allowlist.allows(text[cand.start : cand.end], cand.kind)
            )
    seal = _plan_seal(
        _FORMAT_VERSION, input_sha256, policy_version, mode, token_mode, candidates
    )
    return TextReviewPlan(input_sha256, policy_version, mode, token_mode, candidates, seal)


def _valid_bounds(start: int, end: int, length: int) -> bool:
    return type(start) is int and type(end) is int and 0 <= start < end <= length


def _review_entries(
    plan: TextReviewPlan,
    kept: Iterable[tuple[int, int]],
    added: tuple[TextReviewCandidate, ...],
) -> list[tuple[TextReviewCandidate, bool]]:
    # Keep decisions name detected candidates only. Manual ranges are always veiled.
    kept = frozenset(kept)
    entries = [(span, (span.start, span.end) not in kept) for span in plan.candidates]
    entries.extend((span, True) for span in added)
    return sorted(entries, key=lambda entry: entry[0].start)


def approve_text_review(
    text: str,
    plan: TextReviewPlan,
    *,
    policy_version: str,
    keep: Iterable[tuple[int, int]] = (),
    add: Iterable[Match] = (),
) -> ApprovedTextReview:
    """Approve the candidates, with exact keep exceptions and manual additions.

    A manual range may overlap kept candidates, so it can adjust their boundaries.
    The ranges that will be veiled must stay disjoint.
    """
    if type(plan) is not TextReviewPlan:
        raise TypeError("Expected a TextReviewPlan")
    text = _as_text(text)
    _check_plan(text, plan, policy_version)

    detected = {(span.start, span.end) for span in plan.candidates}
    kept: set[tuple[int, int]] = set()
    for span in keep:
        if (
            type(span) is not tuple
            or len(span) != 2
            or not _valid_bounds(*span, len(text))
            or span not in detected
        ):
            raise ValueError("Keep decisions must identify exact candidate ranges")
        if span in kept:
            raise ValueError("Duplicate keep decision")
        kept.add(span)

    additions = []
    for match in add:
        if (
            not isinstance(match, Match)
            or not _valid_bounds(match.start, match.end, len(text))
            or not isinstance(match.kind, str)
            or not str.strip(match.kind)
        ):
            raise ValueError("Manual additions must have valid ranges and kinds")
        additions.append(
            TextReviewCandidate(
                match.start, match.end, str.__str__(match.kind), ("manual",)
            )
        )
    added = tuple(sorted(additions, key=lambda span: span.start))
    tokens = iter(_TOKEN.finditer(text)) if plan.mode == "detect" else iter(())
    token = next(tokens, None)
    previous_end = 0
    for span, veiled in _review_entries(plan, kept, added):
        if not veiled:
            continue
        if span.start < previous_end:
            raise ValueError("Text review ranges overlap or are duplicated")
        previous_end = span.end
        while token is not None and token.end() <= span.start:
            token = next(tokens, None)
        if token is not None and token.start() < span.end:
            raise ValueError("Text review range overlaps an existing Veilkit token")

    frozen_kept = frozenset(kept)
    seal = _approval_seal(plan, frozen_kept, added)
    return ApprovedTextReview(plan, frozen_kept, added, seal)


def _validated_approval_text(
    text: str,
    approval: ApprovedTextReview,
    policy_version: str,
) -> str:
    if type(approval) is not ApprovedTextReview:
        raise TypeError("Expected an ApprovedTextReview")
    plan = approval.plan
    if type(plan) is not TextReviewPlan:
        raise ValueError("Invalid approved text review plan")
    text = _as_text(text)
    _check_plan(text, plan, policy_version)
    if (
        type(approval.kept) is not frozenset
        or not all(
            type(span) is tuple and len(span) == 2 and _valid_bounds(*span, len(text))
            for span in approval.kept
        )
        or not _frozen_candidates(approval.added)
    ):
        raise ValueError("Invalid text review approval fields")
    seal = _approval_seal(plan, approval.kept, approval.added)
    if type(approval._seal) is not bytes or not compare_digest(seal, approval._seal):
        raise ValueError("Text review approval has changed or came from another process")
    return text


def _prepare_review_edits(
    text: str,
    approval: ApprovedTextReview,
    replace: Callable[[str, TextReviewCandidate], tuple[str, int | None]],
) -> tuple[list[TextEdit], tuple[TextReviewSpan, ...]]:
    entries = _review_entries(approval.plan, approval.kept, approval.added)
    edits: list[TextEdit] = []
    ordinals: list[int | None] = []
    starts: list[int] = []
    ends: list[int] = []
    output_starts: list[int] = []
    output_ends: list[int] = []
    shift = 0
    for span, veiled in entries:
        if veiled:
            replacement, ordinal = replace(text[span.start : span.end], span)
            edits.append((span.start, span.end, replacement))
            ordinals.append(ordinal)
            starts.append(span.start)
            ends.append(span.end)
            output_starts.append(span.start + shift)
            shift += len(replacement) - (span.end - span.start)
            output_ends.append(span.end + shift)

    def output_offset(position: int, *, is_end: bool) -> int:
        # A kept range under a manual range maps to the output that replaced it.
        if is_end:
            index = bisect_left(starts, position) - 1
            if index >= 0 and position <= ends[index]:
                return output_ends[index]
        else:
            index = bisect_right(starts, position) - 1
            if index >= 0 and position < ends[index]:
                return output_starts[index]
        return position if index < 0 else position + output_ends[index] - ends[index]

    spans = []
    edit_index = 0
    for span, veiled in entries:
        decision: Decision = "keep"
        ordinal = None
        if veiled:
            decision = "veil"
            output_start = output_starts[edit_index]
            output_end = output_ends[edit_index]
            ordinal = ordinals[edit_index]
            edit_index += 1
        else:
            output_start = output_offset(span.start, is_end=False)
            output_end = output_offset(span.end, is_end=True)
        spans.append(
            TextReviewSpan(
                span.start,
                span.end,
                output_start,
                output_end,
                span.kind,
                span.sources,
                decision,
                ordinal,
            )
        )
    return edits, tuple(spans)


def apply_text_review(
    text: str,
    approval: ApprovedTextReview,
    store: KeysetWriter,
    *,
    policy_version: str,
) -> TextReviewResult:
    """Apply the approved edits once per call, without running detection again."""
    text = _validated_approval_text(text, approval, policy_version)
    session = _extract_session(store)
    veiler = _Pseudonymizer(
        text, token_mode=approval.plan.token_mode, session=session
    )

    def veiler_replacement(
        original: str, candidate: TextReviewCandidate
    ) -> tuple[str, int | None]:
        replacement = veiler.token(original, kind=candidate.kind)
        return replacement, veiler.ordinals.get(original)

    edits, spans = _prepare_review_edits(text, approval, veiler_replacement)
    if not edits:
        return TextReviewResult(text, None, spans)
    masked = _save_text_edits(text, edits, veiler, store)
    return TextReviewResult(masked.text, masked.keyset_id, spans)


def project_text_review(
    text: str,
    approval: ApprovedTextReview,
    *,
    policy_version: str,
    replace: Callable[[str, TextReviewCandidate], str],
) -> TextReviewProjection:
    """Project a sealed approval using replace(original, candidate) for each veil decision.

    Returns source and output offsets with no keyset. Callback exceptions propagate.
    """
    try:
        text = _validated_approval_text(text, approval, policy_version)
    except ValueError as error:
        raise TextReviewValidationError(str(error)) from None
    if not callable(replace):
        raise TypeError("replace must be callable")

    def caller_replacement(
        original: str, candidate: TextReviewCandidate
    ) -> tuple[str, None]:
        replacement = replace(original, candidate)
        if not isinstance(replacement, str):
            raise TypeError("replace must return a string")
        return str.__str__(replacement), None

    edits, spans = _prepare_review_edits(text, approval, caller_replacement)
    return TextReviewProjection(apply_edits(text, edits), spans)
