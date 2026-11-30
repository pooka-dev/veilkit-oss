"""Experimental review ranking, using model margins and explicit Korean context."""

import bisect
import re
import unicodedata

from veilkit import PiiMatch
from veilkit._detection import _untokenized_ranges
from veilkit._ko_prose import _NONPERSON

from .fp_reduction import _HANGUL, _LEFT_WORD, _nonperson, _public_body, _word_start
from .improved_rules import (
    _ORG_SUFFIX,
    _PARTICLE,
    _PERSON,
    _PERSON_ROLE,
    _WORD_END,
    public_value,
)
from .round3_policy import (
    OPTIONS as R3_OPTIONS,
    compound_extension,
    public_body_ranges,
    secondary_people,
)

OPTIONS = ("weighted", "bounded", *R3_OPTIONS)
MAX_PROSE = 5
MIN_SCORE = 4.0

_NAME_FIELD = re.compile(
    r"(?<!\w)(?:\[(?:이름|성명|작성자|담당자)\]|(?:이름|성명|작성자|담당자))"
    rf"[ \t]*[:：=][ \t]*(?P<value>{_PERSON}){_WORD_END}"
)
_COPULA = r"(?:이었(?:다|으며|고)|였(?:다|으며|고)|이다|이며|이고|입니다)"
_HUMAN_ACTOR = re.compile(
    r"(?<!\w)[가-힣]{1,10}(?:한|은|는|던|낸)[ \t]+(?:사람|분|이)(?:은|는|이|가)[ \t]+"
    rf"(?P<value>{_PERSON})(?={_COPULA}(?!\w))"
    r"|(?<!\w)(?:서명한|기록한|확인한)[ \t]+"
    rf"(?P<signer>{_PERSON})(?={_COPULA}(?!\w))"
)
_DECOMPOSED = re.compile(r"[\u1100-\u1112][\u1161-\u1175][\u11a8-\u11c2]?")
_ORG_WORD = re.compile(
    rf"(?<![\w@])[가-힣]{{2,16}}?{_ORG_SUFFIX}(?={_PARTICLE}(?![\w@]))"
)
_PUBLIC_LIST = re.compile(
    r"(?<!\w)공개[ \t]+(?:항목|목록|예시)[ \t]*[:：=][ \t]*[^\r\n.!?;]+"
)


def _normalized_unit(unit):
    pieces = []
    offsets = [0]
    start = 0
    for match in _DECOMPOSED.finditer(unit):
        pieces.append(unit[start : match.start()])
        offsets.extend(range(start + 1, match.start() + 1))
        pieces.append(unicodedata.normalize("NFC", match[0]))
        offsets.append(match.end())
        start = match.end()
    if not pieces:
        return unit, None
    pieces.append(unit[start:])
    offsets.extend(range(start + 1, len(unit) + 1))
    return "".join(pieces), offsets


def _named_roles(text):
    for left, right in _untokenized_ranges(text):
        unit, offsets = _normalized_unit(text[left:right])
        for pattern in (_NAME_FIELD, _HUMAN_ACTOR, _PERSON_ROLE):
            for match in pattern.finditer(unit):
                group = "signer" if match.lastgroup == "signer" else "value"
                if match[group] in _NONPERSON:
                    continue
                start, end = match.span(group)
                if offsets is not None:
                    start, end = offsets[start], offsets[end]
                yield PiiMatch(left + start, left + end, "NAME")


def _disjoint(start, end, protected, ends):
    index = bisect.bisect_right(ends, start)
    return index == len(protected) or end <= protected[index].start


def _reconcile(text, matches, proposals, protected, *, allow_compounds=False):
    starts = [m.start for m in matches]
    ends = [m.end for m in matches]
    protected_ends = [m.end for m in protected]
    result = []
    chosen = set()
    cursor = 0
    previous_end = 0
    for proposal in sorted(set(proposals), key=lambda m: (m.start, -m.end, m.kind)):
        start, end = proposal.start, proposal.end
        if start < previous_end:
            continue
        first = bisect.bisect_right(ends, start)
        if proposal.kind == "NAME" and first < len(matches):
            leading = matches[first]
            if leading.kind == "NAME" and leading.start == start and leading.end < end:
                extension = (
                    compound_extension(text, leading, proposal)
                    if allow_compounds
                    else None
                )
                if extension is None:
                    continue
                proposal, end = extension, extension.end
        if not _disjoint(start, end, protected, protected_ends):
            continue
        stop = bisect.bisect_left(starts, end)
        overlaps = matches[first:stop]
        if any(m.start < start or m.end > end or m.kind == "ADDRESS" for m in overlaps):
            continue
        if proposal.kind == "ORG" and not any(m.kind == "ORG" for m in overlaps):
            continue
        result.extend(matches[cursor:first])
        result.append(proposal)
        chosen.add(proposal)
        cursor = stop
        previous_end = end
    result.extend(matches[cursor:])
    return result, chosen


def _in_ranges(match, public_ranges, public_starts):
    index = bisect.bisect_right(public_starts, match.start) - 1
    return index >= 0 and match.end <= public_ranges[index][1]


def _org_proposals(text, matches):
    # A correction needs a contained ORG proposal in the same Hangul word.
    for match in matches:
        if match.kind != "ORG" or not "가" <= text[match.start] <= "힣":
            continue
        preceding = _LEFT_WORD.search(text, max(0, match.start - 32), match.start)
        start = preceding.start() if preceding else match.start
        org = _ORG_WORD.match(text, start)
        if org is not None and org.end() >= match.end:
            yield PiiMatch(start, org.end(), "ORG")


def _score(text, match, margins, designated_public):
    if designated_public(match):
        return MIN_SCORE - 1
    margin = margins.get(match)
    score = 4.8 if margin is None else MIN_SCORE + 3 * margin / (2 + margin)
    if _public_body(text, match):
        score -= 2.5
    if match.kind == "NAME":
        value = text[match.start : match.end]
        if _HANGUL.fullmatch(value):
            start = _word_start(text, match.start)
            right = _HANGUL.match(text, match.end, min(len(text), match.end + 20))
            end = right.end() if right else match.end
            if _nonperson(text, match, start, end):
                score -= 1.8
        elif any(unicodedata.category(char) == "So" for char in value):
            return MIN_SCORE - 1
    return score


def ranked_matches(
    text, matches, builtins, margins, *, option, checked_names, seeds=()
):
    is_r3 = option in R3_OPTIONS
    ranges = [match.span() for match in _PUBLIC_LIST.finditer(text)]
    starts = [start for start, _ in ranges]
    bodies = public_body_ranges(text) if is_r3 else []
    body_starts = [start for start, _ in bodies]

    def designated_public(match):
        return _in_ranges(match, ranges, starts) or (
            match.kind in {"NAME", "ORG"} and _in_ranges(match, bodies, body_starts)
        )

    roles = (
        match
        for match in _named_roles(text)
        if not designated_public(match)
        and (match in checked_names or not public_value(text, match))
    )
    matches, explicit = _reconcile(
        text, matches, roles, builtins, allow_compounds=is_r3
    )
    if option != "r3-person":
        orgs = list(_org_proposals(text, matches))
        if orgs:
            protected = sorted([*builtins, *explicit], key=lambda match: match.start)
            matches, _ = _reconcile(text, matches, orgs, protected)
    if seeds:
        proposals = [
            m
            for m in secondary_people(text, seeds)
            if not designated_public(m) and not public_value(text, m)
        ]
        if proposals:
            protected = sorted([*builtins, *matches], key=lambda match: match.start)
            rescued, _ = _reconcile(text, [], proposals, protected)
            matches.extend(rescued)
    ranked = [
        (
            (
                8.0
                if match in explicit
                else _score(text, match, margins, designated_public)
            ),
            match,
        )
        for match in matches
    ]
    selected = [(score, match) for score, match in ranked if score >= MIN_SCORE]
    if option == "bounded" and len(selected) > MAX_PROSE:
        selected.sort(key=lambda item: (-item[0], item[1].start))
        selected = selected[:MAX_PROSE]
    return sorted((match for _, match in selected), key=lambda match: match.start)
