"""Experimental finance classification and boundary recovery on top of the frozen profile."""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from functools import cache

from veilkit import DetectionPolicy, PiiMatch
from veilkit import _financial_recall as rules
from veilkit._detection import (
    _TOKEN,
    _detect_with_policy,
    _merge_matches,
    _non_geographic_phones,
    _untokenized_ranges,
)
from veilkit._lexicons import _terms

from benchmarks.kdpii.candidate_recall import _DIGITS, _MAX_GROUPS, _RUN
from benchmarks.kdpii.evaluate import numeric_core

_REFERENCE_POLICY = DetectionPolicy(regions=("KR",))


def frozen(text: str) -> list[PiiMatch]:
    """Run the archived opt-in financial rule independently of the live profile."""
    matches, _ = _detect_with_policy(text, None, False, False, _REFERENCE_POLICY)
    starts, ends = [hit.start for hit in matches], [hit.end for hit in matches]
    source = _TOKEN.sub(lambda hit: "|" * len(hit[0]), text)
    extra = [
        PiiMatch(start, end, kind)
        for start, end, kind in rules.financial_candidates(source, None)
        if all(
            hit.kind in (kind, "NUMBER")
            for hit in matches[bisect_right(ends, start) : bisect_left(starts, end)]
        )
    ]
    merged = _merge_matches(matches + extra) if extra else matches
    if not (
        "070" in text or "+82" in text or "15" in text or "16" in text or "18" in text
    ):
        return merged
    phones = list(_non_geographic_phones(text, merged))
    return _merge_matches(merged + phones) if phones else merged


_CARD_PHRASE = re.compile(r"카드[ \t]*번호")
_CARD_NEGATED = re.compile(
    r"카드[ \t]*번호(?:는|가|은|이)?[ \t]*(?:아니|아님|아닌|무관)"
)
_COPULA = re.compile(r"일[ \t]+(?:거|것)(?:야|예요|입니다|이야|같|[ \t]|$)")
_IDENTIFIER = re.compile(r"[A-Za-z_]-?$|[가-힣]-$")
_CHAIN_RIGHT = re.compile(r"[ \t]*[:：‐‑‒–—―−/][ \t]*[0-9]")
_CHAIN_MARKS = ":：‐‑‒–—―−/"
_EXPIRY = re.compile(
    r"[ \t]+(?:0[1-9]|1[0-2])/(?:[0-9]{4}|[0-9]{2})(?![A-Za-z0-9_/-]|\.[0-9])"
)
_SCOPE = re.compile(r"[\r\n;；|,!！?？]|\.(?=[ \t])")
_CARD_WORD = re.compile(r"카드[ \t-]{0,2}$")


@cache
def institutions() -> tuple[
    re.Pattern[str], re.Pattern[str], re.Pattern[str], frozenset[str]
]:
    bank_before, bank_after, issuer_before, strong = rules._institutions()
    ending = rules._PARTICLE.replace("(?:", "(?:인데요|인데|이야|이요|네요|야|요|", 1)
    bank_after = re.compile(
        bank_after.pattern.replace(rules._PARTICLE, ending), bank_after.flags
    )

    terms = _terms("KR")
    brand = rules._alternatives(
        set(terms["card_issuer"]) | set(terms["bank_card_issuer"]) | set(terms["bank"])
    )
    network = rules._alternatives(set(terms["card_network"]))
    product = rf"{brand}[ \t]*(?:프리미엄|플래티넘|골드)[ \t]*{network}(?:[ \t]*카드)?"
    prefix = r"(?<![가-힣A-Za-z])("
    full = prefix + product + "|" + issuer_before.pattern.removeprefix(prefix)
    return bank_before, bank_after, re.compile(full, issuer_before.flags), strong


def _preceded_by_numeric_connector(text: str, left: int, start: int) -> bool:
    stop = start
    while stop > left and text[stop - 1] in " \t":
        stop -= 1
    if stop == left or text[stop - 1] not in _CHAIN_MARKS:
        return False
    stop -= 1
    while stop > left and text[stop - 1] in " \t":
        stop -= 1
    return stop > left and text[stop - 1].isdigit()


def classify(
    text: str, start: int, end: int, groups: tuple[int, ...], left: int, right: int
) -> tuple[PiiMatch, bool] | None:
    """Return a proposal plus whether clear card evidence can resolve an account conflict."""
    digits = sum(groups)
    if not 10 <= digits <= 19:
        return None
    written = text[start:end]
    if (
        "." in written
        or "--" in written
        or ("-" in written and (" " in written or "\t" in written))
    ):
        return None
    before = text[max(0, start - 1) : start]
    after = text[end : end + 1]
    if (
        before in ("/", "_")
        or before.isdigit()
        or _preceded_by_numeric_connector(text, left, start)
        or _CHAIN_RIGHT.match(text, end, right)
        or after.isdigit()
        or (
            end < right
            and (after in ("_", "/") or (after.isascii() and after.isalpha()))
        )
        or (after == "." and text[end + 1 : end + 2].isdigit())
        or (before == "." and text[max(0, start - 2) : start - 1].isdigit())
    ):
        return None
    # Keep corroborating names and labels within the same clause.
    left = max(left, start - 34)
    right = min(right, end + 20)
    for boundary in _SCOPE.finditer(text, left, start):
        left = boundary.end()
    if (boundary := _SCOPE.search(text, end, right)) is not None:
        right = boundary.start()
    bank_before, bank_after, issuer_before, strong = institutions()
    prefix = bank_before.search(text, left, start)
    suffix = bank_after.match(text, end, right)
    if suffix and (prefix or rules._NUMBER_AFTER.match(text, suffix.end(1), right)):
        suffix = None
    issuer = issuer_before.search(text, left, start)
    explicit_card = rules._CARD_LABEL.search(text, left, start)
    nearby_card = _CARD_PHRASE.search(text, left, start)
    account = rules._ACCOUNT_FIELD.search(text, left, start)
    if issuer and not account:
        account = rules._ACCOUNT_FIELD.search(text, left, issuer.start(1))
    if _IDENTIFIER.search(text, max(left, start - 2), start) and not (
        prefix or issuer or explicit_card or account
    ):
        return None
    unrelated = rules._UNRELATED.search(text, left, start) or rules._UNRELATED.search(
        text, end, right
    )

    card_shape = groups in rules._CARD_GROUPS or (len(groups) == 1 and digits >= 14)
    unit = rules._UNIT.match(text, end, right)
    if unit and not (issuer and card_shape and _COPULA.match(text, end, right)):
        return None
    if (
        card_shape
        and not account
        and (explicit_card or not _CARD_NEGATED.search(text, left, start))
        and (explicit_card or not unrelated)
        and (
            issuer
            or explicit_card
            or (len(groups) > 1 and nearby_card and not (prefix or suffix))
        )
    ):
        override = bool(
            explicit_card
            or (
                issuer
                and (digits >= 16 or _CARD_WORD.search(text, issuer.start(1), start))
                and not rules._ACCOUNT_CONTEXT.search(text, left, start)
            )
        )
        return PiiMatch(issuer.start(1) if issuer else start, end, "CARD"), override

    if digits > 14 or unrelated or not (account or prefix or suffix):
        return None
    if (
        digits < 12
        and "-" not in written
        and not account
        and not any(cue[1].casefold() in strong for cue in (prefix, suffix) if cue)
    ):
        return None
    return PiiMatch(
        prefix.start(1) if prefix else start,
        suffix.end(1) if suffix else end,
        "ACCOUNT",
    ), False


def proposals(text: str) -> Iterator[tuple[PiiMatch, bool]]:
    for left, right in _untokenized_ranges(text):
        for run in _RUN.finditer(text, left, right):
            start, end = run.span()
            size = end - start
            if not 10 <= size <= 64:
                continue
            groups = list(_DIGITS.finditer(text, start, end))
            sizes = tuple(group.end() - group.start() for group in groups)
            judged = classify(text, start, end, sizes, left, right)
            if judged:
                yield judged
                continue

            # Only split a rejected run when trailing expiry syntax resolves the cut.
            if len(groups) < 2 or text[end : end + 1] != "/":
                continue
            for count in range(1, min(len(groups), _MAX_GROUPS + 1)):
                stop = groups[count - 1].end()
                if _EXPIRY.match(text, stop, right):
                    partial = classify(text, start, stop, sizes[:count], left, stop)
                    if partial and partial[0].kind == "CARD":
                        yield partial
                    break


def experimental(text: str) -> list[PiiMatch]:
    prior = frozen(text)
    proposed = list(proposals(text))
    if not proposed:
        return prior
    starts = [hit.start for hit in prior]
    ends = [hit.end for hit in prior]
    replacements = {}
    added = []
    for proposal, override in proposed:
        first = bisect_right(ends, proposal.start)
        last = bisect_left(starts, proposal.end)
        if last - first > 1:
            continue
        if first != last:
            existing = prior[first]
            if existing == proposal:
                continue
            if first in replacements:
                continue
            if existing.kind == proposal.kind:
                proposal = PiiMatch(
                    min(existing.start, proposal.start),
                    max(existing.end, proposal.end),
                    proposal.kind,
                )
            elif not (
                override
                and existing.kind == "ACCOUNT"
                and proposal.kind == "CARD"
                and numeric_core(text, existing.start, existing.end)
                == numeric_core(text, proposal.start, proposal.end)
            ):
                continue

        # Two consecutive candidates can compete for the same institution alias.
        if added and proposal.start < added[-1].end:
            continue
        if first != last:
            replacements[first] = proposal
        added.append(proposal)

    if not added:
        return prior
    kept = [match for i, match in enumerate(prior) if i not in replacements]
    return sorted(kept + added, key=lambda hit: hit.start)
