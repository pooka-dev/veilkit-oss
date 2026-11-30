"""Paired percentile intervals over resampled document families or templates."""

import math
import random
from collections import Counter, defaultdict

REPLICATES = 10_000
SEED = 261130


def _unit(base, candidate):
    counts = Counter(
        (metric, label)
        for metric in ("tp", "fp", "fn", "public", "public_hits")
        for label, *_ in candidate[metric]
    )
    counts.update(("base_tp", label) for label, *_ in base["tp"])
    counts.update(("base_public_hits", label) for label, *_ in base["public_hits"])
    counts.update(
        {
            ("forbidden", "crossed"): len(candidate["crossed_forbidden_joins"]),
            ("forbidden", "total"): candidate["forbidden_joins"],
        }
    )
    counts[("document_fp", len(candidate["fp"]))] += 1
    counts[
        ("document_person_fp", sum(label == "PERSON" for label, *_ in candidate["fp"]))
    ] += 1
    return counts


def _quantile(histogram, position):
    for value, frequency in sorted(histogram):
        position -= frequency
        if position <= 0:
            return value
    raise ValueError("Quantile exceeds document count")


def _metrics(counts, kinds, public):
    values = {}

    def rate(key, num, den):
        if den:
            values[key] = num / den

    for kind in kinds:
        tp, fp, fn = (counts[metric, kind] for metric in ("tp", "fp", "fn"))
        rate(f"{kind}/precision", tp, tp + fp)
        rate(f"{kind}/recall", tp, tp + fn)
        rate(f"{kind}/f1", 2 * tp, 2 * tp + fp + fn)
        if kind == "PERSON":
            rate("PERSON/recall_delta", tp - counts["base_tp", kind], tp + fn)
    for label in public:
        rate(f"public/{label}", counts["public_hits", label], counts["public", label])
        rate(
            f"public/{label}/delta",
            counts["public_hits", label] - counts["base_public_hits", label],
            counts["public", label],
        )
    rate(
        "forbidden_join_rate",
        counts["forbidden", "crossed"],
        counts["forbidden", "total"],
    )
    for key in ("document_fp", "document_person_fp"):
        histogram = [
            (value, amount)
            for (metric, value), amount in counts.items()
            if metric == key
        ]
        docs = sum(amount for _, amount in histogram)
        low = _quantile(histogram, (docs + 1) // 2)
        high = _quantile(histogram, docs // 2 + 1)
        values[f"{key}/median"] = (low + high) / 2
        values[f"{key}/p90"] = _quantile(histogram, math.ceil(0.9 * docs))
        values[f"{key}/mean"] = (
            sum(value * amount for value, amount in histogram) / docs
        )
    return values


def intervals(rows, baseline, candidate):
    groups = defaultdict(Counter)
    for row, base, actual in zip(rows, baseline, candidate, strict=True):
        if not row["id"] == base["id"] == actual["id"]:
            raise ValueError("Unpaired document in bootstrap")
        groups[row["family"]].update(_unit(base, actual))
    clusters = list(groups.values())
    total = sum(clusters, Counter())
    kinds = sorted({key for field, key in total if field in {"tp", "fp", "fn"}})
    public = sorted({key for field, key in total if field == "public"})
    point = _metrics(total, kinds, public)
    observed = defaultdict(list)
    if len(clusters) >= 2:
        rng = random.Random(SEED)
        cache = {}
        for _ in range(REPLICATES):
            draw = tuple(
                sorted(
                    Counter(rng.choices(range(len(clusters)), k=len(clusters))).items()
                )
            )
            if draw not in cache:
                counts = Counter()
                for index, multiplicity in draw:
                    for key, value in clusters[index].items():
                        counts[key] += value * multiplicity
                cache[draw] = _metrics(counts, kinds, public)
            for key, value in cache[draw].items():
                observed[key].append(value)

    result = {}
    for key, value in point.items():
        draws = sorted(observed[key])
        interval = (
            [draws[math.ceil(q * len(draws)) - 1] for q in (0.025, 0.975)]
            if draws
            else None
        )
        result[key] = {"estimate": value, "ci95": interval, "valid_draws": len(draws)}
    return {"clusters": len(clusters), "metrics": result}
