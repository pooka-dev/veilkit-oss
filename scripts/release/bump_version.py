"""Print a git-apply compatible version patch. The checkout is always read-only."""

import argparse
import difflib
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION = re.compile(rf"({NUMBER}\.{NUMBER}\.{NUMBER})(?:rc({NUMBER}))?")


def release_files(version, rust_version):
    yield "packages/veilkit/pyproject.toml", "[project]", "veilkit", version
    yield "uv.lock", "[[package]]", "veilkit", version
    for crate in ("formats", "xlsx"):
        name = f"veilkit-native-{crate}"
        yield f"native/{crate}/pyproject.toml", "[project]", name, version
        yield f"native/{crate}/Cargo.toml", "[package]", name, rust_version
        yield f"native/{crate}/Cargo.lock", "[[package]]", name, rust_version


def edit(text, table, name, version):
    sections = re.split(r"(?=^\[)", text, flags=re.MULTILINE)
    matches = 0
    for i, section in enumerate(sections):
        if section.partition("\n")[0] != table:
            continue
        data = tomllib.loads(section)[table.strip("[]")]
        entry = data[0] if table == "[[package]]" else data
        if entry.get("name") != name:
            continue
        pattern = rf'^version = "{re.escape(entry["version"])}"$'
        sections[i], count = re.subn(
            pattern, f'version = "{version}"', section, flags=re.MULTILINE
        )
        matches += count
    if matches != 1:
        raise ValueError(
            f"Expected one static version for {table} {name}, found {matches}"
        )
    return "".join(sections)


def version_order(match):
    base, rc = match.groups()
    return tuple(map(int, base.split("."))), rc is None, int(rc or 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", help="proposed stable or rc version")
    parser.add_argument("--dry-run", action="store_true", help="print diff (default)")
    parser.add_argument("--allow-downgrade", action="store_true", help="allow a lower version")
    args = parser.parse_args()
    match = VERSION.fullmatch(args.version)
    if not match:
        parser.error("Expected X.Y.Z or X.Y.ZrcN without leading zeros")
    current = tomllib.loads(
        (ROOT / "packages/veilkit/pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    current_match = VERSION.fullmatch(current)
    if not current_match:
        parser.error("Current VeilKit version must use X.Y.Z or X.Y.ZrcN")
    if not args.allow_downgrade and version_order(match) < version_order(current_match):
        parser.error(f"{args.version} is lower than {current}; use --allow-downgrade to allow it")
    base, rc = match.groups()
    patch = []
    for path, table, name, version in release_files(
        args.version, f"{base}-rc.{rc}" if rc else base
    ):
        before = (ROOT / path).read_text(encoding="utf-8")
        after = edit(before, table, name, version)
        patch.extend(
            difflib.unified_diff(
                before.splitlines(True),
                after.splitlines(True),
                f"a/{path}",
                f"b/{path}",
            )
        )
    sys.stdout.writelines(patch)


if __name__ == "__main__":
    main()
