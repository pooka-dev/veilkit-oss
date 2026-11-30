"""Measure the opt-in delta on the frozen 018 workloads, with or without inference."""

import argparse
import hashlib
import json
import os
import platform
import resource
import time
from pathlib import Path

from cpu_candidate_perf import FIXTURES, get_fixture, offline_evidence, stats

from ..generalization.candidates import Candidate
from ..generalization.fp_reduction import OPTIONS
from .compare import PROFILES
from .review import review_plan


def measure(profile, option, bundle, name, replay, pairs):
    text = get_fixture(name)
    baseline = Candidate(profile, bundle)
    candidate = Candidate(profile, bundle, fp_reduction=option)
    if replay:
        first = time.perf_counter()
        frozen = tuple(baseline.model(text))
        inference_ms = (time.perf_counter() - first) * 1000
        baseline.model = candidate.model = lambda _: frozen
    else:
        inference_ms = None
        candidate.model = baseline.model

    arms = {"off": baseline, "on": candidate}
    samples = {arm: {"wall_ms": [], "cpu_ms": []} for arm in arms}
    digests = {}
    loads = []
    for trial in range(pairs + 2):
        names = tuple(arms) if not trial % 2 else tuple(reversed(arms))
        load_before = os.getloadavg()[0]
        for arm in names:
            wall, cpu = time.perf_counter(), time.process_time()
            plan = review_plan(arms[arm], text, policy_version=f"024/perf/{arm}")
            cpu_ms = (time.process_time() - cpu) * 1000
            wall_ms = (time.perf_counter() - wall) * 1000
            payload = [
                (match.start, match.end, match.kind, match.sources)
                for match in plan.candidates
            ]
            digest = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
            if digests.setdefault(arm, digest) != digest:
                raise ValueError(f"Unstable {name} review output for {arm}")
            if trial >= 2:
                samples[arm]["wall_ms"].append(wall_ms)
                samples[arm]["cpu_ms"].append(cpu_ms)
        if trial >= 2:
            loads.append([load_before, os.getloadavg()[0]])

    summary = {
        arm: {metric: stats(values) for metric, values in timings.items()}
        for arm, timings in samples.items()
    }
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "profile": profile,
        "option": option,
        "workload": name,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "mode": "replay" if replay else "full",
        "preparation_inference_ms": inference_ms,
        "output_sha256": digests,
        "warmup_pairs": 2,
        "pairs": pairs,
        "samples": samples,
        "one_minute_load": loads,
        "summary": summary,
        "p95_wall_change_pct": (
            summary["on"]["wall_ms"]["p95"] / summary["off"]["wall_ms"]["p95"] - 1
        )
        * 100,
        "p95_cpu_change_pct": (
            summary["on"]["cpu_ms"]["p95"] / summary["off"]["cpu_ms"]["p95"] - 1
        )
        * 100,
        "peak_rss_bytes": rss if platform.system() == "Darwin" else rss * 1024,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--fp-reduction", required=True, choices=OPTIONS)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--workload", required=True, choices=FIXTURES)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--pairs", type=int, default=30)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    network = offline_evidence(None)
    result = measure(
        args.profile,
        args.fp_reduction,
        args.bundle,
        args.workload,
        args.replay,
        args.pairs,
    )
    result["network"] = network
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
