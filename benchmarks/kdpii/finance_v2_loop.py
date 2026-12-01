"""Run the bounded v2 classification experiment and an XLSX round trip per version."""

import argparse
import json
import os
import sys
from io import BytesIO
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from openpyxl import Workbook, load_workbook
from veilkit import DetectionPolicy, SQLiteKeysetStore, unveil, veil
from veilkit.documents import xlsx

from benchmarks.kdpii.evaluate import REGISTRY, _load, score
from benchmarks.kdpii.finance_classification import experimental, frozen
from benchmarks.kdpii.finance_classification_benchmark import _DECOYS
from benchmarks.kdpii.finance_v2 import VERSIONS, DetectorV2, learn

_TARGETS = ("QT_ACCOUNT_NUMBER", "QT_CARD_NUMBER")
_POLICY = DetectionPolicy(regions=(), kinds=("ACCOUNT", "CARD"))
_NUMBER_1 = "119-77-123456"
_NUMBER_2 = "4000-0000-0000-0000"
_ACCOUNT_TEXT = f"계좌번호: {_NUMBER_1}"
_CARD_TEXT = f"카드번호: {_NUMBER_2}"
_VALID_EXPIRY = "카드번호: 1000 0000 0000 0000 12/29"
_EXPIRY_NEGATIVES = tuple(_VALID_EXPIRY + part for part in ("１", ":00", "–9000"))
_CONTROLS = (*_DECOYS, *_EXPIRY_NEGATIVES)


def _milliseconds(start):
    return (perf_counter_ns() - start) / 1e6


def _xlsx_values(data):
    file = load_workbook(BytesIO(data))
    try:
        sheet = file["Fixture"]
        return tuple(sheet[key].value for key in ("A1", "B2", "B3", "C2"))
    finally:
        file.close()


def _check(condition, stage):
    if not condition:
        raise AssertionError(stage)


def e2e(detector, store):
    """Use the detector through both production masking entry points on synthetic data."""
    before = perf_counter_ns()
    text = f"{_ACCOUNT_TEXT}\n{_CARD_TEXT}\n공개 값"
    masked = veil(text, store, policy=_POLICY, detector=detector)
    restored = unveil(masked.text, masked.keyset_id, store)
    _check(
        all(value not in masked.text for value in (_NUMBER_1, _NUMBER_2)), "text-mask"
    )
    _check(restored == text and "공개 값" in masked.text, "text-restore")
    text_ms = _milliseconds(before)

    book = Workbook()
    sheet = book.active
    sheet.title = "Fixture"
    sheet["A1"] = "Header"
    sheet["B2"] = _ACCOUNT_TEXT
    sheet["B3"] = _CARD_TEXT
    sheet["C2"] = "배송번호 7000-0000-0000-0001"
    output = BytesIO()
    book.save(output)
    source = output.getvalue()
    scope = {"sheet": "Fixture", "rows": (2, 3), "columns": (2, 2)}
    before = perf_counter_ns()
    preview = xlsx.preview(source, **scope, policy=_POLICY, detector=detector)
    _check(
        {(m.unit, m.kind, m.start, m.end) for m in preview}
        == {
            ("B2", "ACCOUNT", len(_ACCOUNT_TEXT) - len(_NUMBER_1), len(_ACCOUNT_TEXT)),
            ("B3", "CARD", len(_CARD_TEXT) - len(_NUMBER_2), len(_CARD_TEXT)),
        },
        "xlsx-preview",
    )
    result = xlsx.veil(source, store, **scope, policy=_POLICY, detector=detector)
    values = _xlsx_values(result.data)
    _check(_NUMBER_1 not in values[1] and _NUMBER_2 not in values[2], "xlsx-mask")
    _check(values[0] == "Header" and values[3] == sheet["C2"].value, "xlsx-scope")
    restored = xlsx.unveil(result.data, result.keyset_id, store)
    _check(_xlsx_values(restored) == _xlsx_values(source), "xlsx-restore")
    return {"text_ms": text_ms, "xlsx_ms": _milliseconds(before), "passed": True}


def quality(corpus, detector, split):
    started = perf_counter_ns()
    result = score(corpus, {"candidate": detector}, split)
    targets = {}
    for label in _TARGETS:
        row = result["labels"][label]
        metrics = row["metrics"]["candidate"]
        targets[row["kind"]] = {
            "hits": metrics["exact"]["hits"],
            "spans": row["spans"],
            "precision": metrics["exact_precision"],
            "core_hits": metrics["core"]["hits"],
        }
    return {
        "targets": targets,
        "unannotated_predictions": result["engines"]["candidate"][
            "negative_predictions"
        ],
        "elapsed_ms": _milliseconds(started),
    }


def controlled(detector):
    count = 0
    for text in _CONTROLS:
        before = {(m.start, m.end, m.kind) for m in frozen(text)}
        after = {(m.start, m.end, m.kind) for m in detector(text)}
        count += bool(after - before)
    return count


def reached(result):
    return all(
        item["spans"] > 0 and 100 * item["hits"] >= 99 * item["spans"]
        for item in result["targets"].values()
    )


def rank(replay):
    scores = replay["dev"]["targets"].values()
    return (
        -replay["new_control_cases"],
        -replay["dev"]["unannotated_predictions"],
        min(item["hits"] / item["spans"] if item["spans"] else 0 for item in scores),
        sum(item["hits"] for item in scores),
        min(item["precision"] or 0 for item in scores),
    )


def run(corpus):
    seen = []
    training_start = perf_counter_ns()
    shapes, aliases = learn(corpus)
    training_ms = _milliseconds(training_start)
    active = {}
    with TemporaryDirectory(prefix="veilkit-finance-e2e-") as directory:
        store = SQLiteKeysetStore(
            Path(directory) / "keysets.sqlite", key=token_bytes(32)
        )
        reference = {
            "dev": quality(corpus, experimental, "dev"),
            "e2e": e2e(experimental, store),
            "new_control_cases": controlled(experimental),
        }
        for index, version in enumerate(VERSIONS, 1):
            start = perf_counter_ns()
            detector = DetectorV2(version, shapes, aliases)
            setup_ms = _milliseconds(start)
            measurement = {
                "version": f"v2.{index:02d}",
                "focus": version.focus,
                "setup_ms": setup_ms,
                "dev": quality(corpus, detector, "dev"),
                "new_control_cases": controlled(detector),
            }
            e2e_start = perf_counter_ns()
            try:
                measurement["e2e"] = e2e(detector, store)
            except AssertionError as error:
                measurement["e2e"] = {"passed": False, "failed_stage": str(error)}
            except (ValueError, TypeError, OSError) as error:
                measurement["e2e"] = {
                    "passed": False,
                    "error_type": type(error).__name__,
                }
            measurement["e2e"]["total_ms"] = _milliseconds(e2e_start)
            seen.append(measurement)
            active[index] = detector
            print(
                json.dumps(measurement, ensure_ascii=False, separators=(",", ":")),
                file=sys.stderr,
                flush=True,
            )
            if (
                reached(measurement["dev"])
                and measurement["e2e"]["passed"]
                and not measurement["new_control_cases"]
            ):
                measurement["test"] = quality(corpus, detector, "test")
                if reached(measurement["test"]):
                    return {
                        "training_ms": training_ms,
                        "reference": reference,
                        "versions": seen,
                        "selected": index,
                        "reached": True,
                    }

    eligible = [record for record in seen if record["e2e"]["passed"]]
    if not eligible:
        return {
            "training_ms": training_ms,
            "reference": reference,
            "versions": seen,
            "selected": None,
            "reached": False,
        }
    best = max(eligible, key=rank)
    index = int(best["version"].rpartition(".")[2])
    if "test" not in best:
        best["test"] = quality(corpus, active[index], "test")
    return {
        "training_ms": training_ms,
        "reference": reference,
        "versions": seen,
        "selected": index,
        "reached": reached(best["test"]) and not best["new_control_cases"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    args = parser.parse_args()
    source = next(
        item
        for item in json.loads(REGISTRY.read_bytes())["datasets"]
        if item["name"] == "kdpii"
    )
    root = Path(
        os.environ.get("VEILKIT_BENCH_DATA") or Path.home() / ".cache/veilkit/bench"
    )
    record = source["files"][0]
    report = run(_load(source, args.input or root / "kdpii" / record["path"]))
    report["dataset_sha256"] = record["sha256"]
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
