"""Opt-in contextual corrections for the benchmark-only Korean NER candidates."""

import bisect
import re

from veilkit import PiiMatch

from .improved_rules import _ORG_SUFFIX, _PARTICLE, _PERSON, _SENTENCE, _TITLE_AFTER

OPTIONS = ("public-context", "person-context", "combined")

_PUBLIC_BODY = re.compile(
    rf"(?<![\w@])(?:통계청|국세청|감사원|기상청|행정안전부|국립중앙도서관|"
    rf"(?:서울특별|(?:부산|대구|인천|광주|대전|울산)광역|세종특별자치)시청)"
    rf"(?={_PARTICLE}(?![\w@]))"
    rf"|(?<!\w)(?:공개[ \t]+기관명|공공[ \t]*기관명)[ \t]*[:：=][ \t]*[‘“\[\"]?"
    rf"(?P<declared>[가-힣A-Za-z0-9·&]{{1,16}}(?:[ \t]+[가-힣A-Za-z0-9·&]{{1,16}}){{0,2}}?"
    rf"[ \t]*{_ORG_SUFFIX})(?={_PARTICLE}(?![\w@]))"
)
_HANGUL = re.compile(r"[가-힣]+")
_LEFT_WORD = re.compile(r"[가-힣]+\Z")
_NAME_SUFFIX = re.compile(rf"(?:씨|님)?{_PARTICLE}\Z")
_TITLE_LABEL = re.compile(
    r"(조리사|조교|조정관|통제관|과장|팀장|강사|책임자|담당자|담당|위원장|주무관|사무관)"
    rf"(님{_PARTICLE})?\Z"
)
_TITLE_DESCRIPTION = re.compile(
    r"[ \t]+(?:담당(?:자)?|위원장|조교|주무관)(?:이란|이라는)[ \t]+"
    r"[^.!?;\r\n]{0,24}(?:예시|공개)[ \t]+직함(?![가-힣])"
)
_ACTOR_CUE = re.compile(r"(?<!\w)(?:서명한|기록한|확인한)[ \t]+\Z")
_ACTOR_NAME = re.compile(
    rf"(?P<name>{_PERSON})(?=(?:이었(?:다|고|으며)|였(?:다|고|으며)|이다|이며|이고)(?![\w@]))"
)


def _public_body(text, match):
    if match.kind not in {"NAME", "ORG"} or text[match.start : match.end].isascii():
        return False
    left = max(0, match.start - 72)
    right = min(len(text), match.end + 48)
    for body in _PUBLIC_BODY.finditer(text, left, right):
        start, end = body.span("declared" if body["declared"] else 0)
        if start <= match.start < match.end <= end:
            return True
    return False


def _word_start(text, start):
    preceding = _LEFT_WORD.search(text, max(0, start - 12), start)
    return preceding.start() if preceding else start


def _name_correction(text, match, start):
    if start == match.start:
        return None
    left = text[max(0, start - 20) : start]
    if not _ACTOR_CUE.search(left):
        return None
    proposal = _ACTOR_NAME.match(text, start)
    if proposal and match.end <= proposal.end():
        return PiiMatch(start, proposal.end(), "NAME")
    return None


def _nonperson(text, match, start, end):
    title = _TITLE_LABEL.search(text[start:end])
    if title and (
        title.group(2) and title.start() == 0 or _TITLE_AFTER.match(text, end)
    ):
        return True
    if match.end - match.start == 1:
        return (
            start < match.start
            or not _NAME_SUFFIX.fullmatch(text[match.end : end])
            or bool(_TITLE_DESCRIPTION.match(text, match.end))
        )
    return False


def _person_context(text, matches):
    filtered = []
    corrections = set()
    for match in matches:
        if match.kind == "NAME" and _HANGUL.fullmatch(text[match.start : match.end]):
            start = _word_start(text, match.start)
            correction = _name_correction(text, match, start)
            if correction:
                corrections.add(correction)
            else:
                right = _HANGUL.match(text, match.end, min(len(text), match.end + 20))
                end = right.end() if right else match.end
                if _nonperson(text, match, start, end):
                    continue
        filtered.append(match)

    if not corrections:
        return filtered
    starts = [match.start for match in filtered]
    ends = [match.end for match in filtered]
    replacements = []
    cursor = 0
    for correction in sorted(corrections, key=lambda match: match.start):
        first = bisect.bisect_right(ends, correction.start)
        stop = bisect.bisect_left(starts, correction.end)
        affected = filtered[first:stop]
        if first < cursor or not all(
            correction.start <= match.start < match.end <= correction.end
            and match.kind in {"NAME", "ORG"}
            for match in affected
        ):
            continue
        replacements.extend(filtered[cursor:first])
        replacements.append(correction)
        cursor = stop
    replacements.extend(filtered[cursor:])
    return replacements


def reduce_false_positives(text, matches, option):
    if option in {"public-context", "combined"}:
        matches = [match for match in matches if not _public_body(text, match)]
    if option in {"person-context", "combined"}:
        matches = _person_context(text, matches)
    return matches
