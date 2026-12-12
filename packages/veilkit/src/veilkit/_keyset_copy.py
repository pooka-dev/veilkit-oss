"""Copy clean 0.4 keysets between opened stores without changing their tokens."""

from __future__ import annotations

import os
from contextlib import closing
from time import time

from ._keyset_store import _is_expired
from ._rocks_store import RocksDBKeysetStore
from ._store import SQLiteKeysetStore

_UNSUPPORTED = "copy_keysets supports SQLiteKeysetStore and RocksDBKeysetStore only."


def _is_encrypted(store: SQLiteKeysetStore | RocksDBKeysetStore) -> bool:
    return isinstance(store, RocksDBKeysetStore) or store._cipher is not None


def _is_same_store(
    source: SQLiteKeysetStore | RocksDBKeysetStore,
    destination: SQLiteKeysetStore | RocksDBKeysetStore,
) -> bool:
    if source is destination:
        return True
    try:
        return os.path.samefile(source._path, destination._path)
    except OSError:
        return source._path == destination._path


def copy_keysets(
    source: SQLiteKeysetStore | RocksDBKeysetStore,
    destination: SQLiteKeysetStore | RocksDBKeysetStore,
    *,
    allow_plaintext: bool = False,
) -> int:
    """Copy every unexpired keyset into an empty store and return how many were copied.

    Records keep their keyset IDs, entries, tokens, transforms and expiry, so
    issued tokens restore from the destination. The destination is written in
    one transaction or batch: if anything fails, it stays empty. Copying an
    encrypted store into a plaintext one requires ``allow_plaintext=True``.
    """
    for store in (source, destination):
        if not isinstance(store, (SQLiteKeysetStore, RocksDBKeysetStore)):
            raise TypeError(_UNSUPPORTED)
    if type(allow_plaintext) is not bool:
        raise TypeError("allow_plaintext must be a bool.")
    if _is_same_store(source, destination):
        raise ValueError("The source and destination must be different keyset stores.")
    if _is_encrypted(source) and not _is_encrypted(destination) and not allow_plaintext:
        raise ValueError(
            "Copying encrypted keysets into a plaintext store requires allow_plaintext=True."
        )
    now = time()
    with closing(source._iter_records()) as records:
        # Expired keysets cannot be loaded, so they are not carried over.
        return destination._import_records(
            record for record in records if not _is_expired(record.expires_at, now)
        )
