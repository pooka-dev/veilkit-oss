"""Measure the 018 load-screened r6/r7 011 review paths on matching inputs."""

import argparse
import json
import time
from pathlib import Path

from ..cpu_candidate_perf import P95_BUDGET_PCT, offline_evidence
from ..generalization.round6_policy import PROFILE as R6
from ..generalization.round6_policy import Round6Candidate
from ..generalization.round7_policy import PROFILE, Round7Candidate
from .performance import measure

WORKLOADS = (
    "korean_10000_chars",
    "korean_mixed_1mib",
    "ascii_1mib_clear",
    "ascii_1mib_dense_email",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--workload", choices=WORKLOADS, default=WORKLOADS[0])
    parser.add_argument("--source", required=True)
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    network = offline_evidence(None)
    cold_init_ms = {}

    def prepare(_text, _quiet_window):
        arms = {}
        arm_types = (("off", Round6Candidate), ("on", Round7Candidate))
        for name, candidate in reversed(arm_types) if args.reverse else arm_types:
            started = time.perf_counter()
            arms[name] = candidate(args.bundle)
            cold_init_ms[name] = (time.perf_counter() - started) * 1000
        return arms, None

    report = measure(
        "B-public",
        PROFILE,
        args.bundle,
        args.workload,
        False,
        30,
        args.wait_seconds,
        prepare_arms=prepare,
    )
    report.update(
        source=args.source,
        reference=R6,
        network=network,
        cold_init_ms=cold_init_ms,
        warm_p95_budget_met=report["p95_wall_change_pct"] <= P95_BUDGET_PCT,
    )
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
