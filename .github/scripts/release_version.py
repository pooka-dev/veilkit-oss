import argparse
import re
import tomllib
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Check Veilkit release versions.")
    parser.add_argument("--tag")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    core_path = root / "packages/veilkit/pyproject.toml"
    version = tomllib.loads(core_path.read_text(encoding="utf-8"))["project"]["version"]
    number = r"(?:0|[1-9][0-9]*)"
    match = re.fullmatch(rf"({number}\.{number}\.{number})(?:rc({number}))?", version)
    if match is None:
        parser.error("Expected a version like 0.1.0 or 0.1.0rc1.")
    if args.tag is not None and args.tag != f"v{version}":
        parser.error(f"The package version {version} requires the tag v{version}.")

    base, candidate = match.groups()
    rust_version = base if candidate is None else f"{base}-rc.{candidate}"
    for crate in ("formats", "xlsx"):
        for manifest, section, expected in (
            ("pyproject.toml", "project", version),
            ("Cargo.toml", "package", rust_version),
        ):
            relative = Path("native") / crate / manifest
            declared = tomllib.loads((root / relative).read_text(encoding="utf-8"))
            if declared[section]["version"] != expected:
                parser.error(f"Expected version {expected} in {relative}.")

    print(version)


if __name__ == "__main__":
    main()
