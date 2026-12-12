"""Copy clean 0.4 keysets between stores without changing issued tokens."""

from __future__ import annotations

import os
import secrets
import sqlite3
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from veilkit import (
    KeysetAuthenticationError,
    KeysetEntry,
    KeysetNotFoundError,
    LocalKeysetSession,
    RocksDBKeysetStore,
    SQLiteKeysetStore,
    VeilSession,
    unveil,
    veil,
)
from veilkit import json as vk_json
from veilkit import copy_keysets
from veilkit._keyset_store import KeysetRecord

_HAS_CRYPTO = find_spec("cryptography") is not None
_HAS_ROCKS = _HAS_CRYPTO and find_spec("rocksdict") is not None
_EMAIL = "copy-fixture@example.invalid"
_TEXT = f"Contact {_EMAIL} for the synthetic report."
_NUMBER_DOC = b'{"salary": 120000, "email": "copy-fixture@example.invalid"}'
_BIJECTION_DOC = b'{"n": 1.500, "m": 42}'


def _fill(store):
    """Veil a text and two JSON documents whose entries carry number transforms."""
    text = veil(_TEXT, store)
    number = vk_json.veil(_NUMBER_DOC, store, numbers=True)
    bijection = vk_json.veil(_BIJECTION_DOC, store, numeric_mode="preserve_type")
    return text, number, bijection


def _ids(store):
    return [record.keyset_id for record in store._iter_records()]


def _record(keyset_id, original, *, expires_at=None):
    return KeysetRecord(
        keyset_id=keyset_id,
        entries=(KeysetEntry(ordinal=1, original=original, kind="EMAIL"),),
        expires_at=expires_at,
    )


def _occupied(store, *, expired):
    store._save_record(
        _record("a" * 32, "kept@example.invalid", expires_at=time() - 10 if expired else None)
    )
    return store


def _assert_rejects_non_empty(test, source, destinations):
    reads = []

    def tracked():
        reads.append(True)
        yield from ()

    for name, destination in destinations:
        with test.subTest(destination=name):
            before = _ids(destination)
            with (
                patch.object(source, "_iter_records", tracked),
                test.assertRaisesRegex(ValueError, "must be empty"),
            ):
                copy_keysets(source, destination, allow_plaintext=True)
            test.assertEqual(reads, [])
            test.assertEqual(_ids(destination), before)


def _assert_skips_expired(test, source, destination_path):
    now = time()
    active_id, expired_id, permanent_id = "1" * 32, "2" * 32, "3" * 32
    source._save_record(_record(active_id, "a@example.invalid", expires_at=now + 3600))
    source._save_record(_record(expired_id, "b@example.invalid", expires_at=now - 10))
    source._save_record(_record(permanent_id, "c@example.invalid"))
    destination = SQLiteKeysetStore(destination_path, plaintext=True)

    test.assertEqual(copy_keysets(source, destination, allow_plaintext=True), 2)

    test.assertEqual(_ids(destination), [active_id, permanent_id])
    test.assertEqual(
        destination._load_record(active_id), source._load_record(active_id)
    )
    test.assertEqual(destination._load_record(active_id).expires_at, now + 3600)
    test.assertIsNone(destination._load_record(permanent_id).expires_at)
    test.assertFalse(destination.exists(expired_id))
    test.assertEqual(destination.purge_expired(), 0)
    return expired_id


def _assert_restores(test, store, samples):
    text, number, bijection = samples
    test.assertNotIn(_EMAIL, text.text)
    test.assertNotIn(b"120000", number.data)
    test.assertEqual(unveil(text.text, text.keyset_id, store), _TEXT)
    test.assertEqual(vk_json.unveil(number.data, number.keyset_id, store), _NUMBER_DOC)
    test.assertEqual(
        vk_json.unveil(bijection.data, bijection.keyset_id, store), _BIJECTION_DOC
    )


class CopyKeysetsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.key = secrets.token_bytes(32)
        self.new_key = secrets.token_bytes(32)

    def test_plaintext_to_plaintext_needs_no_opt_in(self):
        source = SQLiteKeysetStore(self.tmp / "plain.sqlite3", plaintext=True)
        samples = _fill(source)
        destination = SQLiteKeysetStore(self.tmp / "copy.sqlite3", plaintext=True)

        self.assertEqual(copy_keysets(source, destination), 3)

        self.assertEqual(_ids(destination), _ids(source))
        _assert_restores(self, destination, samples)
        self.assertEqual(
            [record for record in destination._iter_records()],
            [record for record in source._iter_records()],
        )

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_plaintext_to_encrypted_keeps_tokens_and_transforms(self):
        source = SQLiteKeysetStore(self.tmp / "plain.sqlite3", plaintext=True)
        samples = _fill(source)
        path = self.tmp / "encrypted.sqlite3"
        destination = SQLiteKeysetStore(path, key=self.key)

        self.assertEqual(copy_keysets(source, destination), 3)

        reopened = SQLiteKeysetStore(path, key=self.key)
        _assert_restores(self, reopened, samples)
        self.assertEqual(
            list(reopened._iter_records()), list(source._iter_records())
        )
        self.assertNotIn(_EMAIL.encode(), path.read_bytes())
        self.assertNotIn(b"120000", path.read_bytes())
        _assert_restores(self, source, samples)

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_rotation_reencrypts_under_the_new_key_only(self):
        old_path = self.tmp / "old.sqlite3"
        source = SQLiteKeysetStore(old_path, key=self.key)
        samples = _fill(source)
        new_path = self.tmp / "rotated.sqlite3"

        copied = copy_keysets(source, SQLiteKeysetStore(new_path, key=self.new_key))

        self.assertEqual(copied, 3)
        with self.assertRaises(KeysetAuthenticationError):
            SQLiteKeysetStore(new_path, key=self.key)
        _assert_restores(self, SQLiteKeysetStore(new_path, key=self.new_key), samples)
        _assert_restores(self, SQLiteKeysetStore(old_path, key=self.key), samples)
        self.assertNotIn(self.key, new_path.read_bytes())
        self.assertNotIn(self.new_key, new_path.read_bytes())

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_encrypted_to_plaintext_requires_explicit_opt_in(self):
        source = SQLiteKeysetStore(self.tmp / "encrypted.sqlite3", key=self.key)
        samples = _fill(source)
        destination = SQLiteKeysetStore(self.tmp / "plain.sqlite3", plaintext=True)

        with self.assertRaisesRegex(ValueError, "allow_plaintext=True"):
            copy_keysets(source, destination)
        self.assertEqual(_ids(destination), [])
        with self.assertRaisesRegex(TypeError, "allow_plaintext"):
            copy_keysets(source, destination, allow_plaintext=1)

        self.assertEqual(copy_keysets(source, destination, allow_plaintext=True), 3)
        _assert_restores(self, destination, samples)

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_shared_session_continues_from_the_destination(self):
        source = SQLiteKeysetStore(self.tmp / "session.sqlite3", key=self.key)
        session = VeilSession(source)
        first = session.veil(_TEXT)
        destination = SQLiteKeysetStore(self.tmp / "copy.sqlite3", key=self.new_key)

        self.assertEqual(copy_keysets(source, destination), 1)

        reopened = VeilSession.open(destination, session.session_id)
        self.assertEqual(reopened.unveil(first.text), _TEXT)
        second = reopened.veil(f"Again: {_EMAIL}")
        token = first.text.split(" ")[1]
        self.assertIn(token, second.text)
        self.assertEqual(reopened.entry_count, 1)

    def test_skips_expired_keysets_and_keeps_expiry(self):
        source = SQLiteKeysetStore(self.tmp / "plain.sqlite3", plaintext=True)
        _assert_skips_expired(self, source, self.tmp / "copy.sqlite3")

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_skips_expired_keysets_using_the_authenticated_expiry(self):
        path = self.tmp / "encrypted.sqlite3"
        source = SQLiteKeysetStore(path, key=self.key)
        expired_id = _assert_skips_expired(self, source, self.tmp / "copy.sqlite3")
        # A rewritten SQL column cannot revive an expired encrypted record.
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "UPDATE keysets SET expires_at = ? WHERE id = ?",
                (time() + 99999, expired_id),
            )
        destination = SQLiteKeysetStore(self.tmp / "again.sqlite3", key=self.key)
        self.assertEqual(copy_keysets(source, destination), 2)
        self.assertNotIn(expired_id, _ids(destination))

    def test_rejects_a_non_empty_destination_before_reading_the_source(self):
        source = SQLiteKeysetStore(self.tmp / "source.sqlite3", plaintext=True)
        veil(_TEXT, source)
        orphan_path = self.tmp / "orphan.sqlite3"
        orphan = SQLiteKeysetStore(orphan_path, plaintext=True)
        with closing(sqlite3.connect(orphan_path)) as connection, connection:
            connection.execute(
                "INSERT INTO keyset_entries (keyset_id, ordinal, original) VALUES (?, 1, ?)",
                ("a" * 32, "orphan@example.invalid"),
            )
        destinations = [("plaintext orphan entry", orphan)]
        formats = [("plaintext", {"plaintext": True})]
        if _HAS_CRYPTO:
            formats.append(("encrypted", {"key": self.key}))
        for name, options in formats:
            for expired in (False, True):
                store = SQLiteKeysetStore(self.tmp / f"{name}-{expired}.sqlite3", **options)
                destinations.append(
                    (f"{name} expired={expired}", _occupied(store, expired=expired))
                )
        _assert_rejects_non_empty(self, source, destinations)

    def test_rejects_the_same_store_under_any_alias(self):
        path = self.tmp / "same.sqlite3"
        store = SQLiteKeysetStore(path, plaintext=True)
        veil(_TEXT, store)
        hard_link = self.tmp / "hard-link.sqlite3"
        os.link(path, hard_link)
        aliases = [store, SQLiteKeysetStore(path, plaintext=True)]
        aliases.append(SQLiteKeysetStore(hard_link, plaintext=True))
        symlink = self.tmp / "symlink.sqlite3"
        try:
            symlink.symlink_to(path)
        except OSError:
            pass  # Windows without symlink privileges.
        else:
            aliases.append(SQLiteKeysetStore(symlink, plaintext=True))

        for other in aliases:
            with self.assertRaisesRegex(ValueError, "different keyset stores"):
                copy_keysets(store, other)
        self.assertEqual(len(_ids(store)), 1)

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_rejects_the_same_encrypted_store_opened_twice(self):
        path = self.tmp / "same.sqlite3"
        store = SQLiteKeysetStore(path, key=self.key)
        with self.assertRaisesRegex(ValueError, "different keyset stores"):
            copy_keysets(store, SQLiteKeysetStore(path, key=self.key))

    def test_rejects_session_memory_and_unknown_stores(self):
        store = SQLiteKeysetStore(self.tmp / "store.sqlite3", plaintext=True)
        others = [object()]
        if _HAS_CRYPTO:
            room = self.enterContext(LocalKeysetSession())
            task = self.enterContext(room.task())
            others += [room, task.writer, task.reader, VeilSession(store)]
        for other in others:
            with self.subTest(other=type(other).__name__):
                with self.assertRaisesRegex(TypeError, "SQLiteKeysetStore"):
                    copy_keysets(store, other)
                with self.assertRaisesRegex(TypeError, "SQLiteKeysetStore"):
                    copy_keysets(other, store)

    @unittest.skipUnless(_HAS_CRYPTO, "Install the encryption extra")
    def test_failure_midway_leaves_the_destination_empty(self):
        path = self.tmp / "source.sqlite3"
        source = SQLiteKeysetStore(path, key=self.key)
        good_id, bad_id = "1" * 32, "2" * 32
        source._save_record(_record(good_id, "good@example.invalid"))
        source._save_record(_record(bad_id, "bad@example.invalid"))
        with closing(sqlite3.connect(path)) as connection, connection:
            payload = connection.execute(
                "SELECT payload FROM keysets WHERE id = ?", (bad_id,)
            ).fetchone()[0]
            tampered = payload[:-1] + bytes([payload[-1] ^ 1])
            connection.execute(
                "UPDATE keysets SET payload = ? WHERE id = ?", (tampered, bad_id)
            )
        destination = SQLiteKeysetStore(self.tmp / "copy.sqlite3", key=self.new_key)

        with self.assertRaises(KeysetAuthenticationError) as raised:
            copy_keysets(source, destination)

        message = str(raised.exception)
        self.assertIn(bad_id, message)
        for secret in ("good@example.invalid", "bad@example.invalid"):
            self.assertNotIn(secret, message)
        self.assertNotIn(self.key.hex(), message)
        self.assertEqual(_ids(destination), [])
        with self.assertRaises(KeysetNotFoundError):
            destination._load_record(good_id)

        self.assertTrue(source.delete(bad_id))
        self.assertEqual(copy_keysets(source, destination), 1)
        self.assertEqual(
            destination._load_record(good_id).entries[0].original,
            "good@example.invalid",
        )

    def test_invalid_plaintext_row_midway_rolls_back(self):
        path = self.tmp / "source.sqlite3"
        source = SQLiteKeysetStore(path, plaintext=True)
        source._save_record(_record("1" * 32, "good@example.invalid"))
        source._save_record(_record("2" * 32, "bad@example.invalid"))
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                "UPDATE keyset_entries SET data_type = 'unknown' WHERE keyset_id = ?",
                ("2" * 32,),
            )
        destination = SQLiteKeysetStore(self.tmp / "copy.sqlite3", plaintext=True)

        with self.assertRaisesRegex(ValueError, "data_type") as raised:
            copy_keysets(source, destination)

        self.assertNotIn("bad@example.invalid", str(raised.exception))
        self.assertEqual(_ids(destination), [])


@unittest.skipUnless(_HAS_ROCKS, "Install the rocksdb extra")
class RocksCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.key = secrets.token_bytes(32)
        self.new_key = secrets.token_bytes(32)

    def test_sqlite_to_rocksdb_and_back(self):
        source = SQLiteKeysetStore(self.tmp / "source.sqlite3", plaintext=True)
        samples = _fill(source)
        rocks_path = self.tmp / "rocks"
        with RocksDBKeysetStore(rocks_path, key=self.key) as rocks:
            self.assertEqual(copy_keysets(source, rocks), 3)
            _assert_restores(self, rocks, samples)

        with RocksDBKeysetStore(rocks_path, key=self.key) as rocks:
            _assert_restores(self, rocks, samples)
            back = SQLiteKeysetStore(self.tmp / "back.sqlite3", key=self.new_key)
            self.assertEqual(copy_keysets(rocks, back), 3)
            plain = SQLiteKeysetStore(self.tmp / "plain.sqlite3", plaintext=True)
            with self.assertRaisesRegex(ValueError, "allow_plaintext=True"):
                copy_keysets(rocks, plain)
            self.assertEqual(_ids(plain), [])
            with RocksDBKeysetStore(self.tmp / "rotated", key=self.new_key) as rotated:
                self.assertEqual(copy_keysets(rocks, rotated), 3)
                _assert_restores(self, rotated, samples)
                with self.assertRaisesRegex(ValueError, "must be empty"):
                    copy_keysets(back, rotated)
            with self.assertRaisesRegex(ValueError, "different keyset stores"):
                copy_keysets(rocks, rocks)
        _assert_restores(self, back, samples)
        self.assertEqual(list(back._iter_records()), list(source._iter_records()))
        for file in rocks_path.iterdir():
            if file.is_file():
                self.assertNotIn(_EMAIL.encode(), file.read_bytes())

    def test_failure_midway_leaves_the_rocksdb_destination_empty(self):
        source = SQLiteKeysetStore(self.tmp / "source.sqlite3", plaintext=True)
        source._save_record(_record("1" * 32, "good@example.invalid"))
        source._save_record(_record("2" * 32, "bad@example.invalid"))
        with closing(sqlite3.connect(self.tmp / "source.sqlite3")) as connection:
            with connection:
                connection.execute(
                    "UPDATE keyset_entries SET data_type = 'unknown' WHERE keyset_id = ?",
                    ("2" * 32,),
                )
        path = self.tmp / "rocks"
        with RocksDBKeysetStore(path, key=self.key) as rocks:
            with self.assertRaisesRegex(ValueError, "data_type"):
                copy_keysets(source, rocks)
            self.assertEqual(_ids(rocks), [])
        with RocksDBKeysetStore(path, key=self.key) as rocks:
            self.assertEqual(_ids(rocks), [])
            self.assertTrue(source.delete("2" * 32))
            self.assertEqual(copy_keysets(source, rocks), 1)

    def test_rejects_a_non_empty_rocksdb_destination_before_reading(self):
        source = SQLiteKeysetStore(self.tmp / "source.sqlite3", plaintext=True)
        veil(_TEXT, source)
        with (
            RocksDBKeysetStore(self.tmp / "active", key=self.key) as active,
            RocksDBKeysetStore(self.tmp / "expired", key=self.key) as expired,
        ):
            _assert_rejects_non_empty(
                self,
                source,
                [
                    ("active", _occupied(active, expired=False)),
                    ("expired", _occupied(expired, expired=True)),
                ],
            )

    def test_skips_expired_keysets_from_a_rocksdb_source(self):
        with RocksDBKeysetStore(self.tmp / "rocks", key=self.key) as rocks:
            _assert_skips_expired(self, rocks, self.tmp / "copy.sqlite3")

    def test_damaged_rocksdb_record_names_its_keyset(self):
        path = self.tmp / "rocks"
        good_id, bad_id = "1" * 32, "2" * 32
        with RocksDBKeysetStore(path, key=self.key) as rocks:
            rocks._save_record(_record(good_id, "good@example.invalid"))
            rocks._save_record(_record(bad_id, "bad@example.invalid"))
            database = rocks._require_open()
            payload = database.get(bytes.fromhex(bad_id))
            database.put(bytes.fromhex(bad_id), payload[:-1] + bytes([payload[-1] ^ 1]))
            destination = SQLiteKeysetStore(self.tmp / "copy.sqlite3", key=self.new_key)
            with self.assertRaises(KeysetAuthenticationError) as raised:
                copy_keysets(rocks, destination)
            self.assertIn(bad_id, str(raised.exception))
            self.assertNotIn("bad@example.invalid", str(raised.exception))
            self.assertEqual(_ids(destination), [])

    def test_closed_source_fails_without_writing(self):
        rocks = RocksDBKeysetStore(self.tmp / "rocks", key=self.key)
        veil(_TEXT, rocks)
        rocks.close()
        destination = SQLiteKeysetStore(self.tmp / "copy.sqlite3", key=self.key)
        with self.assertRaisesRegex(ValueError, "closed"):
            copy_keysets(rocks, destination)
        self.assertEqual(_ids(destination), [])


if __name__ == "__main__":
    unittest.main()
