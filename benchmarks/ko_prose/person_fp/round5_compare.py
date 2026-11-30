"""Evaluate opt-in round-five filtering on the expanded public split."""

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from ..generalization.candidates import Candidate
from ..generalization.round4_policy import Round4Candidate
from ..generalization.round5_policy import PROFILE, Round5Candidate
from .calibration import DATA, ignore_allowed, read_split
from .compare import assess, summarize, verify_structured
from .review import review_plan
from .round3_compare import SingleDocumentModelCache
from .round3_fixtures import datasets as legacy_datasets
from .round3_stats import REPLICATES, SEED, intervals
from .round4_compare import OFF, _digests, _losses
from .round4_smoke import public_regressions

R4 = "r4-public-body"
CORPUS_SHA = "b7e1e7c0e5a48d95094c25e0f5349e78feb74f06e9fc6fed8a428b1b0d8a39f3"
LABELS_SHA = "65372db8ff55625fcb708076693616ee025f6741464246c8b65c2ba10fdcc778"


def calibration_rows(split):
    return list(
        read_split(
            split, data=DATA / "expanded", corpus_sha=CORPUS_SHA, labels_sha=LABELS_SHA
        )
    )


def _negative_only(rows, cases):
    fp = [
        len(case["fp"])
        for row, case in zip(rows, cases, strict=True)
        if not row["spans"]
    ]
    return {"documents": len(fp), "any_fp": sum(count > 0 for count in fp),
            "exact_fp": sum(fp)}


def run(bundle, split, e0=None):
    off = Candidate("B-public", bundle)
    r4 = Round4Candidate(bundle)
    r5 = Round5Candidate(bundle)
    cache = SingleDocumentModelCache(off.model)
    off.model = r4.parent.model = r5.parent.parent.model = cache
    candidates = {OFF: off, R4: r4, PROFILE: r5}
    calibration = e0 is None
    datasets = (
        [("expanded-calibration", calibration_rows(split))]
        if calibration
        else [*legacy_datasets(e0, "check"), ("review/public-body", list(public_regressions()))]
    )
    result = {}
    for name, rows in datasets:
        assessed = {arm: [] for arm in candidates}
        digests = {arm: hashlib.sha256() for arm in candidates}
        for row in rows:
            for arm, candidate in candidates.items():
                plan = review_plan(candidate, row["text"], policy_version=f"024-r5/{arm}")
                if name.startswith("E0/"):
                    verify_structured(row["text"], plan)
                _digests(digests[arm], row, plan)
                judged = (
                    SimpleNamespace(
                        candidates=[m for m in plan.candidates if not ignore_allowed(m, row)]
                    )
                    if calibration
                    else plan
                )
                assessed[arm].append(assess(row, judged))
        result[name] = {
            arm: {
                "plan_sha256": digests[arm].hexdigest(),
                "counts": summarize(cases),
                "negative_only": _negative_only(rows, cases),
                **intervals(rows, assessed[OFF], cases),
                "vs_r4": _losses(assessed[R4], cases),
            }
            for arm, cases in assessed.items()
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--split", choices=("tune", "check"), required=True)
    parser.add_argument("--e0-corpus", type=Path)
    parser.add_argument("--source")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.split == "check" and not re.fullmatch(r"[a-f0-9]{40}", args.source or ""):
        parser.error("check requires the full frozen --source SHA")
    if args.e0_corpus and args.split != "check":
        parser.error("legacy regression is part of the post-freeze check")
    started = datetime.now(UTC).isoformat()
    results = run(args.bundle, args.split, args.e0_corpus)
    payload = {
        "source": args.source,
        "split": args.split,
        "suite": "legacy" if args.e0_corpus else "expanded-calibration",
        "started_utc": started,
        "seed": SEED,
        "bootstrap_replicates": REPLICATES,
        "results": results,
    }
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
