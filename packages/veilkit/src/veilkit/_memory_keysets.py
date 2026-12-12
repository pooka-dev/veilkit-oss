"""Keep ciphertext in memory under an independently generated task key."""

import os
from weakref import WeakSet

from ._keyset_crypto import _KEY_SALT_BYTES, KeysetAuthenticationError, _KeysetCipher
from ._keyset_store import (
    _FILE_SNAPSHOT_DENIED,
    _SNAPSHOT_DATA_TYPES,
    KeysetEntry,
    KeysetNotFoundError,
    KeysetRecord,
    _coerce_entries,
    _is_expired,
    _record_from_entries,
    _validate_keyset_id,
)

_NAMESPACE = b"veilkit/local-task-keysets/v1"


class _MemoryKeysets:
    def __init__(self) -> None:
        self._cipher: _KeysetCipher | None = _KeysetCipher(
            os.urandom(32), os.urandom(_KEY_SALT_BYTES), namespace=_NAMESPACE
        )
        self._records: dict[str, bytes] = {}
        _LIVE_KEYSETS.add(self)

    def _require_cipher(self) -> _KeysetCipher:
        if self._cipher is None:
            raise RuntimeError("This task key has been released.")
        return self._cipher

    def save_record(
        self, record: KeysetRecord, *, allow_file_snapshots: bool
    ) -> None:
        _validate_keyset_id(record.keyset_id)
        if not allow_file_snapshots:
            self._require_minimal_entries(record.entries)
        if record.keyset_id in self._records:
            raise FileExistsError("The keyset already exists.")
        self._records[record.keyset_id] = self._require_cipher().seal_record(record)

    def save(
        self,
        keyset_id: str,
        originals: tuple[str | KeysetEntry, ...],
        *,
        allow_file_snapshots: bool,
    ) -> None:
        _validate_keyset_id(keyset_id)
        try:
            entries = _coerce_entries(originals)
        except ValueError as error:
            raise KeysetAuthenticationError(str(error)) from None
        self.save_record(
            _record_from_entries(keyset_id, entries),
            allow_file_snapshots=allow_file_snapshots,
        )

    @staticmethod
    def _require_minimal_entries(entries: tuple[KeysetEntry, ...]) -> None:
        if any(entry.data_type in _SNAPSHOT_DATA_TYPES for entry in entries):
            raise PermissionError(_FILE_SNAPSHOT_DENIED)

    def load_record(self, keyset_id: str) -> KeysetRecord:
        _validate_keyset_id(keyset_id)
        payload = self._records.get(keyset_id)
        if payload is None:
            raise KeysetNotFoundError("The requested keyset does not exist.")
        record = self._require_cipher().open_record(keyset_id, payload)
        if _is_expired(record.expires_at):
            raise KeysetNotFoundError("The requested keyset has expired.")
        return record

    def load(self, keyset_id: str) -> dict[str, str]:
        record = self.load_record(keyset_id)
        return {str(entry.ordinal): entry.original for entry in record.entries}

    def destroy(self) -> None:
        if self._cipher is not None:
            self._cipher._destroy()
            self._cipher = None
        self._records.clear()


_LIVE_KEYSETS: WeakSet[_MemoryKeysets] = WeakSet()


def _drop_inherited_keys() -> None:
    # Child processes cannot rely on locks held by threads that no longer exist.
    for keysets in tuple(_LIVE_KEYSETS):
        keysets.destroy()
    _LIVE_KEYSETS.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_drop_inherited_keys)
