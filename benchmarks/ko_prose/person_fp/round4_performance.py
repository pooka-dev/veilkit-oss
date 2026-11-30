"""Run both round-four PB workloads against the same fixed round-three model."""

import argparse
import json
import os
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

from ..cpu_candidate_perf import MAX_ONE_MINUTE_LOAD, offline_evidence
from ..generalization.candidates import Candidate
from ..generalization.round4_policy import PROFILE, Round4Candidate
from .performance import PB_WORKLOADS, measure

LINE = "서울지방고용노동청이 안내했다. 작성자 설하란 님은 회신했다. 연락처 review@example.test\n"
BLOCK = LINE + "Public information remains clear.\n" * 30


def _prepare(bundle, replay, text, quiet_window):
    reference = Candidate("B-public", bundle, fp_reduction="r3-full")
    current = Round4Candidate(bundle)
    model = reference.model
    inference_ms = None
    if replay:
        quiet_window()
        start = time.perf_counter()
        rescued = []
        scored = tuple(model.scored(text, seeds=rescued))
        inference_ms = (time.perf_counter() - start) * 1000
        if os.getloadavg()[0] > MAX_ONE_MINUTE_LOAD:
            inference_ms = None

        def replay_scored(_, *, seeds=None):
            if seeds is not None:
                seeds.extend(rescued)
            return scored

        model = SimpleNamespace(scored=replay_scored)
    reference.model = current.parent.model = model
    return {"off": reference, "on": current}, inference_ms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--workload", choices=PB_WORKLOADS, required=True)
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")

    replay = args.workload == "pb_korean_mixed_1mib"
    if replay:
        repeats, padding = divmod(1 << 20, len(BLOCK.encode()))
        text = BLOCK * repeats + " " * padding
    else:
        text = (LINE * (10_000 // len(LINE))).ljust(10_000)
    network = offline_evidence(None)
    result = measure(
        "B-public",
        PROFILE,
        args.bundle,
        args.workload,
        replay,
        30 if replay else 20,
        args.wait_seconds,
        text=text,
        prepare_arms=partial(_prepare, args.bundle, replay),
    )
    result.update(
        source=args.source,
        network=network,
        reference="B-public-r3-full",
        repeated_block=BLOCK if replay else LINE,
    )
    if replay:
        result["mode"] = "shared_ranked_replay"
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
