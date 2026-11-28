"""Measure verified service and queue latency for a burst of local jobs."""

import argparse
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from sqlite3 import Error as SQLiteError
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns
from typing import Any

from veilkit import KeysetNotFoundError, SQLiteKeysetStore, pseudonymize, restore

from .run import _dump_report, _environment, nearest_rank
from .workloads import WORKLOADS, Case

_WORKLOADS = ("detect.medium", "sqlite.roundtrip")
_PHONE = "010-0000-0000"


@dataclass(frozen=True, slots=True)
class _Sample:
    service_ns: int
    queue_ns: int
    finished_ns: int
    output: Any = field(repr=False)
    error: str | None = None


def _sample(case: Case, queued_ns: int, ready: Barrier | None = None) -> _Sample:
    if ready is not None:
        ready.wait()
    started_ns = perf_counter_ns()
    try:
        output = case.operation()
    except (KeysetNotFoundError, OSError, SQLiteError, ValueError) as error:
        finished_ns = perf_counter_ns()
        return _Sample(
            finished_ns - started_ns,
            started_ns - queued_ns,
            finished_ns,
            None,
            type(error).__name__,
        )
    finished_ns = perf_counter_ns()
    return _Sample(
        finished_ns - started_ns, started_ns - queued_ns, finished_ns, output
    )


def _sqlite_cases(directory: Path, jobs: range) -> list[Case]:
    path = directory / "keysets.sqlite3"
    store = SQLiteKeysetStore(path, plaintext=True)
    seen_keysets: set[str] = set()

    def case_for(job: int) -> Case:
        email = f"batch-{job}@example.invalid"
        original = f"연락처 {email} / {_PHONE}\n일반 안내 문장\n" * 40
        expected = original.replace(email, "{email}").replace(_PHONE, "{phone}")

        def operation() -> tuple[str, str, str]:
            protected = pseudonymize(original, store)
            reopened = SQLiteKeysetStore(path, plaintext=True)
            recovered = restore(protected.text, protected.keyset_id, reopened)
            return protected.text, protected.keyset_id, recovered

        def verify(result: tuple[str, str, str]) -> bool:
            masked, keyset, recovered = result
            exact_mask = expected.format(
                email=f"[[veilkit:{keyset}:1]]", phone=f"[[veilkit:{keyset}:2]]"
            )
            if keyset in seen_keysets or masked != exact_mask or recovered != original:
                return False
            seen_keysets.add(keyset)
            return True

        return Case(
            original.encode("utf-8"),
            {"masked": expected, "recovered": original, "distinct_keyset": True},
            operation,
            verify,
        )

    return [case_for(job) for job in jobs]


def _cases(identifier: str, directory: Path, workers: int, samples: int) -> list[Case]:
    if identifier == "sqlite.roundtrip":
        return _sqlite_cases(directory, range(-workers, samples))
    return [WORKLOADS[identifier].make_case(directory)] * (workers + samples)


def _failures(cases: Sequence[Case], results: Sequence[_Sample]) -> Counter[str]:
    failures: Counter[str] = Counter()
    for case, result in zip(cases, results, strict=True):
        if result.error:
            failures[result.error] += 1
        elif not case.verify(result.output):
            failures["VerificationError"] += 1
    return failures


def run_setting(identifier: str, workers: int, samples: int) -> dict[str, Any]:
    """Run one fixed-size burst with every worker warmed before submission."""
    if workers < 1 or samples < 1:
        raise ValueError("Expected positive workers and samples")
    with TemporaryDirectory(prefix="veilkit-pressure-") as directory:
        cases = _cases(identifier, Path(directory), workers, samples)
        warmups, measured = cases[:workers], cases[workers:]
        metadata = {
            "id": identifier,
            "workers": workers,
            "warmups": workers,
            "fixture_sha256": sha256(
                "".join(case.fixture_sha256 for case in measured).encode("ascii")
            ).hexdigest(),
            "oracle_sha256": sha256(
                "".join(case.oracle_sha256 for case in measured).encode("ascii")
            ).hexdigest(),
            "samples_requested": samples,
        }
        ready = Barrier(workers, timeout=30)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            warm_jobs = [
                pool.submit(_sample, case, perf_counter_ns(), ready) for case in warmups
            ]
            warm_errors = _failures(warmups, [job.result() for job in warm_jobs])
            if warm_errors:
                return {
                    **metadata,
                    "status": "failed",
                    "stage": "warmup",
                    "samples_verified": 0,
                    "failures": dict(warm_errors),
                }

            batch_started = perf_counter_ns()
            jobs = [pool.submit(_sample, case, perf_counter_ns()) for case in measured]
            results = [job.result() for job in jobs]
            batch_ns = max(result.finished_ns for result in results) - batch_started
        errors = _failures(measured, results)

    verified = len(results) - sum(errors.values())
    if errors:
        return {
            **metadata,
            "status": "failed",
            "stage": "measurement",
            "samples_verified": verified,
            "failures": dict(errors),
        }

    service = [result.service_ns for result in results]
    queue = [result.queue_ns for result in results]
    inclusive = [work + wait for work, wait in zip(service, queue, strict=True)]
    return {
        **metadata,
        "status": "ok",
        "samples_verified": verified,
        "batch_wall_ns": batch_ns,
        "throughput_ops_per_second": verified * 1_000_000_000 / batch_ns,
        "service_samples_ns": service,
        "queue_samples_ns": queue,
        "queue_inclusive_samples_ns": inclusive,
        "service_p50_ns": nearest_rank(service, 50),
        "service_p95_ns": nearest_rank(service, 95),
        "queue_inclusive_p95_ns": nearest_rank(inclusive, 95),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", action="append", choices=_WORKLOADS)
    parser.add_argument(
        "--workers", type=int, action="append", help="Thread count (repeatable)."
    )
    parser.add_argument("--samples", type=int, default=120)
    parser.add_argument("--out", type=Path, help="JSON output path (default stdout).")
    args = parser.parse_args(argv)
    worker_counts = tuple(dict.fromkeys(args.workers or (1, 4, 8)))
    if args.samples < 1 or any(value < 1 for value in worker_counts):
        parser.error("Expected positive samples and worker counts.")

    started = datetime.now(UTC).isoformat()
    rows = [
        run_setting(workload, count, args.samples)
        for workload in dict.fromkeys(args.workload or _WORKLOADS)
        for count in worker_counts
    ]
    report = {
        "schema_version": 1,
        "started_at_utc": started,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "environment": _environment(),
        "clock": "perf_counter_ns",
        "percentile": "nearest_rank",
        "concurrency": "thread_pool_fixed_size_burst",
        "service_interval": "worker operation start to completion",
        "queue_interval": "submission to worker operation start",
        "workloads": rows,
    }
    _dump_report(report, args.out)
    return int(any(row["status"] != "ok" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
