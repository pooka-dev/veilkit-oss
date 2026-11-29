"""Score the independently authored CP-04 Korean prose fixture."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from veilkit import DetectionPolicy, detect, detect_pii

POSITIVE_KINDS = ("PERSON", "ORG", "ADDRESS")
PUBLIC_KINDS = ("PUBLIC_CODE", "PUBLIC_TITLE", "PUBLIC_PLACE", "COMMON", "NONPERSON")
ANNOTATION = re.compile(r"\[([A-Z_]+)\|([^\[\]]+)\]")
GENRES = ("minutes", "mail", "contract", "petition")
REGIONS = ("KR", "US", "UK")


def parse(source):
    seen = set()
    for row in source.splitlines():
        header, annotated = row.split(" — ", 1)
        case_id, genre = header.split()
        if case_id in seen or genre not in GENRES:
            raise ValueError(f"Duplicate case or unknown genre: {header}")
        seen.add(case_id)

        text, end = "", 0
        expected, public = set(), set()
        for match in ANNOTATION.finditer(annotated):
            text += annotated[end : match.start()]
            kind, value = match.groups()
            span = (kind, len(text), len(text) + len(value))
            if kind not in (*POSITIVE_KINDS, *PUBLIC_KINDS):
                raise ValueError(f"Unknown annotation kind in {case_id}: {kind}")
            if kind in POSITIVE_KINDS:
                expected.add(span)
            else:
                public.add(span)
            text += value
            end = match.end()
        text += annotated[end:]
        if not (expected or public) or "[" in text or "]" in text:
            raise ValueError(f"Missing or malformed annotations in {case_id}")
        yield case_id, genre, text, expected, public


def checked_spans(matches, text):
    spans = set()
    next_start = 0
    for match in matches:
        kind = "PERSON" if match.kind == "NAME" else match.kind
        if not next_start <= match.start < match.end <= len(text):
            raise ValueError(f"Unordered, overlapping, or invalid match: {match}")
        spans.add((kind, match.start, match.end))
        next_start = match.end
    return spans


def overlaps(left, right):
    return left[1] < right[2] and right[1] < left[2]


def summary(rows, policy, *, default_alias=False):
    counts = {metric: Counter() for metric in ("TP", "FP", "FN", "overlap_only")}
    public_hits, public_counts, genres = Counter(), Counter(), Counter()
    cases = {}

    for case_id, genre, text, expected, public in rows:
        matches = detect(text, policy=policy)
        if default_alias and matches != detect_pii(text):
            raise ValueError(f"detect_pii(text) and detect(text) differ in {case_id}")
        predicted = checked_spans(matches, text)
        tp = predicted & expected
        fp = predicted - expected
        fn = expected - predicted
        partial = {
            gold
            for gold in fn
            if any(gold[0] == guess[0] and overlaps(gold, guess) for guess in fp)
        }
        hits = {
            span for span in public if any(overlaps(span, guess) for guess in predicted)
        }
        for metric, spans in zip(counts, (tp, fp, fn, partial), strict=True):
            counts[metric].update(kind for kind, _, _ in spans)
        public_counts.update(kind for kind, _, _ in public)
        public_hits.update(kind for kind, _, _ in hits)
        genres[genre] += 1
        cases[case_id] = {
            label: [
                [kind, start, end, text[start:end]]
                for kind, start, end in sorted(spans)
            ]
            for label, spans in (
                ("tp", tp),
                ("fp", fp),
                ("fn", fn),
                ("public_hits", hits),
            )
            if spans
        }

    kinds = (*POSITIVE_KINDS, *sorted(counts["FP"].keys() - set(POSITIVE_KINDS)))
    return {
        "exact": {
            kind: {metric: counter[kind] for metric, counter in counts.items()}
            for kind in kinds
        },
        "public_overlap": {
            kind: {"hits": public_hits[kind], "total": public_counts[kind]}
            for kind in PUBLIC_KINDS
        },
        "genre_counts": dict(genres),
        "cases": cases,
    }


def main():
    corpus = Path(__file__).with_name("corpus.txt").read_bytes()
    rows = list(parse(corpus.decode("utf-8")))
    profiles = {
        "default": summary(rows, None, default_alias=True),
        "multi": summary(rows, DetectionPolicy(regions=REGIONS)),
        "ko_prose": summary(rows, DetectionPolicy(regions=REGIONS, korean_prose=True)),
    }
    report = {"corpus_sha256": hashlib.sha256(corpus).hexdigest(), "profiles": profiles}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
