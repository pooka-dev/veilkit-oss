"""Keep ciphertext in memory under an independently generated task key."""

import os
from weakref import WeakSet

from ._keyset_crypto import _KEY_SALT_BYTES, _KeysetCipher
from ._keyset_store import (
    _FILE_SNAPSHOT_DENIED,
    KeysetNotFoundError,
    _validate_keyset_id,
)
from ._tokens import (
    _image_pixel_value_prefix,
    _length_text_value_prefix,
    _stored_value_prefix,
    _xlsx_cell_value_prefix,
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

    def save(
        self, keyset_id: str, originals: tuple[str, ...], *, allow_file_snapshots: bool
    ) -> None:
        _validate_keyset_id(keyset_id)
        if not allow_file_snapshots:
            self._require_minimal_values(keyset_id, originals)
        if keyset_id in self._records:
            raise FileExistsError("The keyset already exists.")
        entries = tuple(enumerate(originals, start=1))
        self._records[keyset_id] = self._require_cipher().seal(keyset_id, entries)

    @staticmethod
    def _require_minimal_values(keyset_id: str, originals: tuple[str, ...]) -> None:
        reserved = _stored_value_prefix(keyset_id)
        allowed = (
            _xlsx_cell_value_prefix(keyset_id),
            _length_text_value_prefix(keyset_id),
            _image_pixel_value_prefix(keyset_id),
        )
        if any(
            isinstance(value, str)
            and str.startswith(value, reserved)
            and not str.startswith(value, allowed)
            for value in originals
        ):
            raise PermissionError(_FILE_SNAPSHOT_DENIED)

    def load(self, keyset_id: str) -> dict[str, str]:
        _validate_keyset_id(keyset_id)
        payload = self._records.get(keyset_id)
        if payload is None:
            raise KeysetNotFoundError("The requested keyset does not exist.")
        entries = self._require_cipher().open(keyset_id, payload)
        return {str(ordinal): original for ordinal, original in entries}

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
