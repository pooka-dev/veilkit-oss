"""Run one synthetic CPU workload and emit process and cgroup memory evidence."""

import argparse
import gc
import json
import os
import platform
import random
import resource
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
from itertools import zip_longest
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import perf_counter_ns, sleep
from uuid import UUID
from zipfile import ZipFile

from .memory_fixtures import (
    DOC_PARAGRAPHS,
    IMAGE_SIZE,
    LIMIT_BYTES,
    PARAGRAPH_NS,
    PDF_LINES,
    PDF_PAGES,
    XLSX_COLUMNS,
    XLSX_ROWS,
    doc_line,
    xlsx_row,
)

CASES = (
    "idle",
    "keys-large",
    "keys-growth",
    "xlsx-python",
    "xlsx-rust",
    "ocr",
    "mixed",
    "loaded-mixed",
    "loaded-xlsx-rust",
    "loaded-mixed-rust",
)
_CGROUP = Path("/sys/fs/cgroup")
_FILES = (
    "memory.current",
    "memory.peak",
    "memory.max",
    "memory.swap.current",
    "memory.swap.max",
)
_KEYSETS = 4_096
_GROWTH_VALUES = 64
_GROWTH_VALUE_BYTES = 1_024


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except OSError:
        return None


def _counters(path: Path) -> dict[str, int]:
    raw = _read(path)
    return (
        {key: int(value) for key, value in (line.split() for line in raw.splitlines())}
        if raw
        else {}
    )


def _peak(who: int) -> int:
    return resource.getrusage(who).ru_maxrss * (
        1 if platform.system() == "Darwin" else 1_024
    )


def _snapshot() -> dict:
    process = {}
    if status := _read(Path("/proc/self/status")):
        for line in status.splitlines():
            key, separator, value = line.partition(":")
            if separator and key in {"VmRSS", "RssAnon", "RssFile"}:
                process[key + "_bytes"] = int(value.split()[0]) * 1_024
    cgroup = {}
    for name in _FILES:
        if (value := _read(_CGROUP / name)) is not None:
            cgroup[name] = int(value) if value.isdecimal() else value
    stats = _counters(_CGROUP / "memory.stat")
    if cgroup:
        cgroup["memory.events"] = _counters(_CGROUP / "memory.events")
        cgroup["memory.stat"] = {
            name: stats[name]
            for name in ("anon", "file", "kernel", "shmem")
            if name in stats
        }
    return {
        "self_peak_rss_bytes": _peak(resource.RUSAGE_SELF),
        "children_peak_rss_bytes": _peak(resource.RUSAGE_CHILDREN),
        "current_process": process,
        "cgroup": cgroup,
    }


def _emit(event: str, **fields: object) -> None:
    print(json.dumps({"event": event, **fields}), flush=True)


def _measure(stage: str, **fields: object) -> None:
    _emit("measurement", stage=stage, **_snapshot(), **fields)


def _fixture(path: Path) -> bytes:
    data = path.read_bytes()
    _emit(
        "fixture", filename=path.name, bytes=len(data), sha256=sha256(data).hexdigest()
    )
    return data


def _new_store(stack: ExitStack, directory: Path, backend: str):
    from veilkit import RocksDBKeysetStore, SQLiteKeysetStore

    key = token_bytes(32)
    if backend == "rocksdb":
        return stack.enter_context(
            RocksDBKeysetStore(directory / "keys.rocks", key=key)
        )
    return SQLiteKeysetStore(directory / "keys.sqlite3", key=key)


def _rocks_metrics(store, backend: str) -> dict:
    if backend != "rocksdb":
        return {}
    names = (
        "rocksdb.cur-size-all-mem-tables",
        "rocksdb.block-cache-usage",
        "rocksdb.estimate-table-readers-mem",
        "rocksdb.num-running-compactions",
    )
    return {name: store._database.property_int_value(name) for name in names}


def _disk_bytes(directory: Path) -> int:
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def _keys_large(store) -> None:
    expected = tuple(f"합성-{index}@example.invalid" for index in range(50_000))
    keyset_id = "1" * 32
    start = perf_counter_ns()
    store._save(keyset_id, expected)
    _measure("sealed", originals=len(expected), elapsed_ns=perf_counter_ns() - start)
    actual = store._load(keyset_id)
    _measure("opened", originals=len(actual), elapsed_ns=perf_counter_ns() - start)
    if len(actual) != len(expected) or any(
        actual.get(str(index)) != value for index, value in enumerate(expected, 1)
    ):
        raise ValueError("Large keyset roundtrip differs from its oracle.")


def _keys_growth(store, directory: Path, backend: str) -> None:
    generator = random.Random(904520)
    ids = [UUID(int=generator.getrandbits(128), version=4).hex for _ in range(_KEYSETS)]
    body = tuple(
        f"{index:04d}" + "x" * (_GROWTH_VALUE_BYTES - 4)
        for index in range(1, _GROWTH_VALUES)
    )
    start = perf_counter_ns()
    for ordinal, keyset_id in enumerate(ids, 1):
        store._save(keyset_id, (keyset_id + "x" * (_GROWTH_VALUE_BYTES - 32), *body))
        if ordinal % 1024 == 0:
            _measure(
                "growth-write",
                keysets=ordinal,
                disk_bytes=_disk_bytes(directory),
                elapsed_ns=perf_counter_ns() - start,
                rocksdb=_rocks_metrics(store, backend),
            )
    random.Random(904521).shuffle(ids)
    previous = {str(index): value for index, value in enumerate(body, 2)}
    for keyset_id in ids:
        expected = {"1": keyset_id + "x" * (_GROWTH_VALUE_BYTES - 32), **previous}
        if store._load(keyset_id) != expected:
            raise ValueError("Stored keyset differs from its oracle.")
    _measure(
        "growth-reads-verified",
        keysets=len(ids),
        originals_per_keyset=_GROWTH_VALUES,
        disk_bytes=_disk_bytes(directory),
        elapsed_ns=perf_counter_ns() - start,
        rocksdb=_rocks_metrics(store, backend),
    )
    sleep(2)
    _measure(
        "growth-idle",
        disk_bytes=_disk_bytes(directory),
        rocksdb=_rocks_metrics(store, backend),
    )


def _same_row(actual: tuple | None, expected: tuple | None) -> bool:
    return (
        actual is not None
        and expected is not None
        and len(actual) == len(expected)
        and all(
            type(left) is type(right) and left == right
            for left, right in zip(actual, expected)
        )
    )


def _xlsx_verify(data: bytes, rows: int, keyset_id: str | None = None) -> None:
    from openpyxl import load_workbook

    def expected():
        yield xlsx_row(0)
        for index in range(1, rows + 1):
            original = xlsx_row(index)
            if keyset_id is None:
                yield original
            else:
                yield (f"[[veilkit:{keyset_id}:{index}]]", *original[1:])

    with closing(load_workbook(BytesIO(data), read_only=True, data_only=False)) as book:
        if book.sheetnames != ["Data"] or any(
            not _same_row(actual, wanted)
            for actual, wanted in zip_longest(book["Data"].values, expected())
        ):
            raise ValueError("XLSX output differs from its row oracle.")


def _xlsx(
    store, directory: Path, fixtures: Path, rows: int, workers: int, native: bool
) -> None:
    if native:
        from veilkit import xlsx_bulk as adapter
    else:
        from veilkit import xlsx as adapter

    data = _fixture(fixtures / f"rows-{rows}.xlsx")
    data_cells = rows * XLSX_COLUMNS
    _measure("xlsx-ready", data_cells=data_cells, workers=workers)
    start = perf_counter_ns()
    with ExitStack() as stack:
        dispatch: Callable = map
        if workers > 1:
            dispatch = stack.enter_context(ThreadPoolExecutor(max_workers=workers)).map
        masked = list(
            dispatch(
                lambda _: adapter.pseudonymize(data, store, mode="pii"), range(workers)
            )
        )
        for index, result in enumerate(masked):
            (directory / f"masked-{index}.xlsx").write_bytes(result.data)
        _measure("xlsx-masked", elapsed_ns=perf_counter_ns() - start)
        originals = list(
            dispatch(
                lambda item: adapter.restore(item.data, item.keyset_id, store), masked
            )
        )
        for index, result in enumerate(originals):
            (directory / f"restored-{index}.xlsx").write_bytes(result)
        _measure("xlsx-restored", elapsed_ns=perf_counter_ns() - start)
    for protected, recovered in zip(masked, originals, strict=True):
        _xlsx_verify(protected.data, rows, protected.keyset_id)
        _xlsx_verify(recovered, rows)
    _measure("xlsx-verified", verified_data_cells=data_cells * workers)


def _doc_values(kind: str, data: bytes) -> list[str]:
    if kind == "docx":
        from docx import Document

        return [paragraph.text for paragraph in Document(BytesIO(data)).paragraphs]
    if kind == "pdf":
        import pymupdf

        with pymupdf.open(stream=data) as document:
            return [
                line
                for page in document
                for line in page.get_text(sort=True).splitlines()
                if line
            ]

    from lxml import etree

    with ZipFile(BytesIO(data)) as archive:
        section = etree.fromstring(archive.read("Contents/section0.xml"))
    return [
        "".join(node.itertext()) for node in section.findall(f"{{{PARAGRAPH_NS}}}p")
    ]


def _documents(store, directory: Path, fixtures: Path) -> None:
    from veilkit import docx, hwpx, pdf

    for kind, adapter, filename, lines in (
        ("docx", docx, "letters.docx", DOC_PARAGRAPHS),
        ("hwpx", hwpx, "letters.hwpx", DOC_PARAGRAPHS),
        ("pdf", pdf, "report.pdf", PDF_PAGES * PDF_LINES),
    ):
        source = _fixture(fixtures / filename)
        start = perf_counter_ns()
        masked = adapter.pseudonymize(source, store)
        recovered = adapter.restore(masked.data, masked.keyset_id, store)
        (directory / f"restored.{kind}").write_bytes(recovered)
        _measure(kind + "-restored", elapsed_ns=perf_counter_ns() - start)
        if _doc_values(kind, recovered) != [
            doc_line(index) for index in range(1, lines + 1)
        ]:
            raise ValueError("Document restore differs from its oracle.")
        if _doc_values(kind, masked.data) != [
            f"Case {index}: contact [[veilkit:{masked.keyset_id}:{index}]]"
            for index in range(1, lines + 1)
        ]:
            raise ValueError("Document mask differs from its oracle.")


def _ocr(directory: Path, fixtures: Path) -> None:
    from PIL import Image
    from veilkit import image

    source = _fixture(fixtures / "contacts.png")
    start = perf_counter_ns()
    protected = image.redact(
        source, language="eng+kor", timeout=90, backend="tesseract"
    )
    (directory / "redacted.png").write_bytes(protected)
    _measure(
        "ocr-redacted",
        pixels=IMAGE_SIZE[0] * IMAGE_SIZE[1],
        languages="eng+kor",
        elapsed_ns=perf_counter_ns() - start,
    )
    points = json.loads(_fixture(fixtures / "ocr-points.json"))
    if len(points) != 5:
        raise ValueError("Expected five synthetic OCR target points.")
    with Image.open(BytesIO(source)) as original:
        if not all(
            original.getpixel(tuple(point)) == (255, 255, 255) for point in points
        ):
            raise ValueError("OCR target points must start white.")
    with Image.open(BytesIO(protected)) as recovered:
        if recovered.size != IMAGE_SIZE or not all(
            recovered.getpixel(tuple(point)) == (0, 0, 0) for point in points
        ):
            raise ValueError(
                "OCR redaction does not cover the synthetic target pixels."
            )


def _require_envelope() -> None:
    memory = _read(_CGROUP / "memory.max")
    cpu = _read(_CGROUP / "cpu.max")
    if memory is None or not memory.isdecimal() or not 0 < int(memory) <= LIMIT_BYTES:
        raise ValueError(
            "Expected a cgroup v2 memory cap of at most 1,000,000,000 bytes."
        )
    if _read(_CGROUP / "memory.swap.max") != "0":
        raise ValueError("Expected swap to be disabled for the qualification cgroup.")
    if (
        cpu is None
        or cpu.split()[0] == "max"
        or int(cpu.split()[0]) > 2 * int(cpu.split()[1])
    ):
        raise ValueError("Expected a CPU quota of at most two cores.")
    devices = Path("/dev")
    if (
        (devices / "kfd").exists()
        or any(devices.glob("nvidia*"))
        or any((devices / "dri").glob("render*"))
        or any((devices / "dri").glob("card*"))
    ):
        raise ValueError("Expected the worker to have no GPU devices.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--backend", choices=("sqlite", "rocksdb"), default="rocksdb")
    parser.add_argument("--fixtures", type=Path, default=Path("/fixtures"))
    parser.add_argument("--rows", type=int, choices=XLSX_ROWS, default=max(XLSX_ROWS))
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--require-envelope", action="store_true")
    args = parser.parse_args()
    if args.require_envelope:
        _require_envelope()
    _emit(
        "start",
        case=args.case,
        backend=args.backend,
        rows=args.rows,
        workers=args.workers,
        system=platform.system(),
        release=platform.release(),
        arch=platform.machine(),
        python=platform.python_version(),
        limit_verified=args.require_envelope,
        cpu_max=_read(_CGROUP / "cpu.max"),
        omp_thread_limit=os.environ.get("OMP_THREAD_LIMIT"),
    )
    _measure("python-started")
    with (
        TemporaryDirectory(prefix="veilkit-memory-budget-") as scratch,
        ExitStack() as stack,
    ):
        directory = Path(scratch)
        store = (
            None if args.case == "ocr" else _new_store(stack, directory, args.backend)
        )
        if store is not None:
            _measure("store-open", rocksdb=_rocks_metrics(store, args.backend))
        case = args.case.removeprefix("loaded-")
        if case != args.case:
            _keys_growth(store, directory, args.backend)
        if case == "idle":
            sleep(1)
        elif case == "keys-large":
            _keys_large(store)
        elif case == "keys-growth":
            _keys_growth(store, directory, args.backend)
        elif case.startswith("xlsx-"):
            _xlsx(
                store,
                directory,
                args.fixtures,
                args.rows,
                args.workers,
                native=case == "xlsx-rust",
            )
        elif case == "ocr":
            _ocr(directory, args.fixtures)
        else:
            _xlsx(
                store,
                directory,
                args.fixtures,
                args.rows,
                1,
                native=case == "mixed-rust",
            )
            _documents(store, directory, args.fixtures)
            _ocr(directory, args.fixtures)
        gc.collect()
        _measure("verified-open", disk_bytes=_disk_bytes(directory))
    _measure("closed")
    _emit("result", verified=True, veilkit_version=version("veilkit"))


if __name__ == "__main__":
    main()
