"""Measure policy-only lookup scaling over identical proposals without NER."""

import json
from statistics import median
from time import perf_counter_ns

from veilkit import PiiMatch

from ..generalization.round5_policy import proposals
from ..generalization.round6_policy import decisions


def run():
    rows = []
    block = "부산대학교 가온무역 "
    for repeats in (1000, 2000, 4000):
        text = block * repeats
        candidates = [
            PiiMatch(start + offset, start + offset + length, "ORG")
            for start in range(0, len(text), len(block))
            for offset, length in ((0, 5), (6, 4))
        ]
        timings = {}
        for label, apply in (("r5", proposals), ("r6", decisions)):
            samples = []
            for trial in range(6):
                start = perf_counter_ns()
                output = list(apply(text, candidates))
                elapsed_ms = (perf_counter_ns() - start) / 1e6
                kept = output if label == "r5" else [new for _, new, _ in output if new]
                if kept != candidates[1::2]:
                    raise ValueError("Dense fixture changed semantics")
                if trial:
                    samples.append(elapsed_ms)
            timings[label] = {"samples_ms": samples, "median_ms": median(samples)}
        rows.append({"chars": len(text), "proposals": len(candidates), **timings})
    return rows


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
