"""Score the 021 development corpus or the separate synthetic reviewer cases."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from veilkit import (
    DetectionPolicy,
    PiiMatch,
    SQLiteKeysetStore,
    analyze_text,
    apply_text_review,
    approve_text_review,
    detect,
    unveil,
    veil,
)
from veilkit._detection import _TOKEN

from ..generalization.candidates import REGIONS, Candidate
from ..generalization.compare import metrics, overlap
from .candidates import corrected_rules, expand_model_starts
from .review_checks import check_applied, checked_spans, rejects, token_checks

SUITES = {
    "development": (
        "corpus.jsonl",
        "49a004c40b4f8385d89b87ac37d155d64ab8545d0a1ba87f3daa2c7ad587931b",
    ),
    "reviewer": (
        "reviewer_cases.jsonl",
        "7b00a1e1d329b74b6ea8f022f74fa36d879a2708b8ff3ce88273ab718b316d8c",
    ),
}
OFF = DetectionPolicy(regions=REGIONS)
BASELINES = {"A-plus-ordered": "A-plus", "B-expanded": "B"}
MODES = ("key", "length")


def load_corpus(suite):
    filename, expected_hash = SUITES[suite]
    data = Path(__file__).with_name(filename).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValueError(f"021 {suite} corpus hash mismatch")
    rows = list(map(json.loads, data.splitlines()))
    for row in rows:
        text = row["text"]
        labels = sorted(
            row["spans"] + row["public"] + row["tokens"], key=lambda s: s[1]
        )
        checked_spans(text, [(start, end) for _, start, end in labels])
        assert row["tokens"] == [
            ["protected_token", *token.span()] for token in _TOKEN.finditer(text)
        ], row["id"]
    return rows


def span_set(matches):
    return {(match.kind, match.start, match.end) for match in matches}


def score(row, matches):
    gold = set(map(tuple, row["spans"]))
    addresses = {span for span in span_set(matches) if span[0] == "ADDRESS"}
    overlaps = {
        expected: [guess for guess in addresses if overlap(expected, guess)]
        for expected in gold - addresses
    }
    return {
        "tp": sorted(gold & addresses),
        "fp": sorted(addresses - gold),
        "fn": sorted(gold - addresses),
        "partial": sorted(span for span, guesses in overlaps.items() if guesses),
        "late_start_only": sorted(
            span
            for span, guesses in overlaps.items()
            if len(guesses) == 1 and span[1] < guesses[0][1] < guesses[0][2] == span[2]
        ),
        "split_partial": sorted(
            span for span, guesses in overlaps.items() if len(guesses) > 1
        ),
        "disjoint_fp": sorted(
            span
            for span in addresses
            if not any(overlap(span, target) for target in gold)
        ),
    }


def review_decisions(row, matches):
    gold = row["spans"]
    keep = [
        (match.start, match.end)
        for match in matches
        if match.kind == "ADDRESS"
        and not any(left <= match.start < match.end <= right for _, left, right in gold)
    ]
    added = []
    for kind, start, end in gold:
        cursor = start
        for match in matches:
            if match.kind != kind or not start <= match.start < match.end <= end:
                continue
            if cursor < match.start:
                added.append(PiiMatch(cursor, match.start, kind))
            cursor = match.end
        if cursor < end:
            added.append(PiiMatch(cursor, end, kind))
    blocked = any(
        overlap(add, shown) for add in span_set(added) for shown in span_set(matches)
    )
    return keep, added, blocked


def review_case(profile, row, matches, protected, store):
    text = row["text"]
    builtins = set(protected)
    extras = [match for match in matches if match not in builtins]
    keep, additions, blocked = review_decisions(row, matches)
    expected_chars = {
        pos for _, start, end in row["spans"] for pos in range(start, end)
    }
    for mode in MODES:
        revision = f"021/{profile}/{mode}"
        plan = analyze_text(
            text,
            policy_version=revision,
            policy=OFF,
            detector=lambda _: extras,
            token_mode=mode,
        )
        assert [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates] == matches
        assert all(
            m.sources
            == (
                ("builtin",)
                if PiiMatch(m.start, m.end, m.kind) in builtins
                else ("custom",)
            )
            for m in plan.candidates
        )
        checked_spans(text, [(m.start, m.end) for m in plan.candidates])
        decisions = {"keep": keep, "add": additions}
        if blocked:
            with rejects("ranges overlap"):
                approve_text_review(text, plan, policy_version=revision, **decisions)
            decisions = {"keep": keep}
        approval = approve_text_review(text, plan, policy_version=revision, **decisions)
        result = apply_text_review(text, approval, store, policy_version=revision)
        check_applied(text, result, mode, store)
        if not blocked:
            veiled = {
                pos
                for m in result.spans
                if m.kind == "ADDRESS" and m.decision == "veil"
                for pos in range(m.source_start, m.source_end)
            }
            assert veiled == expected_chars
    return {"keep": len(keep), "add": len(additions), "needs_new_plan": blocked}


def public_coverage(row, matches):
    return {
        tuple(span): {
            pos
            for match in matches
            if match.kind == "ADDRESS"
            for pos in range(max(span[1], match.start), min(span[2], match.end))
        }
        for span in row["public"]
    }


def delta(case, baseline, row, matches, original):
    public = public_coverage(row, matches)
    previous = public_coverage(row, original)
    old_ends = Counter(m.end for m in original if m.kind == "ADDRESS")
    new_ends = Counter(m.end for m in matches if m.kind == "ADDRESS")
    return {
        "late_start_to_exact": sorted(
            set(baseline["late_start_only"]) & set(case["tp"])
        ),
        "exact_lost": sorted(set(baseline["tp"]) - set(case["tp"])),
        "new_disjoint_fp": [
            span
            for span in case["disjoint_fp"]
            if not any(overlap(span, prior) for prior in baseline["disjoint_fp"])
        ],
        "new_public_hits": sorted(
            span for span, covered in public.items() if covered and not previous[span]
        ),
        "new_public_coverage": sorted(
            span for span, covered in public.items() if covered - previous[span]
        ),
        "removed_address_ends": sorted((old_ends - new_ends).elements()),
        "added_address_ends": sorted((new_ends - old_ends).elements()),
        "non_address_changed": (
            [m for m in original if m.kind != "ADDRESS"]
            != [m for m in matches if m.kind != "ADDRESS"]
        ),
    }


def structured_check(rules, model, store):
    expected = {
        "EMAIL": "demo-021@example.test",
        "PHONE": "010-0000-0837",
        "ACCOUNT": "123-45-67890",
        "RRN": "000229-3000000",
        "IP": "192.0.2.12",
        "CARD": "4111 1111 1111 1111",
    }
    text = (
        f"📨 {expected['EMAIL']} / {expected['PHONE']} / 계좌 {expected['ACCOUNT']}"
        f" / 주민번호 {expected['RRN']} / {expected['IP']} / {expected['CARD']}"
    )
    gold = sorted(
        (
            PiiMatch(text.index(value), text.index(value) + len(value), kind)
            for kind, value in expected.items()
        ),
        key=lambda match: match.start,
    )
    assert detect(text) == detect(text, policy=DetectionPolicy()) == gold
    protected = detect(text, policy=OFF)
    assert protected == gold
    model_matches = model(text)
    for matches in (
        rules(text),
        corrected_rules(text, protected),
        model_matches,
        expand_model_starts(text, model_matches, protected),
    ):
        assert [match for match in matches if match.kind in expected] == gold
    for mode in MODES:
        for policy in (None, DetectionPolicy()):
            direct = veil(text, store, policy=policy, token_mode=mode)
            assert unveil(direct.text, direct.keyset_id, store, token_mode=mode) == text
            assert all(value not in direct.text for value in expected.values())
            plan = analyze_text(
                text, policy_version="021/default", policy=policy, token_mode=mode
            )
            assert [PiiMatch(m.start, m.end, m.kind) for m in plan.candidates] == gold
            approval = approve_text_review(text, plan, policy_version="021/default")
            result = apply_text_review(
                text, approval, store, policy_version="021/default"
            )
            check_applied(text, result, mode, store)
            assert all(value not in result.text for value in expected.values())
    return sorted(expected)


def line_boundaries():
    for separator in ("\n", "\r\n"):
        prefix = "서울특별시" + separator
        stem = "대전광역시 서구 나무우물길 512-27"
        text = prefix + stem
        expected = [PiiMatch(len(prefix), len(text), "ADDRESS")]
        model = [PiiMatch(text.index("나무"), len(text), "ADDRESS")]
        assert corrected_rules(text, []) == expected
        assert expand_model_starts(text, model, []) == expected


def summarize(cases):
    counts = {
        metric: sum(len(case[metric]) for case in cases)
        for metric in (
            "tp",
            "fp",
            "fn",
            "partial",
            "late_start_only",
            "split_partial",
            "disjoint_fp",
        )
    }
    counts.update(metrics(counts))
    counts["review"] = {
        key: sum(case["review"][key] for case in cases)
        for key in ("keep", "add", "needs_new_plan")
    }
    counts["public_hits"] = dict(
        Counter(span[0] for case in cases for span in case["public_hits"])
    )
    if "delta" in cases[0]:
        counts["delta"] = {
            key: [case["id"] for case in cases if case["delta"][key]]
            for key in cases[0]["delta"]
        }
        counts["delta_counts"] = {
            key: sum(len(case["delta"][key]) for case in cases)
            for key in cases[0]["delta"]
            if key != "non_address_changed"
        }
    return counts


def run(suite, bundle, store):
    rows = load_corpus(suite)
    rules, model = Candidate("A-plus"), Candidate("B", bundle)
    structured = structured_check(rules, model, store)
    token_checks(store)
    line_boundaries()
    cases = {}
    for row in rows:
        text = row["text"]
        protected = detect(text, policy=OFF)
        baseline_b = model(text)
        profiles = {
            "A-plus": rules(text),
            "A-plus-ordered": corrected_rules(text, protected),
            "B": baseline_b,
            "B-expanded": expand_model_starts(text, baseline_b, protected),
        }
        row_cases = {}
        for name, matches in profiles.items():
            spans = span_set(matches)
            assert set(protected) <= set(matches), (row["id"], name)
            assert not any(
                overlap(mark, m) for mark in map(tuple, row["tokens"]) for m in spans
            )
            case = {
                "id": row["id"],
                "family": row["family"],
                "levels": row.get("levels"),
                "matches": sorted(spans, key=lambda span: span[1]),
                **score(row, matches),
                "public_hits": sorted(
                    span
                    for span, covered in public_coverage(row, matches).items()
                    if covered
                ),
                "review": review_case(name, row, matches, protected, store),
            }
            if name in BASELINES:
                prior = BASELINES[name]
                case["delta"] = delta(
                    case, row_cases[prior], row, matches, profiles[prior]
                )
            row_cases[name] = case
            cases.setdefault(name, []).append(case)
    return {
        "suite": suite,
        "corpus_sha256": SUITES[suite][1],
        "cases": len(rows),
        "checks": {
            "structured_kinds": structured,
            "review_modes": MODES,
            "protected_token_cases": sum(bool(row["tokens"]) for row in rows),
            "line_barriers": ["LF", "CRLF"],
            "review_paths_per_mode": len(rows) * len(cases),
        },
        "scores": {profile: summarize(group) for profile, group in cases.items()},
        "details": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=SUITES, default="development")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        store = SQLiteKeysetStore(Path(directory) / "synthetic.sqlite3", plaintext=True)
        report = run(args.suite, args.bundle, store)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
