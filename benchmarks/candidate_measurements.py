"""Collect verified synthetic candidate timings without overlapping other suites."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from sys import platform
from tempfile import gettempdir
from time import perf_counter_ns
from typing import Any

from .run import _dump_report, _environment, nearest_rank

TIMING_LOCK = Path(gettempdir()) / "veilkit-candidate-benchmarks.lock"


@contextmanager
def timing_lock(lock_path: Path = TIMING_LOCK):
    with lock_path.open("a+b") as lock:
        if platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def version_of(package: str) -> str:
    try:
        return version(package)
    except PackageNotFoundError:
        return "unavailable"


@dataclass(frozen=True)
class Candidate:
    name: str
    version: str
    operation: Callable[[], Any]
    verify: Callable[[Any], tuple[str, ...]]


def compare(
    candidates: tuple[Candidate, ...], samples: int, warmups: int
) -> list[dict]:
    """Rotate candidates per repetition and keep the raw timings of failed checks."""
    records = {
        candidate.name: {
            "candidate": candidate.name,
            "version": candidate.version,
            "samples_ns": [],
            "failed_checks": {},
        }
        for candidate in candidates
    }
    with timing_lock():
        for iteration in range(samples + warmups):
            offset = iteration % len(candidates)
            for candidate in (*candidates[offset:], *candidates[:offset]):
                record = records[candidate.name]
                if "error_type" in record:
                    continue
                try:
                    start = perf_counter_ns()
                    result = candidate.operation()
                    duration = perf_counter_ns() - start
                except Exception as error:  # noqa: BLE001
                    record["error_type"] = type(error).__name__
                    record["error"] = (
                        str(error).splitlines()[0][:240] if str(error) else ""
                    )
                    record["failed_iteration"] = iteration + 1
                    continue
                if iteration >= warmups:
                    record["samples_ns"].append(duration)
                try:
                    errors = candidate.verify(result)
                except Exception as error:  # noqa: BLE001
                    errors = (f"verification raised {type(error).__name__}",)
                if iteration >= warmups:
                    for error in errors:
                        checks = record["failed_checks"]
                        checks[error] = checks.get(error, 0) + 1
    for record in records.values():
        raw = record["samples_ns"]
        record["status"] = (
            "error"
            if "error_type" in record
            else "unqualified"
            if record["failed_checks"]
            else "verified"
        )
        if raw:
            record["p50_ns"] = nearest_rank(raw, 50)
            record["p95_ns"] = nearest_rank(raw, 95)
        record["sample_count"] = len(raw)
    return list(records.values())


def write_report(
    label: str, groups: list[dict], samples: int, warmups: int, output: Path
) -> None:
    _dump_report(
        {
            "schema_version": 1,
            "suite": label,
            "recorded_at_utc": datetime.now(UTC).isoformat(),
            "environment": _environment(),
            "samples_per_candidate": samples,
            "discarded_warmups": warmups,
            "percentiles": "nearest rank",
            "groups": groups,
        },
        output,
    )
