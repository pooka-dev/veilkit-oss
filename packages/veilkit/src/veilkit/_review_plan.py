"""Serialized review plans for text, document text units, and OCR regions."""

from __future__ import annotations

import hmac
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, fields
from difflib import SequenceMatcher
from hashlib import sha256
from importlib import import_module
from inspect import signature
from typing import Any, Literal

from ._detection import _TOKEN, Detector, DictionaryMatcher, Match, _uses_numbers
from ._keyset_store import KeysetWriter
from ._policy import MaskMode, Policy, _check_policy
from ._tokens import TokenMode, _validate_token_mode
from .masking import redact as _redact_plain
from .review import (
    _FORMAT_VERSION as _TEXT_FORMAT_VERSION,
    TextReviewCandidate,
    TextReviewPlan,
    _plan_seal,
    analyze_text,
    apply_text_review,
    approve_text_review,
)

__all__ = [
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
]

MediaType = Literal[
    "text", "docx", "hwpx", "pptx", "xlsx", "csv", "markdown", "json", "env", "pdf", "image"
]
Outcome = Literal["veil", "keep", "propagated"]

_PLAN_FORMAT = "veilkit.review.plan"
_APPROVAL_FORMAT = "veilkit.review.approval"
_FORMAT_VERSION = 2
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SOURCES = frozenset({"builtin", "custom", "whole", "manual", "ocr"})
_OFFICE = frozenset({"docx", "hwpx", "pptx", "xlsx"})
_UNIT_OPTIONS: dict[str, frozenset[str]] = {
    "docx": frozenset({"engine"}),
    "hwpx": frozenset(),
    "pptx": frozenset({"slides", "on_unsupported"}),
    "xlsx": frozenset(
        {"sheet", "rows", "columns", "cells", "header_rows", "engine", "mask_charts"}
    ),
    "csv": frozenset({"header", "delimiter", "rows", "columns"}),
    "markdown": frozenset({"code_blocks", "inline_code", "links", "tables", "frontmatter"}),
    "json": frozenset({"jsonl", "include_paths", "exclude_paths"}),
    "env": frozenset({"include_keys", "exclude_keys"}),
}
_UNIT_OUTPUT_OPTIONS = frozenset({"preserve_newlines", "width"})
_REGION_ANALYZE_OPTIONS = {"pdf": frozenset({"pages", "padding"}), "image": frozenset({"padding"})}
_REDACT_OPTIONS = frozenset({"style", "label"})
_REGION_REDACT_OPTIONS = {
    "pdf": frozenset({"output_mode", "fallback", "overlay"}),
    "image": frozenset({"padding", "pixel_engine", "style", "label", "blur_radius", "block_size"}),
}
_REGION_APPLY_OPTIONS = {
    "pdf": frozenset({"output_mode", "fallback", "overlay", "restore_mode"}),
    "image": frozenset(
        {"padding", "pixel_engine", "restore_mode", "style", "label", "blur_radius", "block_size"}
    ),
}
_MEDIA_TYPES = frozenset({"text", *_UNIT_OPTIONS, *_REGION_APPLY_OPTIONS})
_NO_BUILTINS = Policy(builtins=False)


def _fail(message: str) -> ValueError:
    return ValueError(f"Invalid review data: {message}")


@dataclass(frozen=True, slots=True)
class ReviewRegion:
    """A candidate rectangle. PDF pages use display units; images use pixels."""

    left: float
    top: float
    right: float
    bottom: float
    page: int | None = None


@dataclass(frozen=True, slots=True)
class ReviewCandidate:
    """One detected range or region. It never contains the source text."""

    id: str
    kind: str = field(repr=False)
    sources: tuple[str, ...]
    unit: int | None = None
    start: int | None = None
    end: int | None = None
    part: str | None = None
    location: str | None = None
    region: ReviewRegion | None = None
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class ReviewAddition:
    """A manual range in a text unit, or a manual region for PDF and images."""

    kind: str = field(repr=False)
    unit: int | None = None
    start: int | None = None
    end: int | None = None
    region: ReviewRegion | None = None


@dataclass(frozen=True, slots=True)
class ReviewPlan:
    """A serializable analysis bound to the input digest and the policy fingerprint."""

    media_type: MediaType
    input_sha256: str = field(repr=False)
    policy_version: str = field(repr=False)
    policy_fingerprint: str = field(repr=False)
    options_sha256: str | None = field(repr=False)
    mode: MaskMode
    token_mode: TokenMode
    unit_count: int | None
    candidates: tuple[ReviewCandidate, ...]
    seal: str | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return _plan_dict(self, sealed=True)

    def to_json(self) -> str:
        return _dumps(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ReviewPlan:
        return _parse_plan(value)

    @classmethod
    def from_json(cls, value: str | bytes) -> ReviewPlan:
        return _parse_plan(_loads(value))


@dataclass(frozen=True, slots=True)
class ReviewApproval:
    """A plan with keep exceptions by candidate ID and manual additions."""

    plan: ReviewPlan
    keep: tuple[str, ...]
    add: tuple[ReviewAddition, ...]
    seal: str | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return _approval_dict(self, sealed=True)

    def to_json(self) -> str:
        return _dumps(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ReviewApproval:
        return _parse_approval(value)

    @classmethod
    def from_json(cls, value: str | bytes) -> ReviewApproval:
        return _parse_approval(_loads(value))


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    """The decision applied to a candidate (``c<n>``) or a manual addition (``m<n>``)."""

    id: str
    decision: Outcome
    kind: str = field(repr=False)
    sources: tuple[str, ...]
    unit: int | None = None
    start: int | None = None
    end: int | None = None
    output_start: int | None = None
    output_end: int | None = None
    ordinal: int | None = None
    region: ReviewRegion | None = None


@dataclass(frozen=True, slots=True)
class ReviewResult:
    """The applied output, its keyset, and one outcome per reviewed item."""

    media_type: MediaType
    keyset_id: str | None
    outcomes: tuple[ReviewOutcome, ...]
    text: str | None = field(default=None, repr=False)
    data: bytes | None = field(default=None, repr=False)
    surface_report: Any = None
    page_reports: tuple[Any, ...] = ()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _loads(value: str | bytes) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8")
    if not isinstance(value, str):
        raise TypeError("Review JSON must be str or bytes")

    def reject_constant(_: str) -> None:
        raise _fail("non-finite number")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise _fail("duplicate key")
            result[key] = item
        return result

    return json.loads(value, parse_constant=reject_constant, object_pairs_hook=unique)


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def _check_seal_key(seal_key: bytes | None) -> None:
    if seal_key is not None and (type(seal_key) is not bytes or len(seal_key) < 16):
        raise ValueError("seal_key must be at least 16 bytes")


def _seal(seal_key: bytes, payload: dict[str, Any]) -> str:
    return hmac.new(seal_key, _canonical(payload), "sha256").hexdigest()


def _region_dict(region: ReviewRegion) -> dict[str, Any]:
    result: dict[str, Any] = {
        "left": region.left,
        "top": region.top,
        "right": region.right,
        "bottom": region.bottom,
    }
    if region.page is not None:
        result["page"] = region.page
    return result


def _candidate_dict(candidate: ReviewCandidate) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": candidate.id,
        "kind": candidate.kind,
        "sources": list(candidate.sources),
    }
    if candidate.region is not None:
        result["region"] = _region_dict(candidate.region)
        if candidate.confidence is not None:
            result["confidence"] = candidate.confidence
    else:
        result.update(unit=candidate.unit, start=candidate.start, end=candidate.end)
        if candidate.part is not None:
            result["part"] = candidate.part
        if candidate.location is not None:
            result["location"] = candidate.location
    return result


def _addition_dict(addition: ReviewAddition) -> dict[str, Any]:
    if addition.region is not None:
        return {"kind": addition.kind, "region": _region_dict(addition.region)}
    return {
        "kind": addition.kind,
        "unit": addition.unit,
        "start": addition.start,
        "end": addition.end,
    }


def _plan_dict(plan: ReviewPlan, *, sealed: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "format": _PLAN_FORMAT,
        "format_version": _FORMAT_VERSION,
        "media_type": plan.media_type,
        "input_sha256": plan.input_sha256,
        "policy_version": plan.policy_version,
        "policy_fingerprint": plan.policy_fingerprint,
        "options_sha256": plan.options_sha256,
        "mode": plan.mode,
        "token_mode": plan.token_mode,
        "unit_count": plan.unit_count,
        "candidates": [_candidate_dict(candidate) for candidate in plan.candidates],
    }
    if sealed and plan.seal is not None:
        result["seal"] = plan.seal
    return result


def _approval_dict(approval: ReviewApproval, *, sealed: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "format": _APPROVAL_FORMAT,
        "format_version": _FORMAT_VERSION,
        "plan": _plan_dict(approval.plan, sealed=True),
        "keep": list(approval.keep),
        "add": [_addition_dict(addition) for addition in approval.add],
    }
    if sealed and approval.seal is not None:
        result["seal"] = approval.seal
    return result


def _int(value: Any, name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise _fail(name)
    return value


def _number(value: Any, name: str, *, integer: bool) -> float | int:
    if integer:
        if type(value) is not int:
            raise _fail(name)
        return value
    if type(value) not in (int, float) or not math.isfinite(value):
        raise _fail(name)
    return value


def _text(value: Any, name: str) -> str:
    if type(value) is not str or not value.strip():
        raise _fail(name)
    return value


def _keys(value: Mapping[str, Any], required: set[str], optional: set[str], name: str) -> None:
    if not isinstance(value, Mapping) or not required <= value.keys() <= required | optional:
        raise _fail(name)


def _parse_region(value: Any, media_type: str) -> ReviewRegion:
    pdf = media_type == "pdf"
    _keys(value, {"left", "top", "right", "bottom"} | ({"page"} if pdf else set()), set(), "region")
    region = ReviewRegion(
        *(
            _number(value[key], "region", integer=not pdf)
            for key in ("left", "top", "right", "bottom")
        ),
        page=_int(value["page"], "region page") if pdf else None,
    )
    _check_region(region, media_type)
    return region


def _check_region(region: ReviewRegion, media_type: str) -> None:
    pdf = media_type == "pdf"
    numbers = (region.left, region.top, region.right, region.bottom)
    if (
        type(region) is not ReviewRegion
        or any(
            (type(item) is not int) if not pdf else (type(item) not in (int, float) or not math.isfinite(item))
            for item in numbers
        )
        or region.left < 0
        or region.top < 0
        or region.left >= region.right
        or region.top >= region.bottom
        or (pdf and (type(region.page) is not int or region.page < 0))
        or (not pdf and region.page is not None)
    ):
        raise _fail("region bounds")


def _parse_plan(value: Any) -> ReviewPlan:
    _keys(
        value,
        {
            "format", "format_version", "media_type", "input_sha256", "policy_version",
            "policy_fingerprint", "options_sha256", "mode", "token_mode", "unit_count",
            "candidates",
        },
        {"seal"},
        "plan fields",
    )
    if value["format"] != _PLAN_FORMAT or value["format_version"] != _FORMAT_VERSION or type(value["format_version"]) is not int:
        raise ValueError("Unsupported review plan format")
    media_type = value["media_type"]
    if media_type not in _MEDIA_TYPES:
        raise _fail("media_type")
    for key in ("input_sha256", "policy_fingerprint"):
        if type(value[key]) is not str or not _HEX64.fullmatch(value[key]):
            raise _fail(key)
    options_sha256 = value["options_sha256"]
    if (options_sha256 is None) != (media_type not in _UNIT_OPTIONS) or (
        options_sha256 is not None
        and (type(options_sha256) is not str or not _HEX64.fullmatch(options_sha256))
    ):
        raise _fail("options_sha256")
    if value["mode"] not in ("detect", "all") or value["token_mode"] not in ("key", "semantic", "length"):
        raise _fail("mode")
    unit_count = value["unit_count"]
    if media_type in _REGION_APPLY_OPTIONS:
        if unit_count is not None:
            raise _fail("unit_count")
    else:
        _int(unit_count, "unit_count")
    seal = value.get("seal")
    if seal is not None and (type(seal) is not str or not _HEX64.fullmatch(seal)):
        raise _fail("seal")
    candidates = value["candidates"]
    if not isinstance(candidates, list):
        raise _fail("candidates")
    parsed = tuple(_parse_candidate(item, media_type, unit_count) for item in candidates)
    plan = ReviewPlan(
        media_type,
        value["input_sha256"],
        _text(value["policy_version"], "policy_version"),
        value["policy_fingerprint"],
        options_sha256,
        value["mode"],
        value["token_mode"],
        unit_count,
        parsed,
        seal,
    )
    _check_candidates(plan)
    return plan


def _parse_candidate(value: Any, media_type: str, unit_count: int | None) -> ReviewCandidate:
    regions = media_type in _REGION_APPLY_OPTIONS
    if regions:
        _keys(value, {"id", "kind", "sources", "region"}, {"confidence"}, "candidate")
    else:
        _keys(value, {"id", "kind", "sources", "unit", "start", "end"}, {"part", "location"}, "candidate")
    sources = value["sources"]
    if not isinstance(sources, list) or not sources:
        raise _fail("candidate sources")
    if regions:
        confidence = value.get("confidence")
        if confidence is not None:
            _number(confidence, "confidence", integer=False)
        return ReviewCandidate(
            _text(value["id"], "candidate id"),
            _text(value["kind"], "candidate kind"),
            tuple(sources),
            region=_parse_region(value["region"], media_type),
            confidence=confidence,
        )
    for key in ("part", "location"):
        if key in value and type(value[key]) is not str:
            raise _fail(f"candidate {key}")
    return ReviewCandidate(
        _text(value["id"], "candidate id"),
        _text(value["kind"], "candidate kind"),
        tuple(sources),
        unit=_int(value["unit"], "candidate unit"),
        start=_int(value["start"], "candidate start"),
        end=_int(value["end"], "candidate end", minimum=1),
        part=value.get("part"),
        location=value.get("location"),
    )


def _check_candidates(plan: ReviewPlan) -> None:
    if type(plan.candidates) is not tuple:
        raise _fail("candidates")
    regions = plan.media_type in _REGION_APPLY_OPTIONS
    seen = set()
    previous = (-1, -1)
    for index, candidate in enumerate(plan.candidates, 1):
        if (
            type(candidate) is not ReviewCandidate
            or candidate.id != f"c{index}"
            or candidate.id in seen
            or type(candidate.kind) is not str
            or not candidate.kind.strip()
            or type(candidate.sources) is not tuple
            or not candidate.sources
            or any(source not in _SOURCES or source == "manual" for source in candidate.sources)
        ):
            raise _fail("candidate")
        seen.add(candidate.id)
        if regions:
            if candidate.region is None or candidate.unit is not None:
                raise _fail("candidate region")
            _check_region(candidate.region, plan.media_type)
            continue
        if (
            candidate.region is not None
            or type(candidate.unit) is not int
            or type(candidate.start) is not int
            or type(candidate.end) is not int
            or not 0 <= candidate.start < candidate.end
            or not 0 <= candidate.unit < (plan.unit_count or 0)
            or (candidate.unit, candidate.start) < previous
        ):
            raise _fail("candidate range")
        previous = (candidate.unit, candidate.end)


def _check_bounds(candidates: Iterable[ReviewCandidate], lengths: list[int]) -> None:
    for candidate in candidates:
        if candidate.end > lengths[candidate.unit]:  # type: ignore[index,operator]
            raise ValueError("Review candidate range is outside its unit")


def _check_numbers(kind: str, numbers: bool, policy: Policy | None) -> None:
    if kind == "xlsx" and _uses_numbers(numbers, policy):
        raise ValueError("Reviewing xlsx input does not support numbers; numeric cells are not text units")


def _parse_addition(value: Any, media_type: str) -> ReviewAddition:
    if media_type in _REGION_APPLY_OPTIONS:
        _keys(value, {"kind", "region"}, set(), "addition")
        return ReviewAddition(
            _text(value["kind"], "addition kind"), region=_parse_region(value["region"], media_type)
        )
    _keys(value, {"kind", "unit", "start", "end"}, set(), "addition")
    return ReviewAddition(
        _text(value["kind"], "addition kind"),
        unit=_int(value["unit"], "addition unit"),
        start=_int(value["start"], "addition start"),
        end=_int(value["end"], "addition end", minimum=1),
    )


def _parse_approval(value: Any) -> ReviewApproval:
    _keys(value, {"format", "format_version", "plan", "keep", "add"}, {"seal"}, "approval fields")
    if value["format"] != _APPROVAL_FORMAT or value["format_version"] != _FORMAT_VERSION or type(value["format_version"]) is not int:
        raise ValueError("Unsupported review approval format")
    plan = _parse_plan(value["plan"])
    keep, add = value["keep"], value["add"]
    if not isinstance(keep, list) or not isinstance(add, list):
        raise _fail("decisions")
    seal = value.get("seal")
    if seal is not None and (type(seal) is not str or not _HEX64.fullmatch(seal)):
        raise _fail("seal")
    approval = ReviewApproval(
        plan,
        tuple(keep),
        tuple(_parse_addition(item, plan.media_type) for item in add),
        seal,
    )
    _check_decisions(approval)
    return approval


def _fingerprint_value(value: Any) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return repr(value)
    if isinstance(value, (list, tuple)):
        return [_fingerprint_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_fingerprint_value(item) for item in value), key=_dumps)
    # Callables and matchers are identified by type; bump policy_version for content changes.
    return {"type": f"{type(value).__module__}.{type(value).__qualname__}"}


def _policy_fingerprint(
    policy: Policy | None,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    detector: Detector | None,
) -> str:
    described = None
    if policy is not None:
        described = {item.name: _fingerprint_value(getattr(policy, item.name)) for item in fields(policy)}
    return sha256(
        _canonical(
            {
                "policy": described,
                "dictionary": _fingerprint_value(dictionary),
                "detector": _fingerprint_value(detector),
                "nouns": nouns,
                "numbers": numbers,
            }
        )
    ).hexdigest()


def _option_value(value: Any) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if isinstance(value, tuple):
        return {"tuple": [_option_value(item) for item in value]}
    if isinstance(value, list):
        return [_option_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return {"set": sorted((_option_value(item) for item in value), key=_dumps)}
    raise TypeError("Review options must use JSON-compatible values")


def _split_options(
    media_type: str, options: Mapping[str, Any] | None, allowed: frozenset[str]
) -> dict[str, Any]:
    if options is None:
        return {}
    if not isinstance(options, Mapping) or any(type(key) is not str for key in options):
        raise TypeError("options must be a mapping of names to values")
    unknown = set(options) - allowed
    if unknown:
        raise ValueError(f"Unsupported review options for {media_type}: {sorted(unknown)}")
    return dict(options)


def _options_digest(structural: Mapping[str, Any]) -> str:
    return sha256(
        _canonical({key: _option_value(value) for key, value in sorted(structural.items())})
    ).hexdigest()


def _digest(source: str | bytes) -> str:
    if isinstance(source, str):
        return sha256(str.__str__(source).encode("utf-8", "surrogatepass")).hexdigest()
    return sha256(bytes(source)).hexdigest()


def _media_type(source: Any, media_type: str | None) -> str:
    if isinstance(source, str):
        if media_type not in (None, "text"):
            raise ValueError("Text input requires media_type='text'")
        return "text"
    if not isinstance(source, (bytes, bytearray, memoryview)):
        raise TypeError("Review input must be str or bytes")
    if media_type is None or media_type == "text" or media_type not in _MEDIA_TYPES:
        raise ValueError("Choose the document media_type for bytes input")
    return media_type


def _document_module(media_type: str):
    if media_type == "image":
        return import_module("veilkit.image")
    return import_module(f"veilkit.documents.{media_type}")


def _first_free(text: str) -> int | None:
    position = 0
    for token in _TOKEN.finditer(text):
        if token.start() > position:
            break
        position = max(position, token.end())
    return position if position < len(text) else None


_Unit = tuple[str, str, str, "tuple[str, str] | None"]


def _units(media_type: str, data: bytes, structural: Mapping[str, Any]) -> list[_Unit]:
    """Return (context, value, suffix, label) for each detected unit, in veil order."""
    module = _document_module(media_type)
    hook = getattr(module, "_review_units", None)
    if hook is not None:
        return hook(data, **structural)
    seen: list[str] = []

    def capture(text: str) -> list[Match]:
        if text:
            seen.append(text)
        return []

    module.redact(data, policy=_NO_BUILTINS, detector=capture, **structural)
    labels = _labels(media_type, data, structural, seen)
    return [("", text, "", label) for text, label in zip(seen, labels)]


def _labels(
    media_type: str, data: bytes, structural: Mapping[str, Any], units: list[str]
) -> list[tuple[str, str] | None]:
    unknown: list[tuple[str, str] | None] = [None] * len(units)
    preview = getattr(_document_module(media_type), "preview", None)
    if preview is None:
        return unknown
    accepted = signature(preview).parameters
    seen: list[tuple[str, bool]] = []

    def mark(text: str) -> list[Match]:
        if not text:
            return []
        position = _first_free(text)
        seen.append((text, position is not None))
        return [] if position is None else [Match(position, position + 1, "UNIT")]

    try:
        matches = iter(
            preview(
                data,
                policy=_NO_BUILTINS,
                detector=mark,
                **{key: value for key, value in structural.items() if key in accepted},
            )
        )
        if [text for text, _ in seen] != units:
            return unknown
        labels: list[tuple[str, str] | None] = []
        for _, marked in seen:
            if marked:
                found = next(matches)
                labels.append((found.part, found.unit))
            else:
                labels.append(None)
        if next(matches, None) is not None:
            return unknown
        return labels
    except (StopIteration, ValueError, TypeError):
        return unknown


def _unit_candidates(
    index: int, unit: _Unit, first_id: int, analysis: Mapping[str, Any]
) -> list[ReviewCandidate]:
    context, text, suffix, label = unit
    start, stop = len(context), len(context) + len(text)
    found = analyze_text(context + text + suffix, policy_version="unit", **analysis).candidates
    part, location = label if label is not None else (None, None)
    clipped = [
        (max(c.start, start) - start, min(c.end, stop) - start, c)
        for c in found
        if c.end > start and c.start < stop
    ]
    return [
        ReviewCandidate(
            f"c{first_id + offset}",
            candidate.kind,
            tuple(candidate.sources),
            unit=index,
            start=begin,
            end=end,
            part=part,
            location=location,
        )
        for offset, (begin, end, candidate) in enumerate(clipped)
    ]


def analyze(
    source: str | bytes,
    *,
    policy_version: str,
    media_type: MediaType | None = None,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    mode: MaskMode = "detect",
    token_mode: TokenMode = "key",
    detector: Detector | None = None,
    options: Mapping[str, Any] | None = None,
    recognizer: Any = None,
    seal_key: bytes | None = None,
) -> ReviewPlan:
    """Analyze text, a document, or OCR regions into a plan without source text.

    The plan records the input SHA-256, the caller's policy version, a policy
    fingerprint and, for documents, a digest of the unit selection options.
    PDF and image inputs need ``recognizer`` and produce region candidates.
    """
    _check_seal_key(seal_key)
    _check_policy(policy)
    if type(policy_version) is not str or not policy_version.strip():
        raise ValueError("policy_version must be a nonempty string")
    if mode not in ("detect", "all"):
        raise ValueError("mode must be 'detect' or 'all'")
    _validate_token_mode(token_mode)
    kind = _media_type(source, media_type)
    fingerprint = _policy_fingerprint(policy, dictionary, nouns, numbers, detector)
    analysis = {
        "dictionary": dictionary,
        "nouns": nouns,
        "numbers": numbers,
        "policy": policy,
        "mode": mode,
        "token_mode": token_mode,
        "detector": detector,
    }
    options_sha256 = None
    unit_count: int | None
    if kind == "text":
        _split_options(kind, options, frozenset())
        text = str.__str__(source)  # type: ignore[arg-type]
        unit_count = 1
        candidates = _unit_candidates(0, ("", text, "", None), 1, analysis)
        digest = _digest(text)
    elif kind in _UNIT_OPTIONS:
        _check_numbers(kind, numbers, policy)
        structural = _split_options(kind, options, _UNIT_OPTIONS[kind])
        data = bytes(source)  # type: ignore[arg-type]
        units = _units(kind, data, structural)
        candidates = []
        for index, unit in enumerate(units):
            candidates.extend(_unit_candidates(index, unit, len(candidates) + 1, analysis))
        unit_count = len(units)
        options_sha256 = _options_digest(structural)
        digest = _digest(data)
    else:
        if recognizer is None:
            raise ValueError(f"Reviewing {kind} input needs an OCR recognizer")
        if mode != "detect":
            raise ValueError(f"Reviewing {kind} input supports mode='detect' only")
        settings = _split_options(kind, options, _REGION_ANALYZE_OPTIONS[kind])
        data = bytes(source)  # type: ignore[arg-type]
        found = _document_module(kind).preview_ocr(
            data,
            recognizer=recognizer,
            dictionary=dictionary,
            nouns=nouns,
            numbers=numbers,
            policy=policy,
            detector=detector,
            **settings,
        )
        candidates = [
            ReviewCandidate(
                f"c{index}",
                str.__str__(match.kind),
                ("ocr",),
                region=ReviewRegion(
                    match.region.left,
                    match.region.top,
                    match.region.right,
                    match.region.bottom,
                    page=getattr(match.region, "page", None) if kind == "pdf" else None,
                ),
                confidence=match.confidence,
            )
            for index, match in enumerate(found, 1)
        ]
        unit_count = None
        digest = _digest(data)
    plan = ReviewPlan(
        kind,  # type: ignore[arg-type]
        digest,
        policy_version,
        fingerprint,
        options_sha256,
        mode,
        token_mode,
        unit_count,
        tuple(candidates),
    )
    _check_candidates(plan)
    if seal_key is not None:
        plan = ReviewPlan(
            *(getattr(plan, item.name) for item in fields(ReviewPlan) if item.name != "seal"),
            seal=_seal(seal_key, _plan_dict(plan, sealed=False)),
        )
    return plan


def _veiled_entries(
    approval: ReviewApproval,
) -> list[tuple[str, ReviewCandidate | ReviewAddition]]:
    kept = set(approval.keep)
    entries: list[tuple[str, ReviewCandidate | ReviewAddition]] = [
        (candidate.id, candidate)
        for candidate in approval.plan.candidates
        if candidate.id not in kept
    ]
    entries.extend((f"m{index}", addition) for index, addition in enumerate(approval.add, 1))
    return entries


def _check_decisions(approval: ReviewApproval) -> None:
    plan = approval.plan
    if type(plan) is not ReviewPlan or type(approval.keep) is not tuple or type(approval.add) is not tuple:
        raise _fail("approval")
    _check_candidates(plan)
    ids = {candidate.id for candidate in plan.candidates}
    if (
        any(type(item) is not str or item not in ids for item in approval.keep)
        or len(set(approval.keep)) != len(approval.keep)
    ):
        raise ValueError("Keep decisions must name distinct plan candidates")
    regions = plan.media_type in _REGION_APPLY_OPTIONS
    for addition in approval.add:
        if type(addition) is not ReviewAddition or type(addition.kind) is not str or not addition.kind.strip():
            raise ValueError("Manual additions must have a kind")
        if regions:
            if addition.region is None or addition.unit is not None or addition.start is not None:
                raise ValueError("Manual additions for this media type need a region")
            _check_region(addition.region, plan.media_type)
        elif (
            addition.region is not None
            or type(addition.unit) is not int
            or type(addition.start) is not int
            or type(addition.end) is not int
            or not 0 <= addition.start < addition.end
            or not 0 <= addition.unit < (plan.unit_count or 0)
        ):
            raise ValueError("Manual additions need a unit and a valid range")
    if regions:
        return
    ranges = sorted(
        (item.unit, item.start, item.end) for _, item in _veiled_entries(approval)  # type: ignore[misc]
    )
    for previous, current in zip(ranges, ranges[1:]):
        if current[0] == previous[0] and current[1] < previous[2]:
            raise ValueError("Ranges to veil overlap or are duplicated")


def approve(
    plan: ReviewPlan | str | bytes,
    *,
    keep: Iterable[str] = (),
    add: Iterable[ReviewAddition | Match] = (),
    seal_key: bytes | None = None,
) -> ReviewApproval:
    """Approve every candidate except ``keep`` IDs and add manual ranges or regions.

    A manual range may overlap kept candidates to adjust their bounds; the
    ranges that will be veiled must not overlap each other. ``Match`` is
    accepted for text plans and targets unit 0.
    """
    _check_seal_key(seal_key)
    if not isinstance(plan, ReviewPlan):
        plan = ReviewPlan.from_json(plan)
    _verify_plan_seal(plan, seal_key)
    if isinstance(keep, (str, bytes)):
        raise TypeError("keep must be a collection of candidate IDs")
    additions = []
    for item in add:
        if isinstance(item, Match):
            if plan.media_type != "text":
                raise TypeError("Use ReviewAddition for document and region plans")
            item = ReviewAddition(item.kind, unit=0, start=item.start, end=item.end)
        additions.append(item)
    approval = ReviewApproval(plan, tuple(keep), tuple(additions))
    _check_decisions(approval)
    if seal_key is not None:
        approval = ReviewApproval(
            plan,
            approval.keep,
            approval.add,
            _seal(seal_key, _approval_dict(approval, sealed=False)),
        )
    return approval


def _verify_plan_seal(plan: ReviewPlan, seal_key: bytes | None) -> None:
    if seal_key is None:
        if plan.seal is not None:
            raise ValueError("A sealed review plan needs its seal_key")
        return
    if plan.seal is None or not hmac.compare_digest(
        _seal(seal_key, _plan_dict(plan, sealed=False)), plan.seal
    ):
        raise ValueError("The review plan seal does not match")


def _verify_approval_seal(approval: ReviewApproval, seal_key: bytes | None) -> None:
    _verify_plan_seal(approval.plan, seal_key)
    if seal_key is None:
        if approval.seal is not None:
            raise ValueError("A sealed review approval needs its seal_key")
        return
    if approval.seal is None or not hmac.compare_digest(
        _seal(seal_key, _approval_dict(approval, sealed=False)), approval.seal
    ):
        raise ValueError("The review approval seal does not match")


def _text_plan(plan: ReviewPlan, candidates: Iterable[ReviewCandidate]) -> TextReviewPlan:
    items = tuple(
        TextReviewCandidate(candidate.start, candidate.end, candidate.kind, candidate.sources)  # type: ignore[arg-type]
        for candidate in candidates
    )
    return TextReviewPlan(
        plan.input_sha256,
        plan.policy_version,
        plan.mode,
        plan.token_mode,
        items,
        _plan_seal(
            _TEXT_FORMAT_VERSION,
            plan.input_sha256,
            plan.policy_version,
            plan.mode,
            plan.token_mode,
            items,
        ),
    )


def _check_unit(
    plan: ReviewPlan,
    text: str,
    candidates: list[ReviewCandidate],
    kept: set[str],
    additions: list[ReviewAddition],
) -> None:
    # Reuse the text review checks: exact keep ranges, disjoint veiled ranges, token bounds.
    unit_plan = _text_plan(
        ReviewPlan(
            "text",
            _digest(text),
            plan.policy_version,
            plan.policy_fingerprint,
            None,
            plan.mode,
            plan.token_mode,
            1,
            (),
        ),
        candidates,
    )
    approve_text_review(
        text,
        unit_plan,
        policy_version=plan.policy_version,
        keep=[(candidate.start, candidate.end) for candidate in candidates if candidate.id in kept],
        add=[Match(item.start, item.end, item.kind) for item in additions],  # type: ignore[arg-type]
    )


def _apply_text(
    text: str, approval: ReviewApproval, store: KeysetWriter
) -> ReviewResult:
    plan = approval.plan
    _check_bounds(plan.candidates, [len(text)])
    kept = set(approval.keep)
    text_plan = _text_plan(plan, plan.candidates)
    reviewed = approve_text_review(
        text,
        text_plan,
        policy_version=plan.policy_version,
        keep=[(c.start, c.end) for c in plan.candidates if c.id in kept],
        add=[Match(a.start, a.end, a.kind) for a in approval.add],  # type: ignore[arg-type]
    )
    result = apply_text_review(text, reviewed, store, policy_version=plan.policy_version)
    ids = {(c.start, c.end, c.sources): c.id for c in plan.candidates}
    ids.update(
        ((a.start, a.end, ("manual",)), f"m{index}") for index, a in enumerate(approval.add, 1)
    )
    outcomes = tuple(
        ReviewOutcome(
            ids[(span.source_start, span.source_end, span.sources)],
            span.decision,
            span.kind,
            span.sources,
            unit=0,
            start=span.source_start,
            end=span.source_end,
            output_start=span.output_start,
            output_end=span.output_end,
            ordinal=span.ordinal,
        )
        for span in result.spans
    )
    return ReviewResult("text", result.keyset_id, outcomes, text=result.text)


def _redact_text(text: str, approval: ReviewApproval, output: Mapping[str, Any]) -> ReviewResult:
    plan = approval.plan
    _check_bounds(plan.candidates, [len(text)])
    kept = set(approval.keep)
    candidates = list(plan.candidates)
    additions = list(approval.add)
    _check_unit(plan, text, candidates, kept, additions)
    spans = sorted(
        [Match(c.start, c.end, c.kind) for c in candidates if c.id not in kept]  # type: ignore[arg-type]
        + [Match(a.start, a.end, a.kind) for a in additions],  # type: ignore[arg-type]
        key=lambda match: match.start,
    )

    def replay(value: str) -> list[Match]:
        if value != text:
            raise ValueError("Review input has changed")
        return spans

    redacted = (
        _redact_plain(text, policy=_NO_BUILTINS, detector=replay, **output) if spans else text
    )
    outcomes = [
        ReviewOutcome(
            c.id,
            "keep" if c.id in kept else "veil",
            c.kind,
            c.sources,
            unit=0,
            start=c.start,
            end=c.end,
        )
        for c in candidates
    ]
    outcomes.extend(
        ReviewOutcome(f"m{index}", "veil", a.kind, ("manual",), unit=0, start=a.start, end=a.end)
        for index, a in enumerate(additions, 1)
    )
    outcomes.sort(key=lambda item: (item.start, item.end))  # type: ignore[arg-type]
    return ReviewResult("text", None, tuple(outcomes), text=redacted)


@dataclass(frozen=True)
class _Redacted:
    data: bytes
    keyset_id: None = None
    surface_report: Any = None
    page_reports: tuple[Any, ...] = ()


def _changed_ranges(
    media_type: str,
    units: list[str],
    data: bytes,
    structural: Mapping[str, Any],
    candidates: Iterable[ReviewCandidate],
    kept: set[str],
) -> dict[str, bool]:
    """Report whether Office repeat propagation changed each kept range in the output."""
    try:
        after = [text for _, text, _, _ in _units(media_type, data, structural)]
    except ValueError:
        # The keyset is already written; a selector that no longer matches the
        # veiled output (such as a masked header) leaves the kept results as keep.
        return {}
    if len(after) != len(units):
        return {}
    equal: dict[int, list[tuple[int, int]]] = {}
    result = {}
    for candidate in candidates:
        if candidate.id not in kept:
            continue
        unit = candidate.unit
        assert unit is not None and candidate.start is not None and candidate.end is not None
        if unit not in equal:
            blocks = SequenceMatcher(None, units[unit], after[unit], autojunk=False)
            equal[unit] = [(a, a + size) for a, _, size in blocks.get_matching_blocks() if size]
        result[candidate.id] = not any(
            start <= candidate.start and candidate.end <= stop for start, stop in equal[unit]
        )
    return result


def _apply_units(
    data: bytes,
    approval: ReviewApproval,
    store: KeysetWriter | None,
    structural: Mapping[str, Any],
    output: Mapping[str, Any],
) -> ReviewResult:
    plan = approval.plan
    records = _units(plan.media_type, data, structural)
    if len(records) != plan.unit_count:
        raise ValueError("Review document units have changed")
    units = [text for _, text, _, _ in records]
    _check_bounds(plan.candidates, [len(text) for text in units])
    seen = [context + text + suffix for context, text, suffix, _ in records]
    kept = set(approval.keep)
    by_unit: dict[int, list[ReviewCandidate]] = {}
    for candidate in plan.candidates:
        by_unit.setdefault(candidate.unit, []).append(candidate)  # type: ignore[arg-type]
    added: dict[int, list[ReviewAddition]] = {}
    for addition in approval.add:
        added.setdefault(addition.unit, []).append(addition)  # type: ignore[arg-type]
    whole = plan.mode == "all" and not kept and not approval.add
    spans: dict[int, list[Match]] = {}
    for unit in sorted(by_unit.keys() | added.keys()):
        candidates = by_unit.get(unit, [])
        additions = added.get(unit, [])
        if not whole:
            _check_unit(plan, units[unit], candidates, kept, additions)
        spans[unit] = sorted(
            [Match(c.start, c.end, c.kind) for c in candidates if c.id not in kept]  # type: ignore[arg-type]
            + [Match(a.start, a.end, a.kind) for a in additions],  # type: ignore[arg-type]
            key=lambda match: match.start,
        )
    position = 0

    def replay(text: str) -> list[Match]:
        nonlocal position
        if not text:
            return []
        if position >= len(seen) or text != seen[position]:
            raise ValueError("Review document units have changed")
        shift = len(records[position][0])
        position += 1
        return [
            Match(m.start + shift, m.end + shift, m.kind) for m in spans.get(position - 1, [])
        ]

    module = _document_module(plan.media_type)
    one_way = store is None
    veiled: Any
    if not any(spans.values()) and not whole:
        veiled = None
    elif whole:
        veiled = (
            _Redacted(module.redact(data, mode="all", **structural, **output))
            if one_way
            else module.veil(
                data, store, mode="all", token_mode=plan.token_mode, **structural, **output
            )
        )
    else:
        veiled = (
            _Redacted(
                module.redact(
                    data, policy=_NO_BUILTINS, detector=replay, **structural, **output
                )
            )
            if one_way
            else module.veil(
                data,
                store,
                policy=_NO_BUILTINS,
                detector=replay,
                token_mode=plan.token_mode,
                **structural,
                **output,
            )
        )
        if position != len(units):
            raise ValueError("Review document units have changed")
    if veiled is None:
        return ReviewResult(
            plan.media_type,
            None,
            tuple(
                ReviewOutcome(c.id, "keep", c.kind, c.sources, unit=c.unit, start=c.start, end=c.end)
                for c in plan.candidates
            ),
            data=data,
        )
    changed = (
        _changed_ranges(plan.media_type, units, veiled.data, structural, plan.candidates, kept)
        if plan.media_type in _OFFICE and kept
        else {}
    )
    outcomes = []
    for candidate in plan.candidates:
        decision: Outcome = "veil"
        if candidate.id in kept:
            decision = "propagated" if changed.get(candidate.id) else "keep"
        outcomes.append(
            ReviewOutcome(
                candidate.id,
                decision,
                candidate.kind,
                candidate.sources,
                unit=candidate.unit,
                start=candidate.start,
                end=candidate.end,
            )
        )
    outcomes.extend(
        ReviewOutcome(
            f"m{index}", "veil", a.kind, ("manual",), unit=a.unit, start=a.start, end=a.end
        )
        for index, a in enumerate(approval.add, 1)
    )
    outcomes.sort(key=lambda item: (item.unit, item.start, item.end))  # type: ignore[arg-type]
    return ReviewResult(
        plan.media_type,
        veiled.keyset_id,
        tuple(outcomes),
        data=veiled.data,
        surface_report=veiled.surface_report,
        page_reports=veiled.page_reports,
    )


def _apply_regions(
    data: bytes,
    approval: ReviewApproval,
    store: KeysetWriter | None,
    output: Mapping[str, Any],
) -> ReviewResult:
    plan = approval.plan
    kept = set(approval.keep)
    entries = _veiled_entries(approval)
    module = _document_module(plan.media_type)
    region_type = module.Region
    regions = []
    for _, item in entries:
        region = item.region
        assert region is not None
        if plan.media_type == "pdf":
            regions.append(region_type(region.page, region.left, region.top, region.right, region.bottom))
        else:
            regions.append(region_type(int(region.left), int(region.top), int(region.right), int(region.bottom)))
    outcomes = [
        ReviewOutcome(
            candidate.id,
            "keep" if candidate.id in kept else "veil",
            candidate.kind,
            candidate.sources,
            region=candidate.region,
        )
        for candidate in plan.candidates
    ]
    outcomes.extend(
        ReviewOutcome(f"m{index}", "veil", a.kind, ("manual",), region=a.region)
        for index, a in enumerate(approval.add, 1)
    )
    if not regions:
        return ReviewResult(plan.media_type, None, tuple(outcomes), data=data)
    # Regions only: passing a policy would run automatic detection again.
    if store is None:
        redacted = (
            module.redact(data, regions=regions, **output)
            if plan.media_type == "pdf"
            else module.redact(data, regions, **output)
        )
        return ReviewResult(plan.media_type, None, tuple(outcomes), data=redacted)
    veiled = module.veil(data, store, regions=regions, **output)
    return ReviewResult(
        plan.media_type,
        veiled.keyset_id,
        tuple(outcomes),
        data=veiled.data,
        surface_report=veiled.surface_report,
        page_reports=veiled.page_reports,
    )


def _verified(
    source: str | bytes,
    approval: ReviewApproval | str | bytes,
    *,
    policy_version: str,
    dictionary: DictionaryMatcher | None,
    nouns: bool,
    numbers: bool,
    policy: Policy | None,
    detector: Detector | None,
    seal_key: bytes | None,
) -> tuple[ReviewApproval, str, str | bytes]:
    _check_seal_key(seal_key)
    _check_policy(policy)
    if not isinstance(approval, ReviewApproval):
        approval = ReviewApproval.from_json(approval)
    _check_decisions(approval)
    _verify_approval_seal(approval, seal_key)
    plan = approval.plan
    kind = _media_type(source, plan.media_type if not isinstance(source, str) else None)
    if kind != plan.media_type:
        raise ValueError("Review input media type has changed")
    if type(policy_version) is not str or policy_version != plan.policy_version:
        raise ValueError("Review policy version has changed")
    if _policy_fingerprint(policy, dictionary, nouns, numbers, detector) != plan.policy_fingerprint:
        raise ValueError("Review policy fingerprint has changed")
    if kind == "text":
        text = str.__str__(source)  # type: ignore[arg-type]
        if _digest(text) != plan.input_sha256:
            raise ValueError("Review input has changed")
        return approval, kind, text
    data = bytes(source)  # type: ignore[arg-type]
    if _digest(data) != plan.input_sha256:
        raise ValueError("Review input has changed")
    if kind in _UNIT_OPTIONS:
        _check_numbers(kind, numbers, policy)
    return approval, kind, data


def _unit_settings(
    kind: str, plan: ReviewPlan, options: Mapping[str, Any] | None, extra: frozenset[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    settings = _split_options(kind, options, _UNIT_OPTIONS[kind] | _UNIT_OUTPUT_OPTIONS | extra)
    structural = {k: v for k, v in settings.items() if k in _UNIT_OPTIONS[kind]}
    if _options_digest(structural) != plan.options_sha256:
        raise ValueError("Review document options have changed")
    return structural, {k: v for k, v in settings.items() if k not in _UNIT_OPTIONS[kind]}


def apply(
    source: str | bytes,
    approval: ReviewApproval | str | bytes,
    store: KeysetWriter,
    *,
    policy_version: str,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    options: Mapping[str, Any] | None = None,
    seal_key: bytes | None = None,
) -> ReviewResult:
    """Apply an approval once, without running detection again.

    Pass the same detection arguments and unit options used by ``analyze``:
    the input digest, policy version, policy fingerprint, options digest,
    seals, unit bounds, overlaps, and token bounds are checked before any
    keyset is written. Document unit options may be combined with
    ``preserve_newlines`` and ``width``; PDF and image inputs accept their
    output options.
    """
    approval, kind, source = _verified(
        source,
        approval,
        policy_version=policy_version,
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        seal_key=seal_key,
    )
    if kind == "text":
        _split_options(kind, options, frozenset())
        return _apply_text(source, approval, store)  # type: ignore[arg-type]
    data: bytes = source  # type: ignore[assignment]
    if kind in _UNIT_OPTIONS:
        structural, output = _unit_settings(kind, approval.plan, options, frozenset())
        return _apply_units(data, approval, store, structural, output)
    output = _split_options(kind, options, _REGION_APPLY_OPTIONS[kind])
    return _apply_regions(data, approval, store, output)


def redact(
    source: str | bytes,
    approval: ReviewApproval | str | bytes,
    *,
    policy_version: str,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
    options: Mapping[str, Any] | None = None,
    seal_key: bytes | None = None,
) -> ReviewResult:
    """Apply an approval one way, without a keyset or restorable tokens.

    The same checks as :func:`apply` run first. Text and document units are
    replaced like ``redact`` (``options`` may set ``style``, ``label``,
    ``preserve_newlines`` and ``width``); PDF and image regions use their
    adapter's ``redact`` options. The result has ``keyset_id=None``.
    """
    approval, kind, source = _verified(
        source,
        approval,
        policy_version=policy_version,
        dictionary=dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        detector=detector,
        seal_key=seal_key,
    )
    if kind == "text":
        output = _split_options(kind, options, _REDACT_OPTIONS | _UNIT_OUTPUT_OPTIONS)
        return _redact_text(source, approval, output)  # type: ignore[arg-type]
    data: bytes = source  # type: ignore[assignment]
    if kind in _UNIT_OPTIONS:
        structural, output = _unit_settings(kind, approval.plan, options, _REDACT_OPTIONS)
        return _apply_units(data, approval, None, structural, output)
    output = _split_options(kind, options, _REGION_REDACT_OPTIONS[kind])
    return _apply_regions(data, approval, None, output)
