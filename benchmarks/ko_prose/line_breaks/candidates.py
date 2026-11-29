"""Opt-in candidates for the synthetic 022 comparison."""

import re
from bisect import bisect_left
from collections import Counter

from veilkit import PiiMatch
from veilkit._detection import _TOKEN

from ..address_start.candidates import administrative_start, corrected_rules
from ..generalization.candidates import select_rules
from ..generalization.improved_rules import (
    _ADDRESS,
    _ADDRESS_CUE,
    _LOT,
    _NUMBER,
    _ORG_CUE,
    improved_matches,
)
from .span_projection import ProjectionError, _LINE_BREAK, _mark, build_analysis_view

_ROAD_HEAD = re.compile(
    r"(?<![\w@])[가-힣][가-힣0-9·.-]{0,28}?(?:대로|길|로)(?:[0-9]{1,4}번길)?$"
)
_LOT_HEAD = re.compile(rf"(?<![\w@]){_LOT}$")
_NUMBER_HEAD = re.compile(rf"(?:산[ \t]*)?{_NUMBER}(?:번지)?(?![\w@-]|\.[0-9])")
_DATE_OR_ITEM = re.compile(
    rf"(?:[0-9]{{4}}\.[ \t]*[0-9]{{1,2}}\.|[0-9]+(?:-[0-9]+)?[.)][ \t]+|"
    rf"{_NUMBER}[ \t]+(?:건|개|명|년|월|일|회|점|부)(?![\w@])|"
    rf"{_NUMBER}[ \t]+번[ \t]+(?:항목|안건|목록)(?![\w@]))"
)
_DETAIL = r"(?:[0-9]{1,5}[동호층]|지하[ \t]*[0-9]{1,5}층)"
_DETAIL_HEAD = re.compile(rf"{_DETAIL}(?:[ \t]+{_DETAIL}){{0,3}}(?![\w@])")
_LOCAL_UPPER = r"[가-힣][가-힣0-9]{1,11}[시군구]"
_LOCAL_LOWER = r"[가-힣][가-힣0-9]{1,11}[읍면동리]"
_LOCAL_ORDERED = re.compile(rf"(?<![\w@]){_LOCAL_UPPER}[ \t]+{_LOCAL_LOWER}[ \t]+\Z")
_LOCAL_SINGLE = re.compile(rf"(?<![\w@])(?:{_LOCAL_UPPER}|{_LOCAL_LOWER})[ \t]+\Z")
_ORDINARY_PREFIX = re.compile(r"^친구$|(?:가|오|되|으|나|다)면$")
_NAME_CHAR = r"[가-힣一-鿿\U00020000-\U000323af]"
_ORG_LEFT = re.compile(rf"(?<!{_NAME_CHAR}){_NAME_CHAR}{{2,24}}$")
_ORG_RIGHT = re.compile(
    rf"{_NAME_CHAR}{{0,18}}(?:대학병원|대학교|연구소|연구원|진흥원|교육청|위원회|"
    r"재단|협회|공단|공사|센터|협동조합|보존조합)"
    r"(?=(?:으로|에서|에게|의|은|는|에)?(?![\w@]))"
)
_ORG_FIELD = re.compile(
    rf"(?<!\w)(?:(?:{_ORG_CUE}|수신처|수신[ \t]*기관|발신처|소속|제출처)"
    r"(?:은|는|이|가)?[ \t]*(?:[:：=])?|(?:참조|기관)[ \t]*[:：=]|"
    r"(?:보호|비공개|내부)[ \t]+(?:참조|기관)[ \t]*(?:[:：=])?)$"
)
_QUOTES = {"«": "»", "“": "”", "‘": "’", "「": "」", "『": "』", '"': '"'}
_ITEM = re.compile(r"^[ \t]*(?:[-*•▪]|[0-9]+[.)])[ \t]+")
_PUBLIC_HEADING = re.compile(
    r"^[ \t]*(?:[【\[][ \t]*)?(?:공개(?:용|판)?|안내|공지|게시|목록|참고|"
    r"표제|부록|별첨|항목)(?=[ \t:：\]】]|$)"
)
_OPEN_BOUNDARY = "([【〈《「『«“‘\"':：=,;–—"


def _guarded_admin_start(left, anchor, *, across_break=False):
    named = administrative_start(left, anchor)
    prefix = left[:anchor]
    candidates = [named] if named < anchor else []
    if local := _LOCAL_ORDERED.search(prefix):
        candidates.append(local.start())
    if not across_break and (local := _LOCAL_SINGLE.search(prefix)):
        candidates.append(local.start())
    for start in sorted(set(candidates)):
        before = prefix[:start].rstrip()
        address_field = _ADDRESS_CUE.search(before.rstrip(_OPEN_BOUNDARY + " \t"))
        if start != named and not across_break and not address_field:
            continue
        if (
            across_break and before and before[-1] not in _OPEN_BOUNDARY and not address_field
        ):
            continue
        if not any(_ORDINARY_PREFIX.search(word) for word in prefix[start:].split()):
            return start
    return anchor


def _address(left, right, administrative):
    number = _NUMBER_HEAD.match(right)
    road = _ROAD_HEAD.search(left)
    lot = _LOT_HEAD.search(left)
    if (
        number and (road or lot) and not _DATE_OR_ITEM.match(right)
        and (lot or not right.startswith("산"))
    ):
        tail = right[number.end():]
        content = tail.lstrip(" \t")
        detail = _DETAIL_HEAD.match(content) if len(content) < len(tail) else None
        end = number.end()
        if detail:
            end += len(tail) - len(content) + detail.end()
        return (road or lot).start(), end

    detail = _DETAIL_HEAD.match(right)
    if detail:
        for address in _ADDRESS.finditer(left):
            if address.end() == len(left):
                return address.start(), detail.end()

    if administrative:
        body = _ADDRESS.match(right)
        prefix = left + " "
        if body:
            start = _guarded_admin_start(prefix, len(prefix), across_break=True)
            if start < len(prefix):
                return start, body.end()
    return None


def _organization(left, right):
    head = _ORG_LEFT.search(left)
    tail = _ORG_RIGHT.match(right)
    if not head or not tail or _ORG_RIGHT.fullmatch(head[0]):
        return None
    context = left[: head.start()].rstrip()
    quoted = (
        context
        and context[-1] in _QUOTES
        and right[tail.end() :].lstrip().startswith(_QUOTES[context[-1]])
    )
    for token in _TOKEN.finditer(context):
        if token.end() == len(context):
            context = context[: token.start()].rstrip()
            break
    if quoted or _ORG_FIELD.search(context):
        return head.start(), tail.end()
    return None


def line_break_candidates(
    text, *, administrative=False, use_021=False, blocked_spans=(), cuts=()
):
    breaks = tuple(_LINE_BREAK.finditer(text))
    if not breaks:
        return [], Counter()
    tokens = [match.span() for match in _TOKEN.finditer(text)]
    view = build_analysis_view(
        text,
        fold_at=[match.start() for match in breaks if match[0] in ("\n", "\r\n")],
        blocked_spans=(*blocked_spans, *tokens),
        cuts=cuts,
    )
    starts = (0, *(match.end() for match in breaks))
    ends = (*(match.start() for match in breaks), len(text))
    proposals = []
    counts = Counter()
    for index, match in enumerate(breaks):
        left_start = bisect_left(view.source_boundaries, starts[index])
        join = bisect_left(view.source_boundaries, match.start())
        right_start = bisect_left(view.source_boundaries, match.end())
        right_end = bisect_left(view.source_boundaries, ends[index + 1])
        left_line = view.text[left_start:join]
        right_line = view.text[right_start:right_end]
        if (
            "|" in left_line or "|" in right_line
            or ("\t" in left_line.strip() and "\t" in right_line.strip())
            or _ITEM.match(left_line)
            or _ITEM.match(right_line)
            or _PUBLIC_HEADING.match(left_line)
        ):
            counts["independent_item"] += 1
            continue
        left = left_line.rstrip()
        right = right_line.lstrip()
        right_start += len(right_line) - len(right)
        for kind, span in (
            ("ADDRESS", _address(left, right, administrative)),
            ("ORG", _organization(left, right)),
        ):
            if span is None:
                continue
            base, end = span
            corrected = _guarded_admin_start(left, base) if kind == "ADDRESS" and use_021 else base
            for start in (corrected, base) if corrected < base else (base,):
                try:
                    projected = view.project(left_start + start, right_start + end)
                except ProjectionError as error:
                    counts[error.reason] += 1
                    counts.update(
                        ("blocked_separator", separator)
                        for separator in error.blocked_separators
                    )
                    continue
                proposals.append(PiiMatch(*projected, kind))
                if start != corrected:
                    counts["same_line_prefix_fallback"] += 1
                break
    return proposals, counts


def _subtract(text, fragments, boundary):
    for start, end in fragments:
        if end <= boundary.start or boundary.end <= start:
            yield start, end
            continue
        for left, right in ((start, boundary.start), (boundary.end, end)):
            while left < right and (text[left].isspace() or _mark(text[left])):
                left += 1
            while left < right and (
                text[right - 1].isspace() or (right < len(text) and _mark(text[right]))
            ):
                right -= 1
            if left < right:
                yield left, right


def review_extras(text, proposals, baseline):
    """Preserve baseline kinds and split conflicting projected spans before 011."""
    accepted = []
    counts = Counter()
    for proposal in proposals:
        fragments = [(proposal.start, proposal.end)]
        for existing in baseline:
            if existing.end <= proposal.start or proposal.end <= existing.start:
                continue
            if existing.kind == proposal.kind:
                if proposal.start <= existing.start and existing.end <= proposal.end:
                    counts["same_kind_contained"] += 1
                    continue
                counts["same_kind_clipped"] += 1
            else:
                counts["other_kind_clipped"] += 1
            fragments = list(_subtract(text, fragments, existing))
        for existing in accepted:
            if proposal.start < existing.end and existing.start < proposal.end:
                counts["proposal_clipped"] += 1
                fragments = list(_subtract(text, fragments, existing))
        # A clipped fragment can still overlap a contained baseline span and
        # thereby transitively join it to a newer fragment in 011.
        for existing in baseline:
            if existing.kind == proposal.kind:
                for start, end in fragments:
                    if start < existing.end and existing.start < end and any(
                        other.start < existing.end and existing.start < other.end
                        for other in accepted
                    ):
                        counts["same_kind_bridge_clipped"] += 1
                        fragments = list(_subtract(text, fragments, existing))
                        break
        accepted.extend(PiiMatch(start, end, proposal.kind) for start, end in fragments)
    return sorted(accepted, key=lambda match: (match.start, match.end)), counts


def comparison_extras(
    text, builtins, *, line_breaks=False, use_021=False, administrative=False
):
    """Build caller candidates for the three paths using the same 011 policy."""
    if use_021:
        same_line = corrected_rules(text, builtins)
    else:
        same_line = select_rules(improved_matches(text), builtins)
    same_line = [
        match
        for match in same_line
        if match not in builtins and not _LINE_BREAK.search(text, match.start, match.end)
    ]
    counts = Counter()
    if line_breaks:
        proposals, counts = line_break_candidates(
            text, administrative=administrative, use_021=use_021
        )
        new_extras, conflicts = review_extras(text, proposals, [*builtins, *same_line])
        same_line.extend(new_extras)
        counts.update(conflicts)
    return sorted(same_line, key=lambda match: (match.start, match.end)), counts
