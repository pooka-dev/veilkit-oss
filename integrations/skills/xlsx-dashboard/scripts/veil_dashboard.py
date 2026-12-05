#!/usr/bin/env python3
"""Build dashboards from veiled XLSX data, then swap in the real data locally.

    mask   SOURCE.xlsx --project DIR [--state DIR] [--sheet NAME] [--header-rows N]
    swap   SOURCE.xlsx --project DIR --out DIR [--state DIR]
    check  DIR
    reveal FILE --project DIR [--state DIR]     (for the user only; prints real values)

``mask`` reads one sheet (the first one unless ``--sheet`` is given) and writes
only ``data/data.js`` and ``data/schema.json`` into the agent's project. Header
names are kept. Every data value is replaced: text becomes a VeilKit token (the
same text always gets the same token), numbers become synthetic values of the
same shape, dates and date-times move by one secret offset, and times are
randomized. Formula cells use the result Excel saved. The keyset and manifest
stay in a private state directory.

``swap`` copies the project to a new ``--out`` directory and writes the real
``data/data.js`` from the original or a newer workbook with the same header. It
refuses to run when the dashboard source contains a token, because values must
be read from the data at runtime rather than pasted into code.

Nothing printed by ``mask``, ``swap`` or ``check`` contains cell values.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

try:
    import openpyxl
    from veilkit import SQLiteKeysetStore, unveil
    from veilkit.documents import xlsx
except ImportError as error:  # pragma: no cover - environment guard
    sys.exit(f"Install VeilKit with the xlsx and encryption extras: {error}")

TOKEN = re.compile(rb"\[\[veilkit:[0-9a-f]{32}:(?:cell:)?\d+\]\]")
TOKEN_TEXT = re.compile(TOKEN.pattern.decode())
DATA_DIR = "data"
OUT_MARKER = ".veil-dashboard-output"
MAX_DISTINCT_TEXTS = 1_048_575
SKIP_DIRS = {".git", "node_modules"}
EXCEL_ERRORS = {"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A", "#GETTING_DATA", "#SPILL!", "#CALC!"}
_rng = secrets.SystemRandom()


class DashboardError(RuntimeError):
    pass


# ---------------------------------------------------------------- state


def default_state(project: Path) -> Path:
    # Keyed by the project, so a newer source file swaps into the same dashboard.
    digest = hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:16]
    return Path.home() / ".veilkit" / "dashboards" / digest


def _key(state: Path, *, create: bool) -> bytes:
    env = os.environ.get("VEILKIT_DASHBOARD_KEY")
    if env:
        key = base64.b64decode(env)
    else:
        path = state / "key"
        if path.exists():
            key = path.read_bytes()
        elif create:
            key = secrets.token_bytes(32)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(key)
        else:
            raise DashboardError(f"no key in {state} and VEILKIT_DASHBOARD_KEY is not set")
    if len(key) != 32:
        raise DashboardError("the keyset key must be 32 bytes")
    return key


def _store(state: Path, *, create: bool) -> SQLiteKeysetStore:
    if create:
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        state.chmod(0o700)
    elif not state.is_dir():
        raise DashboardError(f"state directory not found: {state}")
    return SQLiteKeysetStore(state / "keysets.sqlite3", key=_key(state, create=create))


def _inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


def _manifest(state: Path) -> dict:
    path = state / "manifest.json"
    if not path.exists():
        raise DashboardError(f"no manifest in {state}; run mask first")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- reading


def _sheet(workbook, name: str | None):
    if name is None:
        return workbook.worksheets[0]
    if name not in workbook.sheetnames:
        raise DashboardError("the selected sheet is not in this workbook")
    return workbook[name]


def _read(source: Path, sheet_name: str | None, header_rows: int) -> tuple[str, list[str], list[list]]:
    workbook = openpyxl.load_workbook(io.BytesIO(source.read_bytes()), data_only=True, read_only=True)
    try:
        sheet = _sheet(workbook, sheet_name)
        sheet.reset_dimensions()  # some writers store a wrong <dimension>; read every row
        header, rows = None, []
        for index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if index < header_rows:
                continue
            if index == header_rows:
                header = list(row)
                continue
            if any(value is not None and value != "" for value in row):
                rows.append(list(row))
        if header is None:
            raise DashboardError("the sheet has no header row")
        width = max([len(header)] + [len(row) for row in rows])
        used = 0
        for column in range(width):
            values = [header[column] if column < len(header) else None]
            values += [row[column] if column < len(row) else None for row in rows]
            if any(value is not None and value != "" for value in values):
                used = column + 1
        columns = [
            ("" if column >= len(header) or header[column] is None else str(header[column]).strip())
            or f"column_{column + 1}"
            for column in range(used)
        ]
        rows = [(row + [None] * used)[:used] for row in rows]
        return sheet.title, columns, rows
    finally:
        workbook.close()


# ---------------------------------------------------------------- masking


def _synthetic_number(value):
    negative = value < 0
    if isinstance(value, int):
        digits = len(str(abs(value)))
        low = 0 if digits == 1 else 10 ** (digits - 1)
        fake = _rng.randint(low, 10**digits - 1)
        return -fake if negative else fake
    if math.isnan(value) or math.isinf(value):
        return None
    text = repr(abs(value))
    if "e" in text or "E" in text:
        fake = abs(value) * _rng.uniform(0.5, 1.5)
        return -fake if negative else fake
    whole, _, fraction = text.partition(".")
    decimals = len(fraction.rstrip("0")) or 1
    digits = len(whole.lstrip("0"))
    integer = 0 if digits == 0 else _rng.randint(10 ** (digits - 1) if digits > 1 else 0, 10**digits - 1)
    scale = 10**decimals
    part = _rng.randint(1, scale - 1)
    while part % 10 == 0:  # keep a non-integral value so readers still see a float
        part = _rng.randint(1, scale - 1)
    fake = round(integer + part / scale, decimals)
    return -fake if negative else fake


def _tokens(texts: set[str], store) -> tuple[str, dict[str, str]]:
    """Veil every distinct text in one keyset so equal texts share one token."""
    if len(texts) > MAX_DISTINCT_TEXTS:
        raise DashboardError("the sheet has more distinct text values than one keyset workbook can hold")
    ordered = list(texts)
    _rng.shuffle(ordered)  # token numbers must not reveal the sort order of the values
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["value"])
    for row, text in enumerate(ordered, start=2):
        cell = sheet.cell(row=row, column=1, value=text)
        cell.data_type = "s"  # text such as "=..." must stay text, not become a formula
    buffer = io.BytesIO()
    book.save(buffer)
    veiled = xlsx.veil(buffer.getvalue(), store, header_rows=1, mode="all")
    masked = openpyxl.load_workbook(io.BytesIO(veiled.data), read_only=True)
    try:
        values = [row[0] for row in masked.active.iter_rows(min_row=2, values_only=True)]
    finally:
        masked.close()
    if len(values) != len(ordered) or not all(isinstance(v, str) and TOKEN_TEXT.fullmatch(v) for v in values):
        raise DashboardError("VeilKit did not return one token per text value")
    return veiled.keyset_id, dict(zip(ordered, values, strict=True))


def _timed_columns(rows: list[list]) -> list[bool]:
    """Columns holding any date-time with a time of day are printed with times in every row."""
    width = len(rows[0]) if rows else 0
    return [any(isinstance(row[i], dt.datetime) and row[i].time() != dt.time() for row in rows) for i in range(width)]


def _iso(value: dt.datetime | dt.date, *, timed: bool = False) -> str:
    # openpyxl reads date-only cells as midnight datetimes; keep them as dates unless the column has times.
    if isinstance(value, dt.datetime) and timed:
        return value.isoformat(timespec="seconds")
    if isinstance(value, dt.datetime) and value.time() == dt.time() and value.tzinfo is None:
        return value.date().isoformat()
    if isinstance(value, dt.datetime):
        return value.isoformat(timespec="seconds")
    return value.isoformat()


def _masked_value(value, tokens: dict[str, str], shift: dt.timedelta, clock: dt.timedelta, timed: bool):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value if value in EXCEL_ERRORS else tokens[value]
    if isinstance(value, (int, float)):
        return _synthetic_number(value)
    if isinstance(value, dt.datetime) and timed:
        return _iso(value + shift + clock, timed=True)  # one offset keeps intervals and hides the time of day
    if isinstance(value, dt.date):
        return _iso(value + shift)
    if isinstance(value, dt.time):
        return dt.time(_rng.randrange(24), _rng.randrange(60), _rng.randrange(60)).isoformat()
    if isinstance(value, dt.timedelta):
        return _synthetic_number(value.total_seconds())
    raise DashboardError(f"unsupported cell type: {type(value).__name__}")


def _real_value(value, timed: bool = False):
    if value is None or value == "":
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, dt.date):
        return _iso(value, timed=timed)
    if isinstance(value, dt.time):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, (bool, int, float, str)):
        return value
    raise DashboardError(f"unsupported cell type: {type(value).__name__}")


def _kind(values: list) -> str:
    kinds = set()
    for value in values:
        if value is None:
            continue
        if isinstance(value, bool):
            kinds.add("boolean")
        elif isinstance(value, (int, float)):
            kinds.add("number")
        elif value in EXCEL_ERRORS:
            kinds.add("error")
        elif TOKEN_TEXT.fullmatch(value):
            kinds.add("text")
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T[\d:]+", value):
            kinds.add("datetime")
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            kinds.add("date")
        elif re.fullmatch(r"\d{2}:\d{2}:\d{2}", value):
            kinds.add("time")
        else:
            raise DashboardError("an unmasked text value reached the output; nothing was written")
    kinds.discard("error")
    if not kinds:
        return "empty"
    return kinds.pop() if len(kinds) == 1 else "mixed"


def _schema(columns: list[str], rows: list[list]) -> dict:
    described = []
    for index, name in enumerate(columns):
        values = [row[index] for row in rows]
        present = [value for value in values if value is not None]
        entry = {"name": name, "type": _kind(values), "non_empty": len(present)}
        if entry["type"] in ("text", "mixed"):
            entry["distinct"] = len({json.dumps(value) for value in present})
        described.append(entry)
    return {"columns": described, "row_count": len(rows)}


def _data_js(columns: list[str], rows: list[list]) -> str:
    payload = json.dumps({"columns": columns, "rows": rows}, ensure_ascii=False, separators=(",", ":"))
    # Keep the payload inert inside a <script> element.
    payload = payload.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return "window.DASHBOARD_DATA = " + payload + ";\n"


# ---------------------------------------------------------------- commands


def mask(source: Path, project: Path, state: Path, header_rows: int, sheet_name: str | None) -> dict:
    if header_rows < 1:
        raise DashboardError("--header-rows must be at least 1")
    if _inside(state, project):
        raise DashboardError("the state directory must be outside the agent's project directory")
    if _inside(source, project):
        raise DashboardError("move the source workbook out of the agent's project directory first")
    sheet_title, columns, rows = _read(source, sheet_name, header_rows)
    texts = {value for row in rows for value in row if isinstance(value, str) and value and value not in EXCEL_ERRORS}

    store = _store(state, create=True)
    keyset_id, tokens = _tokens(texts, store) if texts else (None, {})
    shift = dt.timedelta(days=_rng.choice([days for days in range(-400, 401) if abs(days) >= 30]))
    clock = dt.timedelta(seconds=_rng.randrange(1, 86400))
    timed = _timed_columns(rows)
    try:
        masked = [[_masked_value(value, tokens, shift, clock, timed[i]) for i, value in enumerate(row)] for row in rows]
    except OverflowError as error:
        raise DashboardError("a date is too close to the calendar limits to shift") from error
    schema = _schema(columns, masked)

    target = project / DATA_DIR
    if project.is_symlink() or target.is_symlink():
        raise DashboardError("the project and its data directory must not be symbolic links")
    target.mkdir(parents=True, exist_ok=True)
    (target / "data.js").write_text(_data_js(columns, masked), encoding="utf-8")
    (target / "schema.json").write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (target / "masked.xlsx").unlink(missing_ok=True)  # written by an earlier version of this script

    manifest = {
        "keyset_id": keyset_id,
        "sheet": sheet_title,
        "header_rows": header_rows,
        "columns": columns,
        "timed_columns": timed,
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
    }
    (state / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"rows": len(rows), "columns": len(columns), "project_data": str(target), "state": str(state)}


def _files(directory: Path):
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            yield Path(root) / name


def _symlinks(directory: Path) -> list[str]:
    links = []
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in dirs + files:
            if (Path(root) / name).is_symlink():
                links.append(str((Path(root) / name).relative_to(directory)))
    return sorted(links)


def _scan(directory: Path, *, skip: Path | None = None) -> list[tuple[str, int]]:
    hits = []
    for path in _files(directory):
        if path.is_symlink() or (skip is not None and _inside(path, skip)):
            continue
        count = len(TOKEN.findall(path.read_bytes()))
        if count:
            hits.append((str(path.relative_to(directory)), count))
    return hits


def swap(source: Path, project: Path, out: Path, state: Path) -> dict:
    manifest = _manifest(state)
    if _inside(out, project) or _inside(project, out):
        raise DashboardError("--out must be separate from the agent's project directory")
    if _inside(state, out) or _inside(source, out):
        raise DashboardError("--out must not contain the source workbook or the state directory")
    if _inside(source, project):
        raise DashboardError("move the source workbook out of the agent's project directory first")
    if out.exists() and not (out / OUT_MARKER).is_file():
        raise DashboardError("--out exists and was not created by swap; choose a new directory")
    links = _symlinks(project)
    if links:
        raise DashboardError(f"remove symbolic links from the project before swapping: {', '.join(links)}")

    hardcoded = _scan(project, skip=project / DATA_DIR)
    if hardcoded:
        files = ", ".join(f"{name} ({count})" for name, count in hardcoded)
        raise DashboardError(f"tokens are hard-coded in the dashboard source: {files}. Read them from the data instead")

    _, columns, rows = _read(source, manifest["sheet"], manifest["header_rows"])
    if columns != manifest["columns"]:
        raise DashboardError("the header differs from the masked workbook; run mask again and update the dashboard")
    timed = [a or b for a, b in zip(manifest.get("timed_columns") or [False] * len(columns), _timed_columns(rows),
                                    strict=False)] or [False] * len(columns)
    real = [[_real_value(value, timed[i] if i < len(timed) else False) for i, value in enumerate(row)] for row in rows]

    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".veil-dashboard-", dir=out.parent))
    try:
        build = staging / "out"
        shutil.copytree(project, build, symlinks=True, ignore=shutil.ignore_patterns(*SKIP_DIRS, "masked.xlsx"))
        (build / DATA_DIR).mkdir(exist_ok=True)
        (build / DATA_DIR / "schema.json").unlink(missing_ok=True)
        (build / DATA_DIR / "data.js").write_text(_data_js(columns, real), encoding="utf-8")
        (build / OUT_MARKER).write_text("created by veil_dashboard.py swap\n", encoding="utf-8")
        if _scan(build):
            raise DashboardError("a token remained in the output; nothing was written")
        if out.exists():
            if out.is_symlink() or not (out / OUT_MARKER).is_file():
                raise DashboardError("--out changed during swap; nothing was written")
            shutil.rmtree(out)
        build.rename(out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {"rows": len(rows), "out": str(out)}


def reveal(text_file: Path, state: Path) -> str:
    manifest = _manifest(state)
    text = text_file.read_text(encoding="utf-8")
    if not manifest.get("keyset_id"):
        return text
    return unveil(text, manifest["keyset_id"], _store(state, create=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("mask", "swap"):
        command = sub.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("--project", type=Path, required=True)
        command.add_argument("--state", type=Path)
        if name == "mask":
            command.add_argument("--header-rows", type=int, default=1)
            command.add_argument("--sheet")
        else:
            command.add_argument("--out", type=Path, required=True)
    checker = sub.add_parser("check")
    checker.add_argument("directory", type=Path)
    revealer = sub.add_parser("reveal", help="print FILE with tokens restored (for the user, not the agent)")
    revealer.add_argument("file", type=Path)
    revealer.add_argument("--project", type=Path, required=True)
    revealer.add_argument("--state", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "check":
            hits = _scan(args.directory)
            print(json.dumps({"files_with_tokens": [{"file": f, "tokens": c} for f, c in hits]}, ensure_ascii=False))
            return 1 if hits else 0
        state = args.state or default_state(args.project)
        if args.command == "reveal":
            sys.stdout.write(reveal(args.file, state))
            return 0
        if args.command == "mask":
            result = mask(args.source, args.project, state, args.header_rows, args.sheet)
        else:
            result = swap(args.source, args.project, args.out, state)
    except DashboardError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001
        # Type names only: messages from parsers can quote cell contents.
        print(f"error: {type(error).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
