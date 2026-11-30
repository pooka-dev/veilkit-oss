"""Score the pinned KDPII dataset without writing examples or predicted spans."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from veilkit import DetectionPolicy, PiiMatch, detect

REGISTRY = Path(__file__).resolve().parents[1] / "datasets" / "sources.json"
LABELS = {
    "CV_MILITARY_CAMP": None,
    "CV_POSITION": None,
    "CV_SEX": None,
    "DT_BIRTH": "DATE_OF_BIRTH",
    "FD_MAJOR": None,
    "LCP_COUNTRY": None,
    "LC_ADDRESS": "ADDRESS",
    "LC_PLACE": None,
    "OGG_CLUB": "ORG",
    "OGG_EDUCATION": "ORG",
    "OGG_RELIGION": "ORG",
    "OG_DEPARTMENT": None,
    "OG_WORKPLACE": "ORG",
    "PS_ID": "ONLINE_ID",
    "PS_NAME": "NAME",
    "PS_NICKNAME": None,
    "QT_ACCOUNT_NUMBER": "ACCOUNT",
    "QT_AGE": None,
    "QT_ALIEN_NUMBER": "RRN",
    "QT_CARD_NUMBER": "CARD",
    "QT_DRIVER_NUMBER": "DRIVER_LICENSE",
    "QT_GRADE": None,
    "QT_IP": "IP",
    "QT_LENGTH": None,
    "QT_MOBILE": "PHONE",
    "QT_PASSPORT_NUMBER": "PASSPORT",
    "QT_PHONE": "PHONE",
    "QT_PLATE_NUMBER": "VEHICLE_ID",
    "QT_RESIDENT_NUMBER": "RRN",
    "QT_WEIGHT": None,
    "TMI_EMAIL": "EMAIL",
    "TMI_SITE": None,
    "TM_BLOOD_TYPE": None,
}
_CORE_KINDS = {"ACCOUNT", "CARD"}
_NUMBER = re.compile(r"[0-9]+(?:[ \t.-]+[0-9]+)*")
_METRICS = ("exact", "core", "overlap")
_PROFILES = {
    "default": detect,
    "kr": partial(detect, policy=DetectionPolicy(regions=("KR",))),
    "korean-prose": partial(
        detect, policy=DetectionPolicy(regions=("KR",), korean_prose=True)
    ),
    "kr-finance": partial(
        detect, policy=DetectionPolicy(regions=("KR",), korean_finance=True)
    ),
}
Detector = Callable[[str], list[PiiMatch]]


class BenchmarkError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Gold:
    start: int
    end: int
    label: str


def dialogue_split(dialogue_id: str) -> str:
    return (
        "dev"
        if int.from_bytes(hashlib.sha256(dialogue_id.encode()).digest(), "big") % 5 == 0
        else "test"
    )


def numeric_core(text: str, start: int, end: int) -> tuple[int, int]:
    run = max(
        _NUMBER.finditer(text, start, end),
        key=lambda item: sum(char.isascii() and char.isdigit() for char in item[0]),
        default=None,
    )
    return run.span() if run is not None else (start, end)


def wilson(hits: int, total: int) -> list[float] | None:
    if not total:
        return None
    z = 1.959963984540054
    rate = hits / total
    denominator = 1 + z * z / total
    center = (rate + z * z / (2 * total)) / denominator
    error = (
        z
        / denominator
        * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total))
    )
    return [
        0.0 if hits == 0 else center - error,
        1.0 if hits == total else center + error,
    ]


def _pairs(
    text: str, gold: list[Gold], predictions: list[PiiMatch], metric: str
) -> set[int]:
    expected = [(span.start, span.end) for span in gold]
    actual = [(span.start, span.end) for span in predictions]
    if metric == "core":
        expected = [
            numeric_core(text, span.start, span.end)
            if LABELS[span.label] in _CORE_KINDS
            else edges
            for span, edges in zip(gold, expected, strict=True)
        ]
        actual = [
            numeric_core(text, span.start, span.end)
            if span.kind in _CORE_KINDS
            else edges
            for span, edges in zip(predictions, actual, strict=True)
        ]
    neighbors = []
    for span, (start, end) in zip(gold, expected, strict=True):
        neighbors.append(
            [
                index
                for index, (left, right) in enumerate(actual)
                if predictions[index].kind == LABELS[span.label]
                and (
                    start < right and left < end
                    if metric == "overlap"
                    else (start, end) == (left, right)
                )
            ]
        )

    assigned: dict[int, int] = {}

    def assign(target: int, visited: set[int]) -> bool:
        for prediction in neighbors[target]:
            if prediction in visited:
                continue
            visited.add(prediction)
            if prediction not in assigned or assign(assigned[prediction], visited):
                assigned[prediction] = target
                return True
        return False

    for target in range(len(gold)):
        assign(target, set())
    return set(assigned.values())


def score(dialogues: list[dict], detectors: dict[str, Detector], split: str) -> dict:
    totals: Counter = Counter()
    sentence_totals: Counter = Counter()
    skipped: Counter = Counter()
    counts: Counter = Counter()
    ids = set()
    by_engine = {name: Counter() for name in detectors}
    for dialogue in dialogues:
        sentences = dialogue["sentence"]
        dialogue_id, separator, _ = sentences[0]["id"].rpartition(".")
        if (
            not separator
            or dialogue_id in ids
            or any(row["id"].rpartition(".")[0] != dialogue_id for row in sentences)
        ):
            raise BenchmarkError("invalid or duplicated dialogue ID")
        ids.add(dialogue_id)
        if split != "all" and split != dialogue_split(dialogue_id):
            continue
        counts["dialogues"] += 1
        for sentence in sentences:
            text, annotations = sentence["form"], sentence["PNE"]
            counts["sentences"] += 1
            gold = []
            for row in annotations:
                label, start, end = row["label"], row["begin"], row["end"]
                if label not in LABELS:
                    raise BenchmarkError("unknown gold label")
                if not 0 <= start < end <= len(text) or text[start:end] != row["form"]:
                    skipped[label] += 1
                else:
                    gold.append(Gold(start, end, label))
            totals.update(span.label for span in gold)
            sentence_totals.update({span.label for span in gold})
            if not annotations:
                counts["negative_sentences"] += 1
            gold = sorted(
                (span for span in gold if LABELS[span.label] is not None),
                key=lambda span: (span.start, span.end, span.label),
            )
            for name, detector in detectors.items():
                counter = by_engine[name]
                predictions = detector(text)
                counter.update(
                    ("predictions", span.kind)
                    for span in predictions
                    if span.kind in _CORE_KINDS
                )
                if not annotations:
                    counter["negative_predictions"] += len(predictions)
                    counter["negative_sentences_with_predictions"] += bool(predictions)
                if not gold or not predictions:
                    continue
                counter.update(
                    ("any_kind_overlap", span.label)
                    for span in gold
                    if any(
                        span.start < prediction.end and prediction.start < span.end
                        for prediction in predictions
                    )
                )
                for metric in _METRICS:
                    hits = _pairs(text, gold, predictions, metric)
                    counter.update((metric, gold[index].label) for index in hits)
                    counter.update(
                        ("sentence", metric, label)
                        for label in {gold[i].label for i in hits}
                    )
    rows = {}
    for label, kind in LABELS.items():
        total = totals[label]
        result = {}
        for name, counter in by_engine.items():
            result[name] = (
                {
                    metric: {
                        "hits": counter[metric, label],
                        "recall": counter[metric, label] / total if total else None,
                        "wilson_95": wilson(counter[metric, label], total),
                        "sentence_hits": counter["sentence", metric, label],
                    }
                    for metric in _METRICS
                }
                if kind is not None
                else None
            )
            if kind is not None:
                result[name]["any_kind_overlap"] = counter["any_kind_overlap", label]
            if kind in _CORE_KINDS:
                predictions = counter["predictions", kind]
                result[name]["predicted_spans"] = predictions
                result[name]["exact_precision"] = (
                    counter["exact", label] / predictions if predictions else None
                )
        rows[label] = {
            "kind": kind,
            "spans": total,
            "sentences": sentence_totals[label],
            "excluded": skipped[label],
            "metrics": result,
        }
    negatives = counts["negative_sentences"]
    return {
        "split": split,
        "dialogues": counts["dialogues"],
        "sentences": counts["sentences"],
        "excluded_spans": sum(skipped.values()),
        "negative_sentences": negatives,
        "engines": {
            name: {
                "negative_predictions": counter["negative_predictions"],
                "false_positives_per_1000": counter["negative_predictions"]
                * 1000
                / negatives
                if negatives
                else None,
                "negative_sentences_with_predictions": counter[
                    "negative_sentences_with_predictions"
                ],
            }
            for name, counter in by_engine.items()
        },
        "labels": rows,
    }


def _ko_pii() -> tuple[str, Detector] | None:
    if importlib.util.find_spec("ko_pii") is None:
        return None
    from ko_pii import Anonymizer

    engine = Anonymizer(strategy="redact")
    kinds = {
        "PERSON": "NAME",
        "ADDRESS": "ADDRESS",
        "ORGANIZATION": "ORG",
        "ACCOUNT": "ACCOUNT",
        "CREDIT_CARD": "CARD",
        "CARD": "CARD",
        "FRN": "RRN",
        "DT_BIRTH": "DATE_OF_BIRTH",
        "FOREIGNER_REG": "RRN",
        "RESIDENT_ID": "RRN",
        "FOREIGNER": "RRN",
        "RRN": "RRN",
        "BIRTH_DATE": "DATE_OF_BIRTH",
        "VEHICLE": "VEHICLE_ID",
        "DRIVER_LICENSE": "DRIVER_LICENSE",
        "EMAIL": "EMAIL",
        "IP": "IP",
        "PASSPORT": "PASSPORT",
        "PHONE": "PHONE",
    }

    def predict(text: str) -> list[PiiMatch]:
        try:
            return [
                PiiMatch(hit.start, hit.end, kinds.get(hit.label, hit.label))
                for record in engine.process(text).detections
                if record.action.name == "BLOCK" and (hit := record.detection)
            ]
        except (ValueError, RuntimeError) as error:
            raise BenchmarkError("ko-pii could not score an input sentence") from error

    return f"ko-pii {importlib.metadata.version('ko-pii')}", predict


def markdown(report: dict) -> str:
    lines = [
        f"# KDPII ({report['split']})",
        "",
        (
            f"{report['dialogues']:,} dialogues · {report['sentences']:,} sentences · "
            f"{report['excluded_spans']} excluded spans · {report['negative_sentences']:,} negative sentences"
        ),
        "",
        "| Label | Kind | Spans | Engine | Exact (95% CI) | Core (95% CI) | Overlap (95% CI) |",
        "| --- | --- | ---: | --- | ---: | ---: | ---: |",
    ]

    def cell(result: dict) -> str:
        if result["recall"] is None:
            return "—"
        low, high = result["wilson_95"]
        return f"{result['recall']:.1%} ({low:.1%}–{high:.1%})"

    for label, row in report["labels"].items():
        prefix = f"| {label} | {row['kind'] or 'N/A'} | {row['spans']} |"
        if row["kind"] is None:
            lines.append(f"{prefix} — | — | — | — |")
        else:
            for engine, metrics in row["metrics"].items():
                lines.append(
                    f"{prefix} {engine} | "
                    + " | ".join(cell(metrics[m]) for m in _METRICS)
                    + " |"
                )
    lines.append("")
    for name, engine in report["engines"].items():
        rate = engine["false_positives_per_1000"]
        value = f"{rate:.2f}" if rate is not None else "N/A"
        lines.append(f"- {name} — {value} predictions per 1,000 unannotated sentences.")
    lines += ["", report["dataset"]["attribution"]]
    return "\n".join(lines) + "\n"


def _load(source: dict, path: Path) -> list[dict]:
    (file,) = source["files"]
    if path.stat().st_size != file["size"]:
        raise BenchmarkError("KDPII file size does not match the registry")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != file["sha256"]:
        raise BenchmarkError("KDPII hash does not match the registry")
    return json.loads(data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--split", choices=("all", "dev", "test"), default="dev")
    parser.add_argument("--profile", choices=tuple(_PROFILES), default="default")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--without-ko-pii", action="store_true")
    args = parser.parse_args()
    try:
        source = next(
            item
            for item in json.loads(REGISTRY.read_bytes())["datasets"]
            if item["name"] == "kdpii"
        )
        root = Path(
            os.environ.get("VEILKIT_BENCH_DATA") or Path.home() / ".cache/veilkit/bench"
        ).expanduser()
        path = args.input or root / "kdpii" / source["files"][0]["path"]
        detectors = {f"VeilKit {args.profile}": _PROFILES[args.profile]}
        if not args.without_ko_pii and (comparison := _ko_pii()) is not None:
            name, detector = comparison
            detectors[name] = detector
        report = score(_load(source, path), detectors, args.split)
        report["dataset"] = {
            key: source[key]
            for key in ("revision", "source_url", "license", "attribution")
        }
        report["dataset"]["sha256"] = source["files"][0]["sha256"]
        report["veilkit_version"] = importlib.metadata.version("veilkit")
        if args.json_out:
            if args.json_out.resolve() == path.resolve() or (
                args.json_out.exists() and args.json_out.samefile(path)
            ):
                raise BenchmarkError("--json-out must differ from the dataset path")
            args.json_out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        print(markdown(report), end="")
    except (OSError, BenchmarkError) as error:
        print(f"KDPII: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
