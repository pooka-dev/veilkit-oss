"""Opt-in Korean financial candidates for review and reversible masking."""

import re
from collections.abc import Iterator
from functools import cache

from ._lexicons import _terms

_RUN = re.compile(r"[0-9]+(?:[- \t:：‐‑‒–—―−]+[0-9]+)*")
_SEPARATOR = re.compile(r"[- \t]+")
_UNSUPPORTED_SEPARATOR = re.compile(r"[:：‐‑‒–—―−]")
_RECORD = re.compile(r"[\r\n;；|]")
_ACCOUNT_CONTEXT = re.compile(r"계좌|예금주|입금|송금|이체")
_ACCOUNT_FIELD = re.compile(
    r"(?:계좌(?:[ \t]*번호)?(?:은|는|이|가)?|\b(?:account(?:[ \t_-]+(?:number|no\.?))?|acct))"
    r"[ \t:：=]*$",
    re.IGNORECASE,
)
_CARD_LABEL = re.compile(r"카드[ \t]*번호[ \t:：=-]*$")
_NUMBER_AFTER = re.compile(r"[- \t]*[0-9]")
_IDENTIFIER_PREFIX = re.compile(r"[A-Za-z]-?$|[가-힣]-$")
_UNRELATED = re.compile(
    r"주문|운송장|배송|추적|예약|상품[ \t]*번호|쿠폰|시리얼|일련[ \t]*번호|"
    r"재고|금액|수량|코드|\b(?:ISBN|order|tracking|invoice|serial|voucher|otp)\b",
    re.IGNORECASE,
)
_PARTICLE = (
    r"(?:으로부터|한테서|에게|까지|부터|에서|으로|한테|라고|이고|이며|"
    r"입니다|이다|이에요|예요|이죠|죠|로|에|은|는|이|가|을|를|와|과|도|의|만|랑)?"
)
_WORD_END = rf"(?={_PARTICLE}(?:$|[^가-힣A-Za-z]))"
_UNIT = re.compile(rf"[ \t]*(?:원|(?:만|천|억)[ \t]*원|개|명|년|월|일){_WORD_END}")
_CARD_GROUPS = {(4, 4, 4, 4), (4, 4, 4, 4, 3), (4, 6, 4), (4, 6, 5)}


def _alternatives(words: set[str]) -> str:
    return (
        "(?:"
        + "|".join(
            re.escape(word)
            for word in sorted(words, key=lambda word: (-len(word), word))
        )
        + ")"
    )


@cache
def _institutions() -> tuple[
    re.Pattern[str], re.Pattern[str], re.Pattern[str], frozenset[str]
]:
    lexicon = _terms("KR")
    bank_terms = lexicon["bank"] | lexicon["bank_alias"]
    banks = _alternatives(set(bank_terms))
    issuers = _alternatives(
        set(lexicon["card_issuer"]) | set(lexicon["bank_card_issuer"])
    )
    networks = _alternatives(set(lexicon["card_network"])) + r"(?:[ \t]*카드)?"
    card = rf"(?:{issuers}(?:[ \t]*(?:{networks}|카드))?|{banks}[ \t]*(?:{networks}|카드)|{networks})"
    left = r"(?<![가-힣A-Za-z])("
    between = r")[ \t-]{0,2}$"
    return (
        re.compile(left + banks + between, re.IGNORECASE),
        re.compile(rf"[ \t-]{{0,2}}({banks}){_WORD_END}", re.IGNORECASE),
        re.compile(left + card + between, re.IGNORECASE),
        frozenset(term for term, strong in bank_terms.items() if strong),
    )


def financial_candidates(
    text: str, kinds: frozenset[str] | None
) -> Iterator[tuple[int, int, str]]:
    bank_before, bank_after, issuer_before, strong_banks = _institutions()
    for match in _RUN.finditer(text):
        start, end = match.span()
        if not 10 <= end - start <= 64:
            continue
        number = match[0]
        left_char, right_char = text[max(0, start - 1) : start], text[end : end + 1]
        # Consume the whole numeric run before rejecting an unsupported shape.
        if (
            left_char in {".", "/", "_"}
            or left_char.isdigit()
            or right_char in {"/", "_"}
            or right_char.isdigit()
            or (right_char and right_char.isascii() and right_char.isalnum())
            or (right_char == "." and text[end + 1 : end + 2].isdigit())
            or _UNSUPPORTED_SEPARATOR.search(number)
        ):
            continue
        groups = tuple(map(len, _SEPARATOR.split(number)))
        length = sum(groups)
        if (
            not 10 <= length <= 19
            or len(groups) > 5
            or "--" in number
            or ("-" in number and (" " in number or "\t" in number))
        ):
            continue
        left, right = max(0, start - 34), min(len(text), end + 20)
        for separator in _RECORD.finditer(text, left, start):
            left = separator.end()
        if (separator := _RECORD.search(text, end, right)) is not None:
            right = separator.start()
        if _UNIT.match(text, end, right):
            continue

        prefix = bank_before.search(text, left, start)
        suffix = bank_after.match(text, end, right)
        if suffix and (prefix or _NUMBER_AFTER.match(text, suffix.end(1), right)):
            suffix = None
        issuer = issuer_before.search(text, left, start)
        label = _CARD_LABEL.search(text, left, start)
        account_label = _ACCOUNT_CONTEXT.search(text, left, start)
        if _IDENTIFIER_PREFIX.search(text, max(0, start - 2), start) and not (
            prefix or issuer or label or account_label
        ):
            continue
        unrelated = _UNRELATED.search(text, left, start) or _UNRELATED.search(
            text, end, right
        )
        grouped_card = groups in _CARD_GROUPS and (
            label
            or issuer
            or (len(groups) < 5 and number[0] in ("3" if groups[1] == 6 else "234569"))
        )
        compact_card = len(groups) == 1 and length >= 14 and (issuer or label)
        if (
            (grouped_card or compact_card)
            and (kinds is None or "CARD" in kinds)
            and (label or issuer or not (prefix or suffix))
            and (label or not unrelated)
            and not _ACCOUNT_FIELD.search(text, left, start)
            and not (issuer and _ACCOUNT_FIELD.search(text, left, issuer.start(1)))
        ):
            yield issuer.start(1) if issuer else start, end, "CARD"
            continue

        if (
            length > 14
            or (kinds is not None and "ACCOUNT" not in kinds)
            or unrelated
            or (not (prefix or suffix) and (len(groups) < 3 or not account_label))
        ):
            continue
        if (
            length < 12
            and "-" not in number
            and not account_label
            and not any(
                cue[1].casefold() in strong_banks for cue in (prefix, suffix) if cue
            )
        ):
            # Short space-delimited sequences need a full institution name.
            continue
        yield (
            prefix.start(1) if prefix else start,
            suffix.end(1) if suffix else end,
            "ACCOUNT",
        )
