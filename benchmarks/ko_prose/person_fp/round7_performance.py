"""Measure the 018 load-screened r6/r7 011 review paths on matching inputs."""

import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace

from ..cpu_candidate_perf import P95_BUDGET_PCT, offline_evidence
from ..generalization.round6_policy import PROFILE as R6
from ..generalization.round6_policy import Round6Candidate
from ..generalization.round7_policy import PROFILE, Round7Candidate
from .performance import measure
from .review import review_plan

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
    parser.add_argument(
        "--replay",
        action="store_true",
        help="Replay shared model output for 1 MiB policy timing",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")
    network = offline_evidence(None)
    cold_init_ms = {}
    first_plan_ms = {}

    def prepare(text, quiet_window):
        arms = {}
        arm_types = (("off", Round6Candidate), ("on", Round7Candidate))
        for name, candidate in reversed(arm_types) if args.reverse else arm_types:
            quiet_window()
            started = time.perf_counter()
            arms[name] = candidate(args.bundle)
            cold_init_ms[name] = (time.perf_counter() - started) * 1000
        preparation_inference_ms = None
        if args.replay:
            quiet_window()
            seeds = []
            started = time.perf_counter()
            scored = tuple(arms["off"].parent.model.scored(text, seeds=seeds))
            preparation_inference_ms = (time.perf_counter() - started) * 1000

            def replay(_text, *, seeds=None):
                if seeds is not None:
                    seeds.extend(frozen_seeds)
                return scored

            frozen_seeds = tuple(seeds)
            for candidate in arms.values():
                candidate.parent.model = SimpleNamespace(scored=replay)
            quiet_window()
        for name, candidate in arms.items():
            quiet_window()
            started = time.perf_counter()
            review_plan(candidate, text, policy_version=f"024/perf/{name}")
            first_plan_ms[name] = (time.perf_counter() - started) * 1000
            quiet_window()
        return arms, preparation_inference_ms

    report = measure(
        "B-public",
        PROFILE,
        args.bundle,
        args.workload,
        args.replay,
        30,
        args.wait_seconds,
        prepare_arms=prepare,
    )
    report.update(
        source=args.source,
        reference=R6,
        network=network,
        cold_init_ms=cold_init_ms,
        first_plan_ms=first_plan_ms,
        reverse=args.reverse,
        warm_p95_budget_met=report["p95_wall_change_pct"] <= P95_BUDGET_PCT,
    )
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
