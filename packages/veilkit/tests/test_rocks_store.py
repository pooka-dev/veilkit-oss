import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from unittest.mock import patch

from veilkit import (
    KeysetAuthenticationError,
    KeysetNotFoundError,
    RocksDBKeysetStore,
    SQLiteKeysetStore,
    unveil,
    veil,
)

_ORIGINAL = "private-rocks-keyset-fixture@example.invalid"
_OTHER = "010-0000-0000"


@unittest.skipUnless(
    all(find_spec(name) for name in ("cryptography", "rocksdict")),
    "Install the rocksdb extra",
)
class RocksKeysetStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.directory / "keysets"
        self.key = token_bytes(32)

    def test_roundtrip_reopen_empty_keyset_and_no_cleartext_files(self):
        text = f"연락처 {_ORIGINAL} / {_OTHER} / {_ORIGINAL}"
        with RocksDBKeysetStore(self.path, key=self.key) as store:
            result = veil(text, store)
            empty = veil("공개 문구", store)
            self.assertNotIn(_ORIGINAL, result.text)
        store.close()
        with self.assertRaisesRegex(ValueError, "closed"):
            unveil(result.text, result.keyset_id, store)
        with RocksDBKeysetStore(self.path, key=self.key) as reopened:
            self.assertEqual(unveil(result.text, result.keyset_id, reopened), text)
            self.assertEqual(unveil(empty.text, empty.keyset_id, reopened), empty.text)
            with self.assertRaises(KeysetNotFoundError):
                unveil(empty.text, "f" * 32, reopened)
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        for path in self.path.iterdir():
            if path.is_file():
                contents = path.read_bytes()
                self.assertNotIn(_ORIGINAL.encode(), contents)
                self.assertNotIn(self.key, contents)

    def test_rejects_bad_key_before_creation_and_leaves_foreign_files(self):
        for key in (None, b"short", "a" * 32):
            with self.assertRaises(ValueError):
                RocksDBKeysetStore(self.path, key=key)
            self.assertFalse(self.path.exists())

        self.path.mkdir()
        foreign_file = self.path / "unrelated.txt"
        foreign_file.write_text("keep this", encoding="utf-8")
        with self.assertRaises(ValueError):
            RocksDBKeysetStore(self.path, key=self.key)
        self.assertEqual(list(self.path.iterdir()), [foreign_file])

    def test_rejected_existing_database_is_not_written(self):
        from rocksdict import Options, Rdict

        foreign = self.directory / "foreign"
        with closing(Rdict(str(foreign), Options(raw_mode=True))) as database:
            database[b"data"] = b"plain fixture"

        def snapshot(path):
            return {file.name: file.read_bytes() for file in path.iterdir()}

        before = snapshot(foreign)
        with self.assertRaisesRegex(ValueError, "not a complete"):
            RocksDBKeysetStore(foreign, key=self.key)
        self.assertEqual(snapshot(foreign), before)

        legacy = self.directory / "legacy"
        with closing(Rdict(str(legacy), Options(raw_mode=True))) as database:
            database[b"veilkit/rocksdb-keysets/v1/metadata"] = bytes(64)
        before = snapshot(legacy)
        with self.assertRaisesRegex(ValueError, "0.3 or earlier"):
            RocksDBKeysetStore(legacy, key=self.key)
        self.assertEqual(snapshot(legacy), before)

        with RocksDBKeysetStore(self.path, key=self.key) as store:
            veil(_ORIGINAL, store)
        before = snapshot(self.path)
        with self.assertRaises(KeysetAuthenticationError):
            RocksDBKeysetStore(self.path, key=token_bytes(32))
        self.assertEqual(snapshot(self.path), before)

    def test_rejects_wrong_key_and_swapped_or_invalid_payloads(self):
        from rocksdict import Options, Rdict

        with RocksDBKeysetStore(self.path, key=self.key) as store:
            first = veil(_ORIGINAL, store)
            other = veil(_OTHER, store)
            malformed = store._cipher._encrypt(
                b'["\\ud800"]', store._cipher._keyset_aad(first.keyset_id)
            )
            with self.assertRaises(ValueError):
                store._save("a" * 32, ("\ud800",))
            with self.assertRaises(KeysetNotFoundError):
                unveil("", "a" * 32, store)
        with self.assertRaises(KeysetAuthenticationError):
            RocksDBKeysetStore(self.path, key=token_bytes(32))

        first_key = bytes.fromhex(first.keyset_id)
        with closing(Rdict(str(self.path), Options(raw_mode=True))) as database:
            first_payload = database[first_key]
            swapped = database[bytes.fromhex(other.keyset_id)]
        truncated = first_payload[:-1]
        for payload in (swapped, truncated, malformed):
            with closing(Rdict(str(self.path), Options(raw_mode=True))) as database:
                database[first_key] = payload
            with RocksDBKeysetStore(self.path, key=self.key) as reopened:
                with self.assertRaises(KeysetAuthenticationError):
                    unveil(first.text, first.keyset_id, reopened)
                self.assertEqual(unveil(other.text, other.keyset_id, reopened), _OTHER)

    def test_concurrent_operations_and_immutable_ids(self):
        with (
            RocksDBKeysetStore(self.path, key=self.key) as store,
            ThreadPoolExecutor(max_workers=6) as executor,
        ):

            def roundtrip(number):
                text = f"sample-{number}-{_ORIGINAL}"
                result = veil(text, store)
                return unveil(result.text, result.keyset_id, store)

            results = list(executor.map(roundtrip, range(72)))
            self.assertEqual(results, [f"sample-{i}-{_ORIGINAL}" for i in range(72)])

            keyset_id = "1" * 32

            def attempt_save(value):
                try:
                    store._save(keyset_id, (value,))
                except FileExistsError:
                    return None
                return value

            winners = set(executor.map(attempt_save, (_ORIGINAL, _OTHER))) - {None}
            self.assertEqual(len(winners), 1)
            self.assertEqual(set(store._load(keyset_id).values()), winners)

    def test_synced_write_survives_process_exit_without_close(self):
        script = """
import os
from sys import argv
from veilkit import RocksDBKeysetStore

store = RocksDBKeysetStore(argv[1], key=b'f' * 32)
store._save('6' * 32, ('synthetic value',))
os._exit(0)
"""
        subprocess.run(
            [sys.executable, "-c", script, str(self.path)],
            check=True,
            capture_output=True,
            timeout=20,
        )
        with RocksDBKeysetStore(self.path, key=b"f" * 32) as store:
            with self.assertRaisesRegex(Exception, "[Ll]ock"):
                RocksDBKeysetStore(self.path, key=b"f" * 32)
            token = f"[[veilkit:{'6' * 32}:1]]"
            self.assertEqual(unveil(token, "6" * 32, store), "synthetic value")

    def test_second_process_cannot_open_live_directory(self):
        script = """
from sys import argv
from veilkit import RocksDBKeysetStore

with RocksDBKeysetStore(argv[1], key=b'f' * 32):
    pass
"""
        with RocksDBKeysetStore(self.path, key=b"f" * 32) as store:
            result = veil(_ORIGINAL, store)
            competing = subprocess.run(
                [sys.executable, "-c", script, str(self.path)],
                check=False,
                capture_output=True,
                # The Windows ANSI code page cannot decode every RocksDB message.
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            self.assertNotEqual(competing.returncode, 0)
            self.assertIn("lock", competing.stderr.lower())
            self.assertEqual(unveil(result.text, result.keyset_id, store), _ORIGINAL)

    def test_log_retention_and_periodic_compaction_policy(self):
        for _ in range(8):
            with RocksDBKeysetStore(self.path, key=self.key):
                pass

        options = max(self.path.glob("OPTIONS-*")).read_text(encoding="utf-8")
        for setting in (
            "max_log_file_size=2097152",
            "keep_log_file_num=4",
            "periodic_compaction_seconds=2592000",
        ):
            self.assertIn(setting, options)
        self.assertTrue((self.path / "LOG").is_file())
        self.assertLessEqual(len(list(self.path.glob("LOG.old.*"))) + 1, 4)

    def test_checkpoint_captures_encrypted_keysets_before_later_writes(self):
        with RocksDBKeysetStore(self.path, key=self.key) as store:
            saved = veil(_ORIGINAL, store)
            backup = store.create_checkpoint(self.directory)
            later = veil(_OTHER, store)
            self.assertNotEqual(backup, store.create_checkpoint(self.directory))
            with self.assertRaisesRegex(ValueError, "outside"):
                store.create_checkpoint(self.path)
            subdirectory = self.path / "nested"
            subdirectory.mkdir()
            alias = self.path.with_name(self.path.name.upper())
            if alias.exists() and alias.samefile(self.path):
                with self.assertRaisesRegex(ValueError, "outside"):
                    store.create_checkpoint(alias / subdirectory.name)
            if os.name == "posix":
                link = self.directory / "live-link"
                link.symlink_to(self.path, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, "outside"):
                    store.create_checkpoint(link)

        if os.name == "posix":
            self.assertEqual(backup.parent.stat().st_mode & 0o077, 0)
        for path in backup.iterdir():
            if path.is_file():
                self.assertNotIn(_ORIGINAL.encode(), path.read_bytes())
        with self.assertRaises(KeysetAuthenticationError):
            RocksDBKeysetStore(backup, key=token_bytes(32))
        with RocksDBKeysetStore(backup, key=self.key) as restored:
            self.assertEqual(unveil(saved.text, saved.keyset_id, restored), _ORIGINAL)
            with self.assertRaises(KeysetNotFoundError):
                unveil(later.text, later.keyset_id, restored)

    def test_failed_checkpoint_cleans_its_staging_directory(self):
        with RocksDBKeysetStore(self.path, key=self.key) as store:
            saved = veil(_ORIGINAL, store)
            with (
                patch("rocksdict.Checkpoint", side_effect=OSError("fixture failure")),
                self.assertRaisesRegex(OSError, "fixture failure"),
            ):
                store.create_checkpoint(self.directory)
            self.assertEqual(list(self.directory.iterdir()), [self.path])
            self.assertEqual(unveil(saved.text, saved.keyset_id, store), _ORIGINAL)

    def _write_two_wal_records_before_exit(self) -> tuple[Path, int]:
        script = """
import json
import os
from pathlib import Path
from sys import argv
from veilkit import RocksDBKeysetStore

path = Path(argv[1])
store = RocksDBKeysetStore(path, key=b'f' * 32)
store._save("1" * 32, ("first new record",))
wal = max(path.glob("*.log"))
first_record_end = wal.stat().st_size
store._save("2" * 32, ("second new record",))
assert wal.stat().st_size > first_record_end > 0
print(json.dumps([wal.name, first_record_end]), flush=True)
os._exit(0)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(self.path)],
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        name, first_record_end = json.loads(result.stdout)
        return self.path / name, first_record_end

    def test_incomplete_wal_tail_replays_the_complete_records(self):
        key = b"f" * 32
        with RocksDBKeysetStore(self.path, key=key) as store:
            saved = veil(_ORIGINAL, store)
        wal_path, first_record_end = self._write_two_wal_records_before_exit()
        with wal_path.open("r+b") as wal:
            truncated_end = (wal_path.stat().st_size + first_record_end) // 2
            wal.truncate(truncated_end)

        with RocksDBKeysetStore(self.path, key=key) as reopened:
            self.assertEqual(unveil(saved.text, saved.keyset_id, reopened), _ORIGINAL)
            self.assertEqual(reopened._load("1" * 32), {"1": "first new record"})
            with self.assertRaises(KeysetNotFoundError):
                reopened._load("2" * 32)

    def test_mid_wal_corruption_fails_closed_and_checkpoint_restores(self):
        key = b"f" * 32
        with RocksDBKeysetStore(self.path, key=key) as store:
            saved = veil(_ORIGINAL, store)
            backup = store.create_checkpoint(self.directory)

        wal_path, first_record_end = self._write_two_wal_records_before_exit()
        offset = first_record_end - 1
        with wal_path.open("r+b") as wal:
            wal.seek(offset)
            byte = wal.read(1)
            wal.seek(offset)
            wal.write(bytes([byte[0] ^ 1]))

        before = {file.name: file.read_bytes() for file in self.path.iterdir()}
        with self.assertRaisesRegex(Exception, "[Cc]orruption"):
            RocksDBKeysetStore(self.path, key=key)
        self.assertEqual(
            {file.name: file.read_bytes() for file in self.path.iterdir()}, before
        )
        with RocksDBKeysetStore(backup, key=key) as restored:
            self.assertEqual(unveil(saved.text, saved.keyset_id, restored), _ORIGINAL)

    def test_does_not_occupy_a_sqlite_sidecar_path(self):
        source = self.directory / "legacy.sqlite3"
        legacy = SQLiteKeysetStore(source, plaintext=True)
        result = veil(_ORIGINAL, legacy)
        for suffix in ("-journal", "-WAL", "-shm. "):
            with self.subTest(suffix=suffix):
                sidecar = source.with_name(source.name + suffix)
                with self.assertRaisesRegex(ValueError, "sidecar suffix"):
                    RocksDBKeysetStore(sidecar, key=self.key)
                self.assertFalse(sidecar.exists())
        updated = veil(_OTHER, legacy)
        self.assertEqual(unveil(result.text, result.keyset_id, legacy), _ORIGINAL)
        self.assertEqual(unveil(updated.text, updated.keyset_id, legacy), _OTHER)

    @unittest.skipUnless(find_spec("openpyxl"), "Install the xlsx extra")
    def test_works_through_xlsx_adapter(self):
        from openpyxl import Workbook, load_workbook
        from veilkit import xlsx

        workbook = Workbook()
        workbook.active.append(["Contact", "Count"])
        workbook.active.append([_ORIGINAL, 17])
        source = BytesIO()
        workbook.save(source)
        workbook.close()
        with RocksDBKeysetStore(self.path, key=self.key) as store:
            masked = xlsx.veil(source.getvalue(), store)
        with RocksDBKeysetStore(self.path, key=self.key) as reopened:
            recovered = xlsx.unveil(masked.data, masked.keyset_id, reopened)
        with closing(load_workbook(BytesIO(recovered))) as restored:
            self.assertEqual(restored.active["A2"].value, _ORIGINAL)
            self.assertEqual(restored.active["B2"].value, 17)
