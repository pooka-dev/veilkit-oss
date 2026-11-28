"""Exercise keyset storage across threads and launched worker processes."""

import argparse
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import nullcontext
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import Any

from veilkit import (
    KeysetNotFoundError,
    KeysetStore,
    RocksDBKeysetStore,
    SQLiteKeysetStore,
    pseudonymize,
    restore,
)

from .run import _dump_report, _environment

_FIXTURE_KEY = b"k" * 32
_PROCESS_GATE: Barrier | None = None


def _round_trips(store: KeysetStore, worker: int, keysets: int) -> int:
    for index in range(keysets):
        original = f"Contact fixture-{worker}-{index}@example.invalid"
        masked = pseudonymize(original, store)
        assert original != masked.text and masked.keyset_id
        assert restore(masked.text, masked.keyset_id, store) == original
    return keysets


def _set_process_gate(gate: Barrier) -> None:
    global _PROCESS_GATE
    _PROCESS_GATE = gate


def _process_round_trip(
    mode: str, directory: Path, worker: int, keysets: int
) -> tuple[int, int]:
    assert _PROCESS_GATE is not None
    _PROCESS_GATE.wait(timeout=15)
    if mode == "rocks-shared":
        try:
            with RocksDBKeysetStore(directory, key=_FIXTURE_KEY):
                raise AssertionError("A second writer opened the active RocksDB path")
        except Exception as exc:
            if "lock" not in str(exc).lower():
                raise
            return os.getpid(), 0

    store = (
        RocksDBKeysetStore(directory / f"profile-{worker}", key=_FIXTURE_KEY)
        if mode == "rocks-isolated"
        else nullcontext(SQLiteKeysetStore(directory, key=_FIXTURE_KEY))
    )
    with store as opened:
        return os.getpid(), _round_trips(opened, worker, keysets)


def _process_case(mode: str, path: Path, workers: int, keysets: int) -> list[int]:
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=context,
        initializer=_set_process_gate,
        initargs=(context.Barrier(workers),),
    ) as executor:
        jobs = [
            executor.submit(_process_round_trip, mode, path, index, keysets)
            for index in range(workers)
        ]
        results = [job.result(timeout=30) for job in jobs]
    assert len({pid for pid, _ in results}) == workers
    return [count for _, count in results]


def _shared_sqlite_case(path: Path, workers: int, keysets: int) -> int:
    SQLiteKeysetStore(path, key=_FIXTURE_KEY)
    rounds = _process_case("sqlite-shared", path, workers, keysets)
    assert rounds == [keysets] * workers
    return sum(rounds)


def _run(directory: Path, workers: int, keysets: int) -> dict[str, Any]:
    checked: dict[str, int] = {}
    with RocksDBKeysetStore(directory / "shared.rocks", key=_FIXTURE_KEY) as store:
        gate = Barrier(workers)

        def run_thread(index: int) -> int:
            gate.wait(timeout=15)
            return _round_trips(store, index, keysets)

        with ThreadPoolExecutor(max_workers=workers) as executor:
            jobs = [executor.submit(run_thread, index) for index in range(workers)]
            checked["rocks_shared_handle_threads"] = sum(job.result() for job in jobs)

        results = _process_case(
            "rocks-shared", directory / "shared.rocks", workers, keysets
        )
        assert results == [0] * workers
        checked["rocks_shared_directory_rejected_workers"] = len(results)

        with RocksDBKeysetStore(directory / "second.rocks", key=_FIXTURE_KEY) as second:
            masked = pseudonymize("fixture@example.invalid", store)
            try:
                restore(masked.text, masked.keyset_id, second)
            except KeysetNotFoundError:
                checked["rocks_cross_directory_missing_keysets"] = 1
            else:
                raise AssertionError("A keyset was found in a different store")

    checked["sqlite_shared_file_processes"] = _shared_sqlite_case(
        directory / "shared.sqlite3", workers, keysets
    )
    checked["rocks_separate_directories_processes"] = sum(
        _process_case("rocks-isolated", directory, workers, keysets)
    )

    for case in (
        "rocks_shared_handle_threads",
        "sqlite_shared_file_processes",
        "rocks_separate_directories_processes",
    ):
        assert checked[case] == workers * keysets
    return {"workers": workers, "keysets_per_worker": keysets, "verified": checked}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--keysets", type=int, default=50)
    parser.add_argument(
        "--sqlite-only", action="store_true", help="Exercise only encrypted SQLite."
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.workers < 2 or args.keysets < 1:
        parser.error("Use at least two workers and one keyset per worker.")

    with TemporaryDirectory(prefix="veilkit-keyset-concurrency-") as temporary:
        directory = Path(temporary)
        if args.sqlite_only:
            count = _shared_sqlite_case(
                directory / "shared.sqlite3", args.workers, args.keysets
            )
            results = {
                "workers": args.workers,
                "keysets_per_worker": args.keysets,
                "verified": {"sqlite_shared_file_processes": count},
            }
        else:
            results = _run(directory, args.workers, args.keysets)
    dependencies = (
        ("cryptography",)
        if args.sqlite_only
        else ("cryptography", "orjson", "rocksdict")
    )
    environment = _environment()
    environment["dependencies"].update({name: version(name) for name in dependencies})
    _dump_report(
        {"schema_version": 1, "environment": environment, **results},
        args.out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
