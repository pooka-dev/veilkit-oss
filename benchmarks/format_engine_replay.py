"""Measure the public workbook and PDF paths with encrypted keysets."""

import argparse
import re
from datetime import UTC, datetime
from functools import partial
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from zipfile import ZipFile

import pymupdf
import xlsxwriter
from defusedxml.ElementTree import fromstring
from openpyxl import load_workbook
from veilkit import SQLiteKeysetStore, pdf, xlsx

from .run import VerificationError, _dump_report, _environment, nearest_rank
from .workloads import _token

_KEY = bytes(range(32))
_EMAIL = "private@example.invalid"
_SHEET = "Data"
_HEADERS = ("Customer", "Outside", "Amount", "Next", "Active", "Reserved")
_MARKER = re.compile(rb"vkmask-\d{5}@example\.invalid|vk-mask-formula-literal")
_SHARED_CONTROL = "shared-scope-control@example.invalid"
_FORMULA_TEXT = "=vk-mask-formula-literal"
_ERROR_TEXT = "#REF!"


def _xlsx_fixture(rows: int) -> bytes:
    output = BytesIO()
    with xlsxwriter.Workbook(output) as book:
        book.set_properties({"created": datetime(2026, 1, 1)})
        sheet = book.add_worksheet(_SHEET)
        hidden = book.add_worksheet("Hidden")
        hidden.hide()
        hidden.write_string("A1", "hidden control")
        bold = book.add_format({"bold": True, "font_color": "#225588"})
        amount = book.add_format({"num_format": "0.00"})
        sheet.write_row(0, 0, _HEADERS, bold)
        sheet.merge_range("G1:H1", "merged control")
        sheet.freeze_panes(1, 0)
        for index in range(1, rows + 1):
            first = {
                1: _FORMULA_TEXT,
                2: _ERROR_TEXT,
                3: _SHARED_CONTROL,
            }.get(index, f"vkmask-{index:05}@example.invalid")
            outside = _SHARED_CONTROL if index == 3 else "outside control"
            sheet.write_string(index, 0, first, bold if index == 1 else None)
            sheet.write_string(index, 1, outside)
            sheet.write_number(index, 2, index, amount)
            sheet.write_formula(index, 3, f"=C{index + 1}+1", None, index + 1)
            sheet.write_boolean(index, 4, index % 2 == 0)
    return output.getvalue()


def _xlsx_snapshot(data: bytes, rows: int):
    book = load_workbook(BytesIO(data), read_only=True, data_only=False)
    try:
        sheet = book[_SHEET]
        cells = tuple(
            tuple((cell.value, cell.data_type) for cell in row)
            for row in sheet.iter_rows(max_row=rows + 1, max_col=8)
        )
        styles = (
            book.sheetnames,
            book["Hidden"].sheet_state,
            book["Hidden"]["A1"].value,
            sheet["A1"].font.bold,
            sheet["A2"].font.color.rgb,
            sheet["C2"].number_format,
        )
    finally:
        book.close()
    with ZipFile(BytesIO(data)) as archive:
        tree = fromstring(archive.read("xl/worksheets/sheet1.xml"), forbid_dtd=True)
        pane = tree.find("{*}sheetViews/{*}sheetView/{*}pane")
        styles += (
            tuple(
                node.get("ref") for node in tree.findall("{*}mergeCells/{*}mergeCell")
            ),
            None if pane is None else (pane.get("state"), pane.get("topLeftCell")),
        )
        cached = tuple(
            (cell.get("r"), value)
            for cell in tree.findall("{*}sheetData/{*}row/{*}c")
            if cell.find("{*}f") is not None
            and (value := cell.findtext("{*}v")) not in (None, "")
        )
        findings = {}
        for name in archive.namelist():
            if name.endswith((".xml", ".rels")):
                unique = set(_MARKER.findall(archive.read(name)))
                if unique:
                    findings[name] = len(unique)
    return cells, styles, cached, findings


def _expected_mask(cells, keyset_id):
    return (cells[0],) + tuple(
        ((_token(keyset_id, index), "s"), *row[1:])
        for index, row in enumerate(cells[1:], 1)
    )


def _xlsx_trial(rows: int):
    source = _xlsx_fixture(rows)
    cells, layout, caches, _ = _xlsx_snapshot(source, rows)

    def verify(engine, masked, restored):
        masked_cells, masked_layout, masked_caches, residual = _xlsx_snapshot(
            masked.data, rows
        )
        expected_caches = caches if engine == "umya" else ()
        expected_restored = (cells, layout, expected_caches)
        return (
            masked_cells == _expected_mask(cells, masked.keyset_id)
            and masked_layout == layout
            and not residual
            and masked_caches == expected_caches
            and _xlsx_snapshot(restored, rows)[:3] == expected_restored
        )

    return source, verify


def _pdf_trial(scan: bool):
    count = 2 if scan else 24
    lines = [_EMAIL] if scan else [f"Public record {row} {_EMAIL}" for row in range(12)]
    with pymupdf.open() as source:
        if scan:
            with pymupdf.open() as image:
                page = image.new_page(width=540, height=720)
                page.insert_text((40, 72), _EMAIL)
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
        raster_xref = 0
        for _ in range(count):
            page = source.new_page(width=540, height=720)
            if scan:
                if raster_xref:
                    page.insert_image(page.rect, xref=raster_xref)
                else:
                    raster_xref = page.insert_image(page.rect, pixmap=pixmap)
            for row, text in enumerate(lines):
                page.insert_text(
                    (40, 72 + row * 20), text, render_mode=3 if scan else 0
                )
        data = source.tobytes(deflate=True, no_new_id=True)

    def verify_output(data, expected):
        with pymupdf.open(stream=data) as doc:
            if scan:
                xrefs = set()
                for page in doc:
                    images = page.get_images()
                    if len(images) != 1:
                        return False
                    xrefs.add(images[0][0])
                for xref in xrefs:
                    channels = pymupdf.Pixmap(doc, xref).samples
                    if channels.count(255) != len(channels):
                        return False
            return (
                doc.page_count == count
                and not doc.embfile_names()
                and all(page.get_text().splitlines() == expected for page in doc)
            )

    def verify(masked, restored):
        token = _token(masked.keyset_id, 1)
        return verify_output(
            masked.data, [line.replace(_EMAIL, token) for line in lines]
        ) and verify_output(restored, lines)

    return data, verify


def _measure(source, cases, warmups, samples):
    readings = {name: [] for name, *_ in cases}
    with TemporaryDirectory(prefix="veilkit-format-replay-") as root:
        database = Path(root) / "keysets.sqlite3"
        store = SQLiteKeysetStore(database, key=_KEY)
        for index in range(warmups + samples):
            order = cases if index % 2 == 0 else reversed(cases)
            for name, mask, restore, verify in order:
                start = perf_counter_ns()
                masked = mask(source, store)
                middle = perf_counter_ns()
                restored = restore(
                    masked.data, masked.keyset_id, SQLiteKeysetStore(database, key=_KEY)
                )
                end = perf_counter_ns()
                if not verify(masked, restored):
                    raise VerificationError(f"Output verification failed for {name}")
                if index >= warmups:
                    readings[name].append((middle - start, end - middle, end - start))
    result = {}
    for name, iterations in readings.items():
        statistics = {}
        for step, times in zip(
            ("mask", "reopen_restore", "roundtrip"), zip(*iterations)
        ):
            statistics[step] = {
                "samples_ns": list(times),
                "p50_ns": nearest_rank(times, 50),
                "p95_ns": nearest_rank(times, 95),
            }
        result[name] = {"verified_samples": len(iterations), "timings": statistics}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--rows", type=int, action="append")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if (
        args.samples < 1
        or args.warmups < 0
        or any(size < 3 for size in args.rows or [])
    ):
        parser.error(
            "Provide positive samples, nonnegative warmups and at least 3 rows"
        )
    environment = _environment()
    environment["dependencies"].update(
        {name: version(name) for name in ("veilkit-native-xlsx", "XlsxWriter")}
    )
    report = {
        "environment": environment,
        "started_at_utc": datetime.now(UTC).isoformat(),
        "warmups": args.warmups,
        "workloads": {},
    }
    for rows in args.rows or (2000, 20000):
        source, verify = _xlsx_trial(rows)
        cases = [
            (
                engine,
                partial(
                    xlsx.pseudonymize,
                    engine=engine,
                    sheet=_SHEET,
                    columns=(1, 1),
                    mode="all",
                ),
                partial(xlsx.restore, engine=engine),
                partial(verify, engine),
            )
            for engine in ("openpyxl", "umya")
        ]
        report["workloads"][f"xlsx-{rows}"] = _measure(
            source, cases, args.warmups, args.samples
        )
    for scan in (False, True):
        source, verify = _pdf_trial(scan)
        cases = [
            (
                "pymupdf",
                partial(pdf.pseudonymize, trust_scan_text_layer=scan),
                pdf.restore,
                verify,
            )
        ]
        report["workloads"]["pdf-scan-2" if scan else "pdf-text-24"] = _measure(
            source, cases, args.warmups, args.samples
        )
    report["finished_at_utc"] = datetime.now(UTC).isoformat()
    _dump_report(report, args.out)


if __name__ == "__main__":
    main()
