"""Normalize archive metadata in a setuptools sdist before release checksumming."""

import argparse
import gzip
import os
import tarfile
import tempfile
from pathlib import Path


def normalize(path: Path, epoch: int) -> None:
    if not 0 <= epoch <= 0xFFFFFFFF:
        raise ValueError("SOURCE_DATE_EPOCH must fit the gzip timestamp field")
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        output = Path(directory) / path.name
        with (
            tarfile.open(path, "r:gz") as source,
            output.open("wb") as raw,
            gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=epoch
            ) as compressed,
            tarfile.open(
                fileobj=compressed, mode="w|", format=tarfile.PAX_FORMAT
            ) as target,
        ):
            for item in sorted(source, key=lambda member: member.name):
                if not (item.isfile() or item.isdir()):
                    raise ValueError(f"Unexpected sdist member type for {item.name}")
                data = source.extractfile(item) if item.isfile() else None
                item.mtime = epoch
                item.uid = item.gid = 0
                item.uname = item.gname = ""
                item.pax_headers = {}
                item.mode = 0o755 if item.isdir() or item.mode & 0o111 else 0o644
                target.addfile(item, data)
        output.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdist", type=Path)
    args = parser.parse_args()
    try:
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH", ""))
    except ValueError:
        parser.error("Set SOURCE_DATE_EPOCH to an integer timestamp in seconds")
    normalize(args.sdist, epoch)
