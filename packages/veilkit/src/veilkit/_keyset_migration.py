"""Copy and verify keysets without writing plaintext to the destination."""

import errno
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from itertools import groupby, zip_longest
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from ._keyset_crypto import _KeysetCipher, validate_key
from ._keyset_store import _KEYSET_ID, _database_path, _require_encrypted_path
from ._rocks_store import RocksDBKeysetStore
from ._store import (
    _ENCRYPTED_VERSION,
    _INSERT_ENCRYPTED,
    _PLAINTEXT_VERSION,
    SQLiteKeysetStore,
    _connect,
    _encryption_metadata,
    _find_sidecar,
    _open_cipher,
    _read_schema_version,
    _require_version,
)


def _iter_keysets(
    connection: sqlite3.Connection, cipher: _KeysetCipher | None
) -> Iterator[tuple[str, tuple[tuple[int, str], ...]]]:
    if cipher is not None:
        for keyset_id, payload in connection.execute(
            "SELECT id, payload FROM keysets ORDER BY id"
        ):
            _validate_migration_id(keyset_id)
            yield keyset_id, cipher.open(keyset_id, payload)
        return

    rows = connection.execute(
        """
        SELECT keysets.id, keyset_entries.ordinal, keyset_entries.original
        FROM keysets
        LEFT JOIN keyset_entries ON keyset_id = keysets.id
        ORDER BY keysets.id, keyset_entries.ordinal
        """
    )
    for keyset_id, entries in groupby(rows, key=itemgetter(0)):
        _validate_migration_id(keyset_id)
        yield (
            keyset_id,
            tuple(
                (ordinal, original)
                for _, ordinal, original in entries
                if ordinal is not None
            ),
        )


def _validate_migration_id(keyset_id: str) -> None:
    if not isinstance(keyset_id, str) or _KEYSET_ID.fullmatch(keyset_id) is None:
        raise ValueError("Migration found an invalid keyset identifier.")


def _require_unused_destination(destination: Path) -> None:
    if os.path.lexists(destination):
        raise FileExistsError(
            errno.EEXIST, "Migration destination already exists.", destination
        )
    sidecar = _find_sidecar(destination)
    if sidecar is not None:
        raise FileExistsError(
            errno.EEXIST, "Migration destination has a SQLite sidecar.", sidecar
        )


def _publish_database(staged: Path, destination: Path) -> None:
    if os.name != "posix":
        os.link(staged, destination)
        return

    directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.link(staged, destination)
        os.fsync(directory)
    finally:
        os.close(directory)


def _copy_to_rocksdb(
    source_db: sqlite3.Connection,
    source_cipher: _KeysetCipher | None,
    destination: Path,
    key: bytes,
) -> int:
    with RocksDBKeysetStore._open_destination(destination, key) as target:
        count = 0
        for keyset_id, entries in _iter_keysets(source_db, source_cipher):
            target._save_entries(keyset_id, entries)
            count += 1

        for keyset_id, entries in _iter_keysets(source_db, source_cipher):
            expected = {str(ordinal): original for ordinal, original in entries}
            if target._load(keyset_id) != expected:
                raise ValueError("Encrypted keyset migration verification failed.")

        # The authentication header makes the destination usable.
        target._publish_migration()
    return count


def migrate_keyset_store(
    source_path: str | os.PathLike[str],
    destination_path: str | os.PathLike[str],
    *,
    key: bytes,
    source_key: bytes | None = None,
    backend: Literal["sqlite", "rocksdb"] = "sqlite",
) -> int:
    """Copy a SQLite snapshot to a new encrypted store and preserve token identities."""
    if backend not in ("sqlite", "rocksdb"):
        raise ValueError("Expected a migration backend of 'sqlite' or 'rocksdb'.")
    validate_key(key)
    if source_key is not None:
        validate_key(source_key)
    source = _database_path(source_path).resolve()
    if not source.exists():
        raise FileNotFoundError(
            errno.ENOENT, "Migration source does not exist.", source
        )
    destination = _database_path(destination_path)
    destination = destination.parent.resolve() / destination.name
    _require_encrypted_path(destination)
    if backend == "sqlite":
        _require_unused_destination(destination)
    elif os.path.lexists(destination):
        raise FileExistsError(
            errno.EEXIST, "Migration destination already exists.", destination
        )

    with closing(_connect(source.as_uri() + "?mode=ro")) as source_db:
        # Keep SQLite sort buffers containing legacy originals off disk.
        source_db.execute("PRAGMA temp_store = MEMORY")
        source_db.execute("BEGIN")
        source_version = (
            _ENCRYPTED_VERSION if source_key is not None else _PLAINTEXT_VERSION
        )
        _require_version(_read_schema_version(source_db), source_version)
        source_cipher = None
        if source_key is not None:
            source_cipher = _open_cipher(source_key, _encryption_metadata(source_db))
        elif source_db.execute("PRAGMA foreign_key_check(keyset_entries)").fetchone():
            raise ValueError("Migration source contains orphaned keyset entries.")

        if backend == "rocksdb":
            return _copy_to_rocksdb(source_db, source_cipher, destination, key)
        return _copy_to_sqlite(source_db, source_cipher, destination, key)


def _copy_to_sqlite(
    source_db: sqlite3.Connection,
    source_cipher: _KeysetCipher | None,
    destination: Path,
    key: bytes,
) -> int:
    with TemporaryDirectory(prefix=".veilkit-", dir=destination.parent) as staging:
        staged_path = Path(staging) / "keysets.sqlite3"
        target = SQLiteKeysetStore(staged_path, key=key)
        with closing(target._connect()) as target_db:
            target_db.execute("PRAGMA journal_mode = DELETE")
            target_db.execute("PRAGMA synchronous = FULL")
            target_db.execute("BEGIN IMMEDIATE")
            target_cipher = _open_cipher(key, _encryption_metadata(target_db))
            count = 0
            for keyset_id, entries in _iter_keysets(source_db, source_cipher):
                payload = target_cipher.seal(keyset_id, entries)
                target_db.execute(_INSERT_ENCRYPTED, (keyset_id, payload))
                count += 1
            target_db.execute("COMMIT")

        with closing(_connect(staged_path.as_uri() + "?mode=ro")) as target_db:
            target_db.execute("BEGIN")
            _require_version(_read_schema_version(target_db), _ENCRYPTED_VERSION)
            verified_cipher = _open_cipher(key, _encryption_metadata(target_db))
            for expected, copied in zip_longest(
                _iter_keysets(source_db, source_cipher),
                _iter_keysets(target_db, verified_cipher),
            ):
                if expected != copied:
                    raise ValueError("Encrypted keyset migration verification failed.")

        _require_unused_destination(destination)
        _publish_database(staged_path, destination)
    return count
