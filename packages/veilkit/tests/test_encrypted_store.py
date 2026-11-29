import os
import secrets
import sqlite3
import unittest
from contextlib import closing
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import (
    KeysetAuthenticationError,
    KeysetNotFoundError,
    SQLiteKeysetStore,
    migrate_keyset_store,
    pseudonymize,
    restore,
)

_EMAIL = "unique-encrypted-fixture@example.org"
_PHONE = "010-0000-0000"


@unittest.skipUnless(find_spec("cryptography"), "Install the encryption extra")
class EncryptedStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.directory / "keysets.sqlite3"
        self.key = secrets.token_bytes(32)
        self.store = SQLiteKeysetStore(self.path, key=self.key)

    def test_reopens_and_restores_repeated_values_and_empty_keysets(self):
        text = f"연락처 {_EMAIL} / {_PHONE} / {_EMAIL}"
        result = pseudonymize(text, self.store)
        empty = pseudonymize("개인정보 없는 안내문", self.store)
        reopened = SQLiteKeysetStore(self.path, key=self.key)

        self.assertNotIn(_EMAIL, result.text)
        self.assertNotIn(_PHONE, result.text)
        self.assertEqual(restore(result.text, result.keyset_id, reopened), text)
        self.assertEqual(restore(empty.text, empty.keyset_id, reopened), empty.text)
        with self.assertRaises(KeysetNotFoundError):
            restore(empty.text, "0" * 32, reopened)

    def test_rejects_wrong_key_and_mismatched_storage_mode(self):
        with self.assertRaises(KeysetAuthenticationError):
            SQLiteKeysetStore(self.path, key=secrets.token_bytes(32))
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "requires its encryption key"):
            SQLiteKeysetStore(self.path, plaintext=True)
        self.assertEqual(self.path.read_bytes(), before)

        legacy_path = self.directory / "legacy.sqlite3"
        SQLiteKeysetStore(legacy_path, plaintext=True)
        before = legacy_path.read_bytes()
        with self.assertRaises(ValueError):
            SQLiteKeysetStore(legacy_path, key=self.key)
        self.assertEqual(legacy_path.read_bytes(), before)

    def test_rejects_invalid_key_before_creating_a_file(self):
        new_path = self.directory / "invalid.sqlite3"
        for key in (None, b"short", "0" * 32):
            with self.subTest(key_type=type(key).__name__):
                with self.assertRaises(ValueError):
                    SQLiteKeysetStore(new_path, key=key)
                self.assertFalse(new_path.exists())

    def test_rejects_initialized_sqlite_files_with_deleted_plaintext(self):
        path = self.directory / "previously-used.sqlite3"
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA secure_delete = OFF")
            connection.execute("CREATE TABLE discarded (value TEXT)")
            connection.execute("INSERT INTO discarded VALUES (?)", (_EMAIL * 1000,))
            connection.execute("DROP TABLE discarded")
            self.assertGreater(
                connection.execute("PRAGMA freelist_count").fetchone()[0], 0
            )
        before = path.read_bytes()
        self.assertIn(_EMAIL.encode(), before)
        with self.assertRaisesRegex(ValueError, "requires an empty file"):
            SQLiteKeysetStore(path, key=self.key)
        self.assertEqual(path.read_bytes(), before)

    def test_initialization_refuses_sidecars_but_accepts_an_empty_placeholder(self):
        path = self.directory / "new.sqlite3"
        sidecar = path.with_name(path.name + "-wal")
        sidecar.write_bytes(b"unrelated sidecar")
        with self.assertRaisesRegex(ValueError, "existing SQLite sidecars"):
            SQLiteKeysetStore(path, key=self.key)
        self.assertFalse(path.exists())
        self.assertEqual(sidecar.read_bytes(), b"unrelated sidecar")

        sidecar.unlink()
        path.touch()
        store = SQLiteKeysetStore(path, key=self.key)
        protected = pseudonymize(_EMAIL, store)
        self.assertEqual(restore(protected.text, protected.keyset_id, store), _EMAIL)

    def test_rejects_a_modified_payload_or_one_from_a_different_keyset(self):
        first = pseudonymize(_EMAIL, self.store)
        second = pseudonymize(_PHONE, self.store)
        with closing(sqlite3.connect(self.path)) as connection:
            first_payload = connection.execute(
                "SELECT payload FROM keysets WHERE id = ?", (first.keyset_id,)
            ).fetchone()[0]
            second_payload = connection.execute(
                "SELECT payload FROM keysets WHERE id = ?", (second.keyset_id,)
            ).fetchone()[0]
            changed = first_payload[:-1] + bytes([first_payload[-1] ^ 1])
            for alteration, payload in (
                ("bit flip", changed),
                ("swap", second_payload),
            ):
                with self.subTest(alteration=alteration):
                    with connection:
                        connection.execute(
                            "UPDATE keysets SET payload = ? WHERE id = ?",
                            (payload, first.keyset_id),
                        )
                    with self.assertRaises(KeysetAuthenticationError):
                        restore(first.text, first.keyset_id, self.store)
        self.assertEqual(restore(second.text, second.keyset_id, self.store), _PHONE)

    def test_keeps_originals_out_of_database_sidecars_and_backup(self):
        pseudonymize(_EMAIL, self.store)
        journal_path = self.path.with_name(self.path.name + "-journal")
        wal_path = self.path.with_name(self.path.name + "-wal")
        backup_path = self.directory / "backup.sqlite3"

        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA journal_mode = DELETE").fetchone()
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE keysets SET payload = randomblob(length(payload))"
            )
            self._assert_protected(journal_path)
            connection.rollback()

            connection.execute("PRAGMA journal_mode = WAL").fetchone()
            connection.execute("BEGIN")
            connection.execute("SELECT id FROM keysets").fetchall()
            result = pseudonymize(_EMAIL, self.store)
            self._assert_protected(wal_path)
            shared_memory = self.path.with_name(self.path.name + "-shm")
            if shared_memory.exists():
                self._assert_protected(shared_memory)
            connection.rollback()
            with closing(sqlite3.connect(backup_path)) as backup:
                connection.backup(backup)

        self._assert_protected(self.path)
        self._assert_protected(backup_path)
        reopened = SQLiteKeysetStore(backup_path, key=self.key)
        self.assertEqual(restore(result.text, result.keyset_id, reopened), _EMAIL)

    def _assert_protected(self, path):
        data = path.read_bytes()
        self.assertTrue(data)
        self.assertFalse(_EMAIL.encode() in data, f"Original persisted in {path.name}")
        self.assertFalse(self.key in data, f"Encryption key persisted in {path.name}")

    def test_failed_encrypted_write_leaves_existing_records_unchanged(self):
        result = pseudonymize(_EMAIL, self.store)
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TRIGGER reject_new_keyset BEFORE INSERT ON keysets
                    BEGIN
                        SELECT RAISE(ABORT, 'forced test failure');
                    END
                    """
                )
            with self.assertRaises(sqlite3.IntegrityError):
                pseudonymize(_PHONE, self.store)
            self.assertEqual(
                connection.execute("SELECT id FROM keysets").fetchall(),
                [(result.keyset_id,)],
            )
            with connection:
                connection.execute("DROP TRIGGER reject_new_keyset")

        self.assertEqual(restore(result.text, result.keyset_id, self.store), _EMAIL)
        retry = pseudonymize(_PHONE, self.store)
        self.assertEqual(restore(retry.text, retry.keyset_id, self.store), _PHONE)

    @unittest.skipUnless(find_spec("docx"), "Install the docx extra")
    def test_encrypted_store_through_docx_adapter(self):
        from docx import Document
        from veilkit import docx

        document = Document()
        document.add_paragraph(_EMAIL)
        data = BytesIO()
        document.save(data)

        result = docx.pseudonymize(data.getvalue(), self.store)
        masked = Document(BytesIO(result.data))
        self.assertEqual(masked.paragraphs[0].text, f"[[veilkit:{result.keyset_id}:1]]")
        reopened = SQLiteKeysetStore(self.path, key=self.key)
        restored = docx.restore(result.data, result.keyset_id, reopened)
        self.assertEqual(Document(BytesIO(restored)).paragraphs[0].text, _EMAIL)

        length = docx.veil(data.getvalue(), self.store, token_mode="length")
        restored = docx.unveil(
            length.data, length.keyset_id, reopened, token_mode="length"
        )
        self.assertEqual(restored, data.getvalue())
        self._assert_protected(self.path)

    def test_migrates_plaintext_and_rotates_keys_without_changing_source(self):
        legacy_path = self.directory / "legacy.sqlite3"
        legacy = SQLiteKeysetStore(legacy_path, plaintext=True)
        text = f"{_EMAIL} 및 {_PHONE} / {_EMAIL}"
        result = pseudonymize(text, legacy)
        empty = pseudonymize("", legacy)
        legacy_bytes = legacy_path.read_bytes()

        encrypted_path = self.directory / "encrypted.sqlite3"
        self.assertEqual(
            migrate_keyset_store(legacy_path, encrypted_path, key=self.key), 2
        )
        self.assertEqual(legacy_path.read_bytes(), legacy_bytes)
        self._assert_protected(encrypted_path)
        encrypted = SQLiteKeysetStore(encrypted_path, key=self.key)
        self.assertEqual(
            restore(result.text, result.keyset_id, encrypted),
            text,
        )

        rotated_path = self.directory / "rotated.sqlite3"
        new_key = secrets.token_bytes(32)
        encrypted_bytes = encrypted_path.read_bytes()
        self.assertEqual(
            migrate_keyset_store(
                encrypted_path, rotated_path, key=new_key, source_key=self.key
            ),
            2,
        )
        self.assertEqual(encrypted_path.read_bytes(), encrypted_bytes)
        with self.assertRaises(KeysetAuthenticationError):
            SQLiteKeysetStore(rotated_path, key=self.key)
        rotated = SQLiteKeysetStore(rotated_path, key=new_key)
        self.assertEqual(restore(result.text, result.keyset_id, rotated), text)
        self.assertEqual(restore(empty.text, empty.keyset_id, rotated), "")

    def test_migration_preserves_sparse_legacy_ordinals(self):
        legacy_path = self.directory / "legacy.sqlite3"
        legacy = SQLiteKeysetStore(legacy_path, plaintext=True)
        result = pseudonymize(f"{_EMAIL} / {_PHONE}", legacy)
        with closing(sqlite3.connect(legacy_path)) as connection, connection:
            connection.execute(
                "DELETE FROM keyset_entries WHERE keyset_id = ? AND ordinal = 1",
                (result.keyset_id,),
            )
        expected = f"[[veilkit:{result.keyset_id}:1]] / {_PHONE}"
        self.assertEqual(restore(result.text, result.keyset_id, legacy), expected)

        destination = self.directory / "sparse.sqlite3"
        self.assertEqual(
            migrate_keyset_store(legacy_path, destination, key=self.key), 1
        )
        encrypted = SQLiteKeysetStore(destination, key=self.key)
        self.assertEqual(restore(result.text, result.keyset_id, encrypted), expected)

    def test_migration_preserves_an_existing_destination_and_does_not_create_source(
        self,
    ):
        legacy_path = self.directory / "legacy.sqlite3"
        SQLiteKeysetStore(legacy_path, plaintext=True)
        destination = self.directory / "destination.sqlite3"
        destination.write_bytes(b"existing destination")

        with self.assertRaises(FileExistsError):
            migrate_keyset_store(legacy_path, destination, key=self.key)
        self.assertEqual(destination.read_bytes(), b"existing destination")

        absent_source = self.directory / "missing.sqlite3"
        absent_output = self.directory / "unused.sqlite3"
        with self.assertRaises(FileNotFoundError):
            migrate_keyset_store(absent_source, absent_output, key=self.key)
        self.assertFalse(absent_source.exists())
        self.assertFalse(absent_output.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks required")
    def test_migration_rejects_a_dangling_destination_sidecar(self):
        legacy_path = self.directory / "legacy.sqlite3"
        SQLiteKeysetStore(legacy_path, plaintext=True)
        destination = self.directory / "destination.sqlite3"
        sidecar = destination.with_name(destination.name + "-wal")
        missing = self.directory / "missing.sqlite3"
        sidecar.symlink_to(missing)

        with self.assertRaises(FileExistsError):
            migrate_keyset_store(legacy_path, destination, key=self.key)
        self.assertFalse(destination.exists())
        self.assertEqual(sidecar.readlink(), missing)

    def test_migration_cannot_publish_under_a_sqlite_sidecar_name(self):
        legacy_path = self.directory / "legacy.sqlite3"
        legacy = SQLiteKeysetStore(legacy_path, plaintext=True)
        pseudonymize(_EMAIL, legacy)
        for suffix in ("-journal", "-wal", "-shm", "-JOURNAL. "):
            with self.subTest(suffix=suffix):
                destination = legacy_path.with_name(legacy_path.name + suffix)
                with self.assertRaisesRegex(ValueError, "sidecar suffix"):
                    migrate_keyset_store(legacy_path, destination, key=self.key)
                self.assertFalse(destination.exists())

    def test_migration_failure_does_not_publish_a_partial_database(self):
        legacy_path = self.directory / "legacy.sqlite3"
        legacy = SQLiteKeysetStore(legacy_path, plaintext=True)
        first = pseudonymize(_EMAIL, legacy)
        second = pseudonymize(_PHONE, legacy)
        last_id = max(first.keyset_id, second.keyset_id)
        with closing(sqlite3.connect(legacy_path)) as connection, connection:
            connection.execute(
                "UPDATE keyset_entries SET original = ? WHERE keyset_id = ?",
                (b"invalid BLOB in legacy TEXT field", last_id),
            )
        before = legacy_path.read_bytes()
        original_files = set(self.directory.iterdir())
        destination = self.directory / "incomplete.sqlite3"

        with self.assertRaises(ValueError):
            migrate_keyset_store(legacy_path, destination, key=self.key)
        self.assertEqual(set(self.directory.iterdir()), original_files)
        self.assertEqual(legacy_path.read_bytes(), before)
