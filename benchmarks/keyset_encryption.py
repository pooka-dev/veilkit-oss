"""Compare plaintext and encrypted keyset writes and reopened reads."""

import argparse
from functools import partial
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from secrets import token_bytes
from uuid import uuid4

from veilkit import SQLiteKeysetStore

from .run import _dump_report, _environment, run_workload
from .workloads import Case, Workload


def _prepare(directory: Path, *, size: int, encrypted: bool, operation: str) -> Case:
    originals = tuple(f"record-{number}@example.invalid" for number in range(size))
    oracle = {str(index): value for index, value in enumerate(originals, start=1)}
    fixture = "\n".join(originals).encode()
    path = directory / "keysets.sqlite3"
    settings = {"key": token_bytes(32)} if encrypted else {"plaintext": True}
    store = SQLiteKeysetStore(path, **settings)

    if operation == "write":

        def write() -> str:
            keyset_id = uuid4().hex
            store._save(keyset_id, originals)
            return keyset_id

        def verify_write(keyset_id: str) -> bool:
            return store._load(keyset_id) == oracle

        return Case(fixture, oracle, write, verify_write)

    keyset_id = uuid4().hex
    store._save(keyset_id, originals)

    def read() -> dict[str, str]:
        reopened = SQLiteKeysetStore(path, **settings)
        return reopened._load(keyset_id)

    def verify_read(entries: dict[str, str]) -> bool:
        return entries == oracle

    return Case(fixture, oracle, read, verify_read)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--warmups", type=int, default=10)
    parser.add_argument("--encrypted-first", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.samples < 1 or args.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups.")
    if find_spec("cryptography") is None:
        parser.error("Install veilkit[encryption] to compare storage modes.")

    environment = _environment()
    environment["dependencies"]["cryptography"] = version("cryptography")
    workloads = []
    for size in (2, 128):
        for operation in ("write", "reopen_read"):
            for encrypted in (args.encrypted_first, not args.encrypted_first):
                mode = "encrypted" if encrypted else "plaintext"
                identifier = f"{size}.{operation}.{mode}"
                workload = Workload(
                    f"{operation} a {size}-value {mode} keyset",
                    partial(
                        _prepare, size=size, encrypted=encrypted, operation=operation
                    ),
                )
                workloads.append(
                    run_workload(identifier, workload, args.warmups, args.samples)
                )

    report = {
        "schema_version": 1,
        "environment": environment,
        "clock": "perf_counter_ns",
        "percentile": "nearest_rank",
        "samples": args.samples,
        "warmups": args.warmups,
        "workloads": workloads,
    }
    _dump_report(report, args.out)
    return 0 if all(workload["status"] == "ok" for workload in workloads) else 1


if __name__ == "__main__":
    raise SystemExit(main())
