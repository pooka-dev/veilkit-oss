"""Keep reversible model text tokens in one local process."""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable
from dataclasses import replace
from fnmatch import translate
from hashlib import sha256
from os import getpid
from threading import RLock
from typing import Literal, Self
from uuid import uuid4

from .._detection import (
    _TOKEN,
    Detector,
    DictionaryMatcher,
    _clip_token_matches,
    detect,
)
from .._policy import Policy, _kind_names
from .._type_preserving import NumericBijection, _numeric_key
from .._tokens import (
    TokenProfile,
    _resolve_token_profile,
    _semantic_escaped_pattern,
    _semantic_pattern,
    _semantic_scope,
    _semantic_token,
    _token_prefix,
    _valid_semantic_left,
)
from ..keyset_session import KeysetClosedError
from ..known_values import KnownValueMatcher
from ..restoration import UnrestoredToken, UnveilReport, _trace_restoration

NumericMode = Literal["reject", "preserve_type"]
Number = int | float
# Amounts, rates, periods, dates and bare numbers recur with other meanings, so
# they are masked where detection finds them but not propagated as known values.
CONTEXTUAL_KINDS = frozenset(
    {"CURRENCY", "PERCENTAGE", "FISCAL_PERIOD", "BUSINESS_METRIC", "DATE", "NUMBER"}
)
_MAX_VALUES = 4096
_KNOWN_KINDS = ("VALUE", "RESTORED")
_NUMBER_TEXT = re.compile(
    r"(?<![0-9.])-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?(?![0-9]|\.[0-9])"
)
_REDRAWS = 8
_PARTIAL = re.compile(r"[1-9][0-9]{0,3}\]?")
_SEMANTIC_PARTIAL_TAIL = re.compile(
    r"(?:[A-Z][A-Z0-9_]{0,63}(?:_(?:[1-9][0-9]{0,3})?)?)?"
)


def _numeric_twin(number: tuple[str, Number]) -> tuple[str, Number] | None:
    """Return the same value under the other JSON number type, if it has one."""
    kind, value = number
    if kind == "float":
        return ("int", int(value)) if float(value).is_integer() else None
    try:
        return ("float", float(value))
    except OverflowError:
        return None


class ConversationVeil:
    """Reuse tokens across calls until the conversation closes.

    ``numeric_mode="preserve_type"`` replaces sensitive numbers in tool-call
    data with room-scoped synthetic numbers of the same type, sign, and digit
    count. ``numeric_keys`` adds case-insensitive glob patterns for the nearest
    JSON object key whose numbers are always replaced. ``repeat_kinds`` selects
    the kinds whose originals are masked again without their detection context;
    ``None`` selects every kind except :data:`CONTEXTUAL_KINDS`.
    """

    def __init__(
        self,
        *,
        policy: Policy | None = None,
        dictionary: DictionaryMatcher | None = None,
        detector: Detector | None = None,
        token_mode: Literal["key", "semantic"] = "key",
        token_profile: TokenProfile | None = None,
        numeric_mode: NumericMode = "reject",
        numeric_keys: Collection[str] = (),
        repeat_kinds: Collection[str] | None = None,
    ) -> None:
        if token_mode == "length":
            raise ValueError("ConversationVeil supports token_mode='key' or 'semantic'")
        if numeric_mode not in ("reject", "preserve_type"):
            raise ValueError("numeric_mode must be 'reject' or 'preserve_type'")
        if isinstance(numeric_keys, (str, bytes)) or not isinstance(
            numeric_keys, Collection
        ):
            raise TypeError("numeric_keys must be a collection of key patterns")
        patterns = tuple(dict.fromkeys(numeric_keys))
        if not all(isinstance(pattern, str) and pattern for pattern in patterns):
            raise ValueError("numeric_keys must contain nonempty strings")
        if patterns and numeric_mode != "preserve_type":
            raise ValueError("numeric_keys needs numeric_mode='preserve_type'")
        self._repeat_kinds = (
            None
            if repeat_kinds is None
            else frozenset(_kind_names(repeat_kinds, "repeat_kinds"))
        )
        self._numeric_mode: NumericMode = numeric_mode
        self._numeric_keys = (
            re.compile("|".join(translate(pattern.casefold()) for pattern in patterns))
            if patterns
            else None
        )
        resolved_mode, resolved_profile = _resolve_token_profile(
            token_mode, token_profile
        )
        self._id = uuid4().hex
        self._token_mode: Literal["key", "semantic"] = resolved_mode  # type: ignore[assignment]
        self._semantic_prefix = (
            resolved_profile.prefix if resolved_profile is not None else "VK"
        )
        self._scope = _semantic_scope(self._id)
        if self._token_mode == "semantic":
            self._prefix = f"{self._semantic_prefix}_{self._scope}_"
            self._token = _semantic_pattern(self._semantic_prefix)
            self._escaped_token = _semantic_escaped_pattern(self._semantic_prefix)
        else:
            self._prefix = _token_prefix(self._id)
            self._token = re.compile(re.escape(self._prefix) + r"([1-9][0-9]{0,3})\]\]")
            self._escaped_token = self._token
        self._policy = policy
        self._dictionary = dictionary
        self._detector = detector
        self._ordinals: dict[str, int] = {}
        self._originals: list[str] = []
        self._kinds: list[str] = []
        self._tokens: list[str] = []
        # Originals that propagate as known values, in registration order.
        self._repeating: dict[str, None] = {}
        self._known: KnownValueMatcher | None = None
        # Restored originals are masked in later text but are not used by the
        # fail-closed checks on keys, control fields, numbers and signed thinking.
        self._restored: dict[str, None] = {}
        self._restored_known: KnownValueMatcher | None = None
        self._numbers = NumericBijection()
        self._number_pairs: list[tuple[Number, Number]] = []
        self._masked_numbers: set[tuple[str, Number]] = set()
        # Numbers sent unchanged in tool data; new synthetic values avoid them.
        self._plain_numbers: dict[tuple[str, Number], None] = {}
        self._upstream_values: set[tuple[str, str, bytes]] = set()
        # Attachment masking caches; cleared with the conversation.
        self._media: dict = {}
        self._revision = 0
        self._closed = False
        self._pid = getpid()
        self._lock = RLock()

    def _require_open(self) -> None:
        if self._closed or getpid() != self._pid:
            raise KeysetClosedError("The model conversation is closed.")

    def _ranges(self, text: str) -> list[tuple[int, int]]:
        """Return the spans to veil. Call with the lock held and the room open."""
        return [(start, end) for start, end, _ in self._ranges_with_kinds(text)]

    def _ranges_with_kinds(
        self, text: str, restored: bool = True
    ) -> list[tuple[int, int, str]]:
        """Return the spans and kinds to veil. Call with the lock held and the room open."""
        # Policy detection skips standard tokens itself; custom semantic prefixes and
        # known values need every active token masked out first.
        custom_semantic = (
            self._token_mode == "semantic" and self._semantic_prefix != "VK"
        )
        detect_source = text
        if custom_semantic and f"{self._semantic_prefix}_" in text:
            detect_source = self._token.sub(lambda tok: " " * len(tok[0]), text)
        source = _TOKEN.sub(lambda token: "\0" * len(token[0]), text)
        if custom_semantic and f"{self._semantic_prefix}_" in source:
            source = self._token.sub(lambda tok: "\0" * len(tok[0]), source)

        policy_allow = self._policy.allowlist if self._policy is not None else None
        detect_policy = (
            replace(self._policy, allowlist=None)
            if detect_source is not text and policy_allow is not None
            else self._policy
        )
        detected = detect(
            detect_source,
            policy=detect_policy,
            dictionary=self._dictionary,
            detector=self._detector,
        )
        if detect_source is not text and detected:
            detected = _clip_token_matches(text, detected, extra_token=self._token)
            if policy_allow is not None:
                detected = [
                    hit
                    for hit in detected
                    if not policy_allow.allows(text[hit.start : hit.end], hit.kind)
                ]
        spans: list[tuple[int, int, str]] = [
            (hit.start, hit.end, hit.kind) for hit in detected
        ]
        if self._known is not None:
            spans.extend(
                (start, end, "VALUE") for start, end in self._known.residues(source)
            )
        if restored and self._restored_known is not None:
            spans.extend(
                (start, end, "RESTORED")
                for start, end in self._restored_known.residues(source)
            )
        ranges: list[tuple[int, int, str]] = []
        for start, end, kind in sorted(
            spans, key=lambda item: (item[0], item[2] in _KNOWN_KINDS)
        ):
            if source is not text and source[start:end] != text[start:end]:
                continue
            if ranges and start < ranges[-1][1]:
                prev_start, prev_end, prev_kind = ranges[-1]
                chosen_kind = prev_kind if prev_kind not in _KNOWN_KINDS else kind
                ranges[-1] = (prev_start, max(prev_end, end), chosen_kind)
            else:
                ranges.append((start, end, kind))
        return ranges

    def _make_token(self, ordinal: int, kind: str) -> str:
        if self._token_mode == "semantic":
            return _semantic_token(
                self._id, kind, ordinal, prefix=self._semantic_prefix
            )
        return f"{self._prefix}{ordinal}]]"

    def veil(self, text: str) -> str:
        """Mask detected values and known originals without rewriting existing tokens."""
        return self._veil(text)

    def _veil(self, text: str, *, restored: bool = True) -> str:
        self._require_open()
        with self._lock:
            self._require_open()
            ranges = self._ranges_with_kinds(text, restored)
            added: dict[str, str] = {}
            repeating: list[str] = []
            for start, end, kind in ranges:
                val = text[start:end]
                if val not in self._ordinals and val not in added:
                    added[val] = kind
                # A value repeats once any detection gives it a repeating kind.
                if (
                    val not in self._repeating
                    and kind != "RESTORED"
                    and self._repeats(kind)
                ):
                    repeating.append(val)
            if len(self._originals) + len(added) > _MAX_VALUES:
                raise ValueError("The model conversation exceeds the value limit.")
            if added:
                for original, kind in added.items():
                    self._originals.append(original)
                    self._kinds.append(kind)
                    ordinal = len(self._originals)
                    self._ordinals[original] = ordinal
                    self._tokens.append(self._make_token(ordinal, kind))
                self._revision += 1
            if repeating:
                self._repeating.update(dict.fromkeys(repeating))
                self._rebuild_known()
                self._revision += 1

            parts = []
            cursor = 0
            for start, end, _ in ranges:
                ordinal = self._ordinals[text[start:end]]
                parts.extend((text[cursor:start], self._tokens[ordinal - 1]))
                cursor = end
            parts.append(text[cursor:])
            return "".join(parts)

    def restore(self, text: str) -> str:
        """Restore exact tokens from this conversation in one pass.

        Restored originals repeat as known values in later requests, so a
        restored value sent back to the model is masked again whatever its kind.
        """
        return self._restore(text)

    def restore_with_report(self, text: str) -> tuple[str, UnveilReport]:
        """Restore tokens and report token-shaped ranges left unchanged.

        The report holds offsets in the restored text and a reason, never an
        original value. Synthetic tool-call numbers are restored only inside
        tool-call inputs, so any left in the text are reported as
        ``synthetic_number``. Numbers derived from them, such as sums, are not
        recognized.
        """
        self._require_open()
        with self._lock:
            self._require_open()
            edits: list[tuple[int, int, str]] = []
            for match in self._token.finditer(text):
                if self._token_mode == "semantic":
                    if match[1] != self._scope:
                        continue
                    ordinal = int(match[3])
                else:
                    ordinal = int(match[1])
                if ordinal > len(self._originals) or (
                    self._tokens[ordinal - 1] != match[0]
                ):
                    continue
                edits.append((match.start(), match.end(), self._originals[ordinal - 1]))
            traced = _trace_restoration(
                text,
                edits,
                self._id,
                token_mode=self._token_mode,
                semantic_prefix=self._semantic_prefix,
            )
            self._promote(original for _, _, original in edits)
            unrestored = list(traced.report.unrestored)
            if self._number_pairs:
                synthetic = {fake for _, fake in self._number_pairs}
                for match in _NUMBER_TEXT.finditer(traced.text):
                    lexeme = match[0]
                    if len(lexeme) > 400:
                        continue
                    value: Number = (
                        float(lexeme) if any(c in lexeme for c in ".eE") else int(lexeme)
                    )
                    if value in synthetic:
                        unrestored.append(
                            UnrestoredToken(match.start(), match.end(), "synthetic_number")
                        )
                unrestored.sort(key=lambda item: (item.start, item.end))
            return traced.text, UnveilReport(tuple(unrestored))

    def _promote(self, originals: Iterable[str]) -> None:
        """Mask restored originals in later text. Hold the lock."""
        added = [
            value
            for value in dict.fromkeys(originals)
            if value not in self._repeating and value not in self._restored
        ]
        if added:
            self._restored.update(dict.fromkeys(added))
            self._restored_known = KnownValueMatcher(self._restored)
            self._revision += 1

    def _restore(
        self,
        text: str,
        *,
        escaped: bool = False,
        _left_context: str = "",
        _promote: bool = True,
    ) -> str:
        self._require_open()
        with self._lock:
            self._require_open()

            # A restored original that comes back in a later request must be
            # masked again even when its kind does not repeat.
            restored: list[str] = []
            if self._token_mode == "semantic":
                check_left = escaped or bool(_left_context)
                pattern = self._escaped_token if check_left else self._token
                combined = (_left_context + text) if _left_context else text
                offset = len(_left_context)

                def replace_semantic(match: re.Match[str]) -> str:
                    if check_left and not _valid_semantic_left(
                        combined, offset + match.start(), escaped=escaped
                    ):
                        return match[0]
                    if match[1] != self._scope:
                        return match[0]
                    ordinal = int(match[3])
                    if ordinal > len(self._originals):
                        return match[0]
                    if self._tokens[ordinal - 1] != match[0]:
                        return match[0]
                    original = self._originals[ordinal - 1]
                    restored.append(original)
                    return (
                        json.dumps(original, ensure_ascii=False)[1:-1]
                        if escaped
                        else original
                    )

                result = pattern.sub(replace_semantic, text)
                if _promote:
                    self._promote(restored)
                return result

            def replace(match: re.Match[str]) -> str:
                ordinal = int(match[1])
                if ordinal > len(self._originals):
                    return match[0]
                original = self._originals[ordinal - 1]
                restored.append(original)
                return (
                    json.dumps(original, ensure_ascii=False)[1:-1]
                    if escaped
                    else original
                )

            result = self._token.sub(replace, text)
            if _promote:
                self._promote(restored)
            return result

    def close(self) -> None:
        if getpid() != self._pid:
            raise KeysetClosedError(
                "The model conversation belongs to its creating process."
            )
        with self._lock:
            self._closed = True
            self._ordinals.clear()
            self._originals.clear()
            self._kinds.clear()
            self._tokens.clear()
            self._repeating.clear()
            self._known = None
            self._restored.clear()
            self._restored_known = None
            self._numbers = NumericBijection()
            self._number_pairs.clear()
            self._masked_numbers.clear()
            self._plain_numbers.clear()
            self._upstream_values.clear()
            self._media.clear()

    def _received(self, kind: str, field: str, value: str) -> None:
        fingerprint = (kind, field, sha256(value.encode()).digest())
        with self._lock:
            self._require_open()
            if (
                fingerprint not in self._upstream_values
                and len(self._upstream_values) >= _MAX_VALUES
            ):
                raise ValueError("The model conversation exceeds the echo limit.")
            self._upstream_values.add(fingerprint)

    def _may_echo(self, kind: str, field: str, value: str) -> bool:
        fingerprint = (kind, field, sha256(value.encode()).digest())
        with self._lock:
            self._require_open()
            return fingerprint in self._upstream_values

    def _repeats(self, kind: str) -> bool:
        if self._repeat_kinds is None:
            return kind not in CONTEXTUAL_KINDS
        return kind in self._repeat_kinds

    def _rebuild_known(self) -> None:
        self._known = (
            KnownValueMatcher(self._repeating) if self._repeating else None
        )

    def _rebuild_numbers(self) -> None:
        self._numbers = NumericBijection()
        for original, synthetic in self._number_pairs:
            self._numbers.register(original, synthetic)

    def _checkpoint(self) -> tuple[int, int, int, int]:
        """Return the sizes that a failed request rolls back to. Hold the lock."""
        return (
            len(self._originals),
            len(self._repeating),
            len(self._number_pairs),
            len(self._plain_numbers),
        )

    def _rollback(self, checkpoint: tuple[int, int, int, int]) -> None:
        """Forget values and numbers registered after a checkpoint. Hold the lock."""
        if self._closed:
            return
        originals, repeating, numbers, plain = checkpoint
        if originals != len(self._originals):
            for value in self._originals[originals:]:
                del self._ordinals[value]
            del self._originals[originals:]
            del self._kinds[originals:]
            del self._tokens[originals:]
            self._revision += 1
        if repeating != len(self._repeating):
            for value in list(self._repeating)[repeating:]:
                del self._repeating[value]
            self._rebuild_known()
            self._revision += 1
        if numbers != len(self._number_pairs):
            for original, _ in self._number_pairs[numbers:]:
                self._masked_numbers.discard(_numeric_key(original))
            del self._number_pairs[numbers:]
            self._rebuild_numbers()
        if plain != len(self._plain_numbers):
            for number in list(self._plain_numbers)[plain:]:
                del self._plain_numbers[number]

    def _numeric_key_matches(self, key: str | None) -> bool:
        return (
            key is not None
            and self._numeric_keys is not None
            and self._numeric_keys.match(key.casefold()) is not None
        )

    def _veil_number(
        self, value: Number, key: str | None, avoid: Collection[tuple[str, Number]]
    ) -> Number:
        """Return the synthetic number for a tool-data value, or the value itself.

        A value equal to a synthetic number already issued is replaced too, so
        the model never sees one number with two meanings in tool data. A value
        replaced earlier is replaced under other keys only when ``NUMBER`` repeats.
        """
        with self._lock:
            self._require_open()
            number = _numeric_key(value)
            forms = (number, twin) if (twin := _numeric_twin(number)) else (number,)
            raw = str(value)
            if not (
                (
                    self._repeats("NUMBER")
                    and any(form in self._masked_numbers for form in forms)
                )
                or any(self._numbers.restore(form[1]) is not None for form in forms)
                or self._numeric_key_matches(key)
                or self._veil(raw, restored=False) != raw
            ):
                if len(self._plain_numbers) < _MAX_VALUES:
                    self._plain_numbers[number] = None
                return value
            if number in self._masked_numbers:
                return self._numbers.mask(value)
            if len(self._number_pairs) >= _MAX_VALUES:
                raise ValueError("The model conversation exceeds the value limit.")
            for _ in range(_REDRAWS):
                synthetic = self._numbers.mask(value)
                chosen = _numeric_key(synthetic)
                chosen_twin = _numeric_twin(chosen)
                if not any(
                    form is not None
                    and (form in avoid or form in self._plain_numbers)
                    for form in (chosen, chosen_twin)
                ):
                    break
                # Drop a draw equal to a number the model saw unchanged. A tiny
                # domain may keep the last draw; restoration stays one to one.
                self._rebuild_numbers()
            else:
                synthetic = self._numbers.mask(value)
            self._number_pairs.append((value, synthetic))
            self._masked_numbers.add(number)
            return synthetic

    def _restore_number(self, value: object) -> Number | None:
        """Return the original of a synthetic number with the exact same type."""
        if type(value) not in (int, float):
            return None
        with self._lock:
            self._require_open()
            try:
                return self._numbers.restore(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return None

    def __enter__(self) -> Self:
        self._require_open()
        return self

    def __exit__(self, *_exception: object) -> None:
        self.close()

    def __reduce_ex__(self, protocol: int) -> None:
        raise TypeError("Model conversations cannot be copied or serialized.")


def _advance_left_context(previous: str, committed: str) -> str:
    """Keep a bounded lookbehind tail while preserving exact backslash parity."""
    if not committed:
        return previous
    combined = previous + committed
    if len(combined) <= 16:
        return combined
    cut = len(combined) - 10
    keep = combined[cut:]
    lead_bs = 0
    while lead_bs < len(keep) and keep[lead_bs] == "\\":
        lead_bs += 1
    before_bs = 0
    idx = cut - 1
    while idx >= 0 and combined[idx] == "\\":
        before_bs += 1
        idx -= 1
    if before_bs:
        total_bs = before_bs + lead_bs
        prefix_bs = "\\" if total_bs % 2 == 1 else "\\\\"
        return prefix_bs + keep[lead_bs:]
    return keep


class StreamUnveiler:
    """Restore model text deltas while retaining at most one partial token."""

    def __init__(
        self,
        conversation: ConversationVeil,
        *,
        _escaped: bool = False,
        _promote: bool = True,
    ) -> None:
        self._conversation = conversation
        self._escaped = _escaped
        self._promote = _promote
        self._pending = ""
        self._left_context = ""
        self._finished = False

    def feed(self, delta: str, *, final: bool = False) -> str:
        if self._finished:
            raise ValueError("The text stream has already ended.")
        data = self._pending + delta
        split = len(data)
        if not final:
            prefix = self._conversation._prefix
            if self._conversation._token_mode == "semantic":
                lead = prefix[0]
                combined = self._left_context + data
                offset = len(self._left_context)
                # A semantic token is at most prefix + 64 (kind) + 1 (_) + 4 (ordinal).
                window = len(prefix) + 70
                for start in range(max(0, len(data) - window), len(data)):
                    if data[start] != lead:
                        continue
                    if not _valid_semantic_left(
                        combined, offset + start, escaped=self._escaped
                    ):
                        continue
                    tail = data[start:]
                    if prefix.startswith(tail) or (
                        tail.startswith(prefix)
                        and _SEMANTIC_PARTIAL_TAIL.fullmatch(tail[len(prefix) :])
                    ):
                        split = start
                        break
            else:
                for start in range(max(0, len(data) - len(prefix) - 5), len(data)):
                    if data[start] != "[":
                        continue
                    tail = data[start:]
                    if prefix.startswith(tail) or (
                        tail.startswith(prefix)
                        and _PARTIAL.fullmatch(tail[len(prefix) :])
                    ):
                        split = start
                        break
        committed = data[:split]
        restored = self._conversation._restore(
            committed,
            escaped=self._escaped,
            _left_context=self._left_context,
            _promote=self._promote,
        )
        self._left_context = _advance_left_context(self._left_context, committed)
        self._pending = data[split:]
        self._finished = final
        return restored
