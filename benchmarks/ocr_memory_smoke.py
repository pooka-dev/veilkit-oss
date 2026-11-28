"""Verify a boundary-size image and thin inputs inside the CPU-only OCR envelope."""

import argparse
import json
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from veilkit import image

from .memory_budget import _require_envelope

_CGROUP = Path("/sys/fs/cgroup")


def _png(source: Image.Image) -> bytes:
    stream = BytesIO()
    source.save(stream, "PNG")
    return stream.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    args = parser.parse_args()
    _require_envelope()
    size = (4_000, 5_000)
    text = "roi@example.org"
    position = (130, 2_000)
    with Image.new("RGB", size, "white") as source:
        font = ImageFont.truetype(args.font, 245)
        draw = ImageDraw.Draw(source)
        draw.text(position, text, fill="black", font=font)
        target = draw.textbbox(position, text, font=font)
        draw.rectangle((160, 180, 240, 260), fill="blue")
        source_bytes = _png(source)
    protected = image.redact(
        source_bytes, model_dir=args.model_dir, timeout=90, padding=6
    )
    with Image.open(BytesIO(protected)) as masked:
        if (
            masked.size != size
            or masked.getpixel((200, 200)) != (0, 0, 255)
            or masked.crop(target).getextrema() != ((0, 0), (0, 0), (0, 0))
        ):
            raise ValueError("The boundary-size mask differs from the pixel oracle")
    for dimensions in ((1, 2_000), (2_000, 1)):
        with Image.new("RGB", dimensions, "white") as source:
            if image.detect_regions(_png(source), model_dir=args.model_dir):
                raise ValueError("Unexpected region in a thin blank image")
    metrics = (
        "memory.peak",
        "memory.max",
        "memory.swap.max",
        "memory.events",
        "cpu.max",
    )
    result = {
        "verified": True,
        "image_pixels": size[0] * size[1],
        "thin_images": [[1, 2_000], [2_000, 1]],
        **{name: (_CGROUP / name).read_text().strip() for name in metrics},
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
