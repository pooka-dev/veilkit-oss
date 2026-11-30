"""Measure OCR mask coverage on the synthetic image-only PDF corpus."""

import argparse
import json
from hashlib import sha256
from io import BytesIO
from math import ceil, floor
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw
from pypdf import PdfReader
from review_pdf_corpus import _SCANS, _digital, _ink, _render, _scan
from veilkit import ocr
from veilkit.documents import pdf

_NONZERO = [0] + [255] * 255


def _count(mask):
    return mask.histogram()[255]


def _compare_page(original, visible, output, sensitive, coverage):
    public = _ink(ImageChops.invert(visible)).point(_NONZERO)
    changed = _ink(ImageChops.difference(original, output)).point(_NONZERO)
    black_output = ImageChops.invert(_ink(output).point(_NONZERO))
    covered = ImageChops.multiply(coverage, black_output)
    return {
        "sensitive_pixels": _count(sensitive),
        "remaining_sensitive_pixels": _count(
            ImageChops.multiply(sensitive, ImageChops.invert(covered))
        ),
        "changed_public_pixels": _count(ImageChops.multiply(public, changed)),
    }


def _pixel_bounds(
    region: pdf.Region, size: tuple[float, float], pixels: tuple[int, int]
) -> tuple[int, int, int, int]:
    width, height = size
    pixel_width, pixel_height = pixels
    return (
        floor(region.left * pixel_width / width),
        floor(region.top * pixel_height / height),
        min(pixel_width, ceil(region.right * pixel_width / width)),
        min(pixel_height, ceil(region.bottom * pixel_height / height)),
    )


def _review(corpus: Path, recognizer: ocr.Tesseract, padding: int) -> list[dict]:
    manifest = json.loads((corpus / "results.json").read_text())
    results = []
    for row in manifest:
        if row["group"] != "no-text":
            continue
        filename = row["file"]
        source = (corpus / "samples" / "no-text" / filename).read_bytes()
        if sha256(source).hexdigest() != row["source_sha256"]:
            raise ValueError(f"Corpus source digest mismatch for {filename}")
        number, variant = filename[:-4].split("-", 1)
        scratch, _ = _digital(int(number), private=False)
        style = next(name for name in _SCANS if variant.endswith("-" + name))
        originals = _render(source)
        visible = [image for _, image in _render(_scan(_render(scratch), style))]
        matches = pdf.preview_ocr(source, recognizer=recognizer, padding=padding)
        if matches:
            redacted = pdf.redact(source, regions=[match.region for match in matches])
            outputs = [
                page.images[0].image.convert("RGB")
                for page in PdfReader(BytesIO(redacted)).pages
            ]
        else:
            outputs = [image for _, image in originals]
        pages = []
        off_target = 0
        for index, ((size, original), clean, output) in enumerate(
            zip(originals, visible, outputs, strict=True)
        ):
            sensitive = _ink(ImageChops.difference(original, clean)).point(_NONZERO)
            with Image.new("L", sensitive.size) as coverage:
                paint = ImageDraw.Draw(coverage)
                for match in matches:
                    if match.region.page != index:
                        continue
                    bounds = _pixel_bounds(match.region, size, sensitive.size)
                    off_target += sensitive.crop(bounds).getbbox() is None
                    left, top, right, bottom = bounds
                    paint.rectangle((left, top, right - 1, bottom - 1), fill=255)
                pages.append(
                    _compare_page(original, clean, output, sensitive, coverage)
                )
        if sum(page["sensitive_pixels"] for page in pages) != row["covered_ink_pixels"]:
            raise ValueError(f"Corpus oracle mismatch for {filename}")
        results.append(
            {
                "file": filename,
                "pages": pages,
                "candidates_without_sensitive_overlap": off_target,
                "candidates": [
                    {
                        "kind": m.kind,
                        "page": m.region.page,
                        "bounds": [
                            m.region.left,
                            m.region.top,
                            m.region.right,
                            m.region.bottom,
                        ],
                        "confidence": m.confidence,
                    }
                    for m in matches
                ],
            }
        )
    return results


def _summary(results: list[dict]) -> dict[str, int]:
    pages = [page for file in results for page in file["pages"]]
    return {
        "documents": len(results),
        "pages": len(pages),
        "documents_without_candidates": sum(not file["candidates"] for file in results),
        "documents_fully_covered": sum(
            not any(page["remaining_sensitive_pixels"] for page in file["pages"])
            for file in results
        ),
        "fully_covered_pages": sum(
            not page["remaining_sensitive_pixels"] for page in pages
        ),
        "partially_covered_pages": sum(
            0 < page["remaining_sensitive_pixels"] < page["sensitive_pixels"]
            for page in pages
        ),
        "uncovered_pages": sum(
            page["remaining_sensitive_pixels"] == page["sensitive_pixels"]
            for page in pages
        ),
        "pages_with_changed_public_ink": sum(
            bool(page["changed_public_pixels"]) for page in pages
        ),
        "candidates_without_sensitive_overlap": sum(
            file["candidates_without_sensitive_overlap"] for file in results
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--languages", default="eng")
    parser.add_argument("--psm", type=int, default=3)
    parser.add_argument("--padding", type=int, default=4)
    args = parser.parse_args()
    engine = ocr.Tesseract(languages=args.languages, page_segmentation=args.psm)
    results = _review(args.corpus, engine, args.padding)
    summary = _summary(results)
    args.output.write_text(
        json.dumps(
            {
                "languages": args.languages,
                "psm": args.psm,
                "padding": args.padding,
                "summary": summary,
                "results": results,
            },
            indent=2,
        )
        + "\n"
    )
    print(json.dumps(summary, indent=2))
