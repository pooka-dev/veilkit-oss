import json
import os
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from time import time

from ._keyset_crypto import (
    _KEY_SALT_BYTES,
    KeysetAuthenticationError,
    _KeysetCipher,
    validate_key,
)
from ._keyset_store import (
    _DESTINATION_NOT_EMPTY,
    _SQLITE_SIDECAR_SUFFIXES,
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
    _validate_keyset_id,
    _validate_record,
)

_APPLICATION_ID = 0x564B4954
# Versions 1 and 2 are the plaintext and encrypted formats of veilkit 0.3 and earlier.
_LEGACY_VERSIONS = (1, 2)
_PLAINTEXT_VERSION = 3
_ENCRYPTED_VERSION = 4
_UNSUPPORTED_STORE = "The SQLite file is not a supported veilkit keyset store."
_LEGACY_STORE = (
    "This keyset store was written by veilkit 0.3 or earlier, "
    "which veilkit 0.4 cannot read."
)
_INSERT_ENCRYPTED = "INSERT INTO keysets (id, payload, expires_at) VALUES (?, ?, ?)"
_UPDATE_ENCRYPTED = "UPDATE keysets SET payload = ?, expires_at = ? WHERE id = ?"


def _find_sidecar(path: Path) -> Path | None:
    for suffix in _SQLITE_SIDECAR_SUFFIXES:
        sidecar = path.with_name(path.name + suffix)
        if os.path.lexists(sidecar):
            return sidecar
    return None


def _check_new_encrypted_path(path: Path) -> None:
    _require_encrypted_path(path)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        size = 0
    if size == 0 and _find_sidecar(path) is not None:
        raise ValueError(
            "Cannot initialize an encrypted store with existing SQLite sidecars."
        )


def _connect(uri: str) -> sqlite3.Connection:
    # Closing rolls back unfinished explicit transactions.
    if sys.version_info >= (3, 12):
        return sqlite3.connect(uri, uri=True, autocommit=True)
    return sqlite3.connect(uri, uri=True, isolation_level=None)


def _read_schema_version(connection: sqlite3.Connection) -> tuple[int, int]:
    application_id = connection.execute("PRAGMA application_id").fetchone()[0]
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    return application_id, version


def _require_version(actual: tuple[int, int], expected_version: int) -> None:
    if actual == (_APPLICATION_ID, expected_version):
        return
    if actual == (_APPLICATION_ID, _ENCRYPTED_VERSION):
        raise ValueError("This keyset store requires its encryption key.")
    if actual == (_APPLICATION_ID, _PLAINTEXT_VERSION):
        raise ValueError("This store is plaintext. Open it with plaintext=True.")
    if actual[0] == _APPLICATION_ID and actual[1] in _LEGACY_VERSIONS:
        raise ValueError(_LEGACY_STORE)
    raise ValueError(_UNSUPPORTED_STORE)


def _encryption_metadata(connection: sqlite3.Connection) -> tuple[bytes, bytes]:
    row = connection.execute(
        "SELECT salt, key_check FROM keyset_encryption WHERE singleton = 1"
    ).fetchone()
    if row is None:
        raise KeysetAuthenticationError("Encrypted keyset metadata is missing.")
    return row


def _open_cipher(key: bytes, metadata: tuple[bytes, bytes]) -> _KeysetCipher:
    salt, key_check = metadata
    cipher = _KeysetCipher(key, salt)
    cipher.verify_key_check(key_check)
    return cipher


class SQLiteKeysetStore:
    """Persist keysets with AES-256-GCM, or opt in to plaintext explicitly."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        key: bytes | None = None,
        plaintext: bool = False,
    ) -> None:
        if type(plaintext) is not bool:
            raise TypeError("plaintext must be a bool.")
        if plaintext:
            if key is not None:
                raise ValueError("Cannot supply an encryption key with plaintext=True.")
        elif key is None:
            raise ValueError(
                "A 32-byte encryption key is required. "
                "Pass plaintext=True to use plaintext SQLite keysets."
            )
        else:
            validate_key(key)

        database_path = _database_path(path).resolve()
        if key is not None:
            _check_new_encrypted_path(database_path)
        self._path = database_path
        self._version = _PLAINTEXT_VERSION if plaintext else _ENCRYPTED_VERSION
        self._cipher: _KeysetCipher | None = None
        self._metadata: tuple[bytes, bytes] | None = None

        try:
            descriptor = os.open(
                database_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
        except FileExistsError:
            pass
        except OSError as error:
            raise OSError(
                error.errno, "Could not create the SQLite keyset store."
            ) from None
        else:
            os.close(descriptor)

        self._database_uri = database_path.as_uri() + "?mode=rw"
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            schema_version = _read_schema_version(connection)
            if schema_version == (0, 0):
                if connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise ValueError(_UNSUPPORTED_STORE)
                if key is None:
                    self._initialize_plaintext(connection)
                else:
                    if database_path.stat().st_size != 0:
                        raise ValueError(
                            "A new encrypted store requires an empty file."
                        )
                    self._initialize_encrypted(connection, key)
                connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                connection.execute(f"PRAGMA user_version = {self._version}")
            else:
                _require_version(schema_version, self._version)
                if key is not None:
                    self._metadata = _encryption_metadata(connection)
                    self._cipher = _open_cipher(key, self._metadata)
            connection.execute("COMMIT")

    @staticmethod
    def _initialize_plaintext(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE keysets (
                id TEXT PRIMARY KEY NOT NULL,
                token_mode TEXT NOT NULL DEFAULT 'key',
                token_prefix TEXT NOT NULL DEFAULT 'VK',
                shared INTEGER NOT NULL DEFAULT 0 CHECK (shared IN (0, 1)),
                expires_at REAL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE keyset_entries (
                keyset_id TEXT NOT NULL REFERENCES keysets(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
                original TEXT NOT NULL,
                kind TEXT,
                data_type TEXT NOT NULL DEFAULT 'text',
                token TEXT,
                transform TEXT,
                PRIMARY KEY (keyset_id, ordinal)
            )
            """
        )

    def _initialize_encrypted(self, connection: sqlite3.Connection, key: bytes) -> None:
        salt = os.urandom(_KEY_SALT_BYTES)
        self._cipher = _KeysetCipher(key, salt)
        self._metadata = (salt, self._cipher.new_key_check())
        connection.execute(
            """
            CREATE TABLE keyset_encryption (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                salt BLOB NOT NULL,
                key_check BLOB NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO keyset_encryption (singleton, salt, key_check) VALUES (1, ?, ?)",
            self._metadata,
        )
        connection.execute(
            """
            CREATE TABLE keysets (
                id TEXT PRIMARY KEY NOT NULL,
                payload BLOB NOT NULL CHECK (typeof(payload) = 'blob'),
                expires_at REAL
            )
            """
        )

    def _connect(self) -> sqlite3.Connection:
        return _connect(self._database_uri)

    def _require_current_schema(self, connection: sqlite3.Connection) -> None:
        _require_version(_read_schema_version(connection), self._version)
        if (
            self._metadata is not None
            and _encryption_metadata(connection) != self._metadata
        ):
            raise KeysetAuthenticationError("Encrypted keyset metadata has changed.")

    def _write_plaintext_entries(
        self, connection: sqlite3.Connection, record: KeysetRecord
    ) -> None:
        connection.executemany(
            """
            INSERT INTO keyset_entries (
                keyset_id, ordinal, original, kind, data_type, token, transform
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    record.keyset_id,
                    entry.ordinal,
                    entry.original,
                    entry.kind,
                    entry.data_type,
                    entry.token,
                    (
                        json.dumps(
                            entry.transform,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            allow_nan=False,
                        )
                        if entry.transform is not None
                        else None
                    ),
                )
                for entry in record.entries
            ),
        )

    def _insert_record(
        self, connection: sqlite3.Connection, record: KeysetRecord
    ) -> None:
        if self._cipher is not None:
            payload = self._cipher.seal_record(record)
            connection.execute(
                _INSERT_ENCRYPTED, (record.keyset_id, payload, record.expires_at)
            )
            return
        connection.execute(
            """
            INSERT INTO keysets (id, token_mode, token_prefix, shared, expires_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record.keyset_id,
                record.token_mode,
                record.token_prefix,
                1 if record.shared else 0,
                record.expires_at,
            ),
        )
        self._write_plaintext_entries(connection, record)

    @staticmethod
    def _read_plaintext_entries(
        connection: sqlite3.Connection, keyset_id: str
    ) -> tuple[KeysetEntry, ...]:
        rows = connection.execute(
            """
            SELECT ordinal, original, kind, data_type, token, transform
            FROM keyset_entries
            WHERE keyset_id = ?
            ORDER BY ordinal ASC
            """,
            (keyset_id,),
        ).fetchall()
        return tuple(
            KeysetEntry(
                ordinal=ordinal,
                original=original,
                kind=kind,
                data_type=data_type,
                token=token,
                transform=json.loads(transform) if transform is not None else None,
            )
            for ordinal, original, kind, data_type, token, transform in rows
        )

    def _save_record(self, record: KeysetRecord) -> None:
        valid = _validate_record(record)
        try:
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN IMMEDIATE")
                self._require_current_schema(connection)
                self._insert_record(connection, valid)
                connection.execute("COMMIT")
        except UnicodeEncodeError:
            raise ValueError("Keyset values must be valid UTF-8 text.") from None

    def _import_records(self, records: Iterable[KeysetRecord]) -> int:
        """Insert records into this empty store in one transaction."""
        count = 0
        try:
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                # Keep statement journals with originals off temporary files.
                connection.execute("PRAGMA temp_store = MEMORY")
                connection.execute("BEGIN IMMEDIATE")
                self._require_current_schema(connection)
                tables = ["keysets"]
                if self._cipher is None:
                    tables.append("keyset_entries")
                for table in tables:
                    if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                        raise ValueError(_DESTINATION_NOT_EMPTY)
                for record in records:
                    self._insert_record(connection, _validate_record(record))
                    count += 1
                connection.execute("COMMIT")
        except UnicodeEncodeError:
            raise ValueError("Keyset values must be valid UTF-8 text.") from None
        return count

    def _iter_records(self) -> Iterator[KeysetRecord]:
        """Yield every record, expired ones included, from one read snapshot."""
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA temp_store = MEMORY")
            connection.execute("BEGIN")
            self._require_current_schema(connection)
            if self._cipher is not None:
                for keyset_id, payload in connection.execute(
                    "SELECT id, payload FROM keysets ORDER BY id"
                ):
                    _validate_keyset_id(keyset_id)
                    try:
                        record = self._cipher.open_record(keyset_id, payload)
                    except KeysetAuthenticationError:
                        raise KeysetAuthenticationError(
                            _copy_source_failed(keyset_id)
                        ) from None
                    yield record
                return
            headers = connection.execute(
                """
                SELECT id, token_mode, token_prefix, shared, expires_at
                FROM keysets
                ORDER BY id
                """
            ).fetchall()
            for keyset_id, token_mode, token_prefix, shared, expires_at in headers:
                _validate_keyset_id(keyset_id)
                yield KeysetRecord(
                    keyset_id=keyset_id,
                    entries=self._read_plaintext_entries(connection, keyset_id),
                    token_mode=token_mode,
                    expires_at=expires_at,
                    shared=bool(shared),
                    token_prefix=token_prefix,
                )

    def _upsert_record(
        self, record: KeysetRecord, *, expected_count: int | None = None
    ) -> None:
        valid = _validate_record(record)
        if not valid.shared:
            raise ValueError("Only shared session records can be updated.")
        try:
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN IMMEDIATE")
                self._require_current_schema(connection)
                if self._cipher is not None:
                    existing = connection.execute(
                        "SELECT payload FROM keysets WHERE id = ?", (valid.keyset_id,)
                    ).fetchone()
                    if existing is not None:
                        prior = self._cipher.open_record(valid.keyset_id, existing[0])
                        if not prior.shared:
                            raise FileExistsError("Cannot overwrite an immutable keyset.")
                        if _is_expired(prior.expires_at):
                            raise KeysetNotFoundError(
                                "The requested keyset has expired and cannot be reused."
                            )
                        if (
                            expected_count is not None
                            and len(prior.entries) != expected_count
                        ):
                            raise RuntimeError(
                                "Concurrent modification detected on VeilSession; retry the operation"
                            )
                        payload = self._cipher.seal_record(valid)
                        connection.execute(
                            _UPDATE_ENCRYPTED,
                            (payload, valid.expires_at, valid.keyset_id),
                        )
                    else:
                        if expected_count not in (None, 0):
                            raise KeysetNotFoundError(
                                "The requested keyset does not exist."
                            )
                        payload = self._cipher.seal_record(valid)
                        connection.execute(
                            _INSERT_ENCRYPTED,
                            (valid.keyset_id, payload, valid.expires_at),
                        )
                else:
                    existing = connection.execute(
                        "SELECT shared, expires_at FROM keysets WHERE id = ?",
                        (valid.keyset_id,),
                    ).fetchone()
                    if existing is not None:
                        if not existing[0]:
                            raise FileExistsError("Cannot overwrite an immutable keyset.")
                        if _is_expired(existing[1]):
                            raise KeysetNotFoundError(
                                "The requested keyset has expired and cannot be reused."
                            )
                        if expected_count is not None:
                            current_count = connection.execute(
                                "SELECT COUNT(*) FROM keyset_entries WHERE keyset_id = ?",
                                (valid.keyset_id,),
                            ).fetchone()[0]
                            if current_count != expected_count:
                                raise RuntimeError(
                                    "Concurrent modification detected on VeilSession; retry the operation"
                                )
                        connection.execute(
                            """
                            UPDATE keysets
                            SET token_mode = ?, token_prefix = ?, expires_at = ?
                            WHERE id = ?
                            """,
                            (
                                valid.token_mode,
                                valid.token_prefix,
                                valid.expires_at,
                                valid.keyset_id,
                            ),
                        )
                        connection.execute(
                            "DELETE FROM keyset_entries WHERE keyset_id = ?",
                            (valid.keyset_id,),
                        )
                        self._write_plaintext_entries(connection, valid)
                    else:
                        if expected_count not in (None, 0):
                            raise KeysetNotFoundError(
                                "The requested keyset does not exist."
                            )
                        connection.execute(
                            """
                            INSERT INTO keysets (id, token_mode, token_prefix, shared, expires_at)
                            VALUES (?, ?, ?, 1, ?)
                            """,
                            (
                                valid.keyset_id,
                                valid.token_mode,
                                valid.token_prefix,
                                valid.expires_at,
                            ),
                        )
                        self._write_plaintext_entries(connection, valid)
                connection.execute("COMMIT")
        except UnicodeEncodeError:
            raise ValueError("Keyset values must be valid UTF-8 text.") from None

    def _load_record(self, keyset_id: str, *, now: float | None = None) -> KeysetRecord:
        _validate_keyset_id(keyset_id)
        with closing(self._connect()) as connection:
            # Read header, metadata, and entries from one consistent snapshot.
            connection.execute("BEGIN")
            self._require_current_schema(connection)
            if self._cipher is not None:
                row = connection.execute(
                    "SELECT payload FROM keysets WHERE id = ?", (keyset_id,)
                ).fetchone()
                if row is None:
                    raise KeysetNotFoundError("The requested keyset does not exist.")
                record = self._cipher.open_record(keyset_id, row[0])
                if _is_expired(record.expires_at, now):
                    raise KeysetNotFoundError("The requested keyset has expired.")
                return record
            header = connection.execute(
                "SELECT token_mode, token_prefix, shared, expires_at FROM keysets WHERE id = ?",
                (keyset_id,),
            ).fetchone()
            if header is None:
                raise KeysetNotFoundError("The requested keyset does not exist.")
            token_mode, token_prefix, shared, expires_at = header
            if _is_expired(expires_at, now):
                raise KeysetNotFoundError("The requested keyset has expired.")
            entries = self._read_plaintext_entries(connection, keyset_id)
        return KeysetRecord(
            keyset_id=keyset_id,
            entries=entries,
            token_mode=token_mode,
            expires_at=expires_at,
            shared=bool(shared),
            token_prefix=token_prefix,
        )

    def _save(
        self, keyset_id: str, originals: tuple[str | KeysetEntry, ...]
    ) -> None:
        entries = _coerce_entries(originals)
        self._save_record(_record_from_entries(keyset_id, entries))

    def _load(self, keyset_id: str) -> dict[str, str]:
        record = self._load_record(keyset_id)
        return {str(entry.ordinal): entry.original for entry in record.entries}

    def exists(self, keyset_id: str) -> bool:
        """Return True if the keyset exists and has not expired."""
        _validate_keyset_id(keyset_id)
        try:
            self._load_record(keyset_id)
        except KeysetNotFoundError:
            return False
        return True

    def delete(self, keyset_id: str) -> bool:
        """Delete a keyset from the store. Return True if one was removed."""
        _validate_keyset_id(keyset_id)
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            self._require_current_schema(connection)
            cursor = connection.execute(
                "DELETE FROM keysets WHERE id = ?", (keyset_id,)
            )
            deleted = cursor.rowcount > 0
            connection.execute("COMMIT")
            return deleted

    def purge_expired(self, now: float | None = None) -> int:
        """Delete expired keysets and return the number removed."""
        validated_now = _validate_expires_at(now)
        cutoff = time() if validated_now is None else validated_now
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            self._require_current_schema(connection)
            if self._cipher is not None:
                # Inspect authenticated payloads so an altered column cannot hide expiry.
                rows = connection.execute("SELECT id, payload FROM keysets").fetchall()
                expired_ids = []
                for keyset_id, payload in rows:
                    record = self._cipher.open_record(keyset_id, payload)
                    if _is_expired(record.expires_at, cutoff):
                        expired_ids.append(keyset_id)
                for keyset_id in expired_ids:
                    connection.execute("DELETE FROM keysets WHERE id = ?", (keyset_id,))
                removed = len(expired_ids)
            else:
                cursor = connection.execute(
                    "DELETE FROM keysets WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (cutoff,),
                )
                removed = cursor.rowcount
            connection.execute("COMMIT")
            return removed
