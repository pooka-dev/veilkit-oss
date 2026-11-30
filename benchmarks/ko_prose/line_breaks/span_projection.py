"""Project analysis spans for the Korean line-break design experiment."""

import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from unicodedata import category

Span = tuple[int, int]
Rejection = Literal[
    "invalid_bounds", "blocked_boundary", "multi_break", "ambiguous_endpoint"
]

_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
_FOLDABLE = {"\n", "\r\n"}


class ProjectionError(ValueError):
    def __init__(self, reason: Rejection, blocked_separators: tuple[str, ...] = ()) -> None:
        self.reason = reason
        self.blocked_separators = blocked_separators
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class AnalysisView:
    text: str
    source_boundaries: tuple[int, ...]
    folded: tuple[int, ...]
    blocked: tuple[Span, ...]
    hard_breaks: tuple[tuple[int, int, str], ...]
    cuts: tuple[int, ...]

    def project(self, start: int, end: int) -> Span:
        if not _valid_span(start, end, len(self.text)):
            raise ProjectionError("invalid_bounds")
        left, right = self.source_boundaries[start], self.source_boundaries[end]
        separators = tuple(
            value for begin, stop, value in self.hard_breaks
            if left < stop and begin < right
        )
        if separators or _overlaps(left, right, self.blocked) or any(
            left < cut < right for cut in self.cuts
        ):
            raise ProjectionError("blocked_boundary", separators)
        folds = bisect_left(self.folded, end) - bisect_left(self.folded, start)
        if folds > 1:
            raise ProjectionError("multi_break")
        if _ambiguous_endpoint(self.text, start, end):
            raise ProjectionError("ambiguous_endpoint")
        return left, right


def _valid_span(start: int, end: int, length: int) -> bool:
    return type(start) is int and type(end) is int and 0 <= start < end <= length


def _overlaps(start: int, end: int, spans: Iterable[Span]) -> bool:
    return any(start < right and left < end for left, right in spans)


def _mark(char: str) -> bool:
    return category(char).startswith("M")


def _ambiguous_endpoint(text: str, start: int, end: int) -> bool:
    if text[start].isspace() or _mark(text[start]):
        return True
    if end < len(text) and _mark(text[end]):
        return True
    last_base = end - 1
    while _mark(text[last_base]):
        last_base -= 1
    return text[last_base].isspace()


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
    folded = []
    hard_breaks = []
    previous = 0
    breaks = tuple(_LINE_BREAK.finditer(source))
    for i, match in enumerate(breaks):
        start, end = match.span()
        line_break = match[0]
        left_line = source[previous:start]
        next_break = breaks[i + 1].start() if i + 1 < len(breaks) else source_length
        parts.append(left_line)
        boundaries.extend(range(previous + 1, start + 1))
        if line_break in _FOLDABLE:
            seen_starts.add(start)
        if (
            start in requested_starts
            and line_break in _FOLDABLE
            and left_line.strip()
            and source[end:next_break].strip()
            and not _overlaps(start, end, blocked)
            and not any(start <= cut <= end for cut in cut_positions)
        ):
            folded.append(len(boundaries) - 1)
            parts.append(" ")
            boundaries.append(end)
        else:
            hard_breaks.append((start, end, line_break))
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
        tuple(folded),
        blocked,
        tuple(hard_breaks),
        cut_positions,
    )


def project_spans(
    view: AnalysisView, spans: Iterable[Span]
) -> tuple[list[Span], Counter[Rejection], Counter[str]]:
    projected = []
    rejected: Counter[Rejection] = Counter()
    separators: Counter[str] = Counter()
    for start, end in spans:
        try:
            projected.append(view.project(start, end))
        except ProjectionError as error:
            rejected[error.reason] += 1
            separators.update(error.blocked_separators)
    return projected, rejected, separators
