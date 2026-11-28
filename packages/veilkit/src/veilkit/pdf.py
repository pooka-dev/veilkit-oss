"""Protect PDF text and scan pixels with PyMuPDF."""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import partial
from math import ceil, isfinite
from os import PathLike
from pathlib import Path
from typing import Literal

import pymupdf

from ._files import (
    EditText,
    PseudonymizedFile,
    apply_edits,
    pseudonymize_file,
    restore_file,
)
from ._keyset_store import KeysetStore

_FILE_LIMIT = 16 * 1024 * 1024
_PAGE_LIMIT = 250
_CONTENT_LIMIT = 8 * 1024 * 1024
_TEXT_LIMIT = 2_000_000
_OBJECT_LIMIT = 50_000
_PAGE_PIXELS = 8_000_000
_DOCUMENT_PIXELS = 64_000_000
_IMAGE_PIXELS = 25_000_000
_RASTER_SCALE = 2
_OCR_MARGIN_EM = 0.30
_TEXT_FLAGS = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
_NAME = re.compile(r"/([^\s()<>\[\]{}/%]+)")
_NAME_ESCAPE = re.compile(r"#([0-9a-fA-F]{2})")
_ATTACHMENT_NAMES = {"AF", "EF", "EmbeddedFiles", "EmbeddedFile"}
_TOKEN = re.compile(r"\[\[veilkit:[0-9a-f]{32}:[1-9][0-9]*\]\]")
_FontPath = str | PathLike[str] | None


@dataclass(frozen=True, slots=True)
class Region:
    """A rectangle in points on a zero-based, unrotated PDF page."""

    page: int
    left: float
    top: float
    right: float
    bottom: float


@dataclass(slots=True)
class _Replacement:
    box: pymupdf.Rect
    origin: pymupdf.Point
    size: float
    text: str
    pixel_margin: float = 0


def _open(data: bytes) -> pymupdf.Document:
    if len(data) > _FILE_LIMIT:
        raise ValueError("PDF exceeds the 16 MiB input limit")
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except pymupdf.FileDataError:
        raise ValueError("Invalid or unsupported PDF") from None
    try:
        if document.is_encrypted or document.xref_get_key(-1, "Encrypt")[0] != "null":
            raise ValueError("Encrypted PDFs are unsupported")
        if not document.is_pdf or document.is_repaired:
            raise ValueError("Invalid or repaired PDF")
        if not 1 <= document.page_count <= _PAGE_LIMIT:
            raise ValueError("PDF page count is outside the supported range")
        if document.xref_length() > _OBJECT_LIMIT:
            raise ValueError("PDF exceeds the object limit")
    except BaseException:
        document.close()
        raise
    return document


def _rectangles(
    regions: Iterable[Region], page_count: int
) -> dict[int, list[pymupdf.Rect]]:
    result: dict[int, list[pymupdf.Rect]] = {}
    for region in regions:
        if (
            not isinstance(region, Region)
            or type(region.page) is not int
            or not 0 <= region.page < page_count
        ):
            raise ValueError("PDF region refers to an invalid page")
        values = (region.left, region.top, region.right, region.bottom)
        if any(
            type(value) not in (int, float) or not isfinite(value) for value in values
        ):
            raise ValueError("PDF region coordinates must be finite")
        box = pymupdf.Rect(values)
        if not box.is_valid or box.is_empty:
            raise ValueError("PDF region must have positive width and height")
        result.setdefault(region.page, []).append(box)
    if not result:
        raise ValueError("Supply at least one PDF redaction region")
    return result


def _box(glyphs: list[dict]) -> pymupdf.Rect:
    bounds = pymupdf.Rect(glyphs[0]["bbox"])
    for glyph in glyphs[1:]:
        bounds |= pymupdf.Rect(glyph["bbox"])
    if not bounds.is_valid or bounds.is_empty:
        raise ValueError("Unsupported PDF text geometry")
    return bounds


def _plan(
    page: pymupdf.Page,
    edit: EditText | None,
    *,
    raster: bool,
    remaining: int,
    require_text: bool,
) -> tuple[list[_Replacement], int]:
    lines = page.get_text("rawdict", clip=pymupdf.INFINITE_RECT(), flags=_TEXT_FLAGS)[
        "blocks"
    ]
    replacements = []
    count = 0
    visible_text = False
    for block in lines:
        for line in block.get("lines", ()):
            spans = line["spans"]
            glyphs = [glyph for span in spans for glyph in span["chars"]]
            text = "".join(glyph["c"] for glyph in glyphs)
            count += len(text)
            if count > remaining:
                raise ValueError("Extracted PDF exceeds the text limit")
            visible_text |= bool(text.strip())
            edits = edit(text, False) if edit is not None and text else ()
            if not text.strip() or (raster and not edits):
                continue
            if line["wmode"] != 0 or tuple(line["dir"]) != (1.0, 0.0):
                raise ValueError("Use explicit redaction regions for rotated PDF text")
            size = spans[0]["size"]
            if raster:
                positions = [glyph for glyph in glyphs for _ in glyph["c"]]
                # Advance boxes can miss italic ink and overshooting glyphs.
                margin = max(span["size"] for span in spans) * _OCR_MARGIN_EM
                replacements.extend(
                    _Replacement(
                        _box(positions[start:stop]),
                        pymupdf.Point(positions[start]["origin"]),
                        size,
                        replacement,
                        margin,
                    )
                    for start, stop, replacement in edits
                )
            else:
                replacements.append(
                    _Replacement(
                        _box(glyphs),
                        pymupdf.Point(glyphs[0]["origin"]),
                        size,
                        apply_edits(text, edits) if edits else text,
                    )
                )
    if require_text and not visible_text:
        raise ValueError(
            "PDF page has no extractable text. Supply regions to pdf.redact."
        )
    return replacements, count


def _font(font_path: _FontPath) -> pymupdf.Font:
    if font_path is None:
        return pymupdf.Font("helv")
    with Path(font_path).open("rb") as source:
        data = source.read(_FILE_LIMIT + 1)
    if len(data) > _FILE_LIMIT:
        raise ValueError("TrueType font exceeds the 16 MiB limit")
    return pymupdf.Font(fontbuffer=data)


def _insert(
    page: pymupdf.Page,
    replacements: list[_Replacement],
    font: pymupdf.Font,
    *,
    default_font: bool,
) -> None:
    if not replacements:
        return
    bounds = page.rect
    fontname = "VeilkitText"
    page.insert_font(fontname=fontname, fontbuffer=font.buffer)
    shape = page.new_shape()
    for item in replacements:
        if any(ord(char) > 0xFFFF for char in item.text):
            raise ValueError("PDF output supports Unicode characters in the BMP")
        if default_font:
            try:
                item.text.encode("cp1252")
            except UnicodeEncodeError:
                raise ValueError(
                    "Supply a TrueType font covering the PDF text"
                ) from None
        elif any(not font.has_glyph(ord(char)) for char in item.text):
            raise ValueError("The TrueType font does not cover all PDF text")
        if not item.text:
            continue
        point = item.origin
        width = min(item.box.x1, bounds.x1 - 0.25) - point.x
        advance = font.text_length(item.text, fontsize=item.size)
        if not bounds.contains(point) or width <= 0 or advance <= 0 or item.size <= 0:
            raise ValueError("Replacement text does not fit the PDF page")
        scale = min(1, width / advance)
        # Extractors may collapse repeated glyphs in narrow tokens.
        aspect = max(0.65, scale)
        written = shape.insert_text(
            point,
            item.text,
            fontname=fontname,
            fontsize=item.size * scale / aspect,
            morph=(point, pymupdf.Matrix(aspect, 1)) if aspect < 1 else None,
        )
        if written != 1:
            raise ValueError("Could not insert replacement PDF text")
    shape.commit()


def _rasterize(
    page: pymupdf.Page, output: pymupdf.Document, boxes: list[pymupdf.Rect]
) -> pymupdf.Page:
    page.set_rotation(0)
    rect = page.rect
    for box in boxes:
        if not rect.intersects(box):
            raise ValueError("Redaction rectangle is outside the PDF page")
    matrix = pymupdf.Matrix(_RASTER_SCALE, _RASTER_SCALE)
    pixels = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, annots=False)
    for box in boxes:
        # Cover anti-aliased edge pixels.
        bounds = (box * matrix).irect
        bounds.x0 -= 2
        bounds.y0 -= 2
        bounds.x1 += 2
        bounds.y1 += 2
        pixels.set_rect(bounds & pixels.irect, (255, 255, 255))
    result = output.new_page(width=rect.width, height=rect.height)
    result.insert_image(result.rect, pixmap=pixels)
    return result


def _save(output: pymupdf.Document, expected_tokens: list[Counter[str]]) -> bytes:
    output.scrub(clean_pages=False, redactions=False)
    for xref in range(1, output.xref_length()):
        if output.xref_get_key(xref, "AF")[0] != "null":
            output.xref_set_key(xref, "AF", "null")
    data = output.tobytes(garbage=4, deflate=True)
    if len(data) > _FILE_LIMIT:
        raise ValueError("Rewritten PDF exceeds the 16 MiB limit")
    with _open(data) as checked:
        if checked.embfile_names():
            raise ValueError("Rewritten PDF contains an embedded file")
        for index, expected in enumerate(expected_tokens):
            if expected and expected - Counter(
                _TOKEN.findall(checked[index].get_text())
            ):
                raise ValueError("Replacement token does not fit the PDF page")
        for xref in range(1, checked.xref_length()):
            for name in _NAME.findall(checked.xref_object(xref)):
                decoded = _NAME_ESCAPE.sub(lambda m: chr(int(m[1], 16)), name)
                if decoded in _ATTACHMENT_NAMES:
                    raise ValueError(
                        "Rewritten PDF has an unsupported attachment reference"
                    )
    return data


def _rewrite(
    data: bytes,
    edit: EditText | None,
    *,
    font_path: _FontPath = None,
    regions: Iterable[Region] | None = None,
    masking: bool = False,
    trust_scan_text_layer: bool = False,
) -> bytes:
    with _open(data) as source, pymupdf.open() as output:
        explicit = (
            _rectangles(regions, source.page_count) if regions is not None else {}
        )
        font = _font(font_path)
        remaining = _TEXT_LIMIT
        total_pixels = 0
        expected_tokens: list[Counter[str]] = []
        source.xref_set_key(source.pdf_catalog(), "AF", "null")
        for page in source:
            rotation = page.rotation
            if len(page.read_contents()) > _CONTENT_LIMIT:
                raise ValueError("Decoded PDF page exceeds the content limit")
            image_resources = page.get_images(full=True)
            if any(image[2] * image[3] > _IMAGE_PIXELS for image in image_resources):
                raise ValueError("PDF raster workload exceeds the pixel limit")
            images = page.get_image_info()
            boxes = explicit.get(page.number, [])
            raster = bool(images or image_resources or boxes)
            replacements, count = _plan(
                page, edit, raster=raster, remaining=remaining, require_text=masking
            )
            remaining -= count
            if (
                masking
                and (images or image_resources)
                and (
                    not trust_scan_text_layer
                    or not images
                    or any(
                        not any(
                            item.box.intersects(image["bbox"]) for item in replacements
                        )
                        for image in images
                    )
                )
            ):
                raise ValueError(
                    "Unverified PDF image region. Supply regions to pdf.redact."
                )
            if raster:
                size = ceil(page.rect.width * _RASTER_SCALE) * ceil(
                    page.rect.height * _RASTER_SCALE
                )
                total_pixels += size
                if (
                    size <= 0
                    or size > _PAGE_PIXELS
                    or total_pixels > _DOCUMENT_PIXELS
                    or any(
                        image["width"] * image["height"] > _IMAGE_PIXELS
                        for image in images
                    )
                ):
                    raise ValueError("PDF raster workload exceeds the pixel limit")
                raster_boxes = [
                    item.box
                    + (
                        -item.pixel_margin,
                        -item.pixel_margin,
                        item.pixel_margin,
                        item.pixel_margin,
                    )
                    for item in replacements
                ]
                target = _rasterize(page, output, [*boxes, *raster_boxes])
            else:
                # Rebuild from glyphs to exclude source streams, resources and markup.
                rect = page.rect * page.derotation_matrix
                target = output.new_page(width=rect.width, height=rect.height)
            _insert(target, replacements, font, default_font=font_path is None)
            if masking:
                expected_tokens.append(
                    Counter(
                        token
                        for item in replacements
                        for token in _TOKEN.findall(item.text)
                    )
                )
            target.set_rotation(rotation)
        return _save(output, expected_tokens)


def pseudonymize(
    data: bytes,
    store: KeysetStore,
    *,
    font_path: _FontPath = None,
    trust_scan_text_layer: bool = False,
    engine: Literal["pymupdf", "oxide"] = "pymupdf",
) -> PseudonymizedFile:
    """Replace detected text, including pixels under a verified OCR layer."""
    if engine == "oxide":
        from . import _pdf_oxide

        if font_path is not None or trust_scan_text_layer:
            raise ValueError("PDF Oxide is limited to standard-font digital PDFs")
        return pseudonymize_file(store, partial(_pdf_oxide.rewrite, data, masking=True))
    if engine != "pymupdf":
        raise ValueError("PDF engine must be pymupdf or oxide")
    return pseudonymize_file(
        store,
        partial(
            _rewrite,
            data,
            font_path=font_path,
            masking=True,
            trust_scan_text_layer=trust_scan_text_layer is True,
        ),
    )


def restore(
    data: bytes,
    keyset_id: str,
    store: KeysetStore,
    *,
    font_path: _FontPath = None,
    engine: Literal["pymupdf", "oxide"] = "pymupdf",
) -> bytes:
    """Restore known tokens as text. Redacted source pixels stay removed."""
    if engine == "oxide":
        from . import _pdf_oxide

        if font_path is not None:
            raise ValueError("PDF Oxide is limited to standard-font digital PDFs")
        return restore_file(
            keyset_id, store, partial(_pdf_oxide.rewrite, data, masking=False)
        )
    if engine != "pymupdf":
        raise ValueError("PDF engine must be pymupdf or oxide")
    return restore_file(keyset_id, store, partial(_rewrite, data, font_path=font_path))


def redact(data: bytes, regions: Iterable[Region]) -> bytes:
    """Permanently remove content inside confirmed PDF page regions."""
    return _rewrite(data, None, regions=regions)
