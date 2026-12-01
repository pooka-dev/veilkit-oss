"""Safety replay of v2.523 with explicit numeric and issuer boundaries."""

import re

from veilkit._regions import _luhn

from benchmarks.kdpii.candidate_recall import _DIGITS
from benchmarks.kdpii.finance_v2_card_residual import (
    _PUBLIC_ACRONYMS,
    _TEXTUAL_TRAILER,
    CardResidualDetector,
    reference_v2461,
    repairs,
)
from benchmarks.kdpii.finance_v2_selection import FinanceNames

_LEFT_IDENTIFIER = re.compile(r"[A-Za-z0-9_/]")


class GuardedFinanceNames(FinanceNames):
    def card_prefix(self, text, first, body, level, context):
        start = super().card_prefix(text, first, body, level, context)
        if start is None or (start and text[start - 1].isalnum()):
            return None
        for word in re.findall(r"[A-Za-z]+", text[start:body]):
            if word.lower() in _PUBLIC_ACRONYMS:
                return None
        return start


class GuardedCardResidualDetector(CardResidualDetector):
    def _body_replacements(self, text, first, last):
        for start, end, proposal in super()._body_replacements(text, first, last):
            if start > first and _LEFT_IDENTIFIER.fullmatch(text[start - 1]):
                continue
            if proposal.end < end:
                if not _TEXTUAL_TRAILER.match(text, end, last):
                    continue
                digits = "".join(_DIGITS.findall(text, start, end))
                if _luhn(digits):
                    continue
            yield start, end, proposal


def guarded_v2524(frozen, features):
    names = GuardedFinanceNames(features[1])
    return GuardedCardResidualDetector(
        repairs()[0], reference_v2461(frozen, features[0], names), names
    )
