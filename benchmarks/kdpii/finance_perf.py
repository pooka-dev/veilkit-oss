"""Compare fixed synthetic detector workloads with an archived baseline package."""

import argparse
import importlib.util
import math
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import veilkit

from benchmarks.ko_prose.benchmark import workloads

MIXED = "demo@example.test 010-1234-5678 900101-1234567 카드번호 4111-1111-1111-1111 계좌 119-77-123456 IP 192.0.2.1\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "baseline_package",
        type=Path,
        help="directory containing the archived veilkit __init__.py",
    )
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location(
        "baseline_veilkit",
        args.baseline_package / "__init__.py",
        submodule_search_locations=[str(args.baseline_package)],
    )
    baseline = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = baseline
    spec.loader.exec_module(baseline)

    common = workloads()
    mixed = MIXED * (120_000 // len(MIXED.encode()))
    inputs = {
        "120 KB six identifiers": mixed,
        "1 MiB no matches": common["ascii_1mib_clear"][0],
        "1 MiB dense email": common["ascii_1mib_dense_email"][0],
    }
    detectors = (baseline.detect, veilkit.detect)
    for name, text in inputs.items():
        signature = []
        for detector in detectors:
            signature.append([(hit.start, hit.end, hit.kind) for hit in detector(text)])
        if signature[0] != signature[1]:
            raise AssertionError(
                "the benchmark workload does not yield equivalent results"
            )

        samples = [[], []]
        for index in range(32):
            for column in (0, 1) if index % 2 == 0 else (1, 0):
                start = perf_counter_ns()
                matches = detectors[column](text)
                elapsed = (perf_counter_ns() - start) / 1e6
                if index >= 2:
                    samples[column].append(elapsed)
                del matches
        before, after = (
            sorted(sample)[math.ceil(len(sample) * 0.95) - 1] for sample in samples
        )
        print(
            f"{name} ({len(text.encode()):,} bytes): p95 {before:.2f} → {after:.2f} ms "
            f"({after / before - 1:+.1%}), p50 {median(samples[0]):.2f} → {median(samples[1]):.2f} ms",
            flush=True,
        )


if __name__ == "__main__":
    main()
