"""Measure fixed synthetic detector workloads on one CPU host."""

import argparse
import hashlib
import json
import math
import platform
import statistics
import sys
import time

ONE_MIB = 1 << 20
PLAIN_LINE = "Public information remains clear.\n"
LATE_EMAIL = "contact@example.org"
DENSE_LINE = "Email: audit.01@example.test \n"
KOREAN_LINE = "작성자 김다온 님은 종이별연구소 자료를 읽었다. 장소는 서울시 성북구 달빛길 45이다.\n"
LOG_LINE = (
    "2026-12-11T09:15:02Z INFO worker-3 status=200 duration_ms=42 "
    "bytes=1532 path=/api/v1/items/1042\n"
)
CSV_LINE = "1042,2026-12-11,42.50,EUR,shipped\n"


def repeat_to(text, length):
    return (text * (length // len(text) + 1))[:length]


def workloads():
    suffix = " " + LATE_EMAIL
    dense_count = ONE_MIB // len(DENSE_LINE)
    dense = (DENSE_LINE * dense_count).ljust(ONE_MIB, " ")
    korean_count = 10_000 // len(KOREAN_LINE)
    korean = (KOREAN_LINE * korean_count).ljust(10_000, " ")
    return {
        "ascii_1mib_clear": (repeat_to(PLAIN_LINE, ONE_MIB), 0, 60, 10),
        "ascii_1mib_late_email": (
            repeat_to(PLAIN_LINE, ONE_MIB - len(suffix)) + suffix,
            1,
            60,
            10,
        ),
        "ascii_1mib_dense_email": (dense, dense_count, 20, 2),
        "korean_10000_chars": (korean, korean_count * 3, 20, 2),
        "ascii_1mib_log": (repeat_to(LOG_LINE, ONE_MIB), 0, 20, 2),
        "ascii_1mib_csv": (repeat_to(CSV_LINE, ONE_MIB), 0, 20, 2),
    }


def measure(call, text, expected_count, runs, warmups):
    def sample():
        started = time.perf_counter_ns()
        matches = call(text)
        return (time.perf_counter_ns() - started) / 1e6, matches

    first_ms, expected = sample()
    if len(expected) != expected_count or any(
        not 0 <= match.start < match.end <= len(text) for match in expected
    ):
        raise AssertionError("Reference workload returned unexpected matches")
    durations = []
    for trial in range(warmups + runs):
        elapsed, result = sample()
        if result != expected:
            raise AssertionError("Detector output changed between samples")
        if trial >= warmups:
            durations.append(elapsed)
    data = text.encode()
    return {
        "chars": len(text),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "runs": runs,
        "warmups": warmups,
        "matches": len(expected),
        "first_ms": first_ms,
        "warm_ms_p50": statistics.median(durations),
        "warm_ms_p95": sorted(durations)[math.ceil(runs * 0.95) - 1],
    }


def main():
    import resource

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        choices=("default", "kr", "us", "multi", "ko-prose-multi"),
        required=True,
    )
    parser.add_argument(
        "--runs", type=int, help="Override runs per workload for a smoke check"
    )
    args = parser.parse_args()
    if args.runs is not None and args.runs < 1:
        parser.error("--runs must be positive")

    starts = time.perf_counter_ns()
    import veilkit
    from veilkit import detect

    options = {"korean_prose": True} if args.profile == "ko-prose-multi" else {}
    if hasattr(veilkit, "Policy"):
        profiles = {
            "default": None,
            "kr": veilkit.Policy.kr(),
            "us": veilkit.Policy.us(),
            "multi": veilkit.Policy.for_regions("KR", "US", "UK", **options),
        }
    else:
        # Baseline for a 0.3 package on PYTHONPATH, where DetectionPolicy()
        # selected the KR region.
        legacy = veilkit.DetectionPolicy
        profiles = {
            "default": None,
            "kr": legacy(),
            "us": legacy(regions=("US",)),
            "multi": legacy(regions=("KR", "US", "UK"), **options),
        }
    policy = profiles["multi" if args.profile == "ko-prose-multi" else args.profile]
    initialization_ms = (time.perf_counter_ns() - starts) / 1e6
    results = {}
    for label, (text, expected, runs, warmups) in workloads().items():
        if label == "korean_10000_chars" and args.profile != "ko-prose-multi":
            expected = 0
        results[label] = measure(
            lambda value: detect(value, policy=policy),
            text,
            expected,
            args.runs or runs,
            warmups,
        )
    print(
        json.dumps(
            {
                "profile": args.profile,
                "policy_api": type(policy or profiles["kr"]).__name__,
                "platform": platform.platform(),
                "python": sys.version.split()[0],
                "initialization_ms": initialization_ms,
                "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                * (1 if sys.platform == "darwin" else 1024),
                "workloads": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
