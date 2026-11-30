"""Compare candidates on E0, CP-04 and the frozen 015 holdout."""

import argparse
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path

from ..cp04.evaluate import parse as parse_cp04
from ..evaluate import CORPUS_SHA, verified_bytes
from .candidates import PROFILES, Candidate

ROOT = Path(__file__).resolve().parent
CP04_SHA = "cb96a5fcc2628739b8c901c0e6b21a3187c6a03e556c6c89837cdd2333234de8"
HOLDOUT_SHA = "eb9a75f2e29abc1b1c9488a363079eac118568410cea3eaf4c73f54159bfa30a"
PROSE = ("PERSON", "ORG", "ADDRESS")
STRUCTURED = ("EMAIL", "PHONE", "ACCOUNT", "RRN")
SEED = 261130


def inputs(e0):
    frozen = verified_bytes(e0, CORPUS_SHA)
    rows = [
        row for row in map(json.loads, frozen.splitlines()) if row["split"] == "holdout"
    ]
    for row in rows:
        row["cluster"] = row["family"]
        row["public"] = row.pop("negatives")
    yield "E0", CORPUS_SHA, rows

    cp04 = verified_bytes(ROOT.parent / "cp04" / "corpus.txt", CP04_SHA).decode()
    rows = [
        {
            "id": case_id,
            "text": text,
            "spans": expected,
            "public": public,
            "language": "ko",
            "region": "KR",
            "marked": False,
            "family": genre,
            "cluster": genre,
        }
        for case_id, genre, text, expected, public in parse_cp04(cp04)
    ]
    yield "CP04", CP04_SHA, rows

    holdout = verified_bytes(ROOT / "holdout" / "corpus.jsonl", HOLDOUT_SHA)
    yield "015", HOLDOUT_SHA, list(map(json.loads, holdout.splitlines()))


def overlap(left, right):
    return left[1] < right[2] and right[1] < left[2]


def checked_spans(text, matches):
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + (2 if ord(char) > 0xFFFF else 1))
    encoded = text.encode("utf-16-le")
    predicted = set()
    previous = 0
    for match in matches:
        start, end = match.start, match.end
        if not previous <= start < end <= len(text):
            raise ValueError("Invalid, unordered or overlapping Python span")
        if (
            encoded[2 * offsets[start] : 2 * offsets[end]].decode("utf-16-le")
            != text[start:end]
        ):
            raise ValueError("Span does not round-trip through UTF-16")
        predicted.add(("PERSON" if match.kind == "NAME" else match.kind, start, end))
        previous = end
    return predicted


def assess(row, candidate):
    expected = set(map(tuple, row["spans"]))
    public = set(map(tuple, row["public"]))
    detail = {
        "id": row["id"],
        "language": row["language"],
        "region": row["region"],
        "marked": row["marked"],
        "family": row["family"],
        "cluster": row["cluster"],
        "public": sorted(public),
    }
    try:
        matches = candidate(row["text"], row["region"])
    except Exception as error:  # noqa: BLE001 - record execution failures without scoring empty detections.
        return {
            **detail,
            "error": f"execution:{type(error).__name__}",
            "expected": sorted(expected),
        }
    try:
        predicted = checked_spans(row["text"], matches)
    except (UnicodeError, ValueError):
        return {**detail, "error": "offset", "expected": sorted(expected)}

    tp, fp, fn = expected & predicted, predicted - expected, expected - predicted
    partial = {
        gold
        for gold in fn
        if any(gold[0] == guess[0] and overlap(gold, guess) for guess in fp)
    }
    public_hits = {
        span for span in public if any(overlap(span, guess) for guess in predicted)
    }
    return {
        **detail,
        "tp": sorted(tp),
        "fp": sorted(fp),
        "fn": sorted(fn),
        "partial": sorted(partial),
        "public_hits": sorted(public_hits),
    }


def ratio(num, den):
    return num / den if den else None


def metrics(counts):
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    return {
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


def bootstrap(clusters):
    rng = random.Random(SEED)
    sample_size = len(clusters)
    if sample_size < 2:
        return None
    samples = defaultdict(list)
    for _ in range(2000):
        totals = Counter()
        for cluster in rng.choices(clusters, k=sample_size):
            totals.update(cluster)
        for label, value in metrics(totals).items():
            if value is not None:
                samples[label].append(value)
    intervals = {}
    for label, values in samples.items():
        values.sort()
        intervals[label] = [
            values[math.floor((len(values) - 1) * q)] for q in (0.025, 0.975)
        ]
    return intervals


def exact(cases, kinds, *, intervals=False):
    clusters = {kind: defaultdict(Counter) for kind in kinds}
    error_gold = Counter()
    for case in cases:
        if "error" in case:
            error_gold.update(kind for kind, *_ in case["expected"])
            continue
        for metric in ("tp", "fp", "fn", "partial"):
            for kind, *_ in case[metric]:
                if kind in clusters:
                    clusters[kind][case["cluster"]][metric] += 1
    scores = {}
    for kind, group in clusters.items():
        totals = sum(group.values(), Counter())
        counts = {name: totals[name] for name in ("tp", "fp", "fn", "partial")}
        counts.update(metrics(totals), unscored_gold=error_gold[kind])
        counts["gold"] = totals["tp"] + totals["fn"] + error_gold[kind]
        if intervals:
            # Include clusters with no spans for this type, so strata share the same draw population.
            names = sorted({case["cluster"] for case in cases})
            counts["bootstrap_95"] = bootstrap([group[name] for name in names])
        scores[kind] = counts
    return scores


def wilson(hits, total):
    if not total:
        return None
    z = 1.959963984540054
    rate = hits / total
    center = rate + z * z / (2 * total)
    radius = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total**2))
    scale = 1 + z * z / total
    return [max(0.0, (center - radius) / scale), min(1.0, (center + radius) / scale)]


def public_scores(cases):
    total, hits, errors = Counter(), Counter(), Counter()
    for case in cases:
        total.update(span[0] for span in case["public"])
        (errors if "error" in case else hits).update(
            span[0] for span in case.get("public_hits", case["public"])
        )
    return {
        kind: {
            "total": count,
            "hits": hits[kind],
            "unscored": errors[kind],
            "rate": ratio(hits[kind], count - errors[kind]),
            "wilson_95": wilson(hits[kind], count - errors[kind]),
        }
        for kind, count in sorted(total.items())
    }


def summarize(name, cases):
    scored_scope = cases
    if name == "E0":
        scored_scope = [
            case
            for case in cases
            if case["language"] == "ko"
            and case["region"] == "KR"
            and not case["marked"]
        ]
    structure = [
        case for case in cases if case["language"] == "ko" and case["region"] == "KR"
    ]
    groups = defaultdict(list)
    for case in cases:
        for group, fields in (
            ("language_region_mark", ("language", "region", "marked")),
            ("family", ("family",)),
        ):
            key = "/".join(str(case[field]) for field in fields)
            groups[group, key].append(case)
    return {
        "cases": len(cases),
        "error_ids": {case["id"]: case["error"] for case in cases if "error" in case},
        "prose": exact(scored_scope, PROSE, intervals=True),
        "structured_ko_kr": exact(structure, STRUCTURED, intervals=name == "E0"),
        "public_overlap": public_scores(cases),
        "slices": {
            f"{name}/{key}": {
                "cases": len(group),
                "exact": exact(group, (*PROSE, *STRUCTURED)),
                "public_overlap": public_scores(group),
            }
            for (name, key), group in sorted(groups.items())
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--e0-corpus", type=Path, required=True)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    args = parser.parse_args()
    candidate = Candidate(args.profile, args.bundle)
    args.output.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, corpus_sha, rows in inputs(args.e0_corpus):
        cases = [assess(row, candidate) for row in rows]
        report[name] = {"sha256": corpus_sha, **summarize(name, cases)}
        case_path = args.output / f"{args.profile}-{name}-cases.jsonl"
        with case_path.open("w", encoding="utf-8") as stream:
            for case in cases:
                stream.write(json.dumps(case, ensure_ascii=False) + "\n")
        print(
            f"{args.profile} {name}: {len(rows)} cases, {len(report[name]['error_ids'])} errors",
            flush=True,
        )
    (args.output / f"{args.profile}-summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return int(any(value["error_ids"] for value in report.values()))


if __name__ == "__main__":
    raise SystemExit(main())
