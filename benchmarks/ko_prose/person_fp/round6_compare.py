"""Score the frozen round-six review policy and attribute exact FP differences."""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from ..generalization.candidates import Candidate
from ..generalization.round4_policy import Round4Candidate
from ..generalization.round5_policy import PROFILE as R5, Round5Candidate
from ..generalization.round6_policy import PROFILE, Round6Candidate, decisions
from .calibration import ignore_allowed
from .compare import assess, summarize, verify_structured
from .review import review_plan
from .round3_compare import SingleDocumentModelCache
from .round3_fixtures import datasets as legacy_datasets
from .round3_stats import REPLICATES, SEED, intervals
from .round4_compare import OFF, _digests, _losses
from .round4_smoke import public_regressions
from .round5_compare import R4, _negative_only, calibration_rows

RULES = ("notice", "school", "department", "district", "branch", "trim")
ROOT = Path(__file__).resolve().parents[3]


def verify_checkout(source):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    if git("rev-parse", "HEAD") != source:
        raise ValueError("Check requires HEAD at the full frozen source SHA")
    if git("status", "--porcelain", "--", "benchmarks", "packages/veilkit/src"):
        raise ValueError("Commit candidate and evaluation sources before check")


def judged(row, plan, calibration):
    if calibration:
        plan = SimpleNamespace(
            candidates=[m for m in plan.candidates if not ignore_allowed(m, row)]
        )
    return assess(row, plan)


def attribute(row, r4, base, final, calibration, effects):
    text = row["text"]
    changes = list(decisions(text, r4(text)))
    counts = Counter(rule for _, _, rule in changes if rule)
    previous = len(base["fp"])
    active = set()
    for rule in RULES:
        if not counts[rule]:
            continue
        active.add(rule)
        if len(active) == len(counts):
            case = final
        else:

            def partial_candidate(_text):
                for old, new, reason in changes:
                    value = new if reason in active else old
                    if value is not None:
                        yield value

            partial_candidate.off = r4.off
            case = judged(
                row,
                review_plan(
                    partial_candidate, text, policy_version="024-r6/attribution"
                ),
                calibration,
            )
        current = len(case["fp"])
        effects[rule]["proposal_changes"] += counts[rule]
        effects[rule]["fp_removed"] += previous - current
        previous = current
    if previous != len(final["fp"]):
        raise ValueError("Rule attribution differs from final plan")


def run(bundle, split, e0):
    r4, r5, current = (
        Round4Candidate(bundle),
        Round5Candidate(bundle),
        Round6Candidate(bundle),
    )
    off = Candidate("B-public", bundle)
    off.model = r4.parent.model = r5.parent.parent.model = current.parent.model = (
        SingleDocumentModelCache(off.model)
    )
    candidates = {OFF: off, R4: r4, R5: r5, PROFILE: current}
    calibration = e0 is None
    datasets = (
        [("expanded-calibration", calibration_rows(split))]
        if calibration
        else [
            *legacy_datasets(e0, "check"),
            ("review/public-body", list(public_regressions())),
        ]
    )
    results = {}
    for name, rows in datasets:
        cases = {arm: [] for arm in candidates}
        digests = {arm: hashlib.sha256() for arm in candidates}
        effects = {rule: {"proposal_changes": 0, "fp_removed": 0} for rule in RULES}
        for row in rows:
            for arm, candidate in candidates.items():
                plan = review_plan(
                    candidate, row["text"], policy_version=f"024-r6/{arm}"
                )
                if name.startswith("E0/"):
                    verify_structured(row["text"], plan)
                _digests(digests[arm], row, plan)
                cases[arm].append(judged(row, plan, calibration))
            attribute(row, r4, cases[R4][-1], cases[PROFILE][-1], calibration, effects)
        results[name] = {
            arm: {
                "plan_sha256": digests[arm].hexdigest(),
                "counts": summarize(values),
                "negative_only": _negative_only(rows, values),
                "vs_r4": _losses(cases[R4], values),
                **(intervals(rows, cases[OFF], values) if calibration else {}),
            }
            for arm, values in cases.items()
        }
        results[name][PROFILE]["rule_contributions"] = effects
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--split", choices=("check", "tune"), required=True)
    parser.add_argument("--source")
    parser.add_argument("--e0-corpus", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.split == "check" or args.source:
        verify_checkout(args.source)
    if args.e0_corpus and args.split != "check":
        parser.error("Legacy regression requires the frozen check")
    report = dict(
        source=args.source,
        split=args.split,
        started_utc=datetime.now(UTC).isoformat(),
        replicates=REPLICATES,
        seed=SEED,
    )
    report["results"] = run(args.bundle, args.split, args.e0_corpus)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
