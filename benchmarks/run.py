"""Measure one warmed operation per sample and verify each result."""

import argparse
import json
import os
import platform
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from subprocess import DEVNULL, PIPE, SubprocessError, run
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import perf_counter_ns
from typing import Any

from .workloads import WORKLOADS, Case, Unavailable, Workload, tesseract_version


class VerificationError(RuntimeError):
    """The measured operation did not satisfy its correctness oracle."""


def nearest_rank(samples: Sequence[int], percentile: int) -> int:
    """Return the ceil(N * percentile / 100)-th sample in ascending order."""
    if not samples or not 1 <= percentile <= 100:
        raise ValueError("Expected nonempty samples and a percentile from 1 to 100.")
    index = (len(samples) * percentile + 99) // 100 - 1
    return sorted(samples)[index]


def measure_case(case: Case, warmups: int, samples: int) -> list[int]:
    durations: list[int] = []
    for index in range(warmups + samples):
        start = perf_counter_ns()
        result = case.operation()
        elapsed = perf_counter_ns() - start
        if not case.verify(result):
            raise VerificationError(
                "The operation output differs from its synthetic oracle."
            )
        if index >= warmups:
            durations.append(elapsed)
    return durations


def run_workload(
    identifier: str, workload: Workload, warmups: int, samples: int
) -> dict[str, Any]:
    record = {"id": identifier, "description": workload.description}
    with TemporaryDirectory(prefix="veilkit-bench-") as directory:
        try:
            case = workload.make_case(Path(directory))
        except Unavailable as error:
            return {**record, "status": "skipped", "reason": str(error)}
        except Exception as error:  # noqa: BLE001
            return {
                **record,
                "status": "failed",
                "phase": "prepare",
                "error_type": type(error).__name__,
            }

        record.update(
            fixture_basis=case.fixture_basis,
            fixture_sha256=case.fixture_sha256,
            oracle_sha256=case.oracle_sha256,
        )
        try:
            durations = measure_case(case, warmups, samples)
        except VerificationError as error:
            return {**record, "status": "failed", "reason": str(error)}
        except Exception as error:  # noqa: BLE001
            return {
                **record,
                "status": "failed",
                "phase": "measure",
                "error_type": type(error).__name__,
            }

    return {
        **record,
        "status": "ok",
        "operations_per_sample": 1,
        "samples_ns": durations,
        "p50_ns": nearest_rank(durations, 50),
        "p95_ns": nearest_rank(durations, 95),
    }


def _cpu_model() -> str | None:
    if sys.platform == "darwin":
        try:
            result = run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                stdout=PIPE,
                stderr=DEVNULL,
                check=True,
                text=True,
                timeout=2,
            )
            return result.stdout.strip() or None
        except (OSError, SubprocessError):
            return None
    if sys.platform == "linux":
        try:
            with Path("/proc/cpuinfo").open(encoding="utf-8") as cpuinfo:
                for line in cpuinfo:
                    key, _, value = line.partition(":")
                    if key.strip() == "model name":
                        return value.strip()
        except OSError:
            return None
    return platform.processor() or None


def _rss_bytes() -> int | None:
    if sys.platform not in ("darwin", "linux"):
        return None
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024


def _environment() -> dict[str, Any]:
    dependencies: dict[str, str | None] = {}
    for project in (
        "veilkit",
        "openpyxl",
        "defusedxml",
        "pypdf",
        "PyMuPDF",
        "reportlab",
        "python-docx",
        "lxml",
        "Pillow",
    ):
        try:
            dependencies[project] = version(project)
        except PackageNotFoundError:
            dependencies[project] = None
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "os": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "logical_cpus": os.cpu_count(),
        "cpu_model": _cpu_model(),
        "sqlite": sqlite3.sqlite_version,
        "tesseract": tesseract_version(),
        "dependencies": dependencies,
    }


def run_suite(identifiers: Sequence[str], warmups: int, samples: int) -> dict[str, Any]:
    if warmups < 0 or samples < 1:
        raise ValueError("Expected nonnegative warmups and at least one sample.")
    started = datetime.now(UTC).isoformat()
    environment = _environment()
    workloads = [
        run_workload(identifier, WORKLOADS[identifier], warmups, samples)
        for identifier in identifiers
    ]
    return {
        "schema_version": 1,
        "started_at_utc": started,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "environment": {**environment, "process_peak_rss_bytes": _rss_bytes()},
        "clock": "perf_counter_ns",
        "percentile": "nearest_rank",
        "samples": samples,
        "warmups": warmups,
        "workloads": workloads,
    }


def _dump_report(report: dict[str, Any], path: Path | None) -> None:
    if path is None:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list", action="store_true", help="Print available workload IDs."
    )
    parser.add_argument(
        "--workload",
        choices=tuple(WORKLOADS),
        action="append",
        help="Select a workload (repeatable).",
    )
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--warmups", type=int, default=10)
    parser.add_argument(
        "--out", type=Path, help="Write JSON to this file. Defaults to stdout."
    )
    arguments = parser.parse_args(argv)
    if arguments.list:
        print("\n".join(WORKLOADS))
        return 0
    if arguments.samples < 1 or arguments.warmups < 0:
        parser.error("Expected nonnegative warmups and at least one sample.")

    identifiers = tuple(dict.fromkeys(arguments.workload or WORKLOADS))
    report = run_suite(identifiers, arguments.warmups, arguments.samples)
    _dump_report(report, arguments.out)
    return int(any(row["status"] == "failed" for row in report["workloads"]))


if __name__ == "__main__":
    raise SystemExit(main())
