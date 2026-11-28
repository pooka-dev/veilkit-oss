"""Measure durable, authenticated local storage of immutable keysets."""

from __future__ import annotations

import argparse
import os
import random
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import perf_counter_ns
from uuid import UUID, uuid4

from veilkit import RocksDBKeysetStore, SQLiteKeysetStore
from veilkit._keyset_crypto import _KEY_SALT_BYTES, _KeysetCipher
from veilkit._store import _INSERT_ENCRYPTED

from .run import _dump_report, _environment, measure_case, nearest_rank
from .workloads import Case

_SETTINGS = {
    "sqlite-current": "Unmodified SQLiteKeysetStore with default rollback journal",
    "sqlite-wal": "Persistent connection, WAL, synchronous=FULL",
    "sqlite-wal-full": "Persistent WAL with synchronous=FULL and macOS fullfsync for commits and checkpoints",
    "lmdb": "sync=True, metasync=True, writemap=False, lock=True",
    "rocksdb": "RocksDict raw_mode, WAL, sync=True, use_fsync=True",
    "files": "File fsync, exclusive hard-link publication, directory fsync on POSIX",
    "files-full": "File fsync and exclusive publication, directory fsync, then macOS F_FULLFSYNC",
    "rocks-veilkit": "RocksDBKeysetStore with synchronous raw writes, orjson dense encoding and AES-GCM",
}

Save = Callable[[str, tuple[str, ...]], None]
Load = Callable[[str], dict[str, str]]


@contextmanager
def _lmdb(path: Path) -> Iterator[tuple[Callable, Callable]]:
    import lmdb

    with lmdb.open(
        str(path), subdir=False, map_size=1 << 30, mode=0o600, max_spare_txns=0
    ) as environment:

        def put(key: bytes, payload: bytes) -> None:
            with environment.begin(write=True) as transaction:
                if not transaction.put(key, payload, overwrite=False):
                    raise FileExistsError("The benchmark key already exists.")

        def get(key: bytes) -> bytes:
            with environment.begin() as transaction:
                payload = transaction.get(key)
                if payload is None:
                    raise KeyError(key)
                return payload

        yield put, get


@contextmanager
def _rocksdb(path: Path) -> Iterator[tuple[Callable, Callable]]:
    from rocksdict import Options, Rdict, WriteOptions

    options = Options(raw_mode=True)
    options.create_if_missing(True)
    options.set_use_fsync(True)
    sync = WriteOptions()
    sync.sync = True
    with closing(Rdict(str(path), options)) as database:
        database.set_write_options(sync)
        yield database.put, database.__getitem__


@contextmanager
def _files(path: Path, *, full: bool = False) -> Iterator[tuple[Callable, Callable]]:
    path.mkdir(mode=0o700, exist_ok=True)
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:

        def put(key: bytes, payload: bytes) -> None:
            target = path / key.hex()
            with NamedTemporaryFile(dir=path, delete=False) as handle:
                stage = Path(handle.name)
                try:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.link(stage, target)
                finally:
                    stage.unlink()
                os.fsync(descriptor)
                if full:
                    import fcntl

                    fcntl.fcntl(handle.fileno(), fcntl.F_FULLFSYNC)

        def get(key: bytes) -> bytes:
            return (path / key.hex()).read_bytes()

        yield put, get
    finally:
        os.close(descriptor)


@contextmanager
def _store(kind: str, path: Path, key: bytes) -> Iterator[tuple[Save, Load]]:
    if kind == "rocks-veilkit":
        with RocksDBKeysetStore(path, key=key) as store:
            yield store._save, store._load
        return
    if kind == "sqlite-current":
        store = SQLiteKeysetStore(path, key=key)
        yield store._save, store._load
        return
    if kind.startswith("sqlite-wal"):
        store = SQLiteKeysetStore(path, key=key)
        with closing(store._connect()) as connection:
            assert connection.execute("PRAGMA journal_mode = WAL").fetchone() == (
                "wal",
            )
            connection.execute("PRAGMA synchronous = FULL")
            assert connection.execute("PRAGMA synchronous").fetchone() == (2,)
            if kind == "sqlite-wal-full":
                connection.execute("PRAGMA fullfsync = ON")
                connection.execute("PRAGMA checkpoint_fullfsync = ON")
                assert connection.execute("PRAGMA fullfsync").fetchone() == (1,)
            cipher = store._cipher
            assert cipher is not None

            def save(keyset_id: str, originals: tuple[str, ...]) -> None:
                payload = cipher.seal(keyset_id, tuple(enumerate(originals, 1)))
                connection.execute("BEGIN IMMEDIATE")
                try:
                    store._require_current_schema(connection)
                    connection.execute(_INSERT_ENCRYPTED, (keyset_id, payload))
                    connection.execute("COMMIT")
                finally:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")

            def load(keyset_id: str) -> dict[str, str]:
                connection.execute("BEGIN")
                try:
                    store._require_current_schema(connection)
                    row = connection.execute(
                        "SELECT payload FROM keysets WHERE id = ?", (keyset_id,)
                    ).fetchone()
                    assert row is not None
                finally:
                    connection.execute("ROLLBACK")
                return {
                    str(ordinal): original
                    for ordinal, original in cipher.open(keyset_id, row[0])
                }

            yield save, load
        return

    if kind.startswith("files"):
        backing = _files(path, full=kind == "files-full")
    else:
        backing = {"lmdb": _lmdb, "rocksdb": _rocksdb}[kind](path)
    with backing as (put, get):
        if not _has_header(kind, path, get):
            salt = os.urandom(_KEY_SALT_BYTES)
            cipher = _KeysetCipher(key, salt)
            put(b"header", salt + cipher.new_key_check())
        else:
            header = get(b"header")
            cipher = _KeysetCipher(key, header[:_KEY_SALT_BYTES])
            cipher.verify_key_check(header[_KEY_SALT_BYTES:])

        def save(keyset_id: str, originals: tuple[str, ...]) -> None:
            payload = cipher.seal(keyset_id, tuple(enumerate(originals, 1)))
            put(bytes.fromhex(keyset_id), payload)

        def load(keyset_id: str) -> dict[str, str]:
            entries = cipher.open(keyset_id, get(bytes.fromhex(keyset_id)))
            return {str(ordinal): original for ordinal, original in entries}

        yield save, load


def _has_header(kind: str, path: Path, get: Callable) -> bool:
    if kind.startswith("files"):
        return (path / b"header".hex()).exists()
    try:
        return get(b"header") is not None
    except KeyError:
        return False


def _measure(kind: str, size: int, operation: str, args: argparse.Namespace) -> dict:
    originals = tuple(f"합성-{item}@example.invalid" for item in range(size))
    oracle = {str(i): value for i, value in enumerate(originals, 1)}
    fixture = "\n".join(originals).encode()
    with TemporaryDirectory(
        prefix="veilkit-kv-bench-", dir=args.directory
    ) as directory:
        path = Path(directory) / "keysets"
        key = os.urandom(32)
        initial_id = uuid4().hex
        with _store(kind, path, key) as (save, _):
            save(initial_id, originals)

        with ExitStack() as stack:
            if operation == "reopen":

                def read() -> dict[str, str]:
                    with _store(kind, path, key) as (_, load):
                        return load(initial_id)

                case = Case(fixture, oracle, read, lambda result: result == oracle)
            else:
                save, load = stack.enter_context(_store(kind, path, key))
                if operation == "read":
                    case = Case(
                        fixture,
                        oracle,
                        lambda: load(initial_id),
                        lambda result: result == oracle,
                    )
                else:

                    def write() -> str:
                        keyset_id = uuid4().hex
                        save(keyset_id, originals)
                        return keyset_id

                    case = Case(
                        fixture, oracle, write, lambda result: load(result) == oracle
                    )
            durations = measure_case(case, args.warmups, args.samples)
    return {
        "backend": kind,
        "originals": size,
        "operation": operation,
        "status": "verified",
        "fixture_sha256": case.fixture_sha256,
        "oracle_sha256": case.oracle_sha256,
        "samples_ns": durations,
        "p50_ns": nearest_rank(durations, 50),
        "p95_ns": nearest_rank(durations, 95),
    }


def _burst(kind: str, threads: int, args: argparse.Namespace) -> list[dict]:
    originals = ("합성-burst@example.invalid",)
    oracle = {"1": originals[0]}
    if args.id_order == "ordered":
        ids = [f"{number:032x}" for number in range(1, args.keysets + 1)]
    else:
        generator = random.Random(120995)
        ids = [
            UUID(int=generator.getrandbits(128), version=4).hex
            for _ in range(args.keysets)
        ]
    read_ids = list(ids)
    random.Random(120997).shuffle(read_ids)
    with (
        TemporaryDirectory(prefix="veilkit-kv-burst-", dir=args.directory) as directory,
        _store(kind, Path(directory) / "keysets", os.urandom(32)) as (save, load),
        ThreadPoolExecutor(max_workers=threads) as pool,
    ):

        def write(keyset_id: str) -> None:
            save(keyset_id, originals)

        def read(keyset_id: str) -> None:
            if load(keyset_id) != oracle:
                raise ValueError("The restored burst keyset differs from its oracle.")

        def run_segment(segment: list[str]) -> list[int]:
            durations = []
            for keyset_id in segment:
                start = perf_counter_ns()
                operation(keyset_id)
                durations.append(perf_counter_ns() - start)
            return durations

        results = []
        for name, operation, order in (("write", write, ids), ("read", read, read_ids)):
            start = perf_counter_ns()
            durations = [
                duration
                for segment in pool.map(
                    run_segment, (order[i::threads] for i in range(threads))
                )
                for duration in segment
            ]
            elapsed = perf_counter_ns() - start
            results.append(
                {
                    "backend": kind,
                    "threads": threads,
                    "keysets": args.keysets,
                    "id_order": args.id_order,
                    "originals_per_keyset": 1,
                    "operation": name,
                    "status": "verified",
                    "elapsed_ns": elapsed,
                    "operations_per_second": args.keysets * 1e9 / elapsed,
                    "samples_ns": durations,
                    "p50_ns": nearest_rank(durations, 50),
                    "p95_ns": nearest_rank(durations, 95),
                }
            )
        return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--warmups", type=int, default=10)
    parser.add_argument("--sizes", nargs="+", type=int, default=[1, 100, 1000, 10000])
    parser.add_argument("--backend", choices=tuple(_SETTINGS), action="append")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--threads", nargs="+", type=int)
    parser.add_argument("--keysets", type=int, default=10000)
    parser.add_argument("--id-order", choices=("random", "ordered"), default="random")
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 1 or args.warmups < 0 or min(args.sizes) < 1:
        parser.error("Expected positive sizes/samples and nonnegative warmups.")
    if args.threads:
        if min(args.threads) < 1 or args.keysets < max(args.threads):
            parser.error(
                "Expected a positive worker count and at least one keyset per worker."
            )
        backends = args.backend or ["sqlite-current", "rocks-veilkit"]
        if set(backends) - {"sqlite-current", "rocks-veilkit"}:
            parser.error(
                "Threaded workloads use the public SQLite or RocksDB implementation."
            )
    else:
        backends = args.backend or [
            kind
            for kind in _SETTINGS
            if kind != "rocks-veilkit"
            and (sys.platform == "darwin" or not kind.endswith("-full"))
            and (os.name == "posix" or not kind.startswith("files"))
        ]
    if args.reverse:
        backends = backends[::-1]
    if os.name != "posix" and any(kind.startswith("files") for kind in backends):
        parser.error("Select backends without 'files' on this platform.")
    if sys.platform != "darwin" and any(kind.endswith("-full") for kind in backends):
        parser.error("The '-full' variants add a macOS device flush.")
    environment = _environment()
    dependencies = ["cryptography"] + [
        package
        for package, available in (
            ("lmdb", "lmdb" in backends),
            ("rocksdict", bool({"rocksdb", "rocks-veilkit"} & set(backends))),
            ("orjson", "rocks-veilkit" in backends),
        )
        if available
    ]
    environment["dependencies"].update({name: version(name) for name in dependencies})
    started = datetime.now(UTC).isoformat()
    if args.threads:
        results = [
            result
            for threads in args.threads
            for kind in backends
            for result in _burst(kind, threads, args)
        ]
    else:
        results = [
            _measure(kind, size, operation, args)
            for size in args.sizes
            for operation in ("write", "read", "reopen")
            for kind in backends
        ]
    _dump_report(
        {
            "schema_version": 1,
            "started_utc": started,
            "finished_utc": datetime.now(UTC).isoformat(),
            "environment": environment,
            "settings": {kind: _SETTINGS[kind] for kind in backends},
            "clock": "perf_counter_ns",
            "percentile": "nearest_rank",
            "samples": args.keysets if args.threads else args.samples,
            "warmups": 0 if args.threads else args.warmups,
            "results": results,
        },
        args.out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
