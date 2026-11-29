"""Measure cold and warm CPU latency of a single candidate in a fresh process."""

import argparse
import hashlib
import json
import math
import platform
import resource
import statistics
import sys
import time
from pathlib import Path

from ..benchmark import KOREAN_LINE, ONE_MIB, workloads
from .candidates import PROFILES, Candidate


def korean_1mib():
    count, padding = divmod(ONE_MIB, len(KOREAN_LINE.encode()))
    return KOREAN_LINE * count + " " * padding


def measure(candidate, text, samples, warmups):
    def one():
        start = time.perf_counter_ns()
        result = candidate(text)
        return (time.perf_counter_ns() - start) / 1e6, result

    first, expected = one()
    if any(not 0 <= match.start < match.end <= len(text) for match in expected):
        raise ValueError("Invalid output span")
    warm_ms = []
    for trial in range(warmups + samples):
        duration, result = one()
        if result != expected:
            raise ValueError("Detector output changed between samples")
        if trial >= warmups:
            warm_ms.append(duration)
    data = text.encode()
    return {
        "bytes": len(data),
        "chars": len(text),
        "sha256": hashlib.sha256(data).hexdigest(),
        "matches": len(expected),
        "first_ms": first,
        "warmups": warmups,
        "sample_ms": warm_ms,
        "warm_p50_ms": statistics.median(warm_ms),
        "warm_p95_ms": sorted(warm_ms)[math.ceil(samples * 0.95) - 1],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES[2:], required=True)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument(
        "--workload", choices=(*workloads(), "korean_1mib"), required=True
    )
    parser.add_argument("--samples", type=int)
    args = parser.parse_args()
    if args.samples is not None and args.samples < 1:
        parser.error("--samples must be positive")
    if args.workload == "korean_1mib":
        text, samples, warmups = korean_1mib(), 5, 1
    else:
        text, _, samples, warmups = workloads()[args.workload]
    start = time.perf_counter_ns()
    candidate = Candidate(args.profile, args.bundle)
    init = (time.perf_counter_ns() - start) / 1e6
    result = measure(candidate, text, args.samples or samples, warmups)
    result.update(
        initialization_ms=init,
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
        platform=platform.platform(),
        python=platform.python_version(),
        profile=args.profile,
        workload=args.workload,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
