"""Compare synthetic 022 review candidates without running a model."""

import json
from collections import Counter

from veilkit import DetectionPolicy, PiiMatch, analyze_text, detect

from .candidates import comparison_extras
from .corpora import CORPORA, load_corpus
from .span_projection import _LINE_BREAK

PATHS = {
    "same_line": {},
    "022": {"line_breaks": True},
    "022_with_021": {"line_breaks": True, "use_021": True},
    "022_admin_variant": {"line_breaks": True, "administrative": True},
}


def _slice(text, match):
    breaks = _LINE_BREAK.findall(text, match.start, match.end)
    if len(breaks) > 1:
        return "multi_break"
    if breaks:
        return {"\n": "LF", "\r\n": "CRLF"}.get(breaks[0], "other_break")
    return "same_line"


def score(row, predictions):
    text = row["text"]
    truth = {PiiMatch(start, end, kind) for kind, start, end, _ in row["spans"]}
    results = set(predictions)
    counts = Counter()
    for correct in truth:
        group = (_slice(text, correct), correct.kind)
        counts[(*group, "gold")] += 1
        if correct in results:
            counts[(*group, "exact_tp")] += 1
            continue
        counts[(*group, "exact_fn")] += 1
        parts = sum(
            candidate.kind == correct.kind
            and candidate.start < correct.end
            and correct.start < candidate.end
            for candidate in results
        )
        if parts:
            counts[(*group, "partial")] += 1
        if parts > 1:
            counts[(*group, "split")] += 1
    for extra in results - truth:
        counts[(_slice(text, extra), extra.kind, "exact_fp")] += 1
    for kind, start, end, _ in row["forbidden_joins"]:
        cuts = list(_LINE_BREAK.finditer(text, start, end))
        crossed = cuts and any(
            candidate.start < cuts[0].start() and cuts[-1].end() < candidate.end
            for candidate in results
        )
        for tag in ("all", *row["tags"]):
            group = (row["line_ending"], kind, tag)
            counts[(*group, "forbidden_gold")] += 1
            if crossed:
                counts[(*group, "forbidden_hit")] += 1
    return counts


def compare(rows):
    policy = DetectionPolicy()
    scores = {path: Counter() for path in PATHS}
    diagnostic = {path: Counter() for path in PATHS}
    for row in rows:
        source = row["text"]
        builtins = detect(source, policy=policy)
        for path, options in PATHS.items():
            extras, counters = comparison_extras(source, builtins, **options)
            plan = analyze_text(
                source, policy_version=f"022/{path}", policy=policy,
                detector=lambda _: extras,
            )
            actual = [PiiMatch(match.start, match.end, match.kind) for match in plan.candidates]
            scores[path].update(score(row, actual))
            diagnostic[path].update(counters)
    return {
        path: {
            "scores": {"/".join(key): value for key, value in sorted(scores[path].items())},
            "exact_rates": _exact_rates(scores[path]),
            "diagnostics": {_diagnostic_key(key): value for key, value in diagnostic[path].items()},
        }
        for path in PATHS
    }


def _diagnostic_key(key):
    if isinstance(key, tuple):
        reason, separator = key
        return f"{reason}/{ascii(separator)}"
    return key


def _exact_rates(counts):
    groups = {key[:-1] for key in counts if len(key) == 3}
    rates = {}
    for group in sorted(groups):
        tp = counts[(*group, "exact_tp")]
        predicted = tp + counts[(*group, "exact_fp")]
        gold = counts[(*group, "gold")]
        rates["/".join(group)] = {
            "precision": tp / predicted if predicted else None,
            "recall": tp / gold if gold else None,
        }
    return rates


if __name__ == "__main__":
    print(json.dumps({name: compare(load_corpus(name)) for name in CORPORA}, indent=2))
