"""Generate and review 100 reproducible synthetic PDFs."""

import argparse
import json
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageFilter
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
from veilkit import KeysetNotFoundError, SQLiteKeysetStore
from veilkit.documents import pdf

_LAYOUTS = (
    "simple",
    "multipage",
    "columns",
    "split-font",
    "landscape",
    "rotation",
    "crop-offset",
    "korean",
    "form-object",
    "slanted",
)
_SCANS = ("clean", "grayscale", "soft-focus", "tilted", "half-resolution")
_KOREAN_FONT = "HYSMyeongJo-Medium"
_HEADER = "Synthetic account review"
_SCALE = 2
_NONZERO = [0] + [255] * 255


def _digital(index: int, *, private: bool) -> tuple[bytes, tuple[str, ...]]:
    layout = _LAYOUTS[(index - 1) % len(_LAYOUTS)]
    test_values = (
        f"person.{index:03d}@example.org",
        f"010-0000-{index:04d}",
        f"192.0.2.{index}",
        f"2001:db8::{index}",
        "4111 1111 1111 1111",
    )
    values = [test_values[(index - 1) // len(_LAYOUTS)]]
    if layout in ("columns", "multipage"):
        values.append(f"reply.{index:03d}@example.net")
    width, height = (520, 260) if layout == "landscape" else (440, 320)
    stream = BytesIO()
    canvas = Canvas(stream, pagesize=(width, height), invariant=1)
    canvas.setTitle(f"Synthetic review {index:03d}")
    if private:
        canvas.setAuthor("metadata@example.org")

    def draw_value(value, x, y):
        if not private:
            return
        canvas.setFont("Helvetica", 12)
        if layout == "split-font":
            line = canvas.beginText(x, y)
            line.textOut(value[:6])
            line.setFont("Helvetica-Bold", 12)
            line.textOut(value[6:])
            canvas.drawText(line)
        else:
            canvas.drawString(x, y, value)

    for page_index in range(2 if layout == "multipage" else 1):
        canvas.setFillColor(HexColor("#274660"))
        canvas.setFont("Helvetica-Bold", 15)
        canvas.drawString(48, height - 66, _HEADER)
        canvas.setFont("Helvetica", 10)
        canvas.drawString(
            48, height - 85, f"Fixture {index:03d}   /   Page {page_index + 1}"
        )
        canvas.drawString(48, height - 143, "Contact")
        if layout == "korean":
            pdfmetrics.registerFont(UnicodeCIDFont(_KOREAN_FONT))
            canvas.setFont(_KOREAN_FONT, 13)
            canvas.drawString(124, height - 143, "합성 문서 연락처")
        canvas.setFillColor(HexColor("#172636"))
        if layout == "form-object":
            canvas.beginForm("contact", 0, 0, 260, 28)
            draw_value(values[page_index], 1, 8)
            canvas.endForm()
            canvas.saveState()
            canvas.translate(48, height - 176)
            canvas.doForm("contact")
            canvas.restoreState()
        elif layout == "slanted":
            canvas.saveState()
            canvas.translate(48, height - 186)
            canvas.rotate(12)
            draw_value(values[page_index], 0, 0)
            canvas.restoreState()
        else:
            draw_value(values[page_index], 48, height - 169)
        if layout == "columns":
            draw_value(values[1], width / 2 + 18, height - 190)
        canvas.setFont("Helvetica", 10)
        canvas.drawString(48, 55, "Public status: sample verified")
        if private:
            canvas.linkURL("https://metadata.example.org/private", (48, 48, 85, 67))
        canvas.showPage()
    canvas.save()
    if layout not in ("rotation", "crop-offset"):
        return stream.getvalue(), tuple(values)

    writer = PdfWriter(clone_from=BytesIO(stream.getvalue()))
    if layout == "rotation":
        writer.pages[0].rotate((90, 180, 270)[(index // 10) % 3])
    else:
        writer.pages[0].cropbox.lower_left = (17, 25)
        writer.pages[0].cropbox.upper_right = (width - 11, height - 19)
    rotated = BytesIO()
    writer.write(rotated)
    return rotated.getvalue(), tuple(values)


def _render(data: bytes) -> list[tuple[tuple[float, float], Image.Image]]:
    items = []
    with pdfium.PdfDocument(data) as document:
        for index in range(len(document)):
            with (
                closing(document[index]) as page,
                closing(page.render(scale=_SCALE, draw_annots=False)) as bitmap,
            ):
                items.append((page.get_size(), bitmap.to_pil().convert("RGB")))
    return items


def _scan_style(image: Image.Image, style: str) -> Image.Image:
    if style == "grayscale":
        return image.convert("L").convert("RGB")
    if style == "soft-focus":
        return image.filter(ImageFilter.GaussianBlur(0.8))
    if style == "tilted":
        return image.rotate(1.5, resample=Image.Resampling.BICUBIC, fillcolor="white")
    if style == "half-resolution":
        size = (image.width // 2, image.height // 2)
        return image.resize(size, Image.Resampling.LANCZOS).resize(
            image.size, Image.Resampling.BICUBIC
        )
    return image


def _scan(pages, style):
    stream = BytesIO()
    canvas = Canvas(stream, invariant=1)
    for (width, height), image in pages:
        canvas.setPageSize((width, height))
        canvas.drawImage(ImageReader(_scan_style(image, style)), 0, 0, width, height)
        canvas.showPage()
    canvas.save()
    return stream.getvalue()


def _ink(image):
    red, green, blue = image.split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


def _inspect_output(source_pages, safe_pages, data, file: Path) -> int:
    reader = PdfReader(BytesIO(data))
    if len(reader.pages) != len(source_pages) or reader.attachments:
        raise AssertionError(
            f"{file.name} changed the page count or kept an attachment"
        )
    secret_pixels = 0
    for (_, original), (_, safe), page in zip(
        source_pages, safe_pages, reader.pages, strict=True
    ):
        if page.extract_text().strip() or "/Annots" in page or len(page.images) != 1:
            raise AssertionError(f"{file.name} retained non-raster page content")
        masked = page.images[0].image.convert("RGB")
        if masked.size != original.size:
            raise AssertionError(f"{file.name} changed the page dimensions")
        difference = _ink(ImageChops.difference(original, safe))
        changed = difference.point(_NONZERO)
        if not changed.getbbox():
            raise AssertionError(f"{file.name} does not contain visible synthetic text")
        if ImageChops.multiply(changed, _ink(masked)).getbbox():
            raise AssertionError(f"{file.name} retained sensitive ink")
        changed_by_mask = ImageChops.difference(original, masked)
        public_ink = _ink(ImageChops.invert(safe)).point(_NONZERO)
        if ImageChops.multiply(
            public_ink, _ink(changed_by_mask).point(_NONZERO)
        ).getbbox():
            raise AssertionError(f"{file.name} changed public ink")
        masked_bounds = changed_by_mask.getbbox()
        if masked_bounds is None:
            raise AssertionError(f"{file.name} was unchanged")
        left, top, right, bottom = changed.getbbox()
        x0, y0, x1, y1 = masked_bounds
        if x0 < left - 6 or y0 < top - 6 or x1 > right + 6 or y1 > bottom + 6:
            raise AssertionError(
                f"{file.name} changed pixels outside the expected region"
            )
        secret_pixels += changed.histogram()[255]
    if "metadata@example.org" in str(reader.metadata):
        raise AssertionError(f"{file.name} retained source metadata")
    return secret_pixels


def _verify(source, original, safe, target, values, store, *, regions=None):
    started = perf_counter()
    result = pdf.veil(source, store, regions=regions)
    milliseconds = round((perf_counter() - started) * 1000, 2)
    if pdf.unveil(result.data, result.keyset_id, store) != source:
        raise AssertionError(f"{target.name} did not restore byte for byte")
    for secret in values:
        if secret.encode() in result.data:
            raise AssertionError(f"{target.name} retained an original byte string")
    pixels = _inspect_output(original, safe, result.data, target)
    target.write_bytes(result.data)
    return {
        "milliseconds": milliseconds,
        "covered_ink_pixels": pixels,
        "source_sha256": sha256(source).hexdigest(),
        "masked_sha256": sha256(result.data).hexdigest(),
    }


def _run(destination: Path) -> None:
    source_dir = destination / "samples"
    masked_dir = destination / "masked"
    for group in ("text", "no-text"):
        (source_dir / group).mkdir(parents=True, exist_ok=True)
        (masked_dir / group).mkdir(parents=True, exist_ok=True)

    entries = []
    with TemporaryDirectory() as temporary:
        store = SQLiteKeysetStore(Path(temporary) / "review.sqlite3", key=b"\x17" * 32)
        for index in range(1, 51):
            layout = _LAYOUTS[(index - 1) % len(_LAYOUTS)]
            source, values = _digital(index, private=True)
            safe, _ = _digital(index, private=False)
            source_pages, safe_pages = _render(source), _render(safe)
            if pdf.page_kinds(source) != ("text",) * len(source_pages):
                raise AssertionError(f"Fixture {index} was misclassified as no-text")
            reader = PdfReader(BytesIO(source))
            extracted = "".join(page.extract_text() for page in reader.pages)
            for value in values:
                if value not in extracted:
                    raise AssertionError(
                        f"Fixture {index} does not extract its expected text"
                    )
            filename = f"{index:03d}-{layout}.pdf"
            (source_dir / "text" / filename).write_bytes(source)
            digital = _verify(
                source,
                source_pages,
                safe_pages,
                masked_dir / "text" / filename,
                values,
                store,
            )
            entries.append(
                {
                    "group": "text",
                    "file": filename,
                    "pages": len(source_pages),
                    **digital,
                }
            )

            style = _SCANS[((index - 1) // len(_LAYOUTS) + index - 1) % len(_SCANS)]
            scan = _scan(source_pages, style)
            scanned_pages = _render(scan)
            clean_scanned_pages = _render(_scan(safe_pages, style))
            if pdf.page_kinds(scan) != ("no-text",) * len(scanned_pages):
                raise AssertionError(f"Fixture {index} was misclassified as text")
            try:
                pdf.redact(scan)
            except ValueError as error:
                if "Supply explicit regions" not in str(error):
                    raise
            else:
                raise AssertionError(
                    f"Fixture {index} accepted automatic scan redaction"
                )
            regions = []
            for page, ((_, original), (_, clean)) in enumerate(
                zip(scanned_pages, clean_scanned_pages, strict=True)
            ):
                bounds = ImageChops.difference(original, clean).getbbox()
                if bounds is None:
                    raise AssertionError(
                        f"Scan fixture {index} has no visible synthetic text"
                    )
                regions.append(pdf.Region(page, *(value / _SCALE for value in bounds)))
            filename = f"{index:03d}-{layout}-{style}.pdf"
            (source_dir / "no-text" / filename).write_bytes(scan)
            scanned = _verify(
                scan,
                scanned_pages,
                clean_scanned_pages,
                masked_dir / "no-text" / filename,
                values,
                store,
                regions=regions,
            )
            entries.append(
                {
                    "group": "no-text",
                    "file": filename,
                    "pages": len(scanned_pages),
                    "regions": [
                        [r.page, r.left, r.top, r.right, r.bottom] for r in regions
                    ],
                    **scanned,
                }
            )

        masked = (masked_dir / "text" / "001-simple.pdf").read_bytes()
        try:
            pdf.unveil(masked, "0" * 32, store)
        except KeysetNotFoundError:
            pass
        else:
            raise AssertionError("A mismatched PDF keyset was accepted")
    (destination / "results.json").write_text(json.dumps(entries, indent=2) + "\n")
    print(
        f"Reviewed {len(entries)} PDFs and {sum(entry['pages'] for entry in entries)} pages"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    _run(args.directory)
