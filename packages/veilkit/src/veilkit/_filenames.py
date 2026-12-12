"""Veil values in one file name with tokens that are valid file name characters."""

from __future__ import annotations

import re
from unicodedata import category

from ._custom_rules import Allowlist
from ._detection import Detector, DictionaryMatcher
from ._edits import TextEdit, apply_edits
from ._keyset_store import KeysetWriter
from ._policy import Policy
from ._tokens import TokenProfile, _is_ascii_ident
from .masking import VeiledText, _extract_session, _Pseudonymizer

__all__ = ["veil_filename"]

_MAX_NAME_BYTES = 255
# One to sixteen ASCII letters or digits with at least one letter, so a
# trailing number such as "v1.2" or "2024.12" is not taken as an extension.
_EXTENSION = re.compile(r"\.(?=[0-9]*[A-Za-z])[A-Za-z0-9]{1,16}\Z")
_TAR = ".tar"
_REJECTED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})

Span = tuple[int, int, str | None]


def _check_name(name: str) -> None:
    if not isinstance(name, str):
        raise TypeError("name must be a string")
    if name in ("", ".", ".."):
        raise ValueError("name must be a single nonempty file name")
    if any(
        char in "/\\" or category(char) in _REJECTED_CATEGORIES for char in name
    ):
        raise ValueError(
            "name must be a single file name without path separators or control characters"
        )


def _extension_start(name: str) -> int:
    match = _EXTENSION.search(name)
    if match is None or match.start() == 0:
        return len(name)
    start = match.start()
    if start > len(_TAR) and name[:start].lower().endswith(_TAR):
        start -= len(_TAR)
    return start


def _covered(spans: list[Span], start: int, end: int) -> bool:
    position = start
    for left, right, _ in spans:
        if left > position:
            break
        position = max(position, right)
    return position >= end


def _regions(stem: str, spans: list[Span]) -> list[Span]:
    # Semantic tokens are recognized only between non-identifier characters,
    # so a value touching letters, digits or "_" takes the whole run with it.
    regions: list[Span] = []
    for start, end, kind in sorted(spans):
        while start and _is_ascii_ident(stem[start - 1]):
            start -= 1
        while end < len(stem) and _is_ascii_ident(stem[end]):
            end += 1
        if regions and start <= regions[-1][1]:
            left, right, previous = regions[-1]
            regions[-1] = (left, max(right, end), previous if previous == kind else None)
        else:
            regions.append((start, end, kind))
    return regions


def veil_filename(
    name: str,
    store: KeysetWriter,
    *,
    policy: Policy | None = None,
    dictionary: DictionaryMatcher | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    nouns: bool = False,
    numbers: bool = False,
    token_profile: TokenProfile | None = None,
) -> VeiledText:
    """Veil detected values in one file name and keep its extension.

    Detection treats ``_`` as a space. Restore the name with ``veilkit.unveil``.
    """
    _check_name(name)
    if isinstance(token_profile, TokenProfile) and token_profile.mode != "semantic":
        raise ValueError("veil_filename requires a semantic TokenProfile")
    session = _extract_session(store)
    if session is not None and session.token_mode != "semantic":
        raise ValueError(
            "veil_filename requires a VeilSession with token_mode='semantic'"
        )
    if token_profile is None and session is None:
        token_profile = TokenProfile.semantic()
    veiler = _Pseudonymizer(
        name,
        dictionary,
        nouns=nouns,
        numbers=numbers,
        policy=policy,
        token_profile=token_profile,
        detector=detector,
        allowlist=allowlist,
        session=session,
    )

    view = name.replace("_", " ")
    split = _extension_start(name)
    spans: list[Span] = list(veiler._matched_spans(view[:split], False))
    if split < len(name):
        # Keep the extension only when no value detected in the full name
        # reaches into it beyond what the stem detection already covers.
        stem_spans = sorted(spans)
        whole = list(veiler._matched_spans(view, False))
        if any(
            end > split and not (start < split and _covered(stem_spans, start, split))
            for start, end, _ in whole
        ):
            split, spans = len(name), whole

    stem = name[:split]
    edits: list[TextEdit] = [
        (start, end, veiler.token(stem[start:end], kind=kind))
        for start, end, kind in _regions(stem, spans)
    ]
    masked = apply_edits(name, edits)
    if len(masked.encode("utf-8")) > _MAX_NAME_BYTES:
        raise ValueError(f"Veiled file name exceeds {_MAX_NAME_BYTES} UTF-8 bytes")
    veiler.save(store)
    return VeiledText(masked, veiler.keyset_id)
