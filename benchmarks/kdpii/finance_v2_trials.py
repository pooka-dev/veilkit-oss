"""Run up to 200 predeclared v2 finance candidates and log cumulative results as JSONL."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from veilkit import SQLiteKeysetStore, detect

from benchmarks.kdpii.evaluate import REGISTRY, _load
from benchmarks.kdpii.finance_v2 import VERSIONS, DetectorV2, learn
from benchmarks.kdpii.finance_v2_loop import (
    _POLICY,
    _milliseconds,
    controlled,
    e2e,
    quality,
    reached,
)
from benchmarks.kdpii.finance_v2_refine import RefinedDetector, trials

_MAX_TRIALS = 200
_VERSION_OFFSET = 20


def _record(record):
    print(json.dumps(record, ensure_ascii=False, separators=(",", ":")), flush=True)


def _timed_e2e(detector, store):
    start = perf_counter_ns()
    try:
        result = e2e(detector, store)
    except AssertionError as error:
        result = {"passed": False, "failed_stage": str(error)}
    except (ValueError, OSError, TypeError) as error:
        result = {"passed": False, "error_type": type(error).__name__}
    result["total_ms"] = _milliseconds(start)
    return result


def _rank(entry):
    scores = entry["test"]["targets"].values()
    return (
        min(row["hits"] / row["spans"] for row in scores),
        sum(row["hits"] for row in scores),
        -entry["new_control_cases"],
        min(row["precision"] or 0 for row in scores),
    )


def run(corpus, limit, store):
    start = perf_counter_ns()
    shapes, aliases = learn(corpus)
    learning_time = _milliseconds(start)
    reference = DetectorV2(VERSIONS[16], shapes, aliases)
    _record(
        {
            "phase": "reference",
            "version": "v2.17",
            "learning_ms": learning_time,
            "dev": quality(corpus, reference, "dev"),
            "test": quality(corpus, reference, "test"),
            "e2e": _timed_e2e(reference, store),
            "new_control_cases": controlled(reference),
        }
    )
    best, best_detector = None, None
    for run_no, trial in enumerate(trials()[:limit], 1):
        version = f"v2.{_VERSION_OFFSET + run_no:02d}"
        start = perf_counter_ns()
        detector = RefinedDetector(trial, shapes, aliases, reference)
        setup_ms = _milliseconds(start)
        entry = {
            "phase": "trial",
            "version": version,
            "focus": trial.focus,
            "setup_ms": setup_ms,
            "dev": quality(corpus, detector, "dev"),
            "test": quality(corpus, detector, "test"),
            "e2e": _timed_e2e(detector, store),
            "new_control_cases": controlled(detector),
        }
        entry["reached"] = bool(entry["e2e"]["passed"] and reached(entry["test"]))
        _record(entry)
        if entry["e2e"]["passed"] and (best is None or _rank(entry) > _rank(best)):
            best, best_detector = entry, detector
        if entry["reached"]:
            best, best_detector = entry, detector
            break

    callback = None
    if best_detector is not None:

        def public_detector(text):
            return detect(text, policy=_POLICY, detector=best_detector)

        callback = quality(corpus, public_detector, "test")
    _record(
        {
            "phase": "summary",
            "attempts": run_no,
            "reached": bool(best and best["reached"]),
            "best": best["version"] if best else None,
            "public_callback_test": callback,
        }
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument(
        "--limit",
        type=int,
        choices=range(1, _MAX_TRIALS + 1),
        metavar="1–200",
        default=_MAX_TRIALS,
    )
    args = parser.parse_args()
    source = next(
        item
        for item in json.loads(REGISTRY.read_bytes())["datasets"]
        if item["name"] == "kdpii"
    )
    root = Path(
        os.environ.get("VEILKIT_BENCH_DATA") or Path.home() / ".cache/veilkit/bench"
    )
    record = source["files"][0]
    corpus = _load(source, args.input or root / "kdpii" / record["path"])
    _record(
        {
            "phase": "manifest",
            "dataset_sha256": record["sha256"],
            "candidate_sha256": hashlib.sha256(
                Path(__file__).with_name("finance_v2_refine.py").read_bytes()
            ).hexdigest(),
            "limit": args.limit,
        }
    )
    with TemporaryDirectory(prefix="veilkit-finance-v2-trial-") as directory:
        store = SQLiteKeysetStore(
            Path(directory) / "keysets.sqlite", key=token_bytes(32)
        )
        run(corpus, args.limit, store)


if __name__ == "__main__":
    sys.exit(main())
