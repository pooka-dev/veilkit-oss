"""Find expensive stages without using profiler timings as P95 samples."""

import argparse
import cProfile
import pstats
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from .run import VerificationError, _dump_report, _environment
from .workloads import WORKLOADS


def _source_name(filename: str) -> str:
    for prefix in ("packages/veilkit/src/", "site-packages/", "benchmarks/"):
        if prefix in filename:
            return prefix + filename.partition(prefix)[2]
    return Path(filename).name


def profile(identifiers: Sequence[str], iterations: int, limit: int) -> dict:
    records = []
    for identifier in identifiers:
        with TemporaryDirectory(prefix="veilkit-profile-") as directory:
            case = WORKLOADS[identifier].make_case(Path(directory))
            if not case.verify(case.operation()):
                raise VerificationError(f"Warmup failed for {identifier}")
            profiler = cProfile.Profile()
            for _ in range(iterations):
                profiler.enable()
                try:
                    result = case.operation()
                finally:
                    profiler.disable()
                if not case.verify(result):
                    raise VerificationError(f"Oracle mismatch in {identifier}")

        stats = pstats.Stats(profiler)
        timings = sorted(
            stats.stats.items(), key=lambda entry: entry[1][3], reverse=True
        )
        records.append(
            {
                "id": identifier,
                "fixture_sha256": case.fixture_sha256,
                "oracle_sha256": case.oracle_sha256,
                "iterations": iterations,
                "profiled_total_seconds": stats.total_tt,
                "cumulative_stages": [
                    {
                        "source": _source_name(source),
                        "line": line,
                        "function": name,
                        "calls": calls,
                        "self_seconds": self_time,
                        "cumulative_seconds": cumulative,
                    }
                    for (source, line, name), (
                        _,
                        calls,
                        self_time,
                        cumulative,
                        _,
                    ) in timings[:limit]
                ],
            }
        )
    return {
        "environment": _environment(),
        "clock": "cProfile",
        "workloads": records,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", action="append", choices=tuple(WORKLOADS))
    parser.add_argument("--iterations", type=int, default=12)
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.iterations < 1 or args.limit < 1:
        parser.error("Expected positive iterations and limit.")
    identifiers = tuple(dict.fromkeys(args.workload or WORKLOADS))
    _dump_report(profile(identifiers, args.iterations, args.limit), args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
