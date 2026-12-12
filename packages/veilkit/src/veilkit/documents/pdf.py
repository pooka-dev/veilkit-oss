"""Redact or veil PDF pages into image-only or verified searchable vector PDFs."""

from __future__ import annotations

import re
import zlib
from collections.abc import Callable, Iterable
from contextlib import closing
from ctypes import byref, c_float, c_size_t, c_uint, c_void_p, cast, create_string_buffer
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from math import ceil, floor, inf, isfinite, nextafter
from threading import RLock
from typing import Literal
from uuid import uuid4

import pypdfium2 as pdfium
from pypdfium2 import raw

from .._custom_rules import Allowlist
from .._detection import Detector, DictionaryMatcher, _untokenized_ranges, detect
from .._edits import TextEdit
from .._keyset_store import (
    KeysetNotFoundError,
    KeysetReader,
    KeysetWriter,
    _require_file_snapshot,
)
from .._length import (
    _DOCUMENT_LIMIT,
    _length_mask,
    _load_length_document,
    _prepare_length_document,
    _save_length_document,
)
from .._policy import Policy
from .._surfaces import SurfaceReport, _normalize_surface_items
from .._tokens import _SEMANTIC_TOKEN, TokenMode, TokenProfile, _resolve_token_profile
from ..known_values import KnownValueMatcher
from ..masking import VeiledFile, _Pseudonymizer, _extract_session
from ..ocr import Match, Recognizer, _matches
from ..restoration import (
    _effective_unveil_mode,
    _load_keyset_record,
    _restoration_edits,
)

__all__ = [
    "PageReport",
    "Region",
    "page_kinds",
    "preview_ocr",
    "redact",
    "unveil",
    "veil",
]

_MAX_PAGES = 250
_MAX_PAGE_PIXELS = 8_000_000
_MAX_DOCUMENT_PIXELS = 32_000_000
_MAX_CHARACTERS = 2_000_000
_MAX_PAGE_OBJECTS = 50_000
_MAX_REGIONS = 50_000
_MAX_TEXT_PASSES = 4
_SCALE = 2
_BLACK = (0, 0, 0, 255)
_DIRECT_LENGTH_RE = re.compile(rb"/Length\s+(\d+)(?=\s*(?:[/<>]|$))")
_STREAM_START_RE = re.compile(rb"[ \t\r\n\x0c]*stream(?:\r\n|\n)")
_ENDSTREAM_FALLBACK_RE = re.compile(
    rb"(?:\r\n|\r|\n)?endstream(?=[ \t\r\n\x0c]*endobj(?:[ \t\r\n\x0c]*(?:\d+[ \t\r\n\x0c]+\d+[ \t\r\n\x0c]+obj\b|xref\b|trailer\b|startxref\b|%%EOF)|[ \t\r\n\x0c]*$))"
)
_ENDSTREAM_EXACT_RE = re.compile(
    rb"(?:\r\n|\r|\n)?endstream(?=[ \t\r\n\x0c]*endobj\b)"
)
_MAX_STREAM_DECOMPRESSED = 16 * 1024 * 1024
_MAX_TOTAL_DECOMPRESSED = 32 * 1024 * 1024
_FORBIDDEN_PDF_KEYS_RE = re.compile(
    rb"/(?:JavaScript|JS|EmbeddedFiles|Metadata|Thumb|PieceInfo|AA|OpenAction|Launch)(?=[\s/\[\]<>()%]|$)"
)
_INFO_KEYS = ("Title", "Author", "Subject", "Keywords", "Creator", "Producer", "ModDate")
# PDFium calls must be serialized even across different documents.
_LOCK = RLock()

_PageKind = Literal["text", "no-text"]
OutputMode = Literal["raster", "vector"]
FallbackMode = Literal["error", "raster"]
OverlayStyle = Literal["none", "length", "label"]
PdfRestoreMode = Literal["original", "tokens"]
_Box = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Region:
    """A rectangle in displayed page units, measured from the top left."""

    page: int
    left: float
    top: float
    right: float
    bottom: float


@dataclass(frozen=True, slots=True)
class PageReport:
    """Per-page processing mode and fallback metadata for PDF masking."""

    page: int
    mode: Literal["vector", "raster"]
    replacements: int
    fallback_reason: str | None = None


class _VectorPageUnsupported(ValueError):
    """Raised when a single page cannot be safely rewritten in vector mode."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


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
                raise _VectorPageUnsupported(
                    "unicode_map_error",
                    "PDF contains unmappable characters. Supply explicit regions.",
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
            with closing(document[index]) as page, closing(page.get_textpage()) as textpage:
                text = _characters(textpage, remaining, strict=False)
            remaining -= len(text)
            has_text = any(not char.isspace() and char != "\ufffd" for char in text)
            kinds.append("text" if has_text else "no-text")
    return tuple(kinds)


def _manual_regions(
    regions: Iterable[Region], page_count: int, *, empty: bool = False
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
    if not selected and not empty:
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
            raise _VectorPageUnsupported(
                "marked_content",
                "PDF contains marked content. Supply explicit regions.",
            )
        if obj.type == raw.FPDF_PAGEOBJ_FORM:
            continue
        if obj.type != raw.FPDF_PAGEOBJ_TEXT:
            raise _VectorPageUnsupported(
                "non_text_graphics",
                "PDF page contains non-text graphics. Supply explicit regions.",
            )
        if raw.FPDFTextObj_GetTextRenderMode(obj) != raw.FPDF_TEXTRENDERMODE_FILL:
            raise _VectorPageUnsupported(
                "unsupported_render_mode",
                "Unsupported PDF text rendering mode. Supply explicit regions.",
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
                raise _VectorPageUnsupported(
                    "unsupported_font",
                    "Unsupported PDF font program. Supply explicit regions.",
                )
            fonts.add(font_address)
        text_objects[cast(obj.raw, c_void_p).value] = obj
    return text_objects


def _is_cjk_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        cp == 0x3005
        or 0x3040 <= cp <= 0x30FF
        or 0x31F0 <= cp <= 0x31FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0xFF66 <= cp <= 0xFF9F
        or 0x20000 <= cp <= 0x323AF
    )


def _cjk_originals(originals: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        orig for orig in originals if sum(1 for ch in orig if _is_cjk_char(ch)) >= 2
    )


def _cjk_spans(text: str, cjk_terms: tuple[str, ...]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for term in cjk_terms:
        pos = text.find(term)
        while pos != -1:
            spans.append((pos, pos + len(term)))
            pos = text.find(term, pos + 1)
    return spans


def _text_plan(
    page,
    remaining: int,
    policy: Policy | None,
    detector: Detector | None,
    objects: dict[int, pdfium.PdfTextObj],
    *,
    require_text: bool,
    dictionary: DictionaryMatcher | None = None,
    allowlist: Allowlist | None = None,
    known_matcher: KnownValueMatcher | None = None,
    known_cjk: tuple[str, ...] = (),
) -> tuple[list[tuple[_Box, str, str]], set[int], int]:
    with closing(page.get_textpage()) as textpage:
        text = _characters(textpage, remaining, strict=True)
        if require_text and not text.strip():
            raise _VectorPageUnsupported(
                "no_extractable_text",
                "PDF page has no extractable text. Supply explicit regions.",
            )
        addresses = [
            cast(raw.FPDFText_GetTextObject(textpage, index), c_void_p).value
            for index in range(len(text))
        ]
        if set(objects) != {address for address in addresses if address is not None}:
            raise _VectorPageUnsupported(
                "unmapped_text_objects",
                "PDF has unmapped text objects. Supply explicit regions.",
            )
        page_left, page_bottom, page_right, page_top = page.get_bbox()
        boxes: list[tuple[_Box, str, str]] = []
        matched = set()
        raw_spans: list[tuple[int, int, str]] = [
            (m.start, m.end, m.kind)
            for m in detect(
                text,
                dictionary=dictionary,
                policy=policy,
                detector=detector,
                allowlist=allowlist,
            )
        ]
        if known_matcher is not None:
            for kstart, kend in known_matcher.residues(text):
                raw_spans.append((kstart, kend, "REDACTED"))
        if known_cjk:
            for cstart, cend in _cjk_spans(text, known_cjk):
                raw_spans.append((cstart, cend, "REDACTED"))
        raw_spans.sort(key=lambda item: (item[0], -item[1]))
        spans: list[tuple[int, int, str]] = []
        for s_start, s_end, s_kind in raw_spans:
            if spans and s_start < spans[-1][1]:
                prev_s, prev_e, prev_k = spans[-1]
                spans[-1] = (prev_s, max(prev_e, s_end), prev_k)
            else:
                spans.append((s_start, s_end, s_kind))
        for span_start, span_end, span_kind in spans:
            line = None
            span_text = text[span_start:span_end]
            for index in range(span_start, span_end):
                if text[index] in "\r\n" and line is not None:
                    boxes.append((line, span_text, span_kind))
                    line = None
                if text[index].isspace():
                    continue
                address = addresses[index]
                if address is None:
                    raise _VectorPageUnsupported(
                        "unmapped_text_object",
                        "Unmapped PDF text object. Supply explicit regions.",
                    )
                matched.add(address)
                left, bottom, right, top = textpage.get_charbox(index)
                if (
                    not all(map(isfinite, (left, bottom, right, top)))
                    or left >= right
                    or bottom >= top
                ):
                    raise _VectorPageUnsupported(
                        "unsupported_char_bounds",
                        "Unsupported PDF character bounds. Supply explicit regions.",
                    )
                left, bottom = max(left, page_left), max(bottom, page_bottom)
                right, top = min(right, page_right), min(top, page_top)
                if left < right and bottom < top:
                    if line is not None:
                        left, bottom = min(left, line[0]), min(bottom, line[1])
                        right, top = max(right, line[2]), max(top, line[3])
                    line = (left, bottom, right, top)
            if line is not None:
                boxes.append((line, span_text, span_kind))
        return boxes, matched, len(text)


def _protect_text(
    page,
    remaining: int,
    policy: Policy | None,
    detector: Detector | None,
    objects: dict[int, pdfium.PdfTextObj],
    *,
    dictionary: DictionaryMatcher | None = None,
    allowlist: Allowlist | None = None,
    known_matcher: KnownValueMatcher | None = None,
    known_cjk: tuple[str, ...] = (),
) -> tuple[list[tuple[_Box, str, str]], int]:
    boxes: list[tuple[_Box, str, str]] = []
    original_count = 0
    for attempt in range(_MAX_TEXT_PASSES):
        planned, matched, count = _text_plan(
            page,
            remaining,
            policy,
            detector,
            objects,
            require_text=attempt == 0,
            dictionary=dictionary,
            allowlist=allowlist,
            known_matcher=known_matcher,
            known_cjk=known_cjk,
        )
        if attempt == 0:
            original_count = count
        if not matched:
            return boxes, remaining - original_count
        boxes.extend(planned)
        # A glyph can paint beyond its reported bounds. Remove the source draw object.
        for address in matched:
            obj = objects.pop(address)
            if obj.level > 0:
                obj.close()
                raise _VectorPageUnsupported(
                    "form_xobject_text",
                    "PDF text inside Form XObjects is unsupported. Supply explicit regions.",
                )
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


def _paint_pil_overlay(
    image,
    left: int,
    top: int,
    right: int,
    bottom: int,
    label: str | None,
) -> None:
    from PIL import Image, ImageDraw, ImageFont

    left, top = max(0, left), max(0, top)
    right, bottom = min(image.width, right), min(image.height, bottom)
    if left >= right or top >= bottom:
        return
    w = right - left
    h = bottom - top
    with Image.new("RGB", (w, h), "black") as tile:
        if label and w >= 12 and h >= 10:
            try:
                font = ImageFont.load_default(size=12)
            except TypeError:
                font = ImageFont.load_default()
            draw = ImageDraw.Draw(tile)
            try:
                bbox = draw.textbbox((0, 0), label, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                tx = max(1, (w - tw) // 2 - bbox[0])
                ty = max(0, (h - th) // 2 - bbox[1])
                draw.text((tx, ty), label, fill="white", font=font)
            except UnicodeEncodeError:
                fallback = "[REDACTED]"
                bbox = draw.textbbox((0, 0), fallback, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                tx = max(1, (w - tw) // 2 - bbox[0])
                ty = max(0, (h - th) // 2 - bbox[1])
                draw.text((tx, ty), fallback, fill="white", font=font)
        image.paste(tile, (left, top))


def _overlay_text(overlay: OverlayStyle, original: str | None, kind: str | None) -> str | None:
    if overlay == "none":
        return None
    if overlay == "length":
        return _length_mask(original) if original else "XXXX"
    tag = (kind or "REDACTED").strip().upper() or "REDACTED"
    return f"[{tag}]"


def _append_page(output, bitmap, width: float, height: float) -> None:
    with closing(output.new_page(width, height)) as page:
        image = pdfium.PdfImage.new(output)
        image.set_bitmap(bitmap)
        image.set_matrix(pdfium.PdfMatrix(width, 0, 0, height, 0, 0))
        page.insert_obj(image)
        page.gen_content()


def _render_raster_page(
    output,
    source_page,
    remaining_pixels: int,
    remaining_text: int,
    *,
    auto_detect: bool,
    policy: Policy | None,
    detector: Detector | None,
    allowlist: Allowlist | None,
    manual: Iterable[Region],
    overlay: OverlayStyle,
    dictionary: DictionaryMatcher | None = None,
    known_matcher: KnownValueMatcher | None = None,
    known_cjk: tuple[str, ...] = (),
) -> tuple[int, int, int, set[str]]:
    width, height, pixels = _raster_size(source_page, remaining_pixels)
    remaining_pixels -= pixels
    manual_list = list(manual)
    if any(region.right > width or region.bottom > height for region in manual_list):
        raise ValueError("PDF region extends outside the page")
    boxes: list[tuple[_Box, str, str]] = []
    if auto_detect:
        try:
            objects = _page_objects(source_page, automatic=True)
            boxes, remaining_text = _protect_text(
                source_page,
                remaining_text,
                policy,
                detector,
                objects,
                dictionary=dictionary,
                allowlist=allowlist,
                known_matcher=known_matcher,
                known_cjk=known_cjk,
            )
        except _VectorPageUnsupported:
            if not manual_list:
                raise
            # Only allow manual-only fallback on a mixed page when the page truly
            # has no extractable text (including unmappable U+FFFD glyphs).
            with closing(source_page.get_textpage()) as check_tp:
                probe = _characters(check_tp, remaining_text, strict=False)
            if any(not ch.isspace() for ch in probe):
                raise
            _page_objects(source_page, automatic=False)
    else:
        _page_objects(source_page, automatic=False)

    with closing(
        source_page.render(scale=_SCALE, draw_annots=False, may_draw_forms=False)
    ) as bitmap:
        convert = bitmap.get_posconv(source_page).to_bitmap
        pixel_rects: list[tuple[int, int, int, int, str | None]] = []
        for (left, bottom, right, top), span_text, span_kind in boxes:
            x0, y0 = convert(left, bottom)
            x1, y1 = convert(right, top)
            pixel_rects.append(
                (
                    min(x0, x1) - 2,
                    min(y0, y1) - 2,
                    max(x0, x1) + 2,
                    max(y0, y1) + 2,
                    _overlay_text(overlay, span_text, span_kind),
                )
            )
        for box in manual_list:
            pixel_rects.append(
                (
                    floor(box.left * bitmap.width / width),
                    floor(box.top * bitmap.height / height),
                    ceil(box.right * bitmap.width / width),
                    ceil(box.bottom * bitmap.height / height),
                    _overlay_text(overlay, None, "REDACTED"),
                )
            )
        if overlay == "none":
            for x0, y0, x1, y1, _ in pixel_rects:
                _paint(bitmap, x0, y0, x1, y1)
            _append_page(output, bitmap, width, height)
        else:
            with bitmap.to_pil() as pil_image:
                rgb = pil_image.convert("RGB")
                try:
                    for x0, y0, x1, y1, text_label in pixel_rects:
                        _paint_pil_overlay(rgb, x0, y0, x1, y1, text_label)
                    with closing(pdfium.PdfBitmap.from_pil(rgb)) as overlaid:
                        _append_page(output, overlaid, width, height)
                finally:
                    rgb.close()
    page_originals = {span_text for _, span_text, _ in boxes if span_text}
    return remaining_pixels, remaining_text, len(boxes) + len(manual_list), page_originals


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


def _set_text_utf16(text_obj, value: str) -> None:
    encoded = (value + "\x00").encode("utf-16-le")
    buf = create_string_buffer(encoded)
    if not raw.FPDFText_SetText(text_obj, cast(buf, raw.FPDF_WIDESTRING)):
        raise _VectorPageUnsupported(
            "font_encode_failed",
            "PDF replacement text could not be encoded in the target font.",
        )


def _edit_vector_page(
    doc: pdfium.PdfDocument,
    page: pdfium.PdfPage,
    remaining_text: int,
    compute_edits: Callable[[str], list[TextEdit]],
) -> tuple[int, set[str], list[str], int]:
    """Run Invariant #1 (run splitting + safe replacement font) on one PDF page."""
    # Strip all annotations on this page before rewriting content.
    while (annot_count := raw.FPDFPage_GetAnnotCount(page)) > 0:
        if not raw.FPDFPage_RemoveAnnot(page, 0):
            raise _VectorPageUnsupported(
                "annot_remove_failed",
                "Unable to remove PDF page annotation.",
            )
        if raw.FPDFPage_GetAnnotCount(page) >= annot_count:
            raise _VectorPageUnsupported(
                "annot_remove_failed",
                "Unable to remove PDF page annotation.",
            )

    objects = _page_objects(page, automatic=True)
    with closing(page.get_textpage()) as textpage:
        text = _characters(textpage, remaining_text, strict=True)
        if not text.strip():
            raise _VectorPageUnsupported(
                "no_extractable_text",
                "PDF page has no extractable text. Supply explicit regions.",
            )
        addresses = [
            cast(raw.FPDFText_GetTextObject(textpage, index), c_void_p).value
            for index in range(len(text))
        ]
        if set(objects) != {addr for addr in addresses if addr is not None}:
            raise _VectorPageUnsupported(
                "unmapped_text_objects",
                "PDF has unmapped text objects. Supply explicit regions.",
            )
        edits = compute_edits(text)
        originals = {text[start:end] for start, end, _ in edits}
        # Collect visible public fragments outside masked spans for post-write verification.
        public_snippets: list[str] = []
        cursor = 0
        for start, end, _ in edits:
            piece = text[cursor:start].strip()
            if len(piece) >= 2:
                public_snippets.append(piece.splitlines()[0][:24])
            cursor = end
        tail_piece = text[cursor:].strip()
        if len(tail_piece) >= 2:
            public_snippets.append(tail_piece.splitlines()[0][:24])

        if not edits:
            page.gen_content()
            return 0, set(), public_snippets, remaining_text - len(text)

        # Map each PdfTextObj to its sorted character indices in `text`.
        obj_chars: dict[int, list[int]] = {}
        for idx, addr in enumerate(addresses):
            if addr is not None:
                obj_chars.setdefault(addr, []).append(idx)

        # Map each character index inside an edit to (edit_index, is_edit_start).
        char_edit: dict[int, tuple[int, bool]] = {}
        for edit_idx, (start, end, _) in enumerate(edits):
            first_mapped = True
            for pos in range(start, end):
                if addresses[pos] is not None:
                    char_edit[pos] = (edit_idx, first_mapped)
                    first_mapped = False

        helv_font = raw.FPDFText_LoadStandardFont(doc, b"Helvetica")
        if not helv_font:
            raise _VectorPageUnsupported(
                "standard_font_unavailable",
                "Unable to load standard Helvetica replacement font.",
            )
        try:
            for addr, indices in obj_chars.items():
                if not any(pos in char_edit for pos in indices):
                    continue
                obj = objects[addr]
                if obj.level > 0:
                    raise _VectorPageUnsupported(
                        "form_xobject_text",
                        "PDF text inside Form XObjects is unsupported in vector mode.",
                    )
                orig_font = raw.FPDFTextObj_GetFont(obj)
                size = c_float()
                if (
                    not raw.FPDFTextObj_GetFontSize(obj, byref(size))
                    or not isfinite(size.value)
                    or size.value <= 0
                ):
                    raise _VectorPageUnsupported(
                        "invalid_font_size",
                        "Unsupported PDF font size. Supply explicit regions.",
                    )
                matrix = raw.FS_MATRIX()
                if not raw.FPDFPageObj_GetMatrix(obj, byref(matrix)):
                    raise _VectorPageUnsupported(
                        "invalid_matrix",
                        "Unsupported PDF text matrix. Supply explicit regions.",
                    )
                if (
                    not all(
                        map(
                            isfinite,
                            (matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f),
                        )
                    )
                    or abs(matrix.b) > 1e-4
                    or abs(matrix.c) > 1e-4
                    or matrix.a <= 0
                    or matrix.d <= 0
                ):
                    raise _VectorPageUnsupported(
                        "transformed_text",
                        "Rotated or sheared PDF text is unsupported in vector mode.",
                    )
                r, g, b, a = c_uint(), c_uint(), c_uint(), c_uint()
                has_fill = bool(
                    raw.FPDFPageObj_GetFillColor(obj, byref(r), byref(g), byref(b), byref(a))
                )

                # Split this object's character run into alternating public & replacement runs.
                segments: list[tuple[str, float, bool]] = []
                pub_chars: list[str] = []
                pub_start_pos: int | None = None
                prev_pub_pos: int | None = None

                def checked_left(char_pos: int) -> float:
                    if char_pos == indices[0]:
                        return matrix.e
                    left, bottom, right, top = textpage.get_charbox(char_pos)
                    if not all(map(isfinite, (left, bottom, right, top))):
                        raise _VectorPageUnsupported(
                            "unsupported_char_bounds",
                            "Unsupported PDF character bounds. Supply explicit regions.",
                        )
                    return left

                def flush_public() -> None:
                    nonlocal pub_start_pos, prev_pub_pos
                    if pub_chars and pub_start_pos is not None:
                        segments.append(
                            ("".join(pub_chars), checked_left(pub_start_pos), False)
                        )
                    pub_chars.clear()
                    pub_start_pos = None
                    prev_pub_pos = None

                for pos in indices:
                    if pos not in char_edit:
                        # Split public runs across non-contiguous indices (e.g. TJ kerning
                        # synthetic spaces where addresses[gap] is None) so words keep spacing.
                        if prev_pub_pos is not None and pos > prev_pub_pos + 1:
                            flush_public()
                        if pub_start_pos is None:
                            pub_start_pos = pos
                        pub_chars.append(text[pos])
                        prev_pub_pos = pos
                    else:
                        flush_public()
                        edit_idx, is_start = char_edit[pos]
                        if is_start:
                            repl = edits[edit_idx][2].replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
                            if not repl or not all(0x20 <= ord(ch) <= 0x7E for ch in repl):
                                raise _VectorPageUnsupported(
                                    "non_ascii_replacement",
                                    "Vector PDF replacement text must be printable ASCII.",
                                )
                            segments.append((repl, checked_left(pos), True))
                flush_public()

                # Emit replacement and preserved public text objects.
                min_next_x = -inf
                for seg_text, seg_x, is_repl in segments:
                    if not seg_text:
                        continue
                    placed_x = max(seg_x, min_next_x) if min_next_x != -inf else seg_x
                    target_font = helv_font if is_repl else orig_font
                    new_obj = raw.FPDFPageObj_CreateTextObj(doc, target_font, size.value)
                    if not new_obj:
                        raise _VectorPageUnsupported(
                            "create_text_failed",
                            "Unable to create replacement PDF text object.",
                        )
                    try:
                        _set_text_utf16(new_obj, seg_text)
                        if has_fill:
                            raw.FPDFPageObj_SetFillColor(
                                new_obj, r.value, g.value, b.value, a.value
                            )
                        seg_matrix = raw.FS_MATRIX(
                            matrix.a, matrix.b, matrix.c, matrix.d, placed_x, matrix.f
                        )
                        raw.FPDFPageObj_SetMatrix(new_obj, byref(seg_matrix))
                    except Exception:
                        raw.FPDFPageObj_Destroy(new_obj)
                        raise
                    raw.FPDFPage_InsertObject(page, new_obj)
                    bl, bb, br, bt = c_float(), c_float(), c_float(), c_float()
                    if (
                        raw.FPDFPageObj_GetBounds(
                            new_obj, byref(bl), byref(bb), byref(br), byref(bt)
                        )
                        and isfinite(br.value)
                    ):
                        min_next_x = br.value + (
                            size.value * matrix.a * 0.15 if is_repl else 0.0
                        )
                page.remove_obj(obj)
                obj.close()
        finally:
            raw.FPDFFont_Close(helv_font)

    page.gen_content()
    return len(edits), originals, public_snippets, remaining_text - len(text)


_PDF_DELIM = frozenset(b" \t\r\n\x0c\x00()<>[]{}/%")
_PDF_OP_PREV_DELIM = _PDF_DELIM - {0x2F}
_PDF_HEX_OR_WS = frozenset(b"0123456789abcdefABCDEF \t\r\n\x0c\x00")
_PDF_NUM_BYTES = frozenset(b"0123456789+-.")
_PDF_BREAK_2B = frozenset((b"BT", b"ET", b"T*", b"Td", b"TD", b"Tm"))


def _split_pdf_streams(data: bytes) -> tuple[bytes, list[bytes]]:
    """Linearly split a PDF into non-stream structure bytes and raw stream payloads.

    Only recognizes ``stream`` immediately following a top-level dictionary ``>>``
    (skipping top-level ``(...)`` strings and ``%`` comments) and honors direct
    integer ``/Length`` entries so literal ``endstream endobj`` text inside
    uncompressed streams never truncates the stream or leaks into non-stream checks.
    """
    non_stream_parts: list[bytes] = []
    streams: list[bytes] = []
    n = len(data)
    i = 0
    chunk_start = 0
    dict_stack: list[int] = []
    while i < n:
        ch = data[i]
        if ch == 0x25:  # '%' comment
            while i < n and data[i] not in (0x0A, 0x0D):
                i += 1
            continue
        if ch == 0x28:  # '(' top-level literal string
            i += 1
            depth = 1
            while i < n and depth > 0:
                b = data[i]
                if b == 0x5C and i + 1 < n:
                    i += 2
                    continue
                if b == 0x28:
                    depth += 1
                elif b == 0x29:
                    depth -= 1
                i += 1
            continue
        if ch == 0x3C:  # '<<' dict start or '<hex>' string
            if i + 1 < n and data[i + 1] == 0x3C:
                dict_stack.append(i)
                i += 2
                continue
            j = i + 1
            while j < n and data[j] in _PDF_HEX_OR_WS:
                j += 1
            if j < n and data[j] == 0x3E:
                i = j + 1
                continue
            i += 1
            continue
        if ch == 0x3E and i + 1 < n and data[i + 1] == 0x3E:  # '>>'
            dict_start = dict_stack.pop() if dict_stack else -1
            dict_end = i + 2
            i = dict_end
            if not dict_stack and dict_start >= 0:
                m_start = _STREAM_START_RE.match(data, dict_end)
                if m_start is not None:
                    body_start = m_start.end()
                    body_end = -1
                    after_endstream = -1
                    dict_bytes = data[dict_start:dict_end]
                    m_len = _DIRECT_LENGTH_RE.search(dict_bytes)
                    if m_len is not None:
                        declared = int(m_len.group(1))
                        cand_end = body_start + declared
                        if 0 <= declared and cand_end <= n:
                            m_exact = _ENDSTREAM_EXACT_RE.match(data, cand_end)
                            if m_exact is not None:
                                body_end = cand_end
                                after_endstream = m_exact.end()
                    if body_end < 0:
                        m_fb = _ENDSTREAM_FALLBACK_RE.search(data, body_start)
                        if m_fb is not None:
                            body_end = m_fb.start()
                            after_endstream = m_fb.end()
                    if body_end >= 0:
                        non_stream_parts.append(data[chunk_start:dict_end])
                        non_stream_parts.append(b" ")
                        streams.append(data[body_start:body_end])
                        chunk_start = after_endstream
                        i = after_endstream
            continue
        i += 1
    if chunk_start < n:
        non_stream_parts.append(data[chunk_start:])
    return b"".join(non_stream_parts), streams


def _extract_pdf_stream_strings(
    payload: bytes,
    *,
    decode_ascii_utf16: bool = False,
    group_arrays: bool = True,
) -> tuple[list[str | None], list[str | None], list[str | None]]:
    """Extract literal (...) and hex <...> string values into separate encoding channels.

    When ``group_arrays`` is True (for content streams), concatenates tight kerning
    chunks inside ``[...]`` TJ arrays while splitting on word-space displacements
    (``<= -100``) and emitting ``None`` separators at ``BT``/``ET`` and line-advance
    operator boundaries.
    """
    utf8_parts: list[str | None] = []
    latin1_parts: list[str | None] = []
    utf16_parts: list[str | None] = []
    last_recorded = [False, False, False]
    in_array = False
    arr_utf8: list[str] = []
    arr_latin1: list[str] = []
    arr_utf16: list[str] = []
    n = len(payload)
    i = 0

    def flush_array() -> None:
        last_recorded[0] = last_recorded[1] = last_recorded[2] = False
        if arr_utf8:
            utf8_parts.append("".join(arr_utf8))
            arr_utf8.clear()
        if arr_latin1:
            latin1_parts.append("".join(arr_latin1))
            arr_latin1.clear()
        if arr_utf16:
            utf16_parts.append("".join(arr_utf16))
            arr_utf16.clear()

    def mark_block_break() -> None:
        last_recorded[0] = last_recorded[1] = last_recorded[2] = False
        if utf8_parts and utf8_parts[-1] is not None:
            utf8_parts.append(None)
        if latin1_parts and latin1_parts[-1] is not None:
            latin1_parts.append(None)
        if utf16_parts and utf16_parts[-1] is not None:
            utf16_parts.append(None)

    def mark_break_before_last() -> None:
        for idx_ch, channel in enumerate((utf8_parts, latin1_parts, utf16_parts)):
            if last_recorded[idx_ch]:
                if len(channel) >= 2 and channel[-2] is not None:
                    channel.insert(-1, None)
            elif channel and channel[-1] is not None:
                channel.append(None)
        last_recorded[0] = last_recorded[1] = last_recorded[2] = False

    def record_bytes(raw_bytes: bytes) -> None:
        if not raw_bytes:
            if not (group_arrays and in_array):
                last_recorded[0] = last_recorded[1] = last_recorded[2] = False
            return
        use_arr = group_arrays and in_array
        t_utf8 = arr_utf8 if use_arr else utf8_parts
        t_latin1 = arr_latin1 if use_arr else latin1_parts
        t_utf16 = arr_utf16 if use_arr else utf16_parts
        wrote_utf16 = False
        if raw_bytes.startswith(b"\xfe\xff"):
            t_utf16.append(raw_bytes[2:].decode("utf-16-be", errors="ignore"))
            wrote_utf16 = True
        elif len(raw_bytes) >= 2 and len(raw_bytes) % 2 == 0 and (
            b"\x00" in raw_bytes or not raw_bytes.isascii() or decode_ascii_utf16
        ):
            t_utf16.append(raw_bytes.decode("utf-16-be", errors="ignore"))
            wrote_utf16 = True
        t_utf8.append(raw_bytes.decode("utf-8", errors="ignore"))
        t_latin1.append(raw_bytes.decode("latin-1"))
        if not use_arr:
            last_recorded[0] = True
            last_recorded[1] = True
            last_recorded[2] = wrote_utf16

    while i < n:
        ch = payload[i]
        if ch == 0x25:  # '%' PDF comment outside strings
            while i < n and payload[i] not in (0x0A, 0x0D):
                i += 1
            continue
        if group_arrays and ch == 0x5B:  # '[' TJ array start
            if in_array:
                flush_array()
            in_array = True
            i += 1
            continue
        if group_arrays and ch == 0x5D:  # ']' TJ array end
            if in_array:
                flush_array()
                in_array = False
            i += 1
            continue
        if group_arrays and in_array and ch in _PDF_NUM_BYTES:
            j = i + 1
            while j < n and payload[j] in _PDF_NUM_BYTES:
                j += 1
            if (i == 0 or payload[i - 1] in _PDF_DELIM) and (
                j == n or payload[j] in _PDF_DELIM
            ):
                try:
                    if float(payload[i:j]) <= -100.0:
                        flush_array()
                        mark_block_break()
                except ValueError:
                    pass
            i = j
            continue
        if group_arrays and not in_array:
            if (
                i + 1 < n
                and payload[i : i + 2] in _PDF_BREAK_2B
                and (i == 0 or payload[i - 1] in _PDF_OP_PREV_DELIM)
                and (i + 2 == n or payload[i + 2] in _PDF_DELIM)
            ):
                mark_block_break()
                i += 2
                continue
            if (
                ch in (0x27, 0x22)  # '\'' or '"' text-showing newline operators
                and (i == 0 or payload[i - 1] in _PDF_OP_PREV_DELIM)
                and (i + 1 == n or payload[i + 1] in _PDF_DELIM)
            ):
                mark_break_before_last()
                i += 1
                continue
        if ch == 0x28:  # '(' literal string
            i += 1
            depth = 1
            buf = bytearray()
            while i < n and depth > 0:
                b = payload[i]
                if b == 0x5C and i + 1 < n:  # backslash escape
                    nxt = payload[i + 1]
                    if nxt == 0x0D:  # \<CR> or \<CR><LF> line continuation
                        i += 3 if (i + 2 < n and payload[i + 2] == 0x0A) else 2
                        continue
                    if nxt == 0x0A:  # \<LF> line continuation
                        i += 2
                        continue
                    if nxt in (0x6E, 0x72, 0x74, 0x62, 0x66):  # n r t b f
                        buf.append({0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12}[nxt])
                        i += 2
                    elif 0x30 <= nxt <= 0x37:  # octal \ddd
                        oct_digits = bytes([nxt])
                        i += 2
                        for _ in range(2):
                            if i < n and 0x30 <= payload[i] <= 0x37:
                                oct_digits += bytes([payload[i]])
                                i += 1
                            else:
                                break
                        buf.append(int(oct_digits, 8) & 0xFF)
                    else:
                        buf.append(nxt)
                        i += 2
                    continue
                if b == 0x28:
                    depth += 1
                    buf.append(b)
                elif b == 0x29:
                    depth -= 1
                    if depth > 0:
                        buf.append(b)
                else:
                    buf.append(b)
                i += 1
            record_bytes(bytes(buf))
            continue
        if ch == 0x3C:  # '<'
            if i + 1 < n and payload[i + 1] == 0x3C:  # '<<' dict start
                i += 2
                continue
            j = i + 1
            while j < n and payload[j] in _PDF_HEX_OR_WS:
                j += 1
            if j < n and payload[j] == 0x3E:  # valid '<hex>'
                hex_body = payload[i + 1 : j].translate(None, b" \t\r\n\x0c\x00")
                i = j + 1
                if hex_body:
                    if len(hex_body) % 2 == 1:
                        hex_body += b"0"
                    record_bytes(bytes.fromhex(hex_body.decode("ascii")))
                else:
                    record_bytes(b"")
                continue
            i += 1
            continue
        i += 1
    if in_array:
        flush_array()
    return utf8_parts, latin1_parts, utf16_parts


def _check_extracted_channels(
    payload: bytes,
    matcher: KnownValueMatcher,
    *,
    extra_token: re.Pattern[str] | None,
    decode_ascii_utf16: bool = False,
    cjk_terms: tuple[str, ...] = (),
    group_arrays: bool = True,
) -> None:
    utf8_parts, latin1_parts, utf16_parts = _extract_pdf_stream_strings(
        payload,
        decode_ascii_utf16=decode_ascii_utf16,
        group_arrays=group_arrays,
    )

    def pad_if_token(part: str) -> str:
        if _SEMANTIC_TOKEN.search(part) is not None or (
            extra_token is not None and extra_token.search(part) is not None
        ):
            return f" {part} "
        return part

    for raw_channel in (utf8_parts, latin1_parts, utf16_parts):
        parts = [p for p in raw_channel if p is not None]
        if not parts:
            continue
        space_joined = " ".join(parts)
        block_tight_joined = "".join(
            " " if p is None else pad_if_token(p) for p in raw_channel
        )
        tight_joined = "".join(pad_if_token(p) for p in parts)
        for chunk in (*parts, space_joined, block_tight_joined, tight_joined):
            for start, end in _untokenized_ranges(chunk, extra_token=extra_token):
                segment = chunk[start:end]
                if matcher.residues(segment) or (
                    cjk_terms and any(term in segment for term in cjk_terms)
                ):
                    raise _VectorPageUnsupported(
                        "decoded_stream_residue",
                        "Vector PDF failed post-write decoded stream residual verification.",
                    )


_PDF_TRAILER_ID_RE = re.compile(rb"/ID\s*\[\s*<([0-9A-Fa-f]{32})>\s*<\1>\s*\]")
_PDF_CREATION_DATE_RE = re.compile(
    rb"/CreationDate\s*\(D:\d{4}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    rb"(?:[01]\d|2[0-3])[0-5]\d[0-5]\d"
    rb"(?:Z(?:00'00'?)?|[+-](?:[01]\d|2[0-3])'[0-5]\d'?)?\)"
)


def _strip_generated_pdf_header_fields(non_stream: bytes) -> bytes:
    """Strip PDFium-generated trailer /ID hash and strict ISO /CreationDate timestamp."""
    cleaned = _PDF_CREATION_DATE_RE.sub(b" ", non_stream, count=1)
    trailer_pos = cleaned.rfind(b"trailer")
    if trailer_pos >= 0:
        tail = _PDF_TRAILER_ID_RE.sub(b" ", cleaned[trailer_pos:], count=1)
        cleaned = cleaned[:trailer_pos] + tail
    return cleaned


def _scan_raw_pdf_streams(
    out_bytes: bytes,
    originals: set[str],
    *,
    extra_token: re.Pattern[str] | None = None,
) -> None:
    """Decompress Flate/raw PDF streams (bounded) and reject any residual original text."""
    if not originals:
        return
    matcher = KnownValueMatcher(originals)
    cjk_terms = _cjk_originals(originals)
    decode_ascii_utf16 = any(
        0x0101 <= ord(ch) <= 0x7F7F for orig in originals for ch in orig
    )

    non_stream_raw, raw_streams = _split_pdf_streams(out_bytes)
    non_stream = _strip_generated_pdf_header_fields(non_stream_raw)
    _check_extracted_channels(
        non_stream,
        matcher,
        extra_token=extra_token,
        decode_ascii_utf16=decode_ascii_utf16,
        cjk_terms=cjk_terms,
        group_arrays=False,
    )

    total_decompressed = 0
    for raw_stream in raw_streams:
        candidates = [raw_stream]
        try:
            decomp = zlib.decompressobj()
            inflated = decomp.decompress(raw_stream, _MAX_STREAM_DECOMPRESSED)
            if decomp.unconsumed_tail:
                raise _VectorPageUnsupported(
                    "oversized_stream",
                    "PDF stream exceeds decompressed verification limit.",
                )
            tail = decomp.flush(_MAX_STREAM_DECOMPRESSED - len(inflated) + 1)
            inflated += tail
            if len(inflated) > _MAX_STREAM_DECOMPRESSED:
                raise _VectorPageUnsupported(
                    "oversized_stream",
                    "PDF stream exceeds decompressed verification limit.",
                )
            total_decompressed += len(inflated)
            if total_decompressed > _MAX_TOTAL_DECOMPRESSED:
                raise _VectorPageUnsupported(
                    "oversized_stream",
                    "PDF streams exceed total decompressed verification limit.",
                )
            candidates.append(inflated)
        except zlib.error:
            pass
        for payload in candidates:
            _check_extracted_channels(
                payload,
                matcher,
                extra_token=extra_token,
                decode_ascii_utf16=decode_ascii_utf16,
                cjk_terms=cjk_terms,
            )


def _verify_vector_output(
    out_bytes: bytes,
    originals: set[str],
    vector_pages: dict[int, list[str]],
    *,
    extra_token: re.Pattern[str] | None = None,
    vector_only_bytes: bytes | None = None,
) -> None:
    """Run Invariants #3 & #4: non-body sanitization + independent reopen residual scan."""
    # Check non-body metadata / active structures on PDF object dictionaries ONLY
    # (linearly split streams so public text like "endstream endobj /Metadata" never false-fails).
    non_stream_bytes, _ = _split_pdf_streams(out_bytes)
    bad_key = _FORBIDDEN_PDF_KEYS_RE.search(non_stream_bytes)
    if bad_key is not None:
        raise _VectorPageUnsupported(
            "unsanitized_non_body",
            f"Vector PDF still contains unsanitized structure {bad_key.group(0).decode('ascii')}.",
        )

    matcher = KnownValueMatcher(originals) if originals else None
    cjk_terms = _cjk_originals(originals) if originals else ()
    with _open(out_bytes) as reopened:
        if raw.FPDFDoc_GetAttachmentCount(reopened) != 0:
            raise _VectorPageUnsupported(
                "unsanitized_attachments", "Vector PDF still contains attachments."
            )
        if raw.FPDFDoc_GetJavaScriptActionCount(reopened) != 0:
            raise _VectorPageUnsupported(
                "unsanitized_javascript", "Vector PDF still contains JavaScript."
            )
        if raw.FPDFCatalog_IsTagged(reopened):
            raise _VectorPageUnsupported(
                "unsanitized_struct_tree", "Vector PDF still contains StructTreeRoot."
            )
        if raw.FPDF_GetFormType(reopened) != 0:
            raise _VectorPageUnsupported(
                "unsanitized_acroform", "Vector PDF still contains an AcroForm."
            )
        if raw.FPDFBookmark_GetFirstChild(reopened, None):
            raise _VectorPageUnsupported(
                "unsanitized_outlines", "Vector PDF still contains outlines/bookmarks."
            )
        for key in _INFO_KEYS:
            value = reopened.get_metadata_value(key)
            # PDFium stamps Creator/Producer="PDFium" on every newly constructed document.
            if value and not (key in ("Creator", "Producer") and value == "PDFium"):
                raise _VectorPageUnsupported(
                    "unsanitized_info", f"Vector PDF still contains /Info {key}."
                )

        remaining = _MAX_CHARACTERS
        for index in range(len(reopened)):
            with closing(reopened[index]) as page:
                if raw.FPDFPage_GetAnnotCount(page) != 0:
                    raise _VectorPageUnsupported(
                        "unsanitized_annots",
                        "Vector PDF page still contains annotations.",
                    )
                with closing(page.get_textpage()) as textpage:
                    is_vec = index in vector_pages
                    extracted = _characters(textpage, remaining, strict=is_vec)
                    remaining -= len(extracted)
                if matcher is not None and extracted:
                    for start, end in _untokenized_ranges(
                        extracted, extra_token=extra_token
                    ):
                        segment = extracted[start:end]
                        if matcher.residues(segment) or (
                            cjk_terms and any(term in segment for term in cjk_terms)
                        ):
                            raise _VectorPageUnsupported(
                                "extracted_text_residue",
                                "Vector PDF failed post-write extracted text residual verification.",
                            )
                if is_vec:
                    norm_extracted = " ".join(extracted.split())
                    for snippet in vector_pages[index]:
                        norm_snippet = " ".join(snippet.split())
                        if norm_snippet and norm_snippet not in norm_extracted:
                            raise _VectorPageUnsupported(
                                "public_text_lost",
                                "Vector PDF lost public text during font run splitting.",
                            )

    # Always verify non-stream PDF dictionary/object strings on the full output,
    # and run Flate stream decompression/scanning on vector-only pages (avoiding
    # scanning freshly rendered RGB /Image XObject pixel streams on raster pages).
    if originals:
        decode_ascii_utf16 = any(
            0x0101 <= ord(ch) <= 0x7F7F for orig in originals for ch in orig
        )
        _check_extracted_channels(
            _strip_generated_pdf_header_fields(non_stream_bytes),
            KnownValueMatcher(originals),
            extra_token=extra_token,
            decode_ascii_utf16=decode_ascii_utf16,
            cjk_terms=cjk_terms,
            group_arrays=False,
        )
    if vector_only_bytes is not None:
        _scan_raw_pdf_streams(vector_only_bytes, originals, extra_token=extra_token)
    elif vector_pages:
        _scan_raw_pdf_streams(out_bytes, originals, extra_token=extra_token)


def preview_ocr(
    data: bytes,
    *,
    recognizer: Recognizer,
    pages: Iterable[int] | None = None,
    padding: int = 4,
    dictionary: DictionaryMatcher | None = None,
    nouns: bool = False,
    numbers: bool = False,
    policy: Policy | None = None,
    detector: Detector | None = None,
) -> tuple[Match[Region], ...]:
    """Find OCR regions in displayed page units, with padding in rendered pixels."""
    from ..image._pixels import _png

    result = []
    remaining = _MAX_DOCUMENT_PIXELS
    with _LOCK:
        source = _open(_input(data))
    try:
        with _LOCK:
            count = len(source)
        for index in _page_selection(pages, count):
            with _LOCK, closing(source[index]) as page:
                width, height, pixels = _raster_size(page, remaining)
                remaining -= pixels
                _page_objects(page, automatic=False)
                with closing(
                    page.render(scale=_SCALE, draw_annots=False, may_draw_forms=False)
                ) as bitmap, bitmap.to_pil() as image:
                    png, size = _png(image), image.size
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


def _validate_pdf_options(
    output_mode: OutputMode,
    fallback: FallbackMode,
    overlay: OverlayStyle,
) -> None:
    if output_mode not in ("raster", "vector"):
        raise ValueError("output_mode must be 'raster' or 'vector'")
    if fallback not in ("error", "raster"):
        raise ValueError("fallback must be 'error' or 'raster'")
    if overlay not in ("none", "length", "label"):
        raise ValueError("overlay must be 'none', 'length', or 'label'")


def _run_vector_pipeline(
    data: bytes,
    *,
    regions: Iterable[Region] | None,
    policy: Policy | None,
    detector: Detector | None,
    allowlist: Allowlist | None,
    fallback: FallbackMode,
    overlay: OverlayStyle,
    compute_edits: Callable[[str], list[TextEdit]],
    extra_token: re.Pattern[str] | None,
    dictionary: DictionaryMatcher | None = None,
    empty: bool = False,
    reset_veiler: Callable[[], None] | None = None,
) -> tuple[bytes, tuple[PageReport, ...], SurfaceReport, set[str]]:
    """Build and verify a searchable vector PDF with optional per-page raster fallback."""
    region_tuple: tuple[Region, ...] | None = (
        None if regions is None else tuple(regions)
    )
    run_auto = (
        region_tuple is None
        or policy is not None
        or detector is not None
        or dictionary is not None
    )
    force_raster: dict[int, str] = {}
    known_matcher: KnownValueMatcher | None = None
    known_cjk: tuple[str, ...] = ()
    used_known_originals: frozenset[str] = frozenset()
    for _attempt in range(3):
        if reset_veiler is not None and _attempt > 0:
            reset_veiler()
        remaining_pixels = _MAX_DOCUMENT_PIXELS
        remaining_text = _MAX_CHARACTERS
        reports: list[PageReport] = []
        all_originals: set[str] = set(used_known_originals)
        vector_public: dict[int, list[str]] = {}
        vec_bytes: bytes | None = None
        with _LOCK, _open(data) as source:
            selected = (
                None
                if region_tuple is None
                else _manual_regions(
                    region_tuple,
                    len(source),
                    empty=empty
                    or policy is not None
                    or detector is not None
                    or dictionary is not None,
                )
            )
            with (
                pdfium.PdfDocument.new() as tmp,
                pdfium.PdfDocument.new() as clean,
                pdfium.PdfDocument.new() as vec_clean,
            ):
                for index in range(len(source)):
                    manual = () if selected is None else selected.get(index, ())
                    if manual and index not in force_raster:
                        if fallback == "error":
                            raise ValueError(
                                "Manual PDF regions require raster rendering; "
                                "pass fallback='raster' for mixed vector/raster pages."
                            )
                        force_raster[index] = "manual_region"

                    if index in force_raster:
                        with closing(source[index]) as page:
                            (
                                remaining_pixels,
                                remaining_text,
                                count,
                                page_origs,
                            ) = _render_raster_page(
                                clean,
                                page,
                                remaining_pixels,
                                remaining_text,
                                auto_detect=run_auto,
                                policy=policy,
                                detector=detector,
                                allowlist=allowlist,
                                manual=manual,
                                overlay=overlay,
                                dictionary=dictionary,
                                known_matcher=known_matcher,
                                known_cjk=known_cjk,
                            )
                        all_originals.update(page_origs)
                        reports.append(
                            PageReport(
                                page=index,
                                mode="raster",
                                replacements=count,
                                fallback_reason=force_raster[index],
                            )
                        )
                        continue

                    # Import one page into tmp, rewrite vector text, then deep-copy into clean.
                    tmp_idx = len(tmp)
                    tmp.import_pages(source, pages=[index])
                    page_edits = compute_edits if run_auto else (lambda _text: [])
                    try:
                        with closing(tmp[tmp_idx]) as tmp_page:
                            count, page_origs, pub_snips, remaining_text = _edit_vector_page(
                                tmp, tmp_page, remaining_text, page_edits
                            )
                        clean.import_pages(tmp, pages=[tmp_idx])
                        vec_clean.import_pages(tmp, pages=[tmp_idx])
                        all_originals.update(page_origs)
                        vector_public[index] = pub_snips
                        reports.append(
                            PageReport(page=index, mode="vector", replacements=count)
                        )
                    except _VectorPageUnsupported as err:
                        if fallback == "error":
                            raise ValueError(str(err)) from None
                        force_raster[index] = err.reason
                        with closing(source[index]) as page:
                            (
                                remaining_pixels,
                                remaining_text,
                                count,
                                page_origs,
                            ) = _render_raster_page(
                                clean,
                                page,
                                remaining_pixels,
                                remaining_text,
                                auto_detect=run_auto,
                                policy=policy,
                                detector=detector,
                                allowlist=allowlist,
                                manual=manual,
                                overlay=overlay,
                                dictionary=dictionary,
                                known_matcher=known_matcher,
                                known_cjk=known_cjk,
                            )
                        all_originals.update(page_origs)
                        reports.append(
                            PageReport(
                                page=index,
                                mode="raster",
                                replacements=count,
                                fallback_reason=err.reason,
                            )
                        )

                stream = BytesIO()
                clean.save(stream, flags=raw.FPDF_NO_INCREMENTAL)
                if stream.tell() > _DOCUMENT_LIMIT:
                    raise ValueError("Redacted PDF exceeds the 16 MiB output limit")
                out_bytes = stream.getvalue()
                if vector_public and len(vector_public) < len(source):
                    vec_stream = BytesIO()
                    vec_clean.save(vec_stream, flags=raw.FPDF_NO_INCREMENTAL)
                    vec_bytes = vec_stream.getvalue()

        try:
            with _LOCK:
                _verify_vector_output(
                    out_bytes,
                    all_originals,
                    vector_public,
                    extra_token=extra_token,
                    vector_only_bytes=vec_bytes,
                )
        except _VectorPageUnsupported as verify_err:
            if fallback == "error" or _attempt == 2:
                raise ValueError(str(verify_err)) from None
            if all_originals:
                used_known_originals = frozenset(all_originals)
                known_matcher = KnownValueMatcher(all_originals)
                known_cjk = _cjk_originals(all_originals)
            for page_idx in vector_public:
                force_raster[page_idx] = verify_err.reason
            continue

        # If any page was rasterized while earlier/later pages discovered new originals
        # beyond `used_known_originals`, re-render raster pages with the complete
        # document-wide KnownValueMatcher so no cross-page repeat stays visible in pixels.
        if (
            any(r.mode == "raster" for r in reports)
            and run_auto
            and not all_originals.issubset(used_known_originals)
        ):
            if _attempt == 2:
                raise ValueError("Vector PDF cross-page verification failed to converge")
            used_known_originals = frozenset(all_originals)
            known_matcher = KnownValueMatcher(all_originals)
            known_cjk = _cjk_originals(all_originals)
            continue

        vec_count = sum(1 for r in reports if r.mode == "vector")
        ras_count = sum(1 for r in reports if r.mode == "raster")
        covered = []
        if vec_count:
            covered.append("vector_text")
        if ras_count:
            covered.append("raster_pages")
        stripped = (
            "info_metadata",
            "xmp_metadata",
            "annotations",
            "outlines",
            "acroform",
            "attachments",
            "struct_tree",
        )
        unsupported = tuple(
            dict.fromkeys(
                r.fallback_reason for r in reports if r.fallback_reason is not None
            )
        )
        surface = SurfaceReport(
            covered=_normalize_surface_items(covered),
            stripped=stripped,
            omitted=(),
            unsupported=unsupported,
        )
        return out_bytes, tuple(reports), surface, all_originals

    raise ValueError("Vector PDF verification failed")


def _redact_with_reports(
    data: bytes,
    regions: Iterable[Region] | None,
    policy: Policy | None,
    detector: Detector | None,
    *,
    empty: bool = False,
    output_mode: OutputMode = "raster",
    fallback: FallbackMode = "error",
    overlay: OverlayStyle = "none",
    allowlist: Allowlist | None = None,
) -> tuple[bytes, tuple[PageReport, ...], SurfaceReport]:
    _validate_pdf_options(output_mode, fallback, overlay)
    source_bytes = _input(data)
    if output_mode == "vector":
        def compute_redact_edits(text: str) -> list[TextEdit]:
            hits = detect(text, policy=policy, detector=detector, allowlist=allowlist)
            return [
                (
                    m.start,
                    m.end,
                    f"[{m.kind}]"
                    if overlay == "label"
                    else _length_mask(text[m.start : m.end], preserve_newlines=False),
                )
                for m in hits
            ]

        out_bytes, reports, surface, _ = _run_vector_pipeline(
            source_bytes,
            regions=regions,
            policy=policy,
            detector=detector,
            allowlist=allowlist,
            fallback=fallback,
            overlay=overlay,
            compute_edits=compute_redact_edits,
            extra_token=None,
            empty=empty,
        )
        return out_bytes, reports, surface

    remaining_pixels = _MAX_DOCUMENT_PIXELS
    remaining_text = _MAX_CHARACTERS
    reports: list[PageReport] = []
    with _LOCK, _open(source_bytes) as source, pdfium.PdfDocument.new() as output:
        selected = (
            None
            if regions is None
            else _manual_regions(
                regions,
                len(source),
                empty=empty or policy is not None or detector is not None,
            )
        )
        run_auto = selected is None or policy is not None or detector is not None
        for index in range(len(source)):
            manual = () if selected is None else selected.get(index, ())
            with closing(source[index]) as page:
                remaining_pixels, remaining_text, count, _ = _render_raster_page(
                    output,
                    page,
                    remaining_pixels,
                    remaining_text,
                    auto_detect=run_auto,
                    policy=policy,
                    detector=detector,
                    allowlist=allowlist,
                    manual=manual,
                    overlay=overlay,
                )
            reports.append(PageReport(page=index, mode="raster", replacements=count))
        stream = BytesIO()
        output.save(stream, flags=raw.FPDF_NO_INCREMENTAL)
        if stream.tell() > _DOCUMENT_LIMIT:
            raise ValueError("Redacted PDF exceeds the 16 MiB output limit")
        surface = SurfaceReport(
            covered=("raster_pages",),
            stripped=(
                "info_metadata",
                "xmp_metadata",
                "annotations",
                "outlines",
                "acroform",
                "attachments",
                "struct_tree",
            ),
        )
        return stream.getvalue(), tuple(reports), surface


def _redact(
    data: bytes,
    regions: Iterable[Region] | None,
    policy: Policy | None,
    detector: Detector | None,
    *,
    empty: bool = False,
) -> bytes:
    out_bytes, _, _ = _redact_with_reports(
        data, regions, policy, detector, empty=empty
    )
    return out_bytes


def redact(
    data: bytes,
    *,
    regions: Iterable[Region] | None = None,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    output_mode: OutputMode = "raster",
    fallback: FallbackMode = "error",
    overlay: OverlayStyle = "none",
) -> bytes:
    """Mask detected text and/or explicit regions into a sanitized PDF."""
    out_bytes, _, _ = _redact_with_reports(
        data,
        regions,
        policy,
        detector,
        output_mode=output_mode,
        fallback=fallback,
        overlay=overlay,
        allowlist=allowlist,
    )
    return out_bytes


def veil(
    data: bytes,
    store: KeysetWriter,
    *,
    regions: Iterable[Region] | None = None,
    policy: Policy | None = None,
    detector: Detector | None = None,
    allowlist: Allowlist | None = None,
    output_mode: OutputMode = "raster",
    fallback: FallbackMode = "error",
    overlay: OverlayStyle = "none",
    token_mode: TokenMode | None = None,
    token_profile: TokenProfile | None = None,
    restore_mode: PdfRestoreMode = "original",
) -> VeiledFile:
    """Mask a PDF into raster or searchable vector form and persist its keyset."""
    _validate_pdf_options(output_mode, fallback, overlay)
    if restore_mode not in ("original", "tokens"):
        raise ValueError("restore_mode must be 'original' or 'tokens'")
    if restore_mode == "tokens" and output_mode != "vector":
        raise ValueError("restore_mode='tokens' requires output_mode='vector'")
    source = _input(data)
    session = _extract_session(store)
    if session is not None and (output_mode == "raster" or restore_mode == "original"):
        raise ValueError(
            "Shared VeilSession requires output_mode='vector' and restore_mode='tokens' for PDF"
        )

    if output_mode == "raster":
        if token_mode is not None and token_mode != "length":
            raise ValueError("Raster PDF mode saves an original snapshot (omit token_mode or use 'length')")
        if token_profile is not None:
            raise ValueError("token_profile requires output_mode='vector'")
        _require_file_snapshot(store)
        masked, reports, surface = _redact_with_reports(
            source,
            regions,
            policy,
            detector,
            output_mode="raster",
            fallback=fallback,
            overlay=overlay,
            allowlist=allowlist,
        )
        keyset_id = uuid4().hex
        _save_length_document(source, masked, keyset_id, store, "pdf")
        return VeiledFile(masked, keyset_id, surface_report=surface, page_reports=reports)

    # output_mode == "vector"
    if restore_mode == "original":
        _require_file_snapshot(store)

    if session is not None and token_mode is None and token_profile is None:
        effective_token_mode: TokenMode | None = None
    elif token_mode is not None:
        effective_token_mode = token_mode
    elif restore_mode == "tokens" or token_profile is not None:
        effective_token_mode = "key"
    else:
        effective_token_mode = "length"

    if restore_mode == "tokens" and effective_token_mode == "length":
        raise ValueError("restore_mode='tokens' requires token_mode='key' or 'semantic'")

    veiler = _Pseudonymizer(
        policy=policy,
        detector=detector,
        allowlist=allowlist,
        token_mode=effective_token_mode,
        token_profile=token_profile,
        preserve_newlines=effective_token_mode != "length",
        session=session,
    )
    if restore_mode == "tokens" and veiler.token_mode == "length":
        raise ValueError("restore_mode='tokens' requires token_mode='key' or 'semantic'")

    def compute_veil_edits(text: str) -> list[TextEdit]:
        return veiler.edits(text, False)

    masked, reports, surface, matched_originals = _run_vector_pipeline(
        source,
        regions=regions,
        policy=veiler.policy,
        detector=veiler.detector,
        allowlist=veiler.allowlist,
        dictionary=veiler.dictionary,
        fallback=fallback,
        overlay=overlay,
        compute_edits=compute_veil_edits,
        extra_token=veiler.extra_token_pattern,
        reset_veiler=veiler.reset_pending,
    )
    if restore_mode == "tokens":
        if any(report.mode != "vector" for report in reports):
            raise ValueError(
                "restore_mode='tokens' requires every page to succeed in vector mode; "
                "use restore_mode='original' when raster fallback is needed."
            )
        if any(
            not all(0x20 <= ord(ch) <= 0x7E for ch in orig)
            for orig in matched_originals
        ):
            raise ValueError(
                "restore_mode='tokens' requires printable ASCII original text in vector PDF; "
                "use restore_mode='original' for non-ASCII or multiline documents."
            )
        veiler.save(store)
        return VeiledFile(
            masked, veiler.keyset_id, surface_report=surface, page_reports=reports
        )
    keyset_id = veiler.keyset_id
    _save_length_document(source, masked, keyset_id, store, "pdf")
    return VeiledFile(masked, keyset_id, surface_report=surface, page_reports=reports)


def unveil(
    data: bytes,
    keyset_id: str,
    store: KeysetReader,
    *,
    token_mode: TokenMode = "key",
    token_profile: TokenProfile | None = None,
) -> bytes:
    """Restore an original PDF snapshot or replace tokens directly in a vector PDF."""
    resolved_mode, _ = _resolve_token_profile(token_mode, token_profile)
    source = _input(data)
    if resolved_mode == "length":
        return _load_length_document(source, keyset_id, store, "pdf")
    try:
        return _load_length_document(source, keyset_id, store, "pdf")
    except KeysetNotFoundError:
        pass

    record = _load_keyset_record(keyset_id, store)
    if record.token_mode == "length" or any(
        entry.data_type
        in ("image_original", "image_pixels", "length_text", "length_document")
        for entry in record.entries
    ):
        raise ValueError("PDF token restoration requires a token keyset")
    mode, prefix = _effective_unveil_mode(record, token_mode, token_profile)
    edit = _restoration_edits(
        keyset_id, record, token_mode=mode, semantic_prefix=prefix
    )
    remaining_text = _MAX_CHARACTERS
    with _LOCK, _open(source) as doc, pdfium.PdfDocument.new() as tmp, pdfium.PdfDocument.new() as clean:
        for index in range(len(doc)):
            tmp_idx = len(tmp)
            tmp.import_pages(doc, pages=[index])
            with closing(tmp[tmp_idx]) as tmp_page:
                _, _, _, remaining_text = _edit_vector_page(
                    tmp, tmp_page, remaining_text, lambda text: edit(text, False)
                )
            clean.import_pages(tmp, pages=[tmp_idx])
        stream = BytesIO()
        clean.save(stream, flags=raw.FPDF_NO_INCREMENTAL)
        if stream.tell() > _DOCUMENT_LIMIT:
            raise ValueError("Restored PDF exceeds the 16 MiB output limit")
        return stream.getvalue()
