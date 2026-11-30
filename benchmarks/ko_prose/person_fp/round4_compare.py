"""Score public calibration and earlier regressions using the 011 review plan."""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from ..generalization.candidates import Candidate
from ..generalization.round4_policy import PROFILE, Round4Candidate
from .calibration import ignore_allowed, read_split
from .compare import assess, summarize, verify_structured
from .review import review_plan
from .round3_compare import SingleDocumentModelCache
from .round3_fixtures import datasets as legacy_datasets
from .round3_stats import REPLICATES, SEED, intervals
from .round4_smoke import public_regressions

OFF = "B-public-r3-off"
FULL = "B-public-r3-full"


def _digests(digest, row, plan):
    spans = [
        (match.start, match.end, match.kind, match.sources) for match in plan.candidates
    ]
    digest.update(
        (json.dumps([row["id"], spans], separators=(",", ":")) + "\n").encode()
    )


def _losses(reference, current):
    lost = Counter()
    public = Counter()
    forbidden = 0
    for before, after in zip(reference, current, strict=True):
        if before["id"] != after["id"]:
            raise ValueError("Misaligned comparison documents")
        lost.update(span[0] for span in set(before["tp"]) - set(after["tp"]))
        public.update(
            span[0] for span in set(after["public_hits"]) - set(before["public_hits"])
        )
        forbidden += len(
            set(map(tuple, after["crossed_forbidden_joins"]))
            - set(map(tuple, before["crossed_forbidden_joins"]))
        )
    return {
        "lost_exact_tp": lost,
        "new_public_hits": public,
        "new_forbidden_joins": forbidden,
    }


def run(bundle, suite, split, e0):
    baseline = Candidate("B-public", bundle)
    cache = SingleDocumentModelCache(baseline.model)
    baseline.model = cache
    current = Round4Candidate(bundle)
    current.parent.model = cache
    frozen_full = Candidate("B-public", bundle, fp_reduction="r3-full")
    frozen_full.model = cache
    candidates = {OFF: baseline, FULL: frozen_full, PROFILE: current}
    datasets = (
        [("calibration", list(read_split(split)))]
        if suite == "calibration"
        else [
            *legacy_datasets(e0, split),
            ("review/public-body", list(public_regressions())),
        ]
    )

    results = {}
    for name, rows in datasets:
        scored = {arm: [] for arm in candidates}
        digests = {arm: hashlib.sha256() for arm in candidates}
        for row in rows:
            for arm, candidate in candidates.items():
                plan = review_plan(
                    candidate, row["text"], policy_version=f"024-r4/{arm}"
                )
                if name.startswith("E0/"):
                    verify_structured(row["text"], plan)
                _digests(digests[arm], row, plan)
                scored_plan = (
                    SimpleNamespace(
                        candidates=[
                            m for m in plan.candidates if not ignore_allowed(m, row)
                        ]
                    )
                    if suite == "calibration"
                    else plan
                )
                scored[arm].append(assess(row, scored_plan))
        results[name] = {
            arm: {
                "plan_sha256": digests[arm].hexdigest(),
                "counts": summarize(cases),
                **intervals(rows, scored[OFF], cases),
                "vs_r3_full": _losses(scored[FULL], cases),
                "vs_r3_off": _losses(scored[OFF], cases),
            }
            for arm, cases in scored.items()
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument(
        "--suite", choices=("calibration", "legacy"), default="calibration"
    )
    parser.add_argument("--split", choices=("tune", "check"), required=True)
    parser.add_argument("--e0-corpus", type=Path)
    parser.add_argument("--source")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.split == "check" and not re.fullmatch(r"[0-9a-f]{40}", args.source or ""):
        parser.error("--split check requires the full frozen --source SHA")
    if args.suite == "legacy" and (args.e0_corpus is None or args.split != "check"):
        parser.error("legacy regression requires --split check and --e0-corpus")
    started = datetime.now(UTC).isoformat()
    results = run(args.bundle, args.suite, args.split, args.e0_corpus)
    payload = {
        "source": args.source,
        "suite": args.suite,
        "split": args.split,
        "started_utc": started,
        "seed": SEED,
        "bootstrap_replicates": REPLICATES,
        "results": results,
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
