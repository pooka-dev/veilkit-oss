"""Keep reversible model text tokens in one local process."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from os import getpid
from threading import RLock
from typing import Self
from uuid import uuid4

from .._detection import _TOKEN, Detector, DictionaryMatcher, _detect_custom, detect
from .._policy import DetectionPolicy
from .._tokens import _token_prefix
from ..keyset_session import KeysetClosedError
from ..known_values import KnownValueMatcher

_MAX_VALUES = 4096
_PARTIAL = re.compile(r"[1-9][0-9]{0,3}\]?")


class ConversationVeil:
    """Reuse tokens across calls until the conversation closes."""

    def __init__(
        self,
        *,
        policy: DetectionPolicy | None = None,
        dictionary: DictionaryMatcher | None = None,
        detector: Detector | None = None,
    ) -> None:
        self._prefix = _token_prefix(uuid4().hex)
        self._token = re.compile(re.escape(self._prefix) + r"([1-9][0-9]{0,3})\]\]")
        self._policy = policy
        self._dictionary = dictionary
        self._detector = detector
        self._ordinals: dict[str, int] = {}
        self._originals: list[str] = []
        self._known: KnownValueMatcher | None = None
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
        # The implicit-policy and known-value matchers need a token boundary.
        source = _TOKEN.sub(lambda token: "\0" * len(token[0]), text)
        spans = [
            (hit.start, hit.end)
            for hit in detect(
                source if self._policy is None else text,
                policy=self._policy,
                dictionary=self._dictionary,
            )
        ]
        kinds = self._policy.kinds if self._policy is not None else None
        if self._detector is not None and (kinds is None or kinds):
            spans.extend(
                (hit.start, hit.end)
                for hit in _detect_custom(text, self._detector, kinds)
            )
        if self._known is not None:
            spans.extend(self._known.residues(source))
        ranges: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if source is not text and source[start:end] != text[start:end]:
                continue
            if ranges and start < ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
            else:
                ranges.append((start, end))
        return ranges

    def veil(self, text: str) -> str:
        """Mask detected values and known originals without rewriting existing tokens."""
        self._require_open()
        with self._lock:
            self._require_open()
            ranges = self._ranges(text)
            added = dict.fromkeys(
                text[start:end]
                for start, end in ranges
                if text[start:end] not in self._ordinals
            )
            if len(self._originals) + len(added) > _MAX_VALUES:
                raise ValueError("The model conversation exceeds the value limit.")
            if added:
                for original in added:
                    self._originals.append(original)
                    self._ordinals[original] = len(self._originals)
                self._known = KnownValueMatcher(self._originals)
                self._revision += 1

            parts = []
            cursor = 0
            for start, end in ranges:
                parts.extend(
                    (
                        text[cursor:start],
                        f"{self._prefix}{self._ordinals[text[start:end]]}]]",
                    )
                )
                cursor = end
            parts.append(text[cursor:])
            return "".join(parts)

    def restore(self, text: str) -> str:
        """Restore exact tokens from this conversation in one pass."""
        return self._restore(text)

    def _restore(self, text: str, *, escaped: bool = False) -> str:
        self._require_open()
        with self._lock:
            self._require_open()

            def replace(match: re.Match[str]) -> str:
                ordinal = int(match[1])
                if ordinal > len(self._originals):
                    return match[0]
                original = self._originals[ordinal - 1]
                return (
                    json.dumps(original, ensure_ascii=False)[1:-1]
                    if escaped
                    else original
                )

            return self._token.sub(replace, text)

    def close(self) -> None:
        if getpid() != self._pid:
            raise KeysetClosedError(
                "The model conversation belongs to its creating process."
            )
        with self._lock:
            self._closed = True
            self._ordinals.clear()
            self._originals.clear()
            self._known = None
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

    def _discard_added(self, offset: int) -> None:
        if offset == len(self._originals):
            return
        for value in self._originals[offset:]:
            del self._ordinals[value]
        del self._originals[offset:]
        self._known = KnownValueMatcher(self._originals) if self._originals else None
        self._revision += 1

    def __enter__(self) -> Self:
        self._require_open()
        return self

    def __exit__(self, *_exception: object) -> None:
        self.close()

    def __reduce_ex__(self, protocol: int) -> None:
        raise TypeError("Model conversations cannot be copied or serialized.")


class StreamUnveiler:
    """Restore model text deltas while retaining at most one partial token."""

    def __init__(
        self, conversation: ConversationVeil, *, _escaped: bool = False
    ) -> None:
        self._conversation = conversation
        self._escaped = _escaped
        self._pending = ""
        self._finished = False

    def feed(self, delta: str, *, final: bool = False) -> str:
        if self._finished:
            raise ValueError("The text stream has already ended.")
        data = self._pending + delta
        split = len(data)
        if not final:
            prefix = self._conversation._prefix
            for start in range(max(0, len(data) - len(prefix) - 5), len(data)):
                if data[start] != "[":
                    continue
                tail = data[start:]
                if prefix.startswith(tail) or (
                    tail.startswith(prefix) and _PARTIAL.fullmatch(tail[len(prefix) :])
                ):
                    split = start
                    break
        restored = self._conversation._restore(data[:split], escaped=self._escaped)
        self._pending = data[split:]
        self._finished = final
        return restored
