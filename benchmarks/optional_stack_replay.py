"""Measure selected optional backends through their public Veilkit APIs."""

import argparse
import csv as std_csv
from collections.abc import Callable
from functools import partial
from importlib.metadata import version
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from veilkit import (
    DictionaryMatcher,
    SQLiteKeysetStore,
    csv,
    detect_pii,
    docx,
    image,
    markdown,
    pdf,
)

from .run import _dump_report, _environment, _rss_bytes, nearest_rank
from .workloads import _token

_EMAIL = "test@example.invalid"
_KEY = bytes(range(32))


def _csv_case():
    rows = [
        ("name", "email", "count"),
        *((f"public {i}", _EMAIL, str(i)) for i in range(20_000)),
    ]
    source = StringIO()
    std_csv.writer(source).writerows(rows)

    def values(data):
        return [tuple(row) for row in std_csv.reader(StringIO(data.decode()))]

    def verify(result, restored):
        token = _token(result.keyset_id, 1)
        protected_rows = [
            rows[0],
            *((label, token, number) for label, _, number in rows[1:]),
        ]
        return values(result.data) == protected_rows and values(restored) == rows

    return (
        source.getvalue().encode(),
        partial(csv.pseudonymize, columns=(2, 2)),
        csv.restore,
        verify,
    )


def _markdown_case():
    source = ("## Public heading\n\nReply to " + _EMAIL + ".\n\n").encode() * 500

    def verify(result, restored):
        return (
            result.data
            == source.replace(
                _EMAIL.encode(), f"veilkit-{result.keyset_id}-1-token".encode()
            )
            and restored == source
        )

    return source, markdown.pseudonymize, markdown.restore, verify


def _docx_case(engine):
    from docx import Document

    doc = Document()
    expected = [f"Public {i} {_EMAIL}." for i in range(200)]
    for index in range(len(expected)):
        line = doc.add_paragraph(f"Public {index} ")
        line.add_run("test@").bold = True
        line.add_run("example.invalid.")
    buffer = BytesIO()
    doc.save(buffer)

    def values(data):
        return [paragraph.text for paragraph in Document(BytesIO(data)).paragraphs]

    def verify(result, restored):
        token = _token(result.keyset_id, 1)
        return (
            values(result.data) == [line.replace(_EMAIL, token) for line in expected]
            and values(restored) == expected
        )

    return (
        buffer.getvalue(),
        partial(docx.pseudonymize, engine=engine),
        partial(docx.restore, engine=engine),
        verify,
    )


def _pdf_case(engine):
    import pikepdf
    import pymupdf
    from reportlab.pdfgen.canvas import Canvas

    buffer = BytesIO()
    renderer = Canvas(buffer, invariant=True, pageCompression=0)
    expected = []
    for index in range(24):
        text = f"Public {index} contact-{index}@example.invalid"
        expected.append(text)
        renderer.drawString(70, 740, text)
        renderer.setFillColorRGB(0, 0, 1)
        renderer.rect(30, 30, 30, 30, stroke=0, fill=1)
        renderer.setFillColorRGB(0, 0, 0)
        renderer.showPage()
    renderer.save()
    source = BytesIO()
    with pikepdf.open(buffer) as document:
        document.attachments["private.txt"] = b"sidecar@example.invalid"
        document.Root.AF = pikepdf.Array([document.attachments["private.txt"].obj])
        document.save(source)

    def values(data):
        with pymupdf.open(stream=data) as observed:
            return [
                page.get_text().strip() for page in observed
            ], observed.embfile_names()

    def verify(result, restored):
        masked = [
            f"Public {index} {_token(result.keyset_id, index + 1)}"
            for index in range(len(expected))
        ]
        return values(result.data) == (masked, []) and values(restored) == (
            expected,
            [],
        )

    return (
        source.getvalue(),
        partial(pdf.pseudonymize, engine=engine),
        partial(pdf.restore, engine=engine),
        verify,
    )


def _image_operations():
    from PIL import Image

    size = (1920, 1080)
    gradient = Image.linear_gradient("L").resize(size).convert("RGB")
    exif = gradient.getexif()
    exif[274] = 6
    source = BytesIO()
    gradient.save(source, format="PNG", exif=exif)
    pixels = source.getvalue()
    boxes = [image.Region(40, 300, 620, 680)]
    expected = image.redact(pixels, boxes)

    def oracle(output):
        with (
            Image.open(BytesIO(output)) as observed,
            Image.open(BytesIO(expected)) as reference,
        ):
            return (
                observed.size == reference.size
                and observed.tobytes() == reference.tobytes()
                and not observed.info
            )

    return [
        (
            f"png-{engine}",
            partial(image.redact, pixels, boxes, pixel_engine=engine),
            oracle,
        )
        for engine in ("pillow", "rust")
    ]


def _dictionary_operation():
    terms = [f"code{index:05}" for index in range(10_000)]
    payload = " / ".join([*terms[:1000], _EMAIL])
    dictionary = DictionaryMatcher(terms)
    return (
        "rules-and-dictionary",
        partial(detect_pii, payload, dictionary=dictionary),
        lambda matches: (
            [payload[item.start : item.end] for item in matches]
            == [*terms[:1000], _EMAIL]
        ),
    )


def _measure(
    call: Callable[[], object],
    verify: Callable[[object], bool],
    warmups: int,
    samples: int,
):
    times = []
    for index in range(warmups + samples):
        start = perf_counter_ns()
        output = call()
        elapsed = perf_counter_ns() - start
        if not verify(output):
            raise ValueError("Public engine output diverged from the synthetic oracle")
        if index >= warmups:
            times.append(elapsed)
    return {"samples_ns": times, "p95_ns": nearest_rank(times, 95), "verified": samples}


def _roundtrip(prepare, warmups: int, samples: int):
    data, mask, restore, oracle = prepare()
    with TemporaryDirectory(prefix="veilkit-optional-") as directory:
        path = Path(directory) / "keys.sqlite3"
        store = SQLiteKeysetStore(path, key=_KEY)

        def operation():
            result = mask(data, store)
            return result, restore(
                result.data, result.keyset_id, SQLiteKeysetStore(path, key=_KEY)
            )

        return _measure(operation, lambda outputs: oracle(*outputs), warmups, samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.samples <= 0 or args.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups")
    report = {
        "environment": _environment(),
        "dependencies": {
            name: version(name)
            for name in (
                "veilkit-native-formats",
                "office-oxide",
                "pdf-oxide",
                "pikepdf",
                "pyahocorasick",
            )
        },
        "samples": args.samples,
        "warmups": args.warmups,
        "cases": {},
    }
    for name, prepare in (
        ("csv-20k", _csv_case),
        ("markdown-500", _markdown_case),
        ("docx-200-python-docx", partial(_docx_case, "python-docx")),
        ("docx-200-office-oxide", partial(_docx_case, "office-oxide")),
        ("pdf-24-pymupdf", partial(_pdf_case, "pymupdf")),
        ("pdf-24-oxide", partial(_pdf_case, "oxide")),
    ):
        report["cases"][name] = _roundtrip(prepare, args.warmups, args.samples)
    for name, operation, verify in [*_image_operations(), _dictionary_operation()]:
        report["cases"][name] = _measure(operation, verify, args.warmups, args.samples)
    report["process_peak_rss_bytes"] = _rss_bytes()
    _dump_report(report, args.out)


if __name__ == "__main__":
    main()
