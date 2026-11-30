"""Redact PDF pages into a new, image-only PDF."""

from collections.abc import Iterable
from ctypes import byref, c_size_t, c_void_p, cast
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from math import ceil, floor, inf, isfinite, nextafter
from threading import RLock
from typing import Literal
from uuid import uuid4

import pypdfium2 as pdfium
from pypdfium2 import raw

from .._detection import Detector, DictionaryMatcher, detect
from .._keyset_store import KeysetReader, KeysetWriter, _require_file_snapshot
from .._length import (
    _DOCUMENT_LIMIT,
    _load_length_document,
    _prepare_length_document,
    _save_length_document,
)
from .._policy import DetectionPolicy
from ..masking import PseudonymizedFile
from ..ocr import Match, Recognizer, _matches

__all__ = ["Region", "page_kinds", "preview_ocr", "redact", "unveil", "veil"]

_MAX_PAGES = 250
_MAX_PAGE_PIXELS = 8_000_000
_MAX_DOCUMENT_PIXELS = 32_000_000
_MAX_CHARACTERS = 2_000_000
_MAX_PAGE_OBJECTS = 50_000
_MAX_REGIONS = 50_000
_MAX_TEXT_PASSES = 4
_SCALE = 2
_BLACK = (0, 0, 0, 255)
# PDFium calls must be serialized even across different documents.
_LOCK = RLock()

_PageKind = Literal["text", "no-text"]
_Box = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Region:
    """A rectangle in displayed page units, measured from the top left."""

    page: int
    left: float
    top: float
    right: float
    bottom: float


def _input(data: bytes) -> bytes:
    if not isinstance(data, bytes):
        raise TypeError("PDF data must be bytes")
    data = _prepare_length_document(data)
    if not data.startswith(b"%PDF-"):
        raise ValueError("Invalid PDF header")
    return data


def _open(data: bytes) -> pdfium.PdfDocument:
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError:
        raise ValueError("Invalid, encrypted, or unsupported PDF") from None
    if raw.FPDF_GetSecurityHandlerRevision(document) >= 0:
        document.close()
        raise ValueError("Encrypted PDFs are unsupported")
    if not 1 <= len(document) <= _MAX_PAGES:
        document.close()
        raise ValueError("PDF page count is outside the supported range")
    return document


def _characters(textpage, remaining: int, *, strict: bool) -> str:
    count = textpage.count_chars()
    if not 0 <= count <= remaining:
        raise ValueError("PDF exceeds the extracted text limit")
    characters = []
    for index in range(count):
        codepoint = raw.FPDFText_GetUnicode(textpage, index)
        if (
            not codepoint
            or codepoint > 0x10FFFF
            or 0xD800 <= codepoint <= 0xDFFF
            or raw.FPDFText_HasUnicodeMapError(textpage, index)
        ):
            if strict:
                raise ValueError(
                    "PDF contains unmappable characters. Supply explicit regions."
                )
            codepoint = 0xFFFD
        characters.append(chr(codepoint))
    return "".join(characters)


def page_kinds(data: bytes) -> tuple[_PageKind, ...]:
    """Classify each page by whether PDFium can extract non-whitespace text."""
    kinds: list[_PageKind] = []
    remaining = _MAX_CHARACTERS
    with _LOCK, _open(_input(data)) as document:
        for index in range(len(document)):
            page = document[index]
            try:
                text = _characters(page.get_textpage(), remaining, strict=False)
                remaining -= len(text)
                has_text = any(not char.isspace() and char != "\ufffd" for char in text)
                kinds.append("text" if has_text else "no-text")
            finally:
                page.close()
    return tuple(kinds)


def _manual_regions(
    regions: Iterable[Region], page_count: int
) -> dict[int, list[Region]]:
    selected: dict[int, list[Region]] = {}
    for index, region in enumerate(regions):
        if index >= _MAX_REGIONS:
            raise ValueError("Too many PDF redaction regions")
        if (
            not isinstance(region, Region)
            or type(region.page) is not int
            or not 0 <= region.page < page_count
        ):
            raise ValueError("PDF region refers to an invalid page")
        bounds = (region.left, region.top, region.right, region.bottom)
        if any(
            type(value) not in (int, float)
            or (type(value) is float and not isfinite(value))
            for value in bounds
        ):
            raise ValueError("PDF region coordinates must be finite numbers")
        if not (0 <= region.left < region.right and 0 <= region.top < region.bottom):
            raise ValueError(
                "PDF region must have positive width and height inside the page"
            )
        selected.setdefault(region.page, []).append(region)
    if not selected:
        raise ValueError("Supply at least one PDF redaction region")
    return selected


def _page_objects(page, *, automatic: bool) -> dict[int, pdfium.PdfTextObj]:
    text_objects = {}
    fonts = set()
    for index, obj in enumerate(page.get_objects(max_depth=16)):
        if index >= _MAX_PAGE_OBJECTS or obj.level >= 15:
            raise ValueError("PDF exceeds the page object or nesting limit")
        if not automatic:
            continue
        if raw.FPDFPageObj_CountMarks(obj) != 0:
            raise ValueError("PDF contains marked content. Supply explicit regions.")
        if obj.type == raw.FPDF_PAGEOBJ_FORM:
            continue
        if obj.type != raw.FPDF_PAGEOBJ_TEXT:
            raise ValueError(
                "PDF page contains non-text graphics. Supply explicit regions."
            )
        if raw.FPDFTextObj_GetTextRenderMode(obj) != raw.FPDF_TEXTRENDERMODE_FILL:
            raise ValueError(
                "Unsupported PDF text rendering mode. Supply explicit regions."
            )
        font = raw.FPDFTextObj_GetFont(obj)
        font_address = cast(font, c_void_p).value
        if font_address not in fonts:
            size = c_size_t()
            if (
                not font
                or not raw.FPDFFont_GetFontData(font, None, 0, byref(size))
                or not size.value
            ):
                raise ValueError(
                    "Unsupported PDF font program. Supply explicit regions."
                )
            fonts.add(font_address)
        text_objects[cast(obj.raw, c_void_p).value] = obj
    return text_objects


def _text_plan(
    page,
    remaining: int,
    policy: DetectionPolicy | None,
    detector: Detector | None,
    objects: dict[int, pdfium.PdfTextObj],
    *,
    require_text: bool,
) -> tuple[list[_Box], set[int], int]:
    textpage = page.get_textpage()
    try:
        text = _characters(textpage, remaining, strict=True)
        if require_text and not text.strip():
            raise ValueError(
                "PDF page has no extractable text. Supply explicit regions."
            )
        addresses = [
            cast(raw.FPDFText_GetTextObject(textpage, index), c_void_p).value
            for index in range(len(text))
        ]
        if set(objects) != {address for address in addresses if address is not None}:
            raise ValueError("PDF has unmapped text objects. Supply explicit regions.")
        page_left, page_bottom, page_right, page_top = page.get_bbox()
        boxes = []
        matched = set()
        for match in detect(text, policy=policy, detector=detector):
            line = None
            for index in range(match.start, match.end):
                if text[index] in "\r\n" and line is not None:
                    boxes.append(line)
                    line = None
                if text[index].isspace():
                    continue
                address = addresses[index]
                if address is None:
                    raise ValueError(
                        "Unmapped PDF text object. Supply explicit regions."
                    )
                matched.add(address)
                left, bottom, right, top = textpage.get_charbox(index)
                if (
                    not all(map(isfinite, (left, bottom, right, top)))
                    or left >= right
                    or bottom >= top
                ):
                    raise ValueError(
                        "Unsupported PDF character bounds. Supply explicit regions."
                    )
                left, bottom = max(left, page_left), max(bottom, page_bottom)
                right, top = min(right, page_right), min(top, page_top)
                if left < right and bottom < top:
                    if line is not None:
                        left, bottom = min(left, line[0]), min(bottom, line[1])
                        right, top = max(right, line[2]), max(top, line[3])
                    line = (left, bottom, right, top)
            if line is not None:
                boxes.append(line)
        return boxes, matched, len(text)
    finally:
        textpage.close()


def _protect_text(
    page,
    remaining: int,
    policy: DetectionPolicy | None,
    detector: Detector | None,
    objects: dict[int, pdfium.PdfTextObj],
) -> tuple[list[_Box], int]:
    boxes = []
    original_count = 0
    for attempt in range(_MAX_TEXT_PASSES):
        planned, matched, count = _text_plan(
            page, remaining, policy, detector, objects, require_text=attempt == 0
        )
        if attempt == 0:
            original_count = count
        if not matched:
            return boxes, remaining - original_count
        boxes.extend(planned)
        # A glyph can paint beyond its reported bounds. Remove the source draw object.
        for address in matched:
            obj = objects.pop(address)
            page.remove_obj(obj)
            obj.close()
        if not objects:
            return boxes, remaining - original_count
    raise ValueError(
        "PDF has overlapping text that could not be verified. Supply explicit regions."
    )


def _paint(bitmap, left: int, top: int, right: int, bottom: int) -> None:
    left, top = max(0, left), max(0, top)
    right, bottom = min(bitmap.width, right), min(bitmap.height, bottom)
    if left < right and top < bottom:
        bitmap.fill_rect(_BLACK, left, top, right - left, bottom - top)


def _append_page(output, bitmap, width: float, height: float) -> None:
    page = output.new_page(width, height)
    try:
        image = pdfium.PdfImage.new(output)
        image.set_bitmap(bitmap)
        image.set_matrix(pdfium.PdfMatrix(width, 0, 0, height, 0, 0))
        page.insert_obj(image)
        page.gen_content()
    finally:
        page.close()


def _raster_size(page, remaining: int) -> tuple[float, float, int]:
    width, height = page.get_size()
    if not (isfinite(width) and isfinite(height) and width > 0 and height > 0):
        raise ValueError("Invalid PDF page size")
    pixels = ceil(width * _SCALE) * ceil(height * _SCALE)
    if pixels > min(_MAX_PAGE_PIXELS, remaining):
        raise ValueError("PDF exceeds the raster pixel limit")
    return width, height, pixels


def _pixel_region(
    left: int,
    top: int,
    right: int,
    bottom: int,
    *,
    page: int,
    width: float,
    height: float,
    size: tuple[int, int],
) -> Region:
    return Region(
        page,
        _page_edge(left, width, size[0], high=False),
        _page_edge(top, height, size[1], high=False),
        _page_edge(right, width, size[0], high=True),
        _page_edge(bottom, height, size[1], high=True),
    )


def _page_edge(pixel: int, extent: float, pixels: int, *, high: bool) -> float:
    coordinate = extent * (pixel / pixels)
    # Match the writer's outward rounding at integer pixel edges.
    if high:
        while coordinate * pixels / extent > pixel:
            coordinate = nextafter(coordinate, -inf)
    else:
        while coordinate * pixels / extent < pixel:
            coordinate = nextafter(coordinate, inf)
    return coordinate


def _page_selection(pages: Iterable[int] | None, count: int) -> Iterable[int]:
    if pages is None:
        return range(count)
    selected = {}
    for index in pages:
        if type(index) is not int or not 0 <= index < count or index in selected:
            raise ValueError(
                "OCR pages must be distinct, valid, zero-based page numbers"
            )
        selected[index] = None
    if not selected:
        raise ValueError("Supply at least one PDF page for OCR")
    return selected


def preview_ocr(
    data: bytes,
    *,
    recognizer: Recognizer,
    pages: Iterable[int] | None = None,
    padding: int = 2,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: DetectionPolicy | None = None,
    detector: Detector | None = None,
) -> tuple[Match[Region], ...]:
    """Find PDF candidate regions with OCR, in displayed page coordinates."""
    from ..image._pixels import _png

    result = []
    remaining = _MAX_DOCUMENT_PIXELS
    with _LOCK:
        source = _open(_input(data))
    try:
        with _LOCK:
            count = len(source)
        for index in _page_selection(pages, count):
            with _LOCK:
                page = source[index]
                try:
                    width, height, pixels = _raster_size(page, remaining)
                    remaining -= pixels
                    _page_objects(page, automatic=False)
                    bitmap = page.render(
                        scale=_SCALE, draw_annots=False, may_draw_forms=False
                    )
                    try:
                        with bitmap.to_pil() as image:
                            png, size = _png(image), image.size
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            result.extend(
                _matches(
                    png,
                    size,
                    recognizer,
                    partial(
                        _pixel_region, page=index, width=width, height=height, size=size
                    ),
                    padding=padding,
                    dictionary=dictionary,
                    nouns=nouns,
                    numbers=numbers,
                    policy=policy,
                    detector=detector,
                )
            )
    finally:
        with _LOCK:
            source.close()
    return tuple(result)


def redact(
    data: bytes,
    *,
    regions: Iterable[Region] | None = None,
    policy: DetectionPolicy | None = None,
    detector: Detector | None = None,
) -> bytes:
    """Mask detected text or explicit regions and return a fresh image-only PDF."""
    if regions is not None and (policy is not None or detector is not None):
        raise ValueError(
            "Supply either explicit PDF regions or a text detection policy"
        )
    remaining_pixels = _MAX_DOCUMENT_PIXELS
    remaining_text = _MAX_CHARACTERS
    with _LOCK, _open(_input(data)) as source, pdfium.PdfDocument.new() as output:
        selected = None if regions is None else _manual_regions(regions, len(source))
        for index in range(len(source)):
            page = source[index]
            try:
                width, height, pixels = _raster_size(page, remaining_pixels)
                remaining_pixels -= pixels
                objects = _page_objects(page, automatic=selected is None)
                boxes = []
                manual = ()
                if selected is None:
                    boxes, remaining_text = _protect_text(
                        page, remaining_text, policy, detector, objects
                    )
                else:
                    manual = selected.get(index, ())
                    if any(
                        region.right > width or region.bottom > height
                        for region in manual
                    ):
                        raise ValueError("PDF region extends outside the page")
                bitmap = page.render(
                    scale=_SCALE, draw_annots=False, may_draw_forms=False
                )
                try:
                    convert = bitmap.get_posconv(page).to_bitmap
                    for left, bottom, right, top in boxes:
                        x0, y0 = convert(left, bottom)
                        x1, y1 = convert(right, top)
                        _paint(
                            bitmap,
                            min(x0, x1) - 2,
                            min(y0, y1) - 2,
                            max(x0, x1) + 2,
                            max(y0, y1) + 2,
                        )
                    for box in manual:
                        _paint(
                            bitmap,
                            floor(box.left * bitmap.width / width),
                            floor(box.top * bitmap.height / height),
                            ceil(box.right * bitmap.width / width),
                            ceil(box.bottom * bitmap.height / height),
                        )
                    _append_page(output, bitmap, width, height)
                finally:
                    bitmap.close()
            finally:
                page.close()
        stream = BytesIO()
        output.save(stream)
        if stream.tell() > _DOCUMENT_LIMIT:
            raise ValueError("Redacted PDF exceeds the 16 MiB output limit")
        return stream.getvalue()


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    regions: Iterable[Region] | None = None,
    policy: DetectionPolicy | None = None,
    detector: Detector | None = None,
) -> PseudonymizedFile:
    """Mask a PDF and save its exact original in the selected keyset store."""
    _require_file_snapshot(store)
    source = _input(data)
    masked = redact(source, regions=regions, policy=policy, detector=detector)
    keyset_id = uuid4().hex
    _save_length_document(source, masked, keyset_id, store, "pdf")
    return PseudonymizedFile(masked, keyset_id)


def unveil(data: bytes, keyset_id: str, store: KeysetReader) -> bytes:
    """Return the exact original PDF for a matching veiled PDF and keyset."""
    return _load_length_document(_input(data), keyset_id, store, "pdf")
