"""Persistent multi-file, multi-turn shared keyset sessions."""

from __future__ import annotations

import math
import secrets
from collections.abc import Iterable
from threading import RLock
from time import time
from typing import Literal
from uuid import uuid4

from ._custom_rules import Allowlist, _validate_kind
from ._detection import Detector, DictionaryMatcher, _uses_numbers
from ._keyset_store import (
    KeysetEntry,
    KeysetNotFoundError,
    KeysetRecord,
    KeysetStore,
    _is_expired,
    _validate_keyset_id,
)
from ._policy import MaskMode, Policy, _check_policy
from ._tokens import (
    TokenProfile,
    _resolve_token_profile,
    _semantic_scope,
    _semantic_token,
    _token_prefix,
)
from .masking import VeiledText, _Pseudonymizer, veil as _veil_text
from .restoration import (
    RestoredText,
    unveil as _unveil_text,
    unveil_with_spans as _unveil_spans,
)

__all__ = ["VeilSession"]

_rng = secrets.SystemRandom()


def _validate_ttl(ttl_seconds: float | None) -> float | None:
    if ttl_seconds is None:
        return None
    if type(ttl_seconds) not in (int, float) or not (
        math.isfinite(ttl_seconds) and ttl_seconds > 0
    ):
        raise ValueError("ttl_seconds must be a positive finite number or None")
    return float(ttl_seconds)


class VeilSession:
    """Share one persistent keyset across multiple files, values, and turns.

    Backed by ``SQLiteKeysetStore`` or ``RocksDBKeysetStore``. Can be used
    directly via ``session.veil(...)`` / ``session.veil_values(...)`` or passed
    as ``store=session`` to ``veil()``, ``apply_text_review()``, and document
    adapters (``docx.veil``, ``hwpx.veil``, ``xlsx.veil``, ``pptx.veil``,
    ``csv.veil``, ``markdown.veil``, ``json.veil``, ``env.veil``, and ``pdf.veil`` with
    ``output_mode="vector", restore_mode="tokens"``).
    """

    _is_veil_session = True

    def __init__(
        self,
        store: KeysetStore,
        *,
        session_id: str | None = None,
        token_mode: Literal["key", "semantic"] | None = None,
        token_profile: TokenProfile | None = None,
        policy: Policy | None = None,
        dictionary: DictionaryMatcher | None = None,
        detector: Detector | None = None,
        allowlist: Allowlist | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        if not callable(getattr(store, "_upsert_record", None)) or not callable(
            getattr(store, "_load_record", None)
        ):
            raise TypeError(
                "VeilSession requires a persistent KeysetStore such as "
                "SQLiteKeysetStore or RocksDBKeysetStore"
            )
        explicit_mode = token_mode is not None
        requested_mode = "key" if token_mode is None else token_mode
        if requested_mode == "length":
            raise ValueError("VeilSession supports token_mode='key' or 'semantic'")
        resolved_mode, resolved_profile = _resolve_token_profile(
            requested_mode, token_profile
        )
        _check_policy(policy)
        if allowlist is not None and not isinstance(allowlist, Allowlist):
            raise TypeError("allowlist must be an Allowlist or None")
        ttl = _validate_ttl(ttl_seconds)

        self._store = store
        self._lock = RLock()
        self._policy = policy
        self._dictionary = dictionary
        self._detector = detector
        self._allowlist = allowlist
        self._token_mode: Literal["key", "semantic"] = resolved_mode  # type: ignore[assignment]
        self._token_profile: TokenProfile = (
            resolved_profile
            if resolved_profile is not None
            else (
                TokenProfile.semantic()
                if resolved_mode == "semantic"
                else TokenProfile.key()
            )
        )
        self._persisted_count = 0

        if session_id is None:
            self._session_id = uuid4().hex
            self._expires_at: float | None = time() + ttl if ttl is not None else None
            self._entries: list[KeysetEntry] = []
            self._ordinals: dict[str, int] = {}
            self._typed_ordinals: dict[tuple[str, str], int] = {}
            self._persist_locked(expected_count=0)
        else:
            _validate_keyset_id(session_id)
            self._session_id = session_id
            try:
                existing = self._store._load_record(session_id)  # type: ignore[attr-defined]
            except KeysetNotFoundError:
                self._expires_at = time() + ttl if ttl is not None else None
                self._entries = []
                self._ordinals = {}
                self._typed_ordinals = {}
                # Reject resurrecting an expired keyset ID: _upsert_record fails if
                # an expired record is still stored under this ID.
                self._persist_locked(expected_count=0)
            else:
                if not existing.shared:
                    raise ValueError(
                        "This keyset ID belongs to an immutable single-shot keyset"
                    )
                self._load_state_from_record(
                    existing,
                    ttl=ttl,
                    explicit_profile=token_profile,
                    explicit_mode=requested_mode if explicit_mode else None,
                )

    @classmethod
    def open(
        cls,
        store: KeysetStore,
        session_id: str,
        *,
        policy: Policy | None = None,
        dictionary: DictionaryMatcher | None = None,
        detector: Detector | None = None,
        allowlist: Allowlist | None = None,
    ) -> "VeilSession":
        """Reopen an existing persisted VeilSession. Raises KeysetNotFoundError if absent or expired."""
        if not callable(getattr(store, "_load_record", None)):
            raise TypeError("VeilSession.open requires a persistent KeysetStore")
        _validate_keyset_id(session_id)
        existing = store._load_record(session_id)  # type: ignore[attr-defined]
        if not existing.shared:
            raise ValueError(
                "This keyset ID belongs to an immutable single-shot keyset"
            )
        mode: Literal["key", "semantic"] = (
            "semantic" if existing.token_mode == "semantic" else "key"
        )
        profile = (
            TokenProfile.semantic(existing.token_prefix)
            if mode == "semantic"
            else TokenProfile.key()
        )
        return cls(
            store,
            session_id=session_id,
            token_mode=mode,
            token_profile=profile,
            policy=policy,
            dictionary=dictionary,
            detector=detector,
            allowlist=allowlist,
        )

    def _load_state_from_record(
        self,
        record: KeysetRecord,
        *,
        ttl: float | None,
        explicit_profile: TokenProfile | None,
        explicit_mode: Literal["key", "semantic"] | None,
    ) -> None:
        stored_mode: Literal["key", "semantic"] = (
            "semantic" if record.token_mode == "semantic" else "key"
        )
        stored_prefix = record.token_prefix
        if explicit_profile is not None:
            if explicit_profile.mode != stored_mode:
                raise ValueError("Existing session uses a different token_mode")
            if stored_mode == "semantic" and explicit_profile.prefix != stored_prefix:
                raise ValueError("Existing session uses a different semantic prefix")
        if explicit_mode is not None and explicit_mode != stored_mode:
            raise ValueError("Existing session uses a different token_mode")

        self._token_mode = stored_mode
        self._token_profile = (
            TokenProfile.semantic(stored_prefix)
            if stored_mode == "semantic"
            else TokenProfile.key()
        )
        self._expires_at = time() + ttl if ttl is not None else record.expires_at
        self._sync_from_entries(record.entries)
        if ttl is not None:
            self._persist_locked(expected_count=self._persisted_count)

    def _sync_from_entries(self, entries: tuple[KeysetEntry, ...]) -> None:
        self._entries = list(entries)
        self._persisted_count = len(self._entries)
        self._ordinals = {}
        self._typed_ordinals = {}
        for entry in self._entries:
            if entry.data_type == "text":
                self._ordinals[entry.original] = entry.ordinal
            else:
                self._typed_ordinals[(entry.data_type, entry.original)] = entry.ordinal

    def _require_live_locked(self) -> None:
        if _is_expired(self._expires_at):
            raise KeysetNotFoundError("This VeilSession has expired.")

    def _refresh_locked(self) -> None:
        self._require_live_locked()
        record = self._store._load_record(self._session_id)  # type: ignore[attr-defined]
        if not record.shared:
            raise ValueError("This keyset ID belongs to an immutable single-shot keyset")
        self._expires_at = record.expires_at
        self._sync_from_entries(record.entries)

    def _persist_locked(self, *, expected_count: int) -> None:
        self._require_live_locked()
        record = KeysetRecord(
            keyset_id=self._session_id,
            entries=tuple(self._entries),
            token_mode=self._token_mode,
            expires_at=self._expires_at,
            shared=True,
            token_prefix=self._token_profile.prefix,
        )
        self._store._upsert_record(record, expected_count=expected_count)  # type: ignore[attr-defined]
        self._persisted_count = len(self._entries)

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def keyset_id(self) -> str:
        return self._session_id

    @property
    def token_mode(self) -> Literal["key", "semantic"]:
        return self._token_mode

    @property
    def token_profile(self) -> TokenProfile:
        return self._token_profile

    @property
    def expires_at(self) -> float | None:
        return self._expires_at

    @property
    def entry_count(self) -> int:
        with self._lock:
            self._refresh_locked()
            return len(self._entries)

    def _bind_veiler(
        self,
        veiler: _Pseudonymizer,
        text: str,
        *,
        explicit_token_mode: bool = False,
        explicit_token_profile: TokenProfile | None = None,
    ) -> None:
        with self._lock:
            self._refresh_locked()
            if explicit_token_profile is not None:
                if explicit_token_profile.mode != self._token_mode or (
                    self._token_mode == "semantic"
                    and explicit_token_profile.prefix != self._token_profile.prefix
                ):
                    raise ValueError(
                        "Caller token_profile conflicts with VeilSession configuration"
                    )
            elif explicit_token_mode and veiler.token_mode != self._token_mode:
                raise ValueError(
                    "Caller token_mode conflicts with VeilSession configuration"
                )
            veiler.keyset_id = self._session_id
            veiler.prefix = _token_prefix(self._session_id)
            veiler.token_mode = self._token_mode
            veiler.token_profile = self._token_profile
            veiler.semantic_prefix = self._token_profile.prefix
            if veiler.policy is None and self._policy is not None:
                veiler.policy = self._policy
                veiler.numbers = _uses_numbers(veiler.numbers, veiler.policy)
            if veiler.dictionary is None and self._dictionary is not None:
                veiler.dictionary = self._dictionary
            if veiler.detector is None and self._detector is not None:
                veiler.detector = self._detector
            if veiler.allowlist is None and self._allowlist is not None:
                veiler.allowlist = self._allowlist
            veiler.entries = list(self._entries)
            veiler.ordinals = dict(self._ordinals)
            veiler._typed_ordinals = dict(self._typed_ordinals)
            veiler._initial_count = len(self._entries)

    def _commit_veiler(self, veiler: _Pseudonymizer) -> None:
        with self._lock:
            if len(veiler.entries) == veiler._initial_count:
                return
            self._refresh_locked()
            if len(self._entries) != veiler._initial_count:
                raise RuntimeError(
                    "Concurrent modification detected on VeilSession; retry the operation"
                )
            base_count = len(self._entries)
            new_entries = veiler.entries[veiler._initial_count :]
            self._entries.extend(new_entries)
            for entry in new_entries:
                if entry.data_type == "text":
                    self._ordinals[entry.original] = entry.ordinal
                else:
                    self._typed_ordinals[(entry.data_type, entry.original)] = (
                        entry.ordinal
                    )
            try:
                self._persist_locked(expected_count=base_count)
            except BaseException:
                # Roll back in-memory state if CAS failed in the store.
                del self._entries[base_count:]
                for entry in new_entries:
                    if entry.data_type == "text":
                        self._ordinals.pop(entry.original, None)
                    else:
                        self._typed_ordinals.pop((entry.data_type, entry.original), None)
                raise

    def _save(self, keyset_id: str, originals: tuple[str | KeysetEntry, ...]) -> None:
        raise TypeError("Pass VeilSession directly to veil() or document veil() calls")

    def _load(self, keyset_id: str) -> dict[str, str]:
        with self._lock:
            self._require_live_locked()
            return self._store._load(keyset_id)

    def _load_record(self, keyset_id: str) -> KeysetRecord:
        with self._lock:
            self._require_live_locked()
            return self._store._load_record(keyset_id)  # type: ignore[attr-defined]

    def veil(
        self,
        text: str,
        *,
        dictionary: DictionaryMatcher | None = None,
        nouns: bool = False,
        numbers: bool = False,
        policy: Policy | None = None,
        mode: MaskMode = "detect",
        detector: Detector | None = None,
        allowlist: Allowlist | None = None,
    ) -> VeiledText:
        """Veil text within this shared session, reusing tokens across calls."""
        return _veil_text(
            text,
            self,
            dictionary=self._dictionary if dictionary is None else dictionary,
            nouns=nouns,
            numbers=numbers,
            policy=self._policy if policy is None else policy,
            mode=mode,
            token_mode=self._token_mode,
            token_profile=self._token_profile,
            detector=self._detector if detector is None else detector,
            allowlist=self._allowlist if allowlist is None else allowlist,
        )

    def veil_values(
        self,
        values: Iterable[str],
        *,
        kind: str = "VALUE",
        shuffle: bool = False,
    ) -> dict[str, str]:
        """Assign or reuse tokens for a batch of distinct strings in one atomic write."""
        if isinstance(values, (str, bytes)):
            raise TypeError("values must be an iterable of nonempty strings")
        valid_kind = _validate_kind(kind, "kind")
        if type(shuffle) is not bool:
            raise TypeError("shuffle must be a boolean")

        distinct: list[str] = []
        seen: set[str] = set()
        for value in values:
            if not isinstance(value, str) or not value:
                raise ValueError("Batch values must be nonempty strings")
            if value not in seen:
                seen.add(value)
                distinct.append(value)
        if not distinct:
            return {}

        with self._lock:
            self._refresh_locked()
            base_count = len(self._entries)
            prefix = _token_prefix(self._session_id)
            sem_marker = (
                f"{self._token_profile.prefix}_{_semantic_scope(self._session_id)}_"
            )
            missing = [value for value in distinct if value not in self._ordinals]
            for value in missing:
                if prefix in value or (
                    self._token_mode == "semantic" and sem_marker in value
                ):
                    raise ValueError(
                        "An input value contains this session's token prefix"
                    )
            if shuffle and len(missing) > 1:
                _rng.shuffle(missing)
            if missing:
                added_entries: list[KeysetEntry] = []
                for value in missing:
                    ordinal = len(self._entries) + 1
                    token = (
                        _semantic_token(
                            self._session_id,
                            valid_kind,
                            ordinal,
                            prefix=self._token_profile.prefix,
                        )
                        if self._token_mode == "semantic"
                        else f"{prefix}{ordinal}]]"
                    )
                    entry = KeysetEntry(
                        ordinal=ordinal,
                        original=value,
                        kind=valid_kind,
                        data_type="text",
                        token=token,
                    )
                    self._entries.append(entry)
                    self._ordinals[value] = ordinal
                    added_entries.append(entry)
                try:
                    self._persist_locked(expected_count=base_count)
                except BaseException:
                    del self._entries[base_count:]
                    for entry in added_entries:
                        self._ordinals.pop(entry.original, None)
                    raise

            return {
                value: self._entries[self._ordinals[value] - 1].token
                or f"{prefix}{self._ordinals[value]}]]"
                for value in distinct
            }

    def unveil(self, text: str) -> str:
        """Restore tokens issued by this session."""
        return _unveil_text(
            text,
            self._session_id,
            self,
            token_mode=self._token_mode,
            token_profile=self._token_profile,
        )

    def unveil_with_spans(self, text: str) -> RestoredText:
        """Restore tokens issued by this session and report any unrestored tokens."""
        return _unveil_spans(
            text,
            self._session_id,
            self,
            token_mode=self._token_mode,
            token_profile=self._token_profile,
        )

    def delete(self) -> bool:
        """Remove this session's keyset from its backing store."""
        with self._lock:
            removed = bool(self._store.delete(self._session_id))  # type: ignore[attr-defined]
            self._entries.clear()
            self._ordinals.clear()
            self._typed_ordinals.clear()
            self._persisted_count = 0
            return removed

    def __repr__(self) -> str:
        return (
            f"VeilSession(session_id={self._session_id!r}, "
            f"token_mode={self._token_mode!r})"
        )
