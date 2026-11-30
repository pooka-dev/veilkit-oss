"""Verify the installed macOS arm64 packages used by the frozen CPU model."""

import argparse
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path

PACKAGE_HASHES = {
    "numpy": "57e02ad305c792e2fc3f0ece249917860f160a5613a53fa8847a9d1171906285",
    "onnxruntime": "a2692eab19a3688d62f2d4678722c4362c54a91c8aaac4322841bf5ef06a646d",
    "tokenizers": "e8fdcb74e5f9208ea2a766a608113268875d27f74fbaee9de38e0b0e2c940ca9",
}


def tree_hash(root):
    digest = sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in runtime package: {relative}")
        if path.is_file():
            digest.update(relative.as_posix().encode("utf-8") + b"\0")
            digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_import(name, package):
    spec = find_spec(name)
    if spec is None or spec.origin is None:
        raise ValueError(f"Missing import: {name}")
    if Path(spec.origin).resolve() != (package / "__init__.py").resolve():
        raise ValueError(f"Import does not resolve to the selected path: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site-packages", type=Path, required=True)
    parser.add_argument("--veilkit-source", type=Path, required=True)
    args = parser.parse_args()
    check_import("veilkit", args.veilkit_source / "veilkit")
    for name, expected in PACKAGE_HASHES.items():
        package = args.site_packages / name
        check_import(name, package)
        if tree_hash(package) != expected:
            raise ValueError(f"Installed package hash mismatch: {name}")
        print(f"{name} {expected}")


if __name__ == "__main__":
    main()
