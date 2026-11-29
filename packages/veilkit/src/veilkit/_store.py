import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from ._keyset_crypto import (
    _KEY_SALT_BYTES,
    KeysetAuthenticationError,
    _KeysetCipher,
    validate_key,
)
from ._keyset_store import (
    _SQLITE_SIDECAR_SUFFIXES,
    KeysetNotFoundError,
    _database_path,
    _require_encrypted_path,
)
from ._tokens import _persistent_keyset_values

_APPLICATION_ID = 0x564B4954
_PLAINTEXT_VERSION = 1
_ENCRYPTED_VERSION = 2
_UNSUPPORTED_STORE = "The SQLite file is not a supported veilkit keyset store."
_INSERT_ENCRYPTED = "INSERT INTO keysets (id, payload) VALUES (?, ?)"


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
        raise ValueError("This store is plaintext. Use migrate_keyset_store first.")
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
        connection.execute("CREATE TABLE keysets (id TEXT PRIMARY KEY NOT NULL)")
        connection.execute(
            """
            CREATE TABLE keyset_entries (
                keyset_id TEXT NOT NULL REFERENCES keysets(id),
                ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
                original TEXT NOT NULL,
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
                payload BLOB NOT NULL CHECK (typeof(payload) = 'blob')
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

    def _save(self, keyset_id: str, originals: tuple[str, ...]) -> None:
        originals = _persistent_keyset_values(keyset_id, originals)
        try:
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                connection.execute("BEGIN IMMEDIATE")
                self._require_current_schema(connection)
                if self._cipher is not None:
                    entries = tuple(enumerate(originals, start=1))
                    payload = self._cipher.seal(keyset_id, entries)
                    connection.execute(_INSERT_ENCRYPTED, (keyset_id, payload))
                else:
                    connection.execute(
                        "INSERT INTO keysets (id) VALUES (?)", (keyset_id,)
                    )
                    connection.executemany(
                        """
                        INSERT INTO keyset_entries (keyset_id, ordinal, original)
                        VALUES (?, ?, ?)
                        """,
                        (
                            (keyset_id, ordinal, original)
                            for ordinal, original in enumerate(originals, start=1)
                        ),
                    )
                connection.execute("COMMIT")
        except UnicodeEncodeError:
            raise ValueError("Keyset values must be valid UTF-8 text.") from None

    def _load(self, keyset_id: str) -> dict[str, str]:
        with closing(self._connect()) as connection:
            if self._cipher is not None:
                # Metadata and the payload must come from the same snapshot.
                connection.execute("BEGIN")
            self._require_current_schema(connection)
            if self._cipher is not None:
                row = connection.execute(
                    "SELECT payload FROM keysets WHERE id = ?", (keyset_id,)
                ).fetchone()
                if row is None:
                    raise KeysetNotFoundError("The requested keyset does not exist.")
                entries = self._cipher.open(keyset_id, row[0])
                return {str(ordinal): original for ordinal, original in entries}
            rows = connection.execute(
                """
                SELECT keyset_entries.ordinal, keyset_entries.original
                FROM keysets
                LEFT JOIN keyset_entries ON keyset_entries.keyset_id = keysets.id
                WHERE keysets.id = ?
                """,
                (keyset_id,),
            ).fetchall()

        if not rows:
            raise KeysetNotFoundError("The requested keyset does not exist.")
        return {
            str(ordinal): original for ordinal, original in rows if ordinal is not None
        }
