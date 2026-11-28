"""Optional local phone matching with an explicit national region."""

from collections.abc import Iterator

from ._detection import PiiMatch


class PhoneMatcher:
    """Detect valid international numbers or national numbers in a supplied region."""

    def __init__(self, region: str | None = None) -> None:
        try:
            import phonenumbers
        except ImportError:
            raise ImportError("Install veilkit[phone] for regional phone matching") from None
        if region is not None and (not isinstance(region, str) or region not in phonenumbers.SUPPORTED_REGIONS):
            raise ValueError("Expected an uppercase libphonenumber region code or None")
        self._region = region
        self._library = phonenumbers

    def __call__(self, text: str) -> Iterator[PiiMatch]:
        for match in self._library.PhoneNumberMatcher(text, self._region):
            start, end = match.start, match.end
            while start < end and text[start] == "[":
                start += 1
            while start < end and text[end - 1] == "]":
                end -= 1
            if text[start:start + 2] in ("(+", "(＋", "（+", "（＋"):
                start += 1
                if text[end - 1] in ")）":
                    end -= 1
            if text[start:start + 1] in ("+", "＋") or (
                self._region is not None and self._library.is_valid_number_for_region(match.number, self._region)
            ):
                yield PiiMatch(start, end, "PHONE")
