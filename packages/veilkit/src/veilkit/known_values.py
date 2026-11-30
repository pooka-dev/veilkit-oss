"""Document-local literal matching with offsets in the original Python string."""

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from unicodedata import category, combining, name, normalize

from ._detection import _NUMBER

# A two-syllable key can be a common stem. Permit standalone uses and
# attached titles/particles without matching an unrelated compound.
_SUFFIX = re.compile(
    r"(?:님|씨)?(?:에게서|에게|한테서|한테|께서|께|으로|에서|까지|부터|처럼|보다|하고|이며|이랑|"
    r"이었다|입니다|였다|이다|이라는|라는|조차|마저|더러|뿐|아|야|다|"
    r"이|가|은|는|을|를|의|에|와|과|도|만|로|랑)?(?:가|의|은|는|를|도|만)?"
)
_REGULAR = re.compile(r"[\x00-\x7f가-힣]*")
_CLUSTER = re.compile(r"[\u1100-\u1112][\u1161-\u1175][\u11a8-\u11c2]?|\s+")


@dataclass(frozen=True, slots=True)
class ValueNormalization:
    """Additional code points to ignore when comparing document text."""

    ignored_characters: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.ignored_characters, str):
            raise TypeError("ignored_characters must be a string")


@lru_cache(maxsize=2048)
def _fold(char: str) -> str:
    # Unicode Default_Ignorable_Code_Point, including variation selectors,
    # Hangul fillers and supplementary tag characters.
    point = ord(char)
    if (
        point in (0xAD, 0x34F, 0x61C, 0x3164, 0xFEFF, 0xFFA0)
        or 0x115F <= point <= 0x1160
        or 0x17B4 <= point <= 0x17B5
        or 0x180B <= point <= 0x180F
        or 0x200B <= point <= 0x200F
        or 0x202A <= point <= 0x202E
        or 0x2060 <= point <= 0x206F
        or 0xFE00 <= point <= 0xFE0F
        or 0xFFF0 <= point <= 0xFFF8
        or 0x1BCA0 <= point <= 0x1BCA3
        or 0x1D173 <= point <= 0x1D17A
        or 0xE0000 <= point <= 0xE0FFF
    ):
        return ""
    return normalize("NFKD", normalize("NFKD", char).casefold())


def _view(text: str, ignored: frozenset[str]):
    # Most Office units already use composed Hangul and ordinary spaces.
    if not ignored and (text.isascii() or _REGULAR.fullmatch(text)):
        folded = text.casefold()
        if not re.search(r"[^\S ]|  ", folded):
            offsets = range(len(text))
            return folded, offsets, offsets
    units = [
        (part, index, index)
        for index, char in enumerate(text)
        if char not in ignored
        for part in _fold(char)
    ]
    start = 0
    for index, (part, _, _) in enumerate(units):
        if not combining(part):
            if index - start > 1:
                units[start:index] = sorted(units[start:index], key=lambda item: combining(item[0]))
            start = index + 1
    if len(units) - start > 1:
        units[start:] = sorted(units[start:], key=lambda item: combining(item[0]))

    # Compose Korean syllables and collapse whitespace runs while retaining
    # the first and last source offsets of each resulting code point.
    result = []
    offset = 0
    decomposed = "".join(part for part, _, _ in units)
    for match in _CLUSTER.finditer(decomposed):
        left, right = match.span()
        result.extend(units[offset:left])
        char = " " if match[0][0].isspace() else normalize("NFC", match[0])
        result.append((char, units[left][1], units[right - 1][2]))
        offset = right
    result.extend(units[offset:])
    return (
        "".join(part for part, _, _ in result),
        [left for _, left, _ in result],
        [right for _, _, right in result],
    )


def _word(char: str) -> bool:
    return char.isalnum() or char == "_" or category(char).startswith("M")


class KnownValueMatcher:
    """Match a document's originals and report half-open, unioned source ranges."""

    def __init__(
        self,
        values: Iterable[str],
        *,
        normalization: ValueNormalization = ValueNormalization(),
    ) -> None:
        if isinstance(values, (str, bytes)):
            raise TypeError("values must be an iterable of strings")
        self._has_space_key = False
        self._ignored = frozenset(normalization.ignored_characters)
        # A trie with failure and output links shares prefixes and scans each
        # text unit once, independently of the number of distinct originals.
        self._edges: list[dict[str, int]] = [{}]
        self._end: dict[int, tuple[int, str]] = {}
        for value in values:
            if not isinstance(value, str):
                raise TypeError("Original values must be strings")
            if not value:
                raise ValueError("Original values must be nonempty strings")
            key, _, _ = _view(value, self._ignored)
            if not key.strip():
                continue
            self._has_space_key |= " " in key
            composed = normalize("NFC", key)
            syllables = sum("가" <= char <= "힣" for char in composed)
            if syllables >= 2:
                kind = "korean_word" if syllables == 2 else "hangul"
            elif sum("LATIN" in name(char, "") for char in composed) >= 3:
                kind = "word"
            elif any(c.isdecimal() for c in key):
                kind = "number" if all(c.isdecimal() or c in "-+. ,()" for c in key) else "word"
            elif any(
                c.isalpha() and not ("LATIN" in name(c, "") or "HANGUL" in name(c, ""))
                for c in composed
            ):
                kind = "word"
            else:
                kind = "short"
            state = 0
            for char in key:
                if char not in self._edges[state]:
                    self._edges[state][char] = len(self._edges)
                    self._edges.append({})
                state = self._edges[state][char]
            self._end[state] = (len(key), kind)

        self._fail = [0] * len(self._edges)
        self._output = [0] * len(self._edges)
        pending = deque(self._edges[0].values())
        while pending:
            parent = pending.popleft()
            for char, child in self._edges[parent].items():
                link = self._advance(self._fail[parent], char)
                self._fail[child] = link
                self._output[child] = link if link in self._end else self._output[link]
                pending.append(child)

    def _advance(self, state: int, char: str) -> int:
        while state and char not in self._edges[state]:
            state = self._fail[state]
        return self._edges[state].get(char, 0)

    def _ranges(self, text: str, *, conservative: bool) -> tuple[tuple[int, int], ...]:
        if not self._end:
            return ()
        view, offsets, ends = _view(text, self._ignored)
        numeric_interiors = None
        ranges: list[tuple[int, int]] = []
        state = 0
        for end, char in enumerate(view, 1):
            state = self._advance(state, char)
            hit = state if state in self._end else self._output[state]
            while hit:
                size, kind = self._end[hit]
                hit = self._output[hit]
                start = end - size
                if (start and offsets[start] == ends[start - 1]) or (
                    end < len(view) and ends[end - 1] == offsets[end]
                ):
                    continue
                if kind == "korean_word":
                    if start and _word(view[start - 1]):
                        continue
                    suffix_end = _SUFFIX.match(view, end).end()
                    korean_continuation = end < len(view) and name(view[end], "").startswith("HANGUL ")
                    if suffix_end < len(view) and _word(view[suffix_end]) and not (
                        conservative and korean_continuation
                    ):
                        continue
                if kind == "number":
                    if numeric_interiors is None:
                        numeric_interiors = {
                            i
                            for match in _NUMBER.finditer(view)
                            for i in range(match.start() + 1, match.end())
                        }
                    if start in numeric_interiors or end in numeric_interiors:
                        continue
                if kind in ("short", "word") and (
                    (start and _word(view[start - 1]) and _word(view[start]))
                    or (end < len(view) and _word(view[end - 1]) and _word(view[end]))
                ):
                    continue
                if isinstance(offsets, range):
                    ranges.append((start, end))
                else:
                    ranges.append((min(offsets[start:end]), max(ends[start:end]) + 1))
                break  # Other hits at this end are wholly contained suffixes.
        merged: list[tuple[int, int]] = []
        for left, right in sorted(ranges):
            if merged and left < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], right))
            else:
                merged.append((left, right))
        return tuple(merged)

    def spans(self, text: str) -> tuple[tuple[int, int], ...]:
        """Return literal matches using the recognized Korean suffix grammar."""
        return self._ranges(text, conservative=False)

    def residues(self, text: str) -> tuple[tuple[int, int], ...]:
        """Also flag a two-syllable original followed by an unrecognized Korean ending."""
        return self._ranges(text, conservative=True)

    def reject_residue(self, text: str) -> None:
        if self.residues(text):
            raise ValueError("Document contains a residual original value")
