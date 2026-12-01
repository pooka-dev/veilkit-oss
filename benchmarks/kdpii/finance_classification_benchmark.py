"""Compare exact accuracy, prediction changes, and CPU timing with the frozen profile."""

import argparse
import json
import math
import os
import platform
from collections import Counter
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from benchmarks.kdpii.evaluate import LABELS, REGISTRY, _load, dialogue_split, score
from benchmarks.kdpii.finance_classification import experimental, frozen
from benchmarks.kdpii.finance_perf import MIXED
from benchmarks.ko_prose.benchmark import workloads
from benchmarks.ko_prose.cp04.evaluate import parse
from benchmarks.ko_prose.evaluate import CORPUS_SHA, verified_bytes

_CP04 = Path(__file__).resolve().parents[1] / "ko_prose" / "cp04" / "corpus.txt"
_CP04_SHA = "cb96a5fcc2628739b8c901c0e6b21a3187c6a03e556c6c89837cdd2333234de8"
_ENGINES = {"frozen": frozen, "experimental": experimental}
_FINANCE = {"ACCOUNT", "CARD"}
_DECOYS = (
    "배송번호 4000-0000-0000-0000",
    "일반코드-4000-0000-0000-0000",
    "MODEL-4000-0000-0000-0000",
    "금액 4000-0000-0000-0000",
    "4000-0000-0000-0000원입니다",
    "1:4000-0000-0000-0000:2",
    "12 – 4000-0000-0000-0000",
    "12 - 4000-0000-0000-0000",
    "4000-0000-0000-0000 - 12",
    "시티은행업 123 456 789012",
    "119-77-123456 시티은행업",
    "https://a.example/123456789012 시티은행인데요",
    "123 :            123456789012 시티은행인데요",
    "카드번호 아님 - 공개 시험값 1000 0000 0000 0000",
    "카드번호: 1000 0000 0000 0000 12/29/2026",
    "카드번호: 1000 0000 0000 0000 12/2929X",
    "4000 0000 [[veilkit:0123456789abcdef0123456789abcdef:1]] 0000 0000",
)


def _signature(matches, length):
    result = set()
    last = 0
    for match in matches:
        if not last <= match.start < match.end <= length:
            raise ValueError("A prediction crossed a source boundary.")
        kind = "PERSON" if match.kind == "NAME" else match.kind
        result.add((kind, match.start, match.end))
        last = match.end
    return result


def differences(rows):
    counts = Counter()
    added, removed = Counter(), Counter()
    for text, expected, public in rows:
        before = _signature(frozen(text), len(text))
        after = _signature(experimental(text), len(text))
        new, lost = after - before, before - after
        counts["cases"] += 1
        counts["changed_cases"] += bool(new or lost)
        counts["non_finance_changed_cases"] += any(
            kind not in _FINANCE for kind, _, _ in new | lost
        )
        added.update(kind for kind, _, _ in new)
        removed.update(kind for kind, _, _ in lost)
        counts["new_exact_hits"] += len(new & expected)
        counts["lost_exact_hits"] += len(lost & expected)
        for _, left, right in public:
            counts["public_spans"] += 1
            old_overlap = any(left < end and start < right for _, start, end in before)
            new_overlap = any(left < end and start < right for _, start, end in after)
            counts["new_public_overlaps"] += new_overlap and not old_overlap
            counts["lost_public_overlaps"] += old_overlap and not new_overlap
    return {
        "counts": dict(counts),
        "added_by_kind": dict(added),
        "removed_by_kind": dict(removed),
    }


def paired_timing(texts: list[str], rounds: int) -> dict:
    samples = {name: [] for name in _ENGINES}
    names = tuple(_ENGINES)
    for trial in range(rounds + 2):
        for name in names if trial % 2 == 0 else reversed(names):
            run = _ENGINES[name]
            start = perf_counter_ns()
            for text in texts:
                run(text)
            if trial >= 2:
                samples[name].append((perf_counter_ns() - start) / 1e6)
    stats = {
        name: {
            "p50_ms": median(values),
            "p95_ms": sorted(values)[math.ceil(rounds * 0.95) - 1],
        }
        for name, values in samples.items()
    }
    return {
        "inputs": len(texts),
        "utf8_bytes": sum(len(text.encode()) for text in texts),
        "rounds": rounds,
        **stats,
        "p95_change_percent": (
            stats["experimental"]["p95_ms"] / stats["frozen"]["p95_ms"] - 1
        )
        * 100,
    }


def kdpii_cases(corpus, split):
    for dialogue in corpus:
        sentences = dialogue["sentence"]
        if dialogue_split(sentences[0]["id"].rpartition(".")[0]) != split:
            continue
        for row in sentences:
            text = row["form"]
            expected = set()
            for span in row["PNE"]:
                kind = LABELS[span["label"]]
                start, end = span["begin"], span["end"]
                if (
                    kind
                    and 0 <= start < end <= len(text)
                    and text[start:end] == span["form"]
                ):
                    expected.add(("PERSON" if kind == "NAME" else kind, start, end))
            yield text, expected, set()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--e0", type=Path, help="path to the pinned E0 corpus.jsonl")
    parser.add_argument(
        "--rounds", type=int, default=15, help="paired timing trials, zero skips timing"
    )
    args = parser.parse_args()
    if args.rounds < 0:
        parser.error("--rounds must be nonnegative")
    source = next(
        item
        for item in json.loads(REGISTRY.read_bytes())["datasets"]
        if item["name"] == "kdpii"
    )
    record = source["files"][0]
    root = Path(
        os.environ.get("VEILKIT_BENCH_DATA") or Path.home() / ".cache/veilkit/bench"
    )
    corpus = _load(source, args.input or root / "kdpii" / record["path"])
    summary = score(corpus, _ENGINES, args.split)
    cases = {
        "KDPII": list(kdpii_cases(corpus, args.split)),
        "CP-04": [
            (text, gold, public)
            for _, _, text, gold, public in parse(
                verified_bytes(_CP04, _CP04_SHA).decode()
            )
        ],
        "synthetic_decoys": [
            (text, set(), {("PUBLIC", 0, len(text))}) for text in _DECOYS
        ],
    }
    if args.e0 is not None:
        cases["E0"] = [
            (
                row["text"],
                set(map(tuple, row["spans"])),
                set(map(tuple, row["negatives"])),
            )
            for row in map(json.loads, verified_bytes(args.e0, CORPUS_SHA).splitlines())
            if row["split"] == "holdout"
        ]
    result = {
        "accuracy": summary,
        "dataset_sha256": record["sha256"],
        "side_effects": {key: differences(rows) for key, rows in cases.items()},
        "environment": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "os": platform.platform(),
        },
    }
    if args.rounds:
        timing_cases = {
            key: [row[0] for row in values] for key, values in cases.items()
        }
        known = workloads()
        timing_cases.update(
            {
                "ascii_1mib_clear": [known["ascii_1mib_clear"][0]],
                "ascii_1mib_dense_email": [known["ascii_1mib_dense_email"][0]],
                "korean_10000_chars": [known["korean_10000_chars"][0]],
                "mixed_120kb": [MIXED * (120_000 // len(MIXED.encode()))],
                "dense_finance": [
                    "현대 다이너스카드 3000 000000 0012 시티은행-884-19-004562\n" * 1200
                ],
                "numeric_chain_1600": [" ".join(["4000"] * 1600) + ".1"],
                "numeric_chain_6400": [" ".join(["4000"] * 6400) + ".1"],
            }
        )
        result["timing"] = {
            key: paired_timing(texts, args.rounds)
            for key, texts in timing_cases.items()
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
