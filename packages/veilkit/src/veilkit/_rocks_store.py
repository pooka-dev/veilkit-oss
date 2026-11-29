"""Encrypted immutable keysets in a synchronous embedded key-value store."""

from __future__ import annotations

import json
import os
from contextlib import closing
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from threading import Lock
from typing import TYPE_CHECKING, Self

from ._keyset_crypto import (
    _AUTHENTICATION_FAILED,
    _KEY_SALT_BYTES,
    _SURROGATE,
    KeysetAuthenticationError,
    _KeysetCipher,
    _validated_entries,
    validate_key,
)
from ._keyset_store import (
    _KEYSET_ID,
    KeysetNotFoundError,
    _database_path,
    _require_encrypted_path,
)
from ._tokens import _persistent_keyset_values

if TYPE_CHECKING:
    from rocksdict import Rdict

_NAMESPACE = b"veilkit/rocksdb-keysets/v1"
_HEADER = _NAMESPACE + b"/metadata"
_UNSUPPORTED = "This is not a complete Veilkit RocksDB keyset store."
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

    def seal_originals(self, keyset_id: str, originals: tuple[str, ...]) -> bytes:
        if any(type(value) is not str for value in originals):
            raise ValueError("Keyset values must be valid UTF-8 text.")
        try:
            data = json.dumps(originals, ensure_ascii=False, separators=(",", ":"))
            encoded = data.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("Keyset values must be valid UTF-8 text.") from None
        return self._encrypt(encoded, self._keyset_aad(keyset_id))

    def open_mapping(self, keyset_id: str, payload: bytes) -> dict[str, str]:
        plaintext = self._decrypt(payload, self._keyset_aad(keyset_id))
        try:
            data = json.loads(plaintext.decode("utf-8"))
        except (ValueError, RecursionError):
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED) from None
        if not isinstance(data, list):
            raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
        if data and isinstance(data[0], list):
            # Migrated keysets can have gaps in their ordinals.
            entries = _validated_entries(data)
        else:
            if any(type(value) is not str or _SURROGATE.search(value) for value in data):
                raise KeysetAuthenticationError(_AUTHENTICATION_FAILED)
            entries = enumerate(data, start=1)
        return {str(ordinal): original for ordinal, original in entries}


def _record_key(keyset_id: str) -> bytes:
    if not isinstance(keyset_id, str) or _KEYSET_ID.fullmatch(keyset_id) is None:
        raise ValueError(
            "keyset_id must be a 32-character lowercase hexadecimal string"
        )
    return bytes.fromhex(keyset_id)


class RocksDBKeysetStore:
    """Keep a local encrypted store open for one application's reads and writes."""

    def __init__(self, path: str | os.PathLike[str], *, key: bytes) -> None:
        self._open(_database_path(path).resolve(), key, migrating=False)

    @classmethod
    def _open_destination(cls, path: Path, key: bytes) -> Self:
        store = cls.__new__(cls)
        store._open(path, key, migrating=True)
        return store

    def _open(self, path: Path, key: bytes, *, migrating: bool) -> None:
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

        path.mkdir(mode=0o700, exist_ok=not migrating)
        new = not (path / "CURRENT").is_file()
        if migrating and not new:
            raise FileExistsError("Migration destination already exists.")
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
                if not migrating:
                    database.put(_HEADER, salt + cipher.new_key_check())
                _sync_directory(path.parent)
        except BaseException:
            database.close()
            raise

        self._cipher = cipher
        self._salt = salt
        self._path = path
        self._owner_pid = os.getpid()
        self._lock = Lock()
        self._database: Rdict | None = database

    def _publish_migration(self) -> None:
        with self._lock:
            self._require_open().put(_HEADER, self._salt + self._cipher.new_key_check())

    def _check_process(self) -> None:
        if os.getpid() != self._owner_pid:
            raise RuntimeError("Close RocksDB stores before forking or use spawn.")

    def _require_open(self) -> Rdict:
        database = self._database
        if database is None:
            raise ValueError("This RocksDB keyset store is closed.")
        return database

    def _put(self, record: bytes, payload: bytes) -> None:
        with self._lock:
            database = self._require_open()
            if database.get(record) is not None:
                raise FileExistsError("The keyset already exists.")
            database.put(record, payload)

    def _save(self, keyset_id: str, originals: tuple[str, ...]) -> None:
        self._check_process()
        record = _record_key(keyset_id)
        originals = _persistent_keyset_values(keyset_id, originals)
        self._put(record, self._cipher.seal_originals(keyset_id, originals))

    def _save_entries(
        self, keyset_id: str, entries: tuple[tuple[int, str], ...]
    ) -> None:
        self._check_process()
        self._put(_record_key(keyset_id), self._cipher.seal(keyset_id, entries))

    def _load(self, keyset_id: str) -> dict[str, str]:
        record = _record_key(keyset_id)
        self._check_process()
        with self._lock:
            payload = self._require_open().get(record)
        if payload is None:
            raise KeysetNotFoundError("The requested keyset does not exist.")
        return self._cipher.open_mapping(keyset_id, payload)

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
