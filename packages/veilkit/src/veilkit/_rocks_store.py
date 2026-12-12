"""Encrypted keysets in a synchronous embedded RocksDB key-value store."""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from threading import Lock
from time import time
from typing import TYPE_CHECKING, Self

from ._keyset_crypto import (
    _KEY_SALT_BYTES,
    KeysetAuthenticationError,
    _KeysetCipher,
    validate_key,
)
from ._keyset_store import (
    _DESTINATION_NOT_EMPTY,
    _KEYSET_ID,
    KeysetEntry,
    KeysetNotFoundError,
    KeysetRecord,
    _coerce_entries,
    _copy_source_failed,
    _database_path,
    _is_expired,
    _record_from_entries,
    _require_encrypted_path,
    _validate_expires_at,
    _validate_record,
)

if TYPE_CHECKING:
    from rocksdict import Rdict

_NAMESPACE = b"veilkit/rocksdb-keysets/v1"
# veilkit 0.3 and earlier wrote the metadata under the legacy header key.
_LEGACY_HEADER = _NAMESPACE + b"/metadata"
_HEADER = _NAMESPACE + b"/metadata/v2"
_UNSUPPORTED = "This is not a complete Veilkit RocksDB keyset store."
_LEGACY_STORE = (
    "This keyset store was written by veilkit 0.3 or earlier, "
    "which veilkit 0.4 cannot read."
)
_INFO_LOG_SIZE_BYTES = 2 * 1024 * 1024
_INFO_LOG_FILE_COUNT = 4
_PERIODIC_COMPACTION_SECONDS = 30 * 24 * 60 * 60


def _sync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class _RocksCipher(_KeysetCipher):
    def __init__(self, key: bytes, salt: bytes) -> None:
        super().__init__(key, salt, namespace=_NAMESPACE)


def _record_key(keyset_id: str) -> bytes:
    if not isinstance(keyset_id, str) or _KEYSET_ID.fullmatch(keyset_id) is None:
        raise ValueError(
            "keyset_id must be a 32-character lowercase hexadecimal string"
        )
    return bytes.fromhex(keyset_id)


class RocksDBKeysetStore:
    """Keep a local encrypted store open for one application's reads and writes."""

    def __init__(self, path: str | os.PathLike[str], *, key: bytes) -> None:
        self._open(_database_path(path).resolve(), key)

    def _open(self, path: Path, key: bytes) -> None:
        validate_key(key)
        _require_encrypted_path(path)
        try:
            from rocksdict import (
                AccessType,
                DBCompressionType,
                DBRecoveryMode,
                Options,
                Rdict,
                WriteOptions,
            )
        except ImportError:
            raise ImportError(
                "RocksDB keyset storage requires veilkit[rocksdb]."
            ) from None

        path.mkdir(mode=0o700, exist_ok=True)
        new = not (path / "CURRENT").is_file()
        if new and any(path.iterdir()):
            raise ValueError(_UNSUPPORTED)
        options = Options(raw_mode=True)
        options.create_if_missing(new)
        options.set_use_fsync(True)
        options.set_compression_type(DBCompressionType.none())
        options.set_max_log_file_size(_INFO_LOG_SIZE_BYTES)
        options.set_keep_log_file_num(_INFO_LOG_FILE_COUNT)
        options.set_wal_recovery_mode(DBRecoveryMode.tolerate_corrupted_tail_records())
        metadata = None
        if not new:
            # Opening for writes can rotate WAL or manifests, even if auth fails.
            with closing(
                Rdict(str(path), options, access_type=AccessType.read_only())
            ) as reader:
                metadata = reader.get(_HEADER)
                legacy = metadata is None and reader.get(_LEGACY_HEADER) is not None
            if legacy:
                raise ValueError(_LEGACY_STORE)
            if metadata is None:
                raise ValueError(_UNSUPPORTED)
            salt = metadata[:_KEY_SALT_BYTES]
            cipher = _RocksCipher(key, salt)
            cipher.verify_key_check(metadata[_KEY_SALT_BYTES:])

        writes = WriteOptions()
        writes.sync = True
        writes.disable_wal = False
        database = Rdict(str(path), options)
        try:
            database.set_write_options(writes)
            if database.get(_HEADER) != metadata:
                raise KeysetAuthenticationError(
                    "Encrypted keyset metadata has changed."
                )
            database.set_options(
                {"periodic_compaction_seconds": str(_PERIODIC_COMPACTION_SECONDS)}
            )
            if new:
                if next(iter(database.keys()), None) is not None:
                    raise ValueError(_UNSUPPORTED)
                salt = os.urandom(_KEY_SALT_BYTES)
                cipher = _RocksCipher(key, salt)
                database.put(_HEADER, salt + cipher.new_key_check())
                _sync_directory(path.parent)
        except BaseException:
            database.close()
            raise

        self._cipher = cipher
        self._path = path
        self._owner_pid = os.getpid()
        self._lock = Lock()
        self._database: Rdict | None = database

    def _check_process(self) -> None:
        if os.getpid() != self._owner_pid:
            raise RuntimeError("Close RocksDB stores before forking or use spawn.")

    def _require_open(self) -> Rdict:
        database = self._database
        if database is None:
            raise ValueError("This RocksDB keyset store is closed.")
        return database

    def _put(self, record_key: bytes, payload: bytes) -> None:
        with self._lock:
            database = self._require_open()
            if database.get(record_key) is not None:
                raise FileExistsError("The keyset already exists.")
            database.put(record_key, payload)

    def _save_record(self, record: KeysetRecord) -> None:
        self._check_process()
        valid = _validate_record(record)
        key = _record_key(valid.keyset_id)
        self._put(key, self._cipher.seal_record(valid))

    @staticmethod
    def _require_empty(database: Rdict) -> None:
        for raw_key in database.keys():
            if raw_key != _HEADER:
                raise ValueError(_DESTINATION_NOT_EMPTY)

    def _import_records(self, records: Iterable[KeysetRecord]) -> int:
        """Write records into this empty store as one atomic batch."""
        from rocksdict import WriteBatch, WriteOptions

        self._check_process()
        with self._lock:
            self._require_empty(self._require_open())
        # Build the batch without the lock so a RocksDB source can take its own.
        batch = WriteBatch(raw_mode=True)
        keys: set[bytes] = set()
        for record in records:
            valid = _validate_record(record)
            key = _record_key(valid.keyset_id)
            if key in keys:
                raise ValueError("The source contains a duplicate keyset.")
            keys.add(key)
            batch.put(key, self._cipher.seal_record(valid))
        writes = WriteOptions()
        writes.sync = True
        writes.disable_wal = False
        with self._lock:
            database = self._require_open()
            self._require_empty(database)
            if keys:
                database.write(batch, writes)
        return len(keys)

    def _iter_records(self) -> Iterator[KeysetRecord]:
        """Yield every record, expired ones included, from one locked read."""
        self._check_process()
        with self._lock:
            payloads = [
                (raw_key, payload)
                for raw_key, payload in self._require_open().items()
                if raw_key != _HEADER and len(raw_key) == 16
            ]
        for raw_key, payload in payloads:
            keyset_id = raw_key.hex()
            try:
                record = self._cipher.open_record(keyset_id, payload)
            except KeysetAuthenticationError:
                raise KeysetAuthenticationError(_copy_source_failed(keyset_id)) from None
            yield record

    def _upsert_record(
        self, record: KeysetRecord, *, expected_count: int | None = None
    ) -> None:
        self._check_process()
        valid = _validate_record(record)
        if not valid.shared:
            raise ValueError("Only shared session records can be updated.")
        key = _record_key(valid.keyset_id)
        with self._lock:
            database = self._require_open()
            existing = database.get(key)
            if existing is not None:
                prior = self._cipher.open_record(valid.keyset_id, existing)
                if not prior.shared:
                    raise FileExistsError("Cannot overwrite an immutable keyset.")
                if _is_expired(prior.expires_at):
                    raise KeysetNotFoundError(
                        "The requested keyset has expired and cannot be reused."
                    )
                if expected_count is not None and len(prior.entries) != expected_count:
                    raise RuntimeError(
                        "Concurrent modification detected on VeilSession; retry the operation"
                    )
            elif expected_count not in (None, 0):
                raise KeysetNotFoundError("The requested keyset does not exist.")
            database.put(key, self._cipher.seal_record(valid))

    def _load_record(self, keyset_id: str, *, now: float | None = None) -> KeysetRecord:
        key = _record_key(keyset_id)
        self._check_process()
        with self._lock:
            payload = self._require_open().get(key)
        if payload is None:
            raise KeysetNotFoundError("The requested keyset does not exist.")
        record = self._cipher.open_record(keyset_id, payload)
        if _is_expired(record.expires_at, now):
            raise KeysetNotFoundError("The requested keyset has expired.")
        return record

    def _save(
        self, keyset_id: str, originals: tuple[str | KeysetEntry, ...]
    ) -> None:
        self._check_process()
        entries = _coerce_entries(originals)
        self._save_record(_record_from_entries(keyset_id, entries))

    def _load(self, keyset_id: str) -> dict[str, str]:
        record = self._load_record(keyset_id)
        return {str(entry.ordinal): entry.original for entry in record.entries}

    def exists(self, keyset_id: str) -> bool:
        """Return True if the keyset exists and has not expired."""
        try:
            self._load_record(keyset_id)
        except KeysetNotFoundError:
            return False
        return True

    def delete(self, keyset_id: str) -> bool:
        """Delete a keyset from the store. Return True if one was removed."""
        key = _record_key(keyset_id)
        self._check_process()
        with self._lock:
            database = self._require_open()
            if database.get(key) is None:
                return False
            database.delete(key)
            return True

    def purge_expired(self, now: float | None = None) -> int:
        """Delete expired keysets and return the number removed."""
        validated_now = _validate_expires_at(now)
        cutoff = time() if validated_now is None else validated_now
        self._check_process()
        with self._lock:
            database = self._require_open()
            expired_keys: list[bytes] = []
            for raw_key, payload in database.items():
                if raw_key == _HEADER or len(raw_key) != 16:
                    continue
                keyset_id = raw_key.hex()
                record = self._cipher.open_record(keyset_id, payload)
                if _is_expired(record.expires_at, cutoff):
                    expired_keys.append(raw_key)
            for raw_key in expired_keys:
                database.delete(raw_key)
            return len(expired_keys)

    def __enter__(self) -> Self:
        self._check_process()
        with self._lock:
            self._require_open()
        return self

    def __exit__(self, *_exception: object) -> None:
        self.close()

    def create_checkpoint(self, backup_directory: str | os.PathLike[str]) -> Path:
        """Create a point-in-time encrypted copy under an existing backup directory."""
        self._check_process()
        from rocksdict import Checkpoint

        root = _database_path(backup_directory).resolve(strict=True)
        with self._lock:
            database = self._require_open()
            live_directory = self._path.stat()
            # Match directory identity across path aliases.
            if any(
                os.path.samestat(live_directory, parent.stat())
                for parent in (root, *root.parents)
            ):
                raise ValueError("Keep RocksDB checkpoints outside the live database.")
            workspace = Path(mkdtemp(prefix="veilkit-keysets-", dir=root))
            checkpoint = workspace / "db"
            try:
                Checkpoint(database).create_checkpoint(str(checkpoint))
                _sync_directory(workspace)
                _sync_directory(root)
            except BaseException:
                rmtree(workspace, ignore_errors=True)
                raise
        return checkpoint

    def close(self) -> None:
        """Release the database and its process lock. Closing twice is safe."""
        self._check_process()
        with self._lock:
            if self._database is not None:
                database = self._database
                self._database = None
                database.close()
