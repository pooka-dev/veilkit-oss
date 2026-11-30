"""Measure local document masking on deterministic repeated names."""

import argparse
import statistics
import time
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from openpyxl import Workbook
from veilkit import PiiMatch, SQLiteKeysetStore, docx, xlsx


def detector(text):
    if text.startswith("담당자 "):
        return [PiiMatch(4, len(text), "PER")]
    return []


def source(kind, count):
    document = Document() if kind == "docx" else Workbook(write_only=True)
    append = document.add_paragraph if kind == "docx" else document.create_sheet().append
    for i in range(count):
        name = "정" + chr(0xAC00 + i // 100) + chr(0xAC00 + i % 100)
        for prefix in ("담당자 ", "결재 "):
            text = prefix + name
            append(text if kind == "docx" else [text])
    result = BytesIO()
    document.save(result)
    return result.getvalue()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        store = SQLiteKeysetStore(Path(directory) / "bench", plaintext=True)
        for kind, adapter, count, options in (
            ("docx", docx, 3000, {}),
            ("xlsx", xlsx, 10000, {"header_rows": 0}),
        ):
            data = source(kind, count)
            samples = []
            for _ in range(args.runs):
                start = time.perf_counter()
                adapter.veil(data, store, detector=detector, **options)
                samples.append(time.perf_counter() - start)
            print(
                kind,
                count * 2,
                "median",
                round(statistics.median(samples), 3),
                "seconds",
                [round(n, 3) for n in samples],
                flush=True,
            )


if __name__ == "__main__":
    main()
