"""Project analysis spans for the Korean line-break design experiment."""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Span = tuple[int, int]
Rejection = Literal["invalid_bounds", "blocked_boundary", "ambiguous_endpoint"]

_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
_FOLDABLE = {"\n", "\r\n"}


class ProjectionError(ValueError):
    def __init__(self, reason: Rejection) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class AnalysisView:
    text: str
    source_boundaries: tuple[int, ...]
    folded: frozenset[int]
    blocked: tuple[Span, ...]
    cuts: tuple[int, ...]

    def project(self, start: int, end: int) -> Span:
        if not _valid_span(start, end, len(self.text)):
            raise ProjectionError("invalid_bounds")
        left, right = self.source_boundaries[start], self.source_boundaries[end]
        if _overlaps(left, right, self.blocked) or any(
            left < cut < right for cut in self.cuts
        ):
            raise ProjectionError("blocked_boundary")
        if start in self.folded or end - 1 in self.folded:
            raise ProjectionError("ambiguous_endpoint")
        return left, right


def _valid_span(start: int, end: int, length: int) -> bool:
    return type(start) is int and type(end) is int and 0 <= start < end <= length


def _overlaps(start: int, end: int, spans: Iterable[Span]) -> bool:
    return any(start < right and left < end for left, right in spans)


def build_analysis_view(
    source: str,
    *,
    fold_at: Iterable[int] = (),
    blocked_spans: Iterable[Span] = (),
    cuts: Iterable[int] = (),
) -> AnalysisView:
    """Fold explicitly approved breaks. All coordinates in the arguments use source."""
    source_length = len(source)
    requested = tuple(fold_at)
    blocked = tuple(blocked_spans)
    cut_positions = tuple(cuts)
    if any(type(start) is not int for start in requested):
        raise ValueError("Fold positions must be source code point offsets")
    if any(not _valid_span(start, end, source_length) for start, end in blocked):
        raise ValueError("Blocked spans must be nonempty source ranges")
    if any(type(cut) is not int or not 0 <= cut <= source_length for cut in cut_positions):
        raise ValueError("Cuts must be source code point offsets")

    requested_starts = set(requested)
    seen_starts = set()
    parts = []
    boundaries = [0]
    folded = set()
    hard_breaks = []
    previous = 0
    for match in _LINE_BREAK.finditer(source):
        start, end = match.span()
        line_break = match[0]
        parts.append(source[previous:start])
        boundaries.extend(range(previous + 1, start + 1))
        if line_break in _FOLDABLE:
            seen_starts.add(start)
        if (
            start in requested_starts
            and line_break in _FOLDABLE
            and not _overlaps(start, end, blocked)
            and not any(start <= cut <= end for cut in cut_positions)
        ):
            folded.add(len(boundaries) - 1)
            parts.append(" ")
            boundaries.append(end)
        else:
            hard_breaks.append((start, end))
            parts.append(line_break)
            boundaries.extend(range(start + 1, end + 1))
        previous = end

    if requested_starts - seen_starts:
        raise ValueError("A fold must start at a complete LF or CRLF")
    parts.append(source[previous:])
    boundaries.extend(range(previous + 1, source_length + 1))
    return AnalysisView(
        "".join(parts),
        tuple(boundaries),
        frozenset(folded),
        blocked + tuple(hard_breaks),
        cut_positions,
    )


def project_spans(
    view: AnalysisView, spans: Iterable[Span]
) -> tuple[list[Span], Counter[Rejection]]:
    projected = []
    rejected: Counter[Rejection] = Counter()
    for start, end in spans:
        try:
            projected.append(view.project(start, end))
        except ProjectionError as error:
            rejected[error.reason] += 1
    return projected, rejected
