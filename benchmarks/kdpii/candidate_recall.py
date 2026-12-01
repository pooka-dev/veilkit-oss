"""Measure untyped number candidate coverage on the pinned KDPII dataset."""

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path

from veilkit._detection import _untokenized_ranges

from benchmarks.kdpii.evaluate import (
    REGISTRY,
    _load,
    dialogue_split,
    numeric_core,
    wilson,
)

_DIGITS = re.compile(r"[0-9]+")
_RUN = re.compile(r"[0-9]+(?:[ \t.\-]+[0-9]+)*")
_MIN_DIGITS = 10
_MAX_DIGITS = 19
_MAX_GROUPS = 6
_LABELS = {"QT_ACCOUNT_NUMBER": "ACCOUNT", "QT_CARD_NUMBER": "CARD"}
_METHODS = ("compact", "whole_run", "subranges")
_LOAD_METRICS = (
    "candidates",
    "sentences_with_candidates",
    "max_candidates_in_sentence",
    "unannotated_candidates",
    "unannotated_candidate_sentences",
)


def number_candidates(text: str) -> dict[str, set[tuple[int, int]]]:
    """Generate three sets of original-coordinate spans using only the sentence."""
    result = {method: set() for method in _METHODS}
    for left, right in _untokenized_ranges(text):
        for run in _RUN.finditer(text, left, right):
            groups = list(_DIGITS.finditer(text, *run.span()))
            total_digits = sum(group.end() - group.start() for group in groups)
            if _MIN_DIGITS <= total_digits <= _MAX_DIGITS:
                result["whole_run"].add(run.span())
                result["subranges"].add(run.span())
            for first, group in enumerate(groups):
                digits = group.end() - group.start()
                if _MIN_DIGITS <= digits <= _MAX_DIGITS:
                    result["compact"].add(group.span())

                digits = 0
                for last in groups[first : first + _MAX_GROUPS]:
                    digits += last.end() - last.start()
                    if digits > _MAX_DIGITS:
                        break
                    if digits >= _MIN_DIGITS:
                        result["subranges"].add((group.start(), last.end()))
    return result


def score_candidates(dialogues: list[dict], split: str) -> dict:
    counts: Counter = Counter()
    totals: Counter = Counter()
    excluded: Counter = Counter()
    hits = {method: Counter() for method in _METHODS}
    loads = {method: Counter() for method in _METHODS}
    for dialogue in dialogues:
        sentences = dialogue["sentence"]
        if dialogue_split(sentences[0]["id"].rpartition(".")[0]) != split:
            continue
        counts["dialogues"] += 1
        for row in sentences:
            text, annotations = row["form"], row["PNE"]
            counts["sentences"] += 1
            counts["unannotated_sentences"] += not annotations

            gold = []
            for span in annotations:
                kind = _LABELS.get(span["label"])
                if kind is None:
                    continue
                left, right = span["begin"], span["end"]
                if (
                    not 0 <= left < right <= len(text)
                    or text[left:right] != span["form"]
                ):
                    excluded[kind] += 1
                    continue
                gold.append((kind, numeric_core(text, left, right)))
                totals[kind] += 1

            for method, candidates in number_candidates(text).items():
                counts_for_method = loads[method]
                size = len(candidates)
                counts_for_method["candidates"] += size
                counts_for_method["sentences_with_candidates"] += bool(size)
                counts_for_method["max_candidates_in_sentence"] = max(
                    counts_for_method["max_candidates_in_sentence"], size
                )
                if not annotations:
                    counts_for_method["unannotated_candidates"] += size
                    counts_for_method["unannotated_candidate_sentences"] += bool(size)

                # Consume each candidate at most once, even if target labels overlap.
                for kind, span in gold:
                    if span in candidates:
                        hits[method][kind] += 1
                        candidates.remove(span)

    unannotated = counts["unannotated_sentences"]
    return {
        "split": split,
        **counts,
        "excluded_target_spans": dict(excluded),
        "methods": {
            method: {
                **{key: loads[method][key] for key in _LOAD_METRICS},
                "unannotated_candidates_per_1000": (
                    loads[method]["unannotated_candidates"] * 1000 / unannotated
                    if unannotated
                    else None
                ),
                "targets": {
                    kind: {
                        "hits": hits[method][kind],
                        "spans": totals[kind],
                        "recall": hits[method][kind] / totals[kind]
                        if totals[kind]
                        else None,
                        "wilson_95": wilson(hits[method][kind], totals[kind]),
                    }
                    for kind in _LABELS.values()
                },
            }
            for method in _METHODS
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    args = parser.parse_args()
    source = next(
        item
        for item in json.loads(REGISTRY.read_bytes())["datasets"]
        if item["name"] == "kdpii"
    )
    record = source["files"][0]
    root = Path(
        os.environ.get("VEILKIT_BENCH_DATA") or Path.home() / ".cache/veilkit/bench"
    ).expanduser()
    path = args.input or root / "kdpii" / record["path"]
    report = score_candidates(_load(source, path), args.split)
    report["dataset"] = {
        key: source[key] for key in ("revision", "source_url", "license", "attribution")
    }
    report["dataset"]["sha256"] = record["sha256"]
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
