"""Measure the opt-in delta on the frozen 018 workloads, with or without inference."""

import argparse
import hashlib
import json
import os
import platform
import resource
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from ..cpu_candidate_perf import (
    FIXTURES,
    MAX_ONE_MINUTE_LOAD,
    get_fixture,
    offline_evidence,
    stats,
    wait_for_quiet_host,
    window_closed,
)

from ..generalization.candidates import Candidate, FP_REDUCTION_OPTIONS, RANKED_OPTIONS
from ..generalization.round3_policy import OPTIONS as R3_OPTIONS
from .compare import PROFILES
from .review import review_plan
from .round3_fixtures import pb_pairs

PB_WORKLOADS = ("pb_korean_10000_chars", "pb_korean_mixed_1mib")


def performance_text(name):
    if name not in PB_WORKLOADS:
        return get_fixture(name)
    contrast = "\n".join(row["text"] for row in pb_pairs()) + "\n"
    if name == "pb_korean_10000_chars":
        blocks, padding = divmod(10_000, len(contrast))
    else:
        contrast += "Public information remains clear.\n" * 30
        blocks, padding = divmod(1 << 20, len(contrast.encode()))
    return contrast * blocks + " " * padding


def require_quiet_host(load):
    if load > MAX_ONE_MINUTE_LOAD:
        raise SystemExit(
            f"018 sample deferred: one-minute load {load:.2f} exceeds {MAX_ONE_MINUTE_LOAD:g}"
        )
    return load


def _prepare_legacy(profile, option, bundle, text, replay, quiet_window, deadline):
    baseline = Candidate(profile, bundle)
    candidate = Candidate(profile, bundle, fp_reduction=option)
    if replay:
        quiet_window()
        first = time.perf_counter()
        if option in RANKED_OPTIONS:
            rescue = [] if option in R3_OPTIONS else None
            scored = tuple(baseline.model.scored(text, seeds=rescue))
            frozen = tuple(match for match, _ in scored)

            def replay_scored(_, *, seeds=None):
                if seeds is not None:
                    seeds.extend(rescue)
                return scored

            candidate.model = SimpleNamespace(scored=replay_scored)
        else:
            frozen = tuple(baseline.model(text))
            candidate.model = lambda _: frozen
        inference_ms = (time.perf_counter() - first) * 1000
        baseline.model = lambda _: frozen
        prepare_load = os.getloadavg()[0]
        if prepare_load > MAX_ONE_MINUTE_LOAD:
            if deadline is None:
                require_quiet_host(prepare_load)
            inference_ms = None
    else:
        inference_ms = None
        candidate.model = baseline.model

    return {"off": baseline, "on": candidate}, inference_ms


def measure(
    profile,
    option,
    bundle,
    name,
    replay,
    pairs,
    wait_seconds=0,
    *,
    text=None,
    prepare_arms=None,
):
    deadline = (
        datetime.now(UTC) + timedelta(seconds=wait_seconds) if wait_seconds else None
    )
    pauses = []

    def quiet_window():
        if deadline is None:
            return require_quiet_host(os.getloadavg()[0])
        observation = wait_for_quiet_host(pauses, deadline)
        if window_closed(observation, deadline):
            raise SystemExit(
                "018 measurement window closed before completing all pairs"
            )
        return observation["load_average"][0]

    quiet_window()
    if text is None:
        text = performance_text(name)
    if prepare_arms is None:
        arms, inference_ms = _prepare_legacy(
            profile, option, bundle, text, replay, quiet_window, deadline
        )
    else:
        arms, inference_ms = prepare_arms(text, quiet_window)
    samples = {arm: {"wall_ms": [], "cpu_ms": []} for arm in arms}
    digests = {}
    loads = []
    excluded = []
    for trial in range(pairs + 2):
        names = tuple(arms) if not trial % 2 else tuple(reversed(arms))
        while True:
            quiet_window()
            paired = {}
            pair_loads = []
            for arm in names:
                load_before = os.getloadavg()[0]
                if load_before > MAX_ONE_MINUTE_LOAD:
                    break
                wall, cpu = time.perf_counter(), time.process_time()
                plan = review_plan(arms[arm], text, policy_version=f"024/perf/{arm}")
                cpu_ms = (time.process_time() - cpu) * 1000
                wall_ms = (time.perf_counter() - wall) * 1000
                load_after = os.getloadavg()[0]
                if load_after > MAX_ONE_MINUTE_LOAD:
                    load_before = load_after
                    break
                payload = [
                    (match.start, match.end, match.kind, match.sources)
                    for match in plan.candidates
                ]
                digest = hashlib.sha256(json.dumps(payload).encode()).hexdigest()
                paired[arm] = (wall_ms, cpu_ms, digest)
                pair_loads.extend((load_before, load_after))
            if len(paired) == len(arms):
                if deadline is not None and datetime.now(UTC) >= deadline:
                    raise SystemExit(
                        "018 measurement window closed before completing all pairs"
                    )
                break
            if deadline is None:
                require_quiet_host(load_before)
            excluded.append({"trial": trial + 1, "load": load_before})
        for arm, (wall_ms, cpu_ms, digest) in paired.items():
            if digests.setdefault(arm, digest) != digest:
                raise ValueError(f"Unstable {name} review output for {arm}")
            if trial >= 2:
                samples[arm]["wall_ms"].append(wall_ms)
                samples[arm]["cpu_ms"].append(cpu_ms)
        if trial >= 2:
            loads.append(pair_loads)
        if trial == 0 and name in PB_WORKLOADS and digests["off"] == digests["on"]:
            raise ValueError(
                "PB workload must exercise an observable option difference"
            )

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
        "load_exclusions": excluded,
        "load_pauses": pauses,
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
    parser.add_argument("--fp-reduction", required=True, choices=FP_REDUCTION_OPTIONS)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--workload", required=True, choices=(*FIXTURES, *PB_WORKLOADS))
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--pairs", type=int, default=30)
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")
    network = offline_evidence(None)
    result = measure(
        args.profile,
        args.fp_reduction,
        args.bundle,
        args.workload,
        args.replay,
        args.pairs,
        args.wait_seconds,
    )
    result["network"] = network
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
