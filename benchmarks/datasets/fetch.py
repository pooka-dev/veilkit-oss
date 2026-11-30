"""Download the approved open benchmark datasets with pinned revisions and attribution.

Only entries in ``sources.json`` can be fetched. Every entry must carry a license from
``ALLOWED_LICENSES``, a pinned revision and an attribution. Files are verified against
SHA-256 (or the Git blob hash Hugging Face reports for non-LFS files) before they are
moved into place. Data is written outside the repository by default.

    python benchmarks/datasets/fetch.py list
    python benchmarks/datasets/fetch.py fetch kdpii tab
    python benchmarks/datasets/fetch.py fetch --group text
    python benchmarks/datasets/fetch.py fetch cord-v2-test --max-mb 300
"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
REGISTRY = HERE / "sources.json"
ALLOWED_LICENSES = {
    "CC-BY-4.0",
    "CC-BY-SA-4.0",
    "CC0-1.0",
    "MIT",
    "ODC-BY-1.0",
    "KOGL-Type1",
    "KR-PUBLIC-UNRESTRICTED",
}
SHARE_ALIKE = {"CC-BY-SA-4.0"}
HF = "https://huggingface.co"
USER_AGENT = "veilkit-benchmark-fetch/1"
_REVISION = re.compile(r"[0-9a-f]{40}")
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_CHUNK = 1 << 20

Opener = Callable[[str], "io.BufferedIOBase"]


class FetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class RemoteFile:
    path: str
    url: str
    size: int
    sha256: str | None = None
    git_sha1: str | None = None
    license: str | None = None
    attribution: str | None = None
    source_url: str | None = None


def default_dest() -> Path:
    configured = os.environ.get("VEILKIT_BENCH_DATA")
    return (
        Path(configured).expanduser()
        if configured
        else Path.home() / ".cache" / "veilkit" / "bench"
    )


def load_registry(path: Path = REGISTRY) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data["datasets"]
    problems = [problem for entry in entries for problem in validate_entry(entry)]
    names = [entry.get("name") for entry in entries]
    if len(names) != len(set(names)):
        problems.append("duplicate dataset names")
    if problems:
        raise FetchError("invalid registry: " + "; ".join(problems))
    return entries


def validate_entry(entry: dict) -> list[str]:
    name = entry.get("name", "?")
    problems = []
    for key in (
        "name",
        "group",
        "title",
        "creators",
        "source_url",
        "revision",
        "license",
        "license_url",
        "attribution",
        "citation",
        "kind",
    ):
        if not entry.get(key):
            problems.append(f"{name}: missing {key}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        problems.append(f"{name}: invalid dataset name")
    if entry.get("license") not in ALLOWED_LICENSES:
        problems.append(f"{name}: license {entry.get('license')!r} is not allowed")
    kind = entry.get("kind")
    if kind == "huggingface":
        if not _REVISION.fullmatch(entry.get("revision", "")):
            problems.append(f"{name}: Hugging Face revision must be a full commit SHA")
        if not entry.get("repo") or not entry.get("include"):
            problems.append(f"{name}: missing repo or include")
        rule = entry.get("per_file_license")
        if rule:
            for license_id in rule.get("allowed_licenses", {}).values():
                if license_id not in ALLOWED_LICENSES:
                    problems.append(
                        f"{name}: per-file license {license_id!r} is not allowed"
                    )
    elif kind == "files":
        for item in entry.get("files", []):
            if not re.fullmatch(
                r"[0-9a-f]{64}", item.get("sha256", "")
            ) or not item.get("size"):
                problems.append(f"{name}: {item.get('path')} needs size and sha256")
            if not item.get("url", "").startswith("https://"):
                problems.append(f"{name}: {item.get('path')} must use https")
        if not entry.get("files"):
            problems.append(f"{name}: no files")
    else:
        problems.append(f"{name}: unknown kind {kind!r}")
    return problems


def safe_relative(path: str) -> PurePosixPath:
    candidate = PurePosixPath(path)
    if (
        candidate.is_absolute()
        or any(part in ("", ".", "..") for part in path.split("/"))
        or "\\" in path
        or ":" in path
        or "\0" in path
    ):
        raise FetchError(f"unsafe path from source: {path!r}")
    return candidate


def local_path(root: Path, relative: str) -> Path:
    path = root
    for part in safe_relative(relative).parts:
        path = path / part
        if path.is_symlink():
            raise FetchError("a destination path contains a symbolic link")
    return path


def git_blob_sha1(data_path: Path) -> str:
    digest = hashlib.sha1(f"blob {data_path.stat().st_size}\0".encode())
    with data_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_file(data_path: Path) -> str:
    digest = hashlib.sha256()
    with data_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(remote: RemoteFile, data_path: Path) -> None:
    if data_path.stat().st_size != remote.size:
        raise FetchError(
            f"{remote.path}: size {data_path.stat().st_size} != {remote.size}"
        )
    if remote.sha256 and sha256_file(data_path) != remote.sha256:
        raise FetchError(f"{remote.path}: SHA-256 mismatch")
    if not remote.sha256 and (
        not remote.git_sha1 or git_blob_sha1(data_path) != remote.git_sha1
    ):
        raise FetchError(f"{remote.path}: Git blob hash mismatch")


def _open(url: str):
    if not url.startswith("https://"):
        raise FetchError(f"refusing non-HTTPS URL {url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(request, timeout=60)


def hf_tree(repo: str, revision: str, opener: Opener = _open) -> list[dict]:
    url = f"{HF}/api/datasets/{repo}/tree/{revision}?recursive=true&expand=false"
    files: list[dict] = []
    while url:
        with opener(url) as response:
            files.extend(
                item for item in json.load(response) if item.get("type") == "file"
            )
            link = (
                response.headers.get("Link", "") if hasattr(response, "headers") else ""
            )
        match = _NEXT.search(link or "")
        url = match.group(1) if match else ""
    return files


def hf_url(repo: str, revision: str, path: str) -> str:
    return f"{HF}/datasets/{repo}/resolve/{revision}/{urllib.parse.quote(path)}"


def select(paths: Iterable[str], include: list[str]) -> list[str]:
    chosen = []
    for path in paths:
        name = PurePosixPath(path).name
        if name == ".DS_Store":
            continue
        if any(fnmatch.fnmatchcase(path, pattern) for pattern in include):
            chosen.append(path)
    return sorted(chosen)


def plan_huggingface(
    entry: dict,
    opener: Opener = _open,
    limit: int | None = None,
    extra_include: list[str] | None = None,
) -> list[RemoteFile]:
    repo, revision = entry["repo"], entry["revision"]
    tree = {item["path"]: item for item in hf_tree(repo, revision, opener)}
    if extra_include:
        raise FetchError("file selection must use the approved registry patterns")
    include = entry["include"]
    remotes = []
    for path in select(tree, include):
        safe_relative(path)
        item = tree[path]
        lfs = item.get("lfs") or {}
        remotes.append(
            RemoteFile(
                path=path,
                url=hf_url(repo, revision, path),
                size=int(item["size"]),
                sha256=lfs.get("oid"),
                git_sha1=None if lfs else item.get("oid"),
            )
        )
    rule = entry.get("per_file_license")
    if rule:
        remotes = apply_per_file_license(remotes, rule, opener)
    if limit is not None:
        prefix = rule["prefix"] if rule else ""
        kept, counted = [], 0
        for remote in remotes:
            if prefix and remote.path.startswith(prefix):
                if counted >= limit:
                    continue
                counted += 1
            kept.append(remote)
        remotes = kept
    return remotes


def apply_per_file_license(
    remotes: list[RemoteFile], rule: dict, opener: Opener
) -> list[RemoteFile]:
    manifest = next(
        (remote for remote in remotes if remote.path == rule["manifest"]), None
    )
    if manifest is None:
        raise FetchError(
            f"per-file license manifest {rule['manifest']} is not selected"
        )
    with opener(manifest.url) as response:
        raw = response.read(manifest.size + 1)
    if len(raw) != manifest.size:
        raise FetchError(f"{manifest.path}: size mismatch while reading licenses")
    if manifest.sha256:
        valid = hashlib.sha256(raw).hexdigest() == manifest.sha256
    else:
        valid = (
            hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
            == manifest.git_sha1
        )
    if not valid:
        raise FetchError(f"{manifest.path}: hash mismatch while reading licenses")
    rows = {
        row[rule["filename_column"]]: row
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    }
    allowed = rule["allowed_licenses"]
    result = []
    for remote in remotes:
        if not remote.path.startswith(rule["prefix"]):
            result.append(remote)
            continue
        row = rows.get(remote.path[len(rule["prefix"]) :])
        if row is None or row[rule["license_column"]] not in allowed:
            continue
        result.append(
            RemoteFile(
                **{
                    **remote.__dict__,
                    "license": allowed[row[rule["license_column"]]],
                    "attribution": (row.get(rule["attribution_column"]) or "").strip()
                    or None,
                    "source_url": (row.get(rule["source_column"]) or "").strip()
                    or None,
                },
            )
        )
    return result


def plan_files(entry: dict) -> list[RemoteFile]:
    return [
        RemoteFile(
            path=str(safe_relative(item["path"])),
            url=item["url"],
            size=int(item["size"]),
            sha256=item["sha256"],
        )
        for item in entry["files"]
    ]


def download(
    remote: RemoteFile, target: Path, opener: Opener = _open, attempts: int = 3
) -> bool:
    for attempt in range(1, attempts + 1):
        try:
            return _download_once(remote, target, opener)
        except (OSError, urllib.error.URLError) as error:
            if attempt == attempts:
                raise FetchError(f"{remote.path}: {error}") from error
            time.sleep(2**attempt)
    return False


def _download_once(remote: RemoteFile, target: Path, opener: Opener) -> bool:
    if target.exists():
        try:
            verify(remote, target)
            return False
        except FetchError:
            target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".part-")
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as out, opener(remote.url) as response:
            written = 0
            for chunk in iter(lambda: response.read(_CHUNK), b""):
                written += len(chunk)
                if written > remote.size:
                    raise FetchError(f"{remote.path}: larger than the pinned size")
                out.write(chunk)
        verify(remote, temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return True


def notice_text(entry: dict, remotes: list[RemoteFile]) -> str:
    lines = [
        f"## {entry['title']}",
        "",
        f"- Dataset: `{entry['name']}`",
        f"- Creators: {entry['creators']}",
        f"- Source: {entry['source_url']} (revision `{entry['revision']}`)",
        f"- License: {entry['license']} — {entry['license_url']}",
        f"- Attribution: {entry['attribution']}",
        f"- Citation: {entry['citation']}",
    ]
    if entry.get("notes"):
        lines.append(f"- Notes: {entry['notes']}")
    if entry["license"] in SHARE_ALIKE:
        lines.append(
            "- ShareAlike: keep this data and anything derived from it out of the MIT-licensed repository."
        )
    per_file = [remote for remote in remotes if remote.license]
    if per_file:
        lines += [
            "",
            "| File | License | Publisher attribution | Source |",
            "| --- | --- | --- | --- |",
        ]
        for remote in per_file:
            cells = (
                remote.path,
                remote.license,
                remote.attribution or "-",
                remote.source_url or "-",
            )
            lines.append(
                "| "
                + " | ".join(
                    cell.replace("|", "\\|").replace("\n", " ") for cell in cells
                )
                + " |"
            )
    return "\n".join(lines) + "\n"


def write_records(
    dest: Path,
    entry: dict,
    remotes: list[RemoteFile],
    selection: list[RemoteFile] | None = None,
) -> None:
    root = dest / entry["name"]
    record = {
        **{
            key: entry[key]
            for key in (
                "name",
                "title",
                "creators",
                "source_url",
                "revision",
                "license",
                "license_url",
                "attribution",
                "citation",
            )
        },
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "selection": [
            remote.path for remote in (selection if selection is not None else remotes)
        ],
        "files": [
            {
                key: value
                for key, value in remote.__dict__.items()
                if value is not None and key != "url"
            }
            for remote in remotes
        ],
    }
    local_path(root, "ATTRIBUTION.md").write_text(
        notice_text(entry, remotes), encoding="utf-8"
    )
    local_path(root, "SOURCE.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    sections = []
    for name in sorted({entry["name"], *(item["name"] for item in load_registry())}):
        folder = dest / name
        source, notice = folder / "SOURCE.json", folder / "ATTRIBUTION.md"
        if (
            not any(p.is_symlink() for p in (folder, source, notice))
            and source.is_file()
            and notice.is_file()
        ):
            sections.append(notice.read_text(encoding="utf-8"))
    header = (
        "# Benchmark dataset attributions\n\nGenerated by benchmarks/datasets/fetch.py. "
        "Keep this file with the data when sharing results that use it.\n\n"
    )
    local_path(dest, "ATTRIBUTION.md").write_text(
        header + "\n".join(sections), encoding="utf-8"
    )


def fetch(
    entry: dict,
    dest: Path,
    max_mb: float,
    limit: int | None,
    extra_include: list[str],
    opener: Opener = _open,
    log=print,
) -> list[RemoteFile]:
    if not math.isfinite(max_mb) or max_mb <= 0 or (limit is not None and limit < 0):
        raise FetchError(
            "expected a positive finite --max-mb and a nonnegative --limit"
        )
    if entry.get("disabled_reason"):
        raise FetchError(entry["disabled_reason"])
    if entry["kind"] == "huggingface":
        effective_limit = limit if limit is not None else entry.get("default_limit")
        remotes = plan_huggingface(entry, opener, effective_limit, extra_include)
    else:
        if extra_include:
            raise FetchError(
                f"{entry['name']}: --include only applies to Hugging Face datasets"
            )
        remotes = plan_files(entry)
    if not remotes:
        raise FetchError("no approved files matched the pinned revision")
    total = sum(remote.size for remote in remotes)
    log(
        f"{entry['name']}: {len(remotes)} files, {total / 1e6:.1f} MB, {entry['license']}"
    )
    if total > max_mb * 1e6:
        raise FetchError(
            f"{entry['name']}: {total / 1e6:.1f} MB exceeds --max-mb {max_mb:g}; "
            "raise --max-mb or lower --limit"
        )
    root = local_path(dest, entry["name"])
    source = local_path(root, "SOURCE.json")
    local_path(root, "ATTRIBUTION.md")
    local_path(dest, "ATTRIBUTION.md")
    # A different selection could leave files that the new attribution omits.
    if source.is_file():
        previous = json.loads(source.read_text(encoding="utf-8"))
        previous_selection = previous.get(
            "selection", [item["path"] for item in previous["files"]]
        )
        if previous["revision"] != entry["revision"] or set(previous_selection) != {
            remote.path for remote in remotes
        }:
            raise FetchError("selection or revision changed; choose a new --dest")
    targets = []
    for remote in remotes:
        if safe_relative(remote.path).parts[0].casefold() in {
            "source.json",
            "attribution.md",
        }:
            raise FetchError("a source file conflicts with local attribution")
        target = local_path(root, remote.path)
        targets.append((remote, target))
    try:
        for remote, target in targets:
            if download(remote, target, opener):
                log(f"  downloaded {remote.path}")
    except (FetchError, OSError):
        # Keep attribution for every verified file from this or an earlier attempt.
        retained = []
        for remote, target in targets:
            try:
                verify(remote, target)
            except (FetchError, OSError):
                continue
            retained.append(remote)
        if retained:
            write_records(dest, entry, retained, selection=remotes)
        raise
    write_records(dest, entry, remotes)
    return remotes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show approved datasets")
    run = sub.add_parser("fetch", help="download approved datasets")
    run.add_argument("names", nargs="*")
    run.add_argument("--group", choices=["text", "document", "all"])
    run.add_argument("--dest", type=Path, default=None)
    run.add_argument("--max-mb", type=float, default=100.0)
    run.add_argument(
        "--limit", type=int, default=None, help="cap per-file-licensed documents"
    )
    run.set_defaults(include=[])
    args = parser.parse_args(argv)
    entries = load_registry()
    if args.command == "list":
        for entry in entries:
            state = " (disabled)" if entry.get("disabled_reason") else ""
            print(
                f"{entry['name']:22s} {entry['group']:9s} {entry['license']:14s} {entry['source_url']}{state}"
            )
        return 0
    by_name = {entry["name"]: entry for entry in entries}
    unknown = [name for name in args.names if name not in by_name]
    if unknown:
        parser.error(f"not in the approved registry: {', '.join(unknown)}")
    chosen = [by_name[name] for name in args.names]
    if args.group:
        chosen += [
            entry
            for entry in entries
            if args.group in ("all", entry["group"])
            and not entry.get("disabled_reason")
            and entry not in chosen
        ]
    if not chosen:
        parser.error("name a dataset or pass --group")
    dest = (args.dest or default_dest()).expanduser().resolve()
    repo_root = HERE.parent.parent.resolve()
    if dest == repo_root or repo_root in dest.parents:
        parser.error("--dest must be outside the repository")
    failed = 0
    for entry in chosen:
        try:
            fetch(entry, dest, args.max_mb, args.limit, args.include)
        except (FetchError, OSError) as error:
            failed += 1
            message = str(error)
            if not message.startswith(f"{entry['name']}:"):
                message = f"{entry['name']}: {message}"
            print(f"error: {message}", file=sys.stderr)
    print(f"attributions: {dest / 'ATTRIBUTION.md'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
