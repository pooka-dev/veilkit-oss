"""Evaluate selected account and card boundaries after v2.401."""

import argparse
import hashlib
import json
import os
from functools import cache
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from veilkit import SQLiteKeysetStore, detect

from benchmarks.kdpii.evaluate import REGISTRY, _load
from benchmarks.kdpii.finance_v2 import learn
from benchmarks.kdpii.finance_v2_boundaries import frozen_v2191
from benchmarks.kdpii.finance_v2_loop import (
    _POLICY,
    _milliseconds,
    controlled,
    quality,
    reached,
)
from benchmarks.kdpii.finance_v2_selection import (
    FinanceNames,
    SelectionDetector,
    previous_v2401,
    selections,
)
from benchmarks.kdpii.finance_v2_trials import _rank, _record, _timed_e2e

_LIMIT = 200
_OFFSET = 420


def run(corpus, limit, store):
    frozen = frozen_v2191(features := learn(corpus))
    names = FinanceNames(features[1])
    reference = previous_v2401(features, frozen)
    started = perf_counter_ns()
    prior = cache(frozen)
    for dialogue in corpus:
        for row in dialogue["sentence"]:
            prior(row["form"])
    cache_ms = _milliseconds(started)
    _record(
        {
            "phase": "reference",
            "version": "v2.401",
            "cache_ms": cache_ms,
            "dev": quality(corpus, reference, "dev"),
            "test": quality(corpus, reference, "test"),
            "e2e": _timed_e2e(reference, store),
            "new_control_cases": controlled(reference),
        }
    )
    best, best_detector = None, None
    for index, trial in enumerate(selections()[:limit], 1):
        candidate = SelectionDetector(trial, prior, features[0], names)
        uncached = SelectionDetector(trial, frozen, features[0], names)
        entry = {
            "phase": "trial",
            "version": f"v2.{_OFFSET + index}",
            "focus": trial.focus,
            "dev": quality(corpus, candidate, "dev"),
            "test": quality(corpus, candidate, "test"),
            "e2e": _timed_e2e(uncached, store),
            "new_control_cases": controlled(candidate),
        }
        entry["reached"] = bool(entry["e2e"]["passed"] and reached(entry["test"]))
        _record(entry)
        if entry["e2e"]["passed"] and (best is None or _rank(entry) > _rank(best)):
            best, best_detector = entry, uncached
        if entry["reached"]:
            best, best_detector = entry, uncached
            break

    uncached_score, callback = None, None
    if best_detector is not None:

        def public_detector(text):
            return detect(text, policy=_POLICY, detector=best_detector)

        uncached_score = quality(corpus, best_detector, "test")
        callback = quality(corpus, public_detector, "test")
    _record(
        {
            "phase": "summary",
            "attempts": index,
            "reached": bool(best and best["reached"]),
            "best": best["version"] if best else None,
            "uncached_test": uncached_score,
            "public_callback_test": callback,
        }
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument(
        "--limit",
        type=int,
        choices=range(1, _LIMIT + 1),
        metavar="1–200",
        default=_LIMIT,
    )
    args = parser.parse_args()
    source = next(
        item
        for item in json.loads(REGISTRY.read_bytes())["datasets"]
        if item["name"] == "kdpii"
    )
    record = source["files"][0]
    root = Path(
        os.environ.get("VEILKIT_BENCH_DATA") or Path.home() / ".cache/veilkit/bench"
    )
    corpus = _load(source, args.input or root / "kdpii" / record["path"])
    candidate = Path(__file__).with_name("finance_v2_selection.py")
    _record(
        {
            "phase": "manifest",
            "dataset_sha256": record["sha256"],
            "candidate_sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(),
            "frozen_sha256": hashlib.sha256(
                candidate.with_name("finance_v2_refine.py").read_bytes()
            ).hexdigest(),
            "limit": args.limit,
        }
    )
    with TemporaryDirectory(prefix="veilkit-finance-selection-") as directory:
        store = SQLiteKeysetStore(
            Path(directory) / "keysets.sqlite", key=token_bytes(32)
        )
        run(corpus, args.limit, store)


if __name__ == "__main__":
    main()
