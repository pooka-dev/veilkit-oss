"""Measure exact 011 review burden on public and development fixtures."""

import argparse
import json
import math
import statistics
from collections import Counter
from pathlib import Path

from veilkit import DetectionPolicy, detect
from veilkit._detection import _TOKEN

from ..address_start.compare import load_corpus as load_021
from ..evaluate import CORPUS_SHA, verified_bytes
from ..generalization.candidates import Candidate, FP_REDUCTION_OPTIONS
from ..generalization.compare import STRUCTURED, checked_spans, inputs, overlap
from ..line_breaks.corpora import CORPORA, load_corpus as load_022
from ..line_breaks.span_projection import _LINE_BREAK
from .review import review_plan

PROFILES = ("B-public", "C-plus")
TUNE_CP04 = frozenset(("minutes", "mail"))
TUNE_015 = frozenset(("exhibit-intake", "enrollment-docket", "access-audit"))
TUNE_CONTROLS = frozenset(
    ("roles-index", "glossary-card", "inventory-help", "public-tour")
)
PUBLIC_TYPES = {
    "PUBLIC_TITLE": "title",
    "COMMON": "common_noun",
    "NONPERSON": "nonperson",
    "PUBLIC_PLACE": "place",
    "public_place": "place",
    "PUBLIC_CODE": "code",
    "address_like_code": "code",
    "PUBLIC_ORG": "public_body",
}


def partition(suite, row):
    if suite == "CP04" and row["family"] in TUNE_CP04:
        return "tune"
    if suite == "015" and (
        row["family"] in TUNE_015 or row["cluster"] in TUNE_CONTROLS
    ):
        return "tune"
    return "check"


def datasets(e0, split):
    if split == "tune":
        e0_tune = [
            dict(row, public=row["negatives"])
            for row in map(json.loads, verified_bytes(e0, CORPUS_SHA).splitlines())
            if row["split"] == "tuning" and row["language"] == "ko"
        ]
        yield "E0-tune/ko", e0_tune
    for suite, _, rows in inputs(e0):
        if suite == "E0":
            for language in ("ko", "mixed", "en"):
                selected = [row for row in rows if row["language"] == language]
                if split == "check":
                    yield f"E0/{language}", selected
        else:
            yield suite, [row for row in rows if partition(suite, row) == split]
    if split == "check":
        for suite in ("development", "reviewer"):
            yield f"021/{suite}", load_021(suite)
        for filename in CORPORA:
            rows = load_022(filename)
            for row in rows:
                row["public"] = []
            yield f"022/{filename}", rows


def fp_type(guess, expected, public):
    for gold in sorted(public):
        if overlap(guess, gold):
            return PUBLIC_TYPES.get(gold[0], "other_public")
    for gold in sorted(expected):
        if overlap(guess, gold):
            return (
                "person_boundary"
                if gold[0] == "PERSON"
                else f"protected_{gold[0].lower()}"
            )
    return "unannotated"


def assess(row, plan):
    text = row["text"]
    actual = checked_spans(text, plan.candidates)
    for token in _TOKEN.finditer(text):
        if any(overlap(("TOKEN", *token.span()), guess) for guess in actual):
            raise ValueError(f"Existing token crossed in {row['id']}")
    expected = {tuple(span[:3]) for span in row["spans"]}
    public = {tuple(span[:3]) for span in row["public"]}
    tp, fp, fn = expected & actual, actual - expected, expected - actual
    forbidden = row.get("forbidden_joins", ())
    crossed = []
    for _, start, end, _ in forbidden:
        breaks = list(_LINE_BREAK.finditer(text, start, end))
        if breaks and any(
            left < breaks[0].start() and breaks[-1].end() < right
            for _, left, right in actual
        ):
            crossed.append([start, end])
    return {
        "id": row["id"],
        "tp": sorted(tp),
        "fp": sorted(fp),
        "fn": sorted(fn),
        "public": sorted(public),
        "public_hits": sorted(
            span for span in public if any(overlap(span, guess) for guess in actual)
        ),
        "forbidden_joins": len(forbidden),
        "crossed_forbidden_joins": crossed,
        "person_fp_types": [
            [*guess, fp_type(guess, expected, public)]
            for guess in sorted(fp)
            if guess[0] == "PERSON"
        ],
    }


def fp_distribution(values):
    ordered = sorted(values)
    return {
        "total": sum(ordered),
        "median": statistics.median(ordered),
        "p90": ordered[math.ceil(0.9 * len(ordered)) - 1],
        "maximum": ordered[-1],
        "histogram": dict(sorted(Counter(ordered).items())),
    }


def summarize(cases):
    counts = {
        metric: Counter(kind for case in cases for kind, *_ in case[metric])
        for metric in ("tp", "fp", "fn", "public", "public_hits")
    }
    return {
        "documents": len(cases),
        "forbidden_joins": sum(case["forbidden_joins"] for case in cases),
        "crossed_forbidden_joins": sum(
            len(case["crossed_forbidden_joins"]) for case in cases
        ),
        **counts,
        "person_fp_by_type": Counter(
            kind for case in cases for *_, kind in case["person_fp_types"]
        ),
        "document_exact_fp": fp_distribution([len(case["fp"]) for case in cases]),
        "document_person_fp": fp_distribution(
            [sum(kind == "PERSON" for kind, *_ in case["fp"]) for case in cases]
        ),
    }


def verify_structured(text, plan):
    def structured(matches):
        return {(m.kind, m.start, m.end) for m in matches if m.kind in STRUCTURED}

    baseline = detect(text, policy=DetectionPolicy(regions=("KR", "US", "UK")))
    if structured(plan.candidates) != structured(baseline):
        raise ValueError("011 review altered builtin structured spans")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--fp-reduction", choices=FP_REDUCTION_OPTIONS)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--e0-corpus", required=True, type=Path)
    parser.add_argument("--split", required=True, choices=("tune", "check"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    candidate = Candidate(args.profile, args.bundle, fp_reduction=args.fp_reduction)
    version = f"024/{args.profile}/{args.fp_reduction or 'off'}"
    results = {}
    for suite, rows in datasets(args.e0_corpus, args.split):
        cases = []
        for row in rows:
            plan = review_plan(candidate, row["text"], policy_version=version)
            if suite.startswith(("E0/", "E0-tune/")):
                verify_structured(row["text"], plan)
            cases.append(assess(row, plan))
        results[suite] = {"summary": summarize(cases), "cases": cases}
        if suite == "E0/ko":
            prose = [
                case for row, case in zip(rows, cases, strict=True) if not row["marked"]
            ]
            results[suite]["unmarked_summary"] = summarize(prose)
    args.output.write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
