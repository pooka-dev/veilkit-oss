"""Replay supported local OCR paths against synthetic pixel fixtures."""

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from sys import platform
from time import perf_counter_ns, sleep
from typing import Any

from veilkit import image

from .candidate_measurements import TIMING_LOCK as _LOCK
from .candidate_measurements import timing_lock
from .qualify_korean_ocr import _area, _Case, _Fixture, _fixture, _score
from .run import _dump_report, _environment, _rss_bytes, nearest_rank

_PADDING = 2
_ENGINES = ("veilkit-ocr", "veilkit-vision-word", "tesseract-word")
_Detector = Callable[[bytes], list[image.Region]]
_CASES = (
    _Case(
        "phone-clean",
        34,
        ((("지원팀 샘플", False),), (("휴대전화 ", False), ("010-0000-7319", True))),
    ),
    _Case(
        "phone-rotated",
        36,
        ((("상담 접수 ", False), ("010-0000-8971", True)),),
        angle=-8,
    ),
    _Case(
        "email-compact",
        21,
        ((("접수 안내", False),), (("회신 ", False), ("qa+audit@example.test", True))),
        encoding="JPEG",
    ),
    _Case(
        "email-alone", 32, ((("검토 문서", False),), (("review@mail.example", True),))
    ),
    _Case(
        "account-label",
        35,
        ((("계좌번호 ", False), ("23-47-91", True)), (("테스트 양식", False),)),
    ),
    _Case(
        "two-fields",
        30,
        (
            (("전화 ", False), ("010-0000-9934", True)),
            (("회신 ", False), ("check@example.test", True)),
        ),
        encoding="JPEG",
        angle=4,
    ),
    _Case(
        "public-notes",
        32,
        ((("회의 시간은 오후 세 시", False),), (("공개 자료 712", False),)),
    ),
    _Case(
        "public-reference",
        31,
        ((("문서번호 23-47-91", False),), (("공개 공지 사항", False),)),
    ),
)
_RAPID_FILES = ("ch_PP-OCRv5_det_mobile.onnx", "korean_PP-OCRv5_rec_mobile.onnx")
_MODELS = {
    "tesseract-word": ("kor.traineddata", "eng.traineddata"),
    "veilkit-ocr": _RAPID_FILES if platform in ("win32", "linux") else (),
    "veilkit-vision-word": (),
}


@dataclass(frozen=True, slots=True)
class _Observation:
    detect_ns: int
    detect_to_png_ns: int
    coverage: dict[str, int]


class _OutputOracleFailure(Exception):
    def __init__(self, error: Exception, detect_ns: int, detect_to_png_ns: int):
        self.error_type = type(error).__name__
        self.detect_ns = detect_ns
        self.detect_to_png_ns = detect_to_png_ns
        super().__init__(self.error_type)


def _load(candidate: str, model_dir: Path, api_timeout: float | None) -> _Detector:
    if candidate == "tesseract-word":
        os.environ["TESSDATA_PREFIX"] = str(model_dir)
        return lambda data: image.detect_regions(data, backend="tesseract")
    if candidate == "veilkit-vision-word":
        return lambda data: image.detect_regions(
            data,
            backend="vision-word",
            timeout=10 if api_timeout is None else api_timeout,
        )
    return lambda data: image.detect_regions(data, model_dir=model_dir)


def _observe(detector: _Detector, fixture: _Fixture) -> _Observation:
    started = perf_counter_ns()
    regions = detector(fixture.data)
    detected = perf_counter_ns()
    output = image.redact(fixture.data, regions, padding=_PADDING)
    saved = perf_counter_ns()
    try:
        coverage = _score(fixture, regions, output=output)
    except Exception as error:
        raise _OutputOracleFailure(
            error, detected - started, saved - started
        ) from error
    return _Observation(detected - started, saved - started, coverage)


def _model_manifest(candidate: str, model_dir: Path) -> dict[str, str]:
    manifest = {}
    for filename in _MODELS[candidate]:
        with (model_dir / filename).open("rb") as handle:
            manifest[filename] = file_digest(handle, "sha256").hexdigest()
    return manifest


def _measure(
    candidate: str,
    model_dir: Path,
    fixtures: Sequence[tuple[_Case, _Fixture]],
    failures: list[dict[str, Any]],
    samples: int,
    warmups: int,
    api_timeout: float | None = None,
) -> dict[str, Any]:
    os.environ["OMP_THREAD_LIMIT"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"
    stage = "model_manifest"
    setup: dict[str, Any] = {}
    try:
        setup["model_sha256"] = _model_manifest(candidate, model_dir)
        stage = "detector_setup"
        started = perf_counter_ns()
        detector = _load(candidate, model_dir, api_timeout)
        setup["detector_setup_ns"] = perf_counter_ns() - started
    except Exception as error:  # noqa: BLE001
        failures.append({"stage": stage, "error_type": type(error).__name__})
        return setup

    def observe(
        case: _Case, fixture: _Fixture, stage: str, index: int
    ) -> _Observation | None:
        context = {"stage": stage, "fixture_id": case.identifier, "round_index": index}
        try:
            return _observe(detector, fixture)
        except _OutputOracleFailure as error:
            failures.append(
                {
                    **context,
                    "error_type": error.error_type,
                    "failed_step": "pixel_oracle",
                    "detect_ns": error.detect_ns,
                    "detect_to_png_ns": error.detect_to_png_ns,
                }
            )
        except Exception as error:  # noqa: BLE001
            failures.append({**context, "error_type": type(error).__name__})
        return None

    observations = [[] for _ in fixtures]
    first_case, first_fixture = fixtures[0]
    with timing_lock(_LOCK):
        cold = observe(first_case, first_fixture, "first_detection", 0)
    for round_index in range(warmups + samples):
        stage = "warmup" if round_index < warmups else "sample"
        with timing_lock(_LOCK):
            round_records = [
                observe(case, fixture, stage, round_index) for case, fixture in fixtures
            ]
        if round_index >= warmups:
            for record, records in zip(round_records, observations, strict=True):
                if record is not None:
                    records.append(record)
        sleep(0.01)
    peak_rss = _rss_bytes()

    results = []
    for (case, fixture), records in zip(fixtures, observations, strict=True):
        detect_values = [record.detect_ns for record in records]
        pipeline_values = [record.detect_to_png_ns for record in records]
        scores = [record.coverage for record in records]
        target, control = _area(fixture.target), _area(fixture.control)
        minimum = min(
            (score["target_covered_pixels"] for score in scores), default=None
        )
        if minimum is None:
            quality = None
        elif not target:
            quality = "negative"
        else:
            quality = "full" if minimum == target else "partial" if minimum else "miss"
        results.append(
            {
                "id": case.identifier,
                "fixture_sha256": sha256(fixture.data).hexdigest(),
                "encoding": case.encoding,
                "font_size_px": case.font_size_px,
                "rotation_degrees": case.angle,
                "target_ink_pixels": target,
                "control_ink_pixels": control,
                "completed_samples": len(records),
                "worst_target_coverage": quality,
                "false_positive_control_ink_max_pixels": max(
                    (score["control_covered_pixels"] for score in scores), default=None
                ),
                "detect_samples_ns": detect_values,
                "detect_p95_ns": nearest_rank(detect_values, 95)
                if detect_values
                else None,
                "detect_to_png_samples_ns": pipeline_values,
                "detect_to_png_p95_ns": nearest_rank(pipeline_values, 95)
                if pipeline_values
                else None,
                "coverage_samples": scores,
            }
        )
    detect_ns = [value for result in results for value in result["detect_samples_ns"]]
    png_ns = [
        value for result in results for value in result["detect_to_png_samples_ns"]
    ]
    return {
        **setup,
        "first_fixture_id": first_case.identifier,
        "first_detect_ns": cold.detect_ns if cold else None,
        "first_detect_to_png_ns": cold.detect_to_png_ns if cold else None,
        "process_peak_rss_bytes": peak_rss,
        "fixtures": results,
        "completed_samples": len(detect_ns),
        "pooled_detect_p95_ns": nearest_rank(detect_ns, 95) if detect_ns else None,
        "pooled_detect_to_png_p95_ns": nearest_rank(png_ns, 95) if png_ns else None,
    }


def _versions() -> dict[str, str | None]:
    versions = {}
    for project in (
        "rapidocr",
        "onnxruntime",
        "Pillow",
        "pyobjc-framework-Vision",
        "opencv-python-headless",
        "opencv-contrib-python",
        "numpy",
    ):
        try:
            versions[project] = version(project)
        except PackageNotFoundError:
            continue
    return versions


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=_ENGINES)
    parser.add_argument("--label", required=True)
    parser.add_argument("--font", required=True, type=Path)
    parser.add_argument("--model-dir", required=True, type=Path)
    parser.add_argument("--samples", default=20, type=int)
    parser.add_argument("--warmups", default=2, type=int)
    parser.add_argument("--api-timeout", type=float)
    parser.add_argument("--out", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.samples < 1 or arguments.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups.")
    if arguments.api_timeout is not None and (
        arguments.engine != "veilkit-vision-word" or not 0 < arguments.api_timeout <= 60
    ):
        parser.error("--api-timeout requires veilkit-vision-word and up to 60 seconds.")
    environment = _environment()
    runtime_versions = _versions()
    runtime_versions["tesseract_cli"] = environment["tesseract"]
    report = {
        "schema_version": 3,
        "started_at_utc": datetime.now(UTC).isoformat(),
        "candidate": arguments.label,
        "engine": arguments.engine,
        "environment": environment,
        "runtime_versions": runtime_versions,
        "font": arguments.font.name,
        "samples_per_fixture": arguments.samples,
        "warmups_per_fixture": arguments.warmups,
        "shared_thread_limit": 1,
        "padding_px": _PADDING,
        "percentile": "nearest_rank",
        "detector_setup_lock": "outside",
        "first_and_repeated_inference_lock": "inside",
        "pixel_oracle": "exact_timed_png",
        "fixtures": [],
        "completed_samples": 0,
    }
    failures: list[dict[str, Any]] = []
    if arguments.api_timeout is not None:
        report["api_timeout_seconds"] = arguments.api_timeout
    fixtures = []
    try:
        font = arguments.font.read_bytes()
    except OSError as error:
        failures.append({"stage": "font_load", "error_type": type(error).__name__})
    else:
        report["font_sha256"] = sha256(font).hexdigest()
        for case in _CASES:
            try:
                fixtures.append((case, _fixture(case, font)))
            except (OSError, ValueError) as error:
                failures.append(
                    {
                        "stage": "fixture_generation",
                        "fixture_id": case.identifier,
                        "error_type": type(error).__name__,
                    }
                )
    if fixtures:
        report.update(
            _measure(
                arguments.engine,
                arguments.model_dir,
                fixtures,
                failures,
                arguments.samples,
                arguments.warmups,
                arguments.api_timeout,
            )
        )
    report["failures"] = failures
    report["status"] = (
        "ok"
        if not failures
        else ("partial" if report["completed_samples"] else "failed")
    )
    report["finished_at_utc"] = datetime.now(UTC).isoformat()
    _dump_report(report, arguments.out)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
