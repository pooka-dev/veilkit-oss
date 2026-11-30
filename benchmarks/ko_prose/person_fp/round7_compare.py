"""Compare r7 through the 011 plan without writing document text or predictions."""

import argparse
import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from ..cpu_candidate_perf import offline_evidence
from ..generalization.candidates import Candidate
from ..generalization.round4_policy import Round4Candidate
from ..generalization.round6_policy import PROFILE as R6
from ..generalization.round6_policy import Round6Candidate
from ..generalization.round7_policy import PROFILE, RULES, Round7Candidate, decisions
from .compare import fp_distribution, summarize, verify_structured
from .review import review_plan
from .round3_compare import SingleDocumentModelCache
from .round3_fixtures import datasets as legacy_datasets
from .round4_compare import OFF, _digests, _losses
from .round4_smoke import public_regressions
from .round5_compare import R4, _negative_only, calibration_rows
from .round6_compare import judged, verify_checkout

PUBLIC_ALIASES = {
    "CODE": {"CODE", "PUBLIC_CODE", "address_like_code"},
    "COMMON_NOUN": {"COMMON_NOUN", "COMMON"},
    "PUBLIC_BODY": {"PB", "PUBLIC_BODY", "PUBLIC_ORG"},
    "TITLE": {"TITLE", "PUBLIC_TITLE"},
}


class TuneArm:
    def __init__(self, base, enabled):
        self.base = base
        self.off = base.off
        self.enabled = enabled
        self.changes = Counter()
        self.documents = set()
        self.families = set()
        self.authors = set()

    def __call__(self, text):
        kept = []
        for proposal, reason in decisions(text, self.base(text), self.enabled):
            if reason is None:
                kept.append(proposal)
            else:
                self.changes[reason] += 1
        return kept


def public_rates(counts):
    return {
        name: {
            "hits": sum(counts["public_hits"][label] for label in labels),
            "total": sum(counts["public"][label] for label in labels),
        }
        for name, labels in PUBLIC_ALIASES.items()
    }


def delta(before, after):
    changes = (
        ("removed_fp", "fp"),
        ("lost_tp", "tp"),
        ("new_fp", "fp"),
        ("new_tp", "tp"),
    )
    result = {key: Counter() for key, _ in changes}
    sources = Counter()
    for (previous, prev_sources), (current, _) in zip(before, after, strict=True):
        for key, metric in changes:
            left, right = (
                (previous, current)
                if key.startswith(("removed", "lost"))
                else (current, previous)
            )
            changed = set(left[metric]) - set(right[metric])
            result[key].update(kind for kind, *_ in changed)
            if key == "removed_fp":
                sources.update(prev_sources[span[1:]] for span in changed)
    result["removed_fp_sources"] = sources
    return result


def read_plan(arm, row, name, suite, calibration):
    before = arm.changes.total() if isinstance(arm, TuneArm) else None
    plan = review_plan(arm, row["text"], policy_version=f"024-r7/{name}")
    if before is not None and arm.changes.total() > before:
        arm.documents.add(row["id"])
        arm.families.add(row["family"])
        arm.authors.add(row["author"])
    if suite.startswith("E0/"):
        verify_structured(row["text"], plan)
    sources = {(m.start, m.end): "+".join(m.sources) for m in plan.candidates}
    return plan, (judged(row, plan, calibration), sources)


def run(bundle, split, e0=None):
    comparison = {
        OFF: Candidate("B-public", bundle),
        R4: Round4Candidate(bundle),
        R6: Round6Candidate(bundle),
        PROFILE: Round7Candidate(bundle),
    }
    cache = SingleDocumentModelCache(comparison[OFF].model)
    comparison[OFF].model = cache
    for name in (R4, R6, PROFILE):
        comparison[name].parent.model = cache
    calibration = split != "legacy"
    suites = (
        [("expanded-calibration", calibration_rows(split))]
        if calibration
        else [
            *legacy_datasets(e0, "check"),
            ("review/public-body", list(public_regressions())),
        ]
    )
    if split == "tune":
        comparison.update({rule: TuneArm(comparison[R6], (rule,)) for rule in RULES})
        comparison["combined-attribution"] = TuneArm(comparison[R6], RULES)

    results = {}
    for suite, rows in suites:
        digests = {name: hashlib.sha256() for name in comparison}
        records = {name: [] for name in comparison}
        for row in rows:
            for name, arm in comparison.items():
                plan, score = read_plan(arm, row, name, suite, calibration)
                _digests(digests[name], row, plan)
                records[name].append(score)
        results[suite] = {}
        for name, values in records.items():
            cases = [case for case, _ in values]
            totals = summarize(cases)
            all_fp_kinds = sorted({span[0] for case in cases for span in case["fp"]})
            results[suite][name] = {
                "plan_sha256": digests[name].hexdigest(),
                "counts": totals,
                "public_rates": public_rates(totals),
                "negative_only": _negative_only(rows, cases),
                "long_documents": {
                    threshold: fp_distribution(counts)
                    for threshold in (1000, 2000)
                    if (
                        counts := [
                            len(case["fp"])
                            for row, case in zip(rows, cases, strict=True)
                            if len(row["text"]) >= threshold
                        ]
                    )
                },
                "fp_by_document_and_type": {
                    kind: fp_distribution(
                        [
                            sum(value == kind for value, *_ in case["fp"])
                            for case in cases
                        ]
                    )
                    for kind in all_fp_kinds
                },
                "vs_r6": delta(records[R6], values),
                "vs_r4": _losses([case for case, _ in records[R4]], cases),
                "r6_regressions": _losses([case for case, _ in records[R6]], cases),
            }
            if isinstance(comparison[name], TuneArm):
                arm = comparison[name]
                results[suite][name].update(
                    proposal_changes=arm.changes,
                    activation_coverage={
                        "documents": len(arm.documents),
                        "families": sorted(arm.families),
                        "authors": sorted(arm.authors),
                    },
                )
        if (
            split == "tune"
            and digests[PROFILE].digest() != digests["combined-attribution"].digest()
        ):
            raise ValueError("Tune attribution differs from actual r7 plans")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source")
    parser.add_argument("--split", choices=("tune", "check", "legacy"), required=True)
    parser.add_argument("--e0-corpus", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.split != "tune" or args.source is not None:
        verify_checkout(args.source)
    if args.e0_corpus is not None and args.split != "legacy":
        parser.error("--e0-corpus is only used for legacy")
    report = {
        "source": args.source,
        "split": args.split,
        "e0_included": args.e0_corpus is not None,
        "started_utc": datetime.now(UTC).isoformat(),
        "network": offline_evidence(None),
        "results": run(args.bundle, args.split, args.e0_corpus),
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
