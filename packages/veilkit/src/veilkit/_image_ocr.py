"""Local OCR routing and native rectangle conversion for the image adapter."""

from collections.abc import Callable, Iterable
from concurrent.futures import Future
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import ceil, floor, isfinite
from os import PathLike, getenv, getpid
from pathlib import Path
from sys import platform
from threading import Lock, Thread
from time import monotonic
from typing import Literal

from PIL import Image

from ._detection import detect_pii
from .image import OCRBackend, Region

_NativeBackend = Literal["vision", "vision-word", "rapidocr"]
_ModelPath = str | PathLike[str] | None
_MODELS = (
    (
        "ch_PP-OCRv5_det_mobile.onnx",
        4_819_576,
        "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae",
    ),
    (
        "korean_PP-OCRv5_rec_mobile.onnx",
        13_488_748,
        "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b",
    ),
)
_LANGUAGES = {"kor": "ko-KR", "eng": "en-US"}
_NATIVE_LOCK = Lock()
_native_pid: int | None = None
_TIMEOUT = "Local OCR timed out"


class _OCRError(RuntimeError):
    """Report configuration failures without backend details or recognized text."""


def select(backend: OCRBackend) -> _NativeBackend | Literal["tesseract"]:
    if backend in ("vision", "vision-word", "rapidocr", "tesseract"):
        return backend
    if backend != "auto":
        raise ValueError(
            "OCR backend must be auto, vision, vision-word, rapidocr or tesseract"
        )
    if platform == "darwin":
        return "vision"
    if platform in ("win32", "linux"):
        return "rapidocr"
    raise RuntimeError("Automatic OCR supports macOS, Windows and Linux")


def _pixel_box(points: Iterable[Iterable[float]], size: tuple[int, int]) -> Region:
    coordinates = tuple(tuple(point) for point in points)
    if (
        any(len(point) != 2 for point in coordinates)
        or not coordinates
        or not all(isfinite(value) for point in coordinates for value in point)
    ):
        raise ValueError("Invalid OCR geometry")
    x, y = zip(*coordinates, strict=True)
    width, height = size
    return Region(
        max(0, floor(min(x))),
        max(0, floor(min(y))),
        min(width, ceil(max(x))),
        min(height, ceil(max(y))),
    )


def _vision_box(bounds, size: tuple[int, int]) -> Region:
    width, height = size
    left = bounds.origin.x * width
    bottom = (1 - bounds.origin.y) * height
    return _pixel_box(
        (
            (left, bottom - bounds.size.height * height),
            (left + bounds.size.width * width, bottom),
        ),
        size,
    )


def _vision(
    pixels: Image.Image, languages: list[str], *, word_ranges: bool = False
) -> list[Region]:
    try:
        from Foundation import NSData
        from objc import autorelease_pool
        from Vision import (
            VNImageRequestHandler,
            VNRecognizeTextRequest,
            VNRequestTextRecognitionLevelAccurate,
        )
    except ImportError:
        raise _OCRError("Install veilkit[ocr] on macOS to use Apple Vision") from None

    with autorelease_pool():
        request = VNRecognizeTextRequest.alloc().init()
        request.setRevision_(3)
        request.setRecognitionLevel_(VNRequestTextRecognitionLevelAccurate)
        supported, _ = request.supportedRecognitionLanguagesAndReturnError_(None)
        if not supported or not set(languages).issubset(supported):
            raise _OCRError("Apple Vision does not support the requested OCR languages")
        request.setRecognitionLanguages_(languages)
        request.setUsesLanguageCorrection_(False)
        request.setUsesCPUOnly_(True)
        png = BytesIO()
        pixels.save(png, format="PNG", compress_level=1)
        data = png.getvalue()
        image_data = NSData.dataWithBytes_length_(data, len(data))
        handler = VNImageRequestHandler.alloc().initWithData_options_(image_data, {})
        success, _ = handler.performRequests_error_([request], None)
        if not success:
            raise _OCRError("Apple Vision could not recognize the image")
        regions = []
        for observation in request.results() or ():
            candidates = observation.topCandidates_(1)
            if not candidates:
                continue
            candidate = candidates[0]
            value = candidate.string()
            matches = detect_pii(value)
            if not matches:
                continue
            full = _vision_box(observation.boundingBox(), pixels.size)
            if not word_ranges:
                regions.append(full)
                continue
            for match in matches:
                start = len(value[: match.start].encode("utf-16-le")) // 2
                length = len(value[match.start : match.end].encode("utf-16-le")) // 2
                word, _ = candidate.boundingBoxForRange_error_((start, length), None)
                try:
                    box = (
                        _vision_box(word.boundingBox(), pixels.size)
                        if word is not None
                        else full
                    )
                except ValueError:
                    box = full
                if not (
                    full.left <= box.left < box.right <= full.right
                    and full.top <= box.top < box.bottom <= full.bottom
                ):
                    box = full
                regions.append(box)
        return regions


def _verified_model(directory: Path, name: str, length: int, digest: str) -> bytes:
    path = directory / name
    try:
        if path.is_file() and path.stat().st_size == length:
            with path.open("rb") as source:
                data = source.read(length + 1)
            if len(data) == length and sha256(data).hexdigest() == digest:
                return data
    except OSError:
        pass
    raise _OCRError(f"Missing or invalid local OCR model {name}")


@lru_cache(maxsize=1)
def _rapid_engine(directory: Path):
    verified = [_verified_model(directory, *model) for model in _MODELS]
    try:
        from omegaconf import flag_override
        from onnxruntime import GraphOptimizationLevel, InferenceSession, SessionOptions
        from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR
    except ImportError:
        raise _OCRError(
            "Install RapidOCR and ONNX Runtime through veilkit[ocr]"
        ) from None

    options = SessionOptions()
    options.log_severity_level = 4
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    options.graph_optimization_level = GraphOptimizationLevel.ORT_ENABLE_ALL
    detection, recognition = (
        InferenceSession(
            model,
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        for model in verified
    )
    if not recognition.get_modelmeta().custom_metadata_map.get("character"):
        raise _OCRError("The local OCR recognizer is missing its embedded dictionary")
    reader = RapidOCR(
        params={
            "Global.use_cls": False,
            "Global.log_level": "error",
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Det.ocr_version": OCRVersion.PPOCRV5,
            "Det.model_type": ModelType.MOBILE,
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
            "Rec.lang_type": "korean",
        }
    )
    # Prevent lazy model-path reads by supplying verified sessions.
    with flag_override(reader.cfg, "allow_objects", True):
        reader.cfg.Det.session = detection
        reader.cfg.Rec.session = recognition
    return reader


def _rapid_box(points: Iterable[Iterable[float]], size: tuple[int, int]) -> Region:
    quad = tuple(tuple(map(float, point)) for point in points)
    if len(quad) != 4:
        raise ValueError("Invalid RapidOCR quadrilateral")
    box = _pixel_box(quad, size)
    turns = tuple(
        (x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)
        for (x0, y0), (x1, y1), (x2, y2) in zip(
            quad, quad[1:] + quad[:1], quad[2:] + quad[:2], strict=True
        )
    )
    if not all(map(isfinite, turns)) or not (
        all(turn > 0 for turn in turns) or all(turn < 0 for turn in turns)
    ):
        raise ValueError("Invalid RapidOCR quadrilateral")
    return box


def _word_spans(
    line: str, words: Iterable, size: tuple[int, int], full_line: Region
) -> list[tuple[int, int, Region]]:
    cursor = 0
    spans = []
    try:
        for token, _, points in words:
            start = line.find(token, cursor)
            if not token or start < 0 or line[cursor:start].strip():
                return []
            end = start + len(token)
            box = _rapid_box(points, size)
            # Allow two pixels of rounding between word and line coordinates.
            if (
                box.left < full_line.left - 2
                or box.top < full_line.top - 2
                or box.right > full_line.right + 2
                or box.bottom > full_line.bottom + 2
            ):
                return []
            spans.append((start, end, box))
            cursor = end
    except (TypeError, ValueError):
        return []
    return [] if line[cursor:].strip() else spans


def _rapid_regions(output, size: tuple[int, int]) -> list[Region]:
    if output.boxes is None and output.txts is None:
        return []
    if output.boxes is None or output.txts is None:
        raise _OCRError("RapidOCR returned incomplete text geometry")
    words_by_line = output.word_results or ()
    regions = []
    for index, (line, points) in enumerate(zip(output.txts, output.boxes, strict=True)):
        matches = detect_pii(line)
        if not matches:
            continue
        full_line = _rapid_box(points, size)
        words = words_by_line[index] if len(words_by_line) == len(output.txts) else ()
        spans = _word_spans(line, words or (), size, full_line)
        for match in matches:
            indices = [
                i
                for i, (start, end, _) in enumerate(spans)
                if start < match.end and end > match.start
            ]
            regions.append(
                _word_region(spans, indices[0], indices[-1], full_line)
                if indices
                else full_line
            )
    return regions


def _word_region(
    spans: list[tuple[int, int, Region]], first: int, last: int, line: Region
) -> Region:
    boxes = [box for _, _, box in spans[first : last + 1]]
    left = min(box.left for box in boxes)
    right = max(box.right for box in boxes)
    margin = max(2, ceil((line.bottom - line.top) * 0.12))
    # Recognizers can underestimate ink width.
    if first == 0:
        left = min(left, line.left)
    else:
        left = min(left, max(line.left, left - margin, spans[first - 1][2].right))
    if last == len(spans) - 1:
        right = max(right, line.right)
    else:
        right = max(right, min(line.right, right + margin, spans[last + 1][2].left))
    return Region(
        left,
        min(line.top, *(box.top for box in boxes)),
        right,
        max(line.bottom, *(box.bottom for box in boxes)),
    )


def _rapid_input(pixels: Image.Image) -> tuple[Image.Image, tuple[int, int]]:
    width, height = pixels.size
    if min(width, height) >= 32 and max(width, height) <= 4 * min(width, height):
        return pixels, pixels.size
    # RapidOCR upscales the short detector side, amplifying thin inputs.
    scale = min(1, 2000 / max(width, height))
    content = (max(1, round(width * scale)), max(1, round(height * scale)))
    short = max(32, ceil(max(content) / 3))
    canvas = Image.new("RGB", (max(short, content[0]), max(short, content[1])), "white")
    raster = (
        pixels
        if pixels.size == content
        else pixels.resize(content, Image.Resampling.LANCZOS)
    )
    canvas.paste(raster, (0, 0))
    return canvas, content


def _rapid(pixels: Image.Image, model_dir: _ModelPath) -> list[Region]:
    model_dir = model_dir or getenv("VEILKIT_OCR_MODEL_DIR")
    if not model_dir:
        raise _OCRError(
            "Configure local RapidOCR models with model_dir or VEILKIT_OCR_MODEL_DIR"
        )
    engine = _rapid_engine(Path(model_dir).resolve())
    import numpy as np

    canvas, content = _rapid_input(pixels)
    bgr = np.asarray(canvas)[:, :, ::-1].copy()
    try:
        output = engine(bgr, use_cls=False, return_word_box=True)
    except IndexError:
        # RapidOCR can index past the word array while filtering valid lines.
        output = engine(bgr, use_cls=False, return_word_box=False)
    regions = _rapid_regions(output, canvas.size)
    if canvas is pixels:
        return regions
    width, height = content
    return [
        Region(
            box.left * pixels.width // width,
            box.top * pixels.height // height,
            ceil(min(width, box.right) * pixels.width / width),
            ceil(min(height, box.bottom) * pixels.height / height),
        )
        for box in regions
        if box.left < width and box.top < height
    ]


def _run_native(work: Callable[[], list[Region]], timeout: float) -> list[Region]:
    global _native_pid
    pid = getpid()
    if _native_pid is not None and _native_pid != pid:
        raise _OCRError("Start OCR subprocesses with spawn after using native OCR")
    _native_pid = pid
    deadline = monotonic() + timeout
    if not _NATIVE_LOCK.acquire(timeout=timeout):
        raise _OCRError(_TIMEOUT)
    if monotonic() >= deadline:
        _NATIVE_LOCK.release()
        raise _OCRError(_TIMEOUT)

    result: Future[tuple[float, list[Region] | BaseException]] = Future()

    def worker() -> None:
        try:
            outcome = work()
        except BaseException as error:  # noqa: BLE001
            outcome = error
        try:
            result.set_result((monotonic(), outcome))
        finally:
            _NATIVE_LOCK.release()

    try:
        Thread(target=worker, name="veilkit-ocr", daemon=True).start()
    except RuntimeError:
        _NATIVE_LOCK.release()
        raise _OCRError("Could not start local OCR") from None
    try:
        completed, outcome = result.result(timeout=max(0, deadline - monotonic()))
    except TimeoutError:
        raise _OCRError(_TIMEOUT) from None
    if completed > deadline:
        raise _OCRError(_TIMEOUT)
    if isinstance(outcome, _OCRError):
        raise outcome from None
    if isinstance(outcome, BaseException):
        raise _OCRError("Local OCR failed or returned invalid geometry")
    return outcome


def detect(
    pixels: Image.Image,
    backend: _NativeBackend,
    language: str,
    timeout: float,
    model_dir: _ModelPath,
) -> list[Region]:
    codes = language.split("+")
    if any(code not in _LANGUAGES for code in codes):
        raise ValueError("Vision and RapidOCR support eng, kor and their combination")
    if backend == "vision":
        return _run_native(
            lambda: _vision(pixels, [_LANGUAGES[code] for code in codes]), timeout
        )
    if backend == "vision-word":
        return _run_native(
            lambda: _vision(
                pixels, [_LANGUAGES[code] for code in codes], word_ranges=True
            ),
            timeout,
        )
    return _run_native(lambda: _rapid(pixels, model_dir), timeout)
