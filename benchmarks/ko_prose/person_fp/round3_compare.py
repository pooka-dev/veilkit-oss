"""Run the frozen 024 round-three matrix and emit group statistics only."""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from ..generalization.candidates import Candidate
from .compare import assess, summarize, verify_structured
from .review import review_plan
from .round3_fixtures import datasets
from .round3_stats import REPLICATES, SEED, intervals

ARMS = (
    ("B-public", None),
    ("B-public", "weighted"),
    ("B-public", "r3-person"),
    ("B-public", "r3-full"),
    ("C-plus", "r3-full"),
)


class SingleDocumentModelCache:
    def __init__(self, model):
        self.model = model

    @lru_cache(maxsize=1)
    def __call__(self, text):
        return tuple(self.model(text))

    @lru_cache(maxsize=1)
    def _scored(self, text, include_seeds):
        seeds = [] if include_seeds else None
        return tuple(self.model.scored(text, seeds=seeds)), seeds

    def scored(self, text, *, seeds=None):
        matches, found = self._scored(text, seeds is not None)
        if seeds is not None:
            seeds.extend(found)
        return matches


def run(bundle, e0, split):
    candidates = {}
    cache = None
    for profile, option in ARMS:
        candidate = Candidate(profile, bundle, fp_reduction=option)
        if cache is None:
            cache = SingleDocumentModelCache(candidate.model)
        candidate.model = cache
        candidates[f"{profile}/{option or 'off'}"] = candidate

    results = {}
    for suite, rows in datasets(e0, split):
        scored = {arm: [] for arm in candidates}
        digests = {arm: hashlib.sha256() for arm in candidates}
        for row in rows:
            for arm, candidate in candidates.items():
                plan = review_plan(
                    candidate, row["text"], policy_version=f"024-r3/{arm}"
                )
                if suite.startswith("E0/"):
                    verify_structured(row["text"], plan)
                scored[arm].append(assess(row, plan))
                spans = [(m.start, m.end, m.kind, m.sources) for m in plan.candidates]
                digests[arm].update(
                    (
                        json.dumps([row["id"], spans], separators=(",", ":")) + "\n"
                    ).encode()
                )
        base = scored["B-public/off"]
        results[suite] = {
            arm: {
                "plan_sha256": digests[arm].hexdigest(),
                "counts": summarize(cases),
                **intervals(rows, base, cases),
            }
            for arm, cases in scored.items()
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--e0-corpus", required=True, type=Path)
    parser.add_argument("--split", required=True, choices=("tune", "check"))
    parser.add_argument("--source")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.split == "check" and not re.fullmatch(r"[0-9a-f]{40}", args.source or ""):
        parser.error("--split check requires the full frozen --source SHA")
    started = datetime.now(UTC).isoformat()
    results = run(args.bundle, args.e0_corpus, args.split)
    payload = {
        "source": args.source,
        "started_utc": started,
        "split": args.split,
        "seed": SEED,
        "bootstrap_replicates": REPLICATES,
        "results": results,
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
