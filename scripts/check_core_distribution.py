"""Verify the core release files in fresh environments outside the checkout."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

OFFLINE = """
import sys

def reject_external_activity(event, args):
    if event.startswith("socket.") or event in {
        "subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.spawn", "os.startfile",
    }:
        raise AssertionError(f"Offline SDK invoked {event}")

sys.addaudithook(reject_external_activity)
"""

CORE_SMOKE = """
from importlib.metadata import version
from pathlib import Path
import sys

import veilkit

assert version("veilkit") == sys.argv[1]
assert Path(veilkit.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
source = "연락처 010-0000-0000, demo@example.com"
assert [(source[m.start:m.end], m.kind) for m in veilkit.detect(source)] == [
    ("demo@example.com", "EMAIL")
]
policy = veilkit.Policy.kr()
assert [(source[m.start:m.end], m.kind) for m in veilkit.detect(source, policy=policy)] == [
    ("010-0000-0000", "PHONE"), ("demo@example.com", "EMAIL")
]
assert not {"onnxruntime", "torch", "tensorflow", "cupy"}.intersection(sys.modules)
"""

ENCRYPTED_SMOKE = """
from secrets import token_bytes

from veilkit import KeysetAuthenticationError, SQLiteKeysetStore, unveil, veil

db = Path("keysets.sqlite3")
key = token_bytes(32)
masked = veil(source, SQLiteKeysetStore(db, key=key), policy=policy)
assert masked.text.startswith("연락처 ")
assert "010-0000-0000" not in masked.text and "demo@example.com" not in masked.text
assert unveil(masked.text, masked.keyset_id, SQLiteKeysetStore(db, key=key)) == source
try:
    wrong_key = bytes(byte ^ 1 for byte in key)
    unveil(masked.text, masked.keyset_id, SQLiteKeysetStore(db, key=wrong_key))
except KeysetAuthenticationError:
    pass
else:
    raise AssertionError("Restoration accepted the wrong encryption key")
"""


def verified_core_files(directory: Path, version: str) -> tuple[Path, Path]:
    checksums = (directory / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    wheel = directory / f"veilkit-{version}-py3-none-any.whl"
    sdist = directory / f"veilkit-{version}.tar.gz"
    for asset in (wheel, sdist):
        actual = hashlib.sha256(asset.read_bytes()).hexdigest()
        entries = [line for line in checksums if line.partition("  ")[2] == asset.name]
        if entries != [f"{actual}  {asset.name}"]:
            raise ValueError(
                f"Missing, duplicate, or incorrect checksum for {asset.name}"
            )
    return wheel, sdist


def fresh_python(directory: Path) -> Path:
    subprocess.run([sys.executable, "-Im", "venv", directory], check=True)
    if os.name == "nt":
        return directory / "Scripts" / "python.exe"
    return directory / "bin" / "python"


def run_pip(python: Path, directory: Path, *args: str | Path) -> None:
    subprocess.run(
        [python, "-Im", "pip", "--isolated", "--disable-pip-version-check", *args],
        cwd=directory,
        check=True,
    )


def check_readme_quickstarts(python: Path, directory: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    for relative in ("README.md", "README.ko.md", "packages/veilkit/README.md"):
        readme = (root / relative).read_text(encoding="utf-8")
        example = re.search(r"^```python\n(.+?)^```$", readme, re.MULTILINE | re.DOTALL)
        if example is None:
            raise ValueError(f"Missing Python quickstart in {relative}")
        print(f"Checking the {relative} quickstart", flush=True)
        subprocess.run(
            [python, "-I", "-X", "utf8", "-c", OFFLINE + example[1]],
            cwd=directory,
            check=True,
        )


def check_cpu_dependencies(python: Path, wheel: Path, wheelhouse: Path) -> None:
    print("Checking the resolved dependencies of all and Office extras", flush=True)
    run_pip(
        python,
        wheel.parent,
        "download",
        "--only-binary=:all:",
        "--dest",
        wheelhouse,
        f"./{wheel.name}[all,docx,hwpx,pptx,xlsx]",
    )
    resolved = sorted(wheelhouse.glob("*.whl"))
    packages = {
        file.name.split("-", 1)[0].lower().replace("_", "-") for file in resolved
    }
    runtimes = {
        "torch",
        "tensorflow",
        "tensorflow-gpu",
        "onnxruntime-gpu",
        "cupy",
        "tensorrt",
    }
    accelerated = sorted(
        name
        for name in packages
        if name in runtimes
        or name.startswith(
            (
                "nvidia-",
                "cuda-",
                "cupy-",
                "onnxruntime-gpu-",
                "tensorrt-",
            )
        )
    )
    if accelerated:
        raise ValueError(
            f"CPU installation includes acceleration packages: {', '.join(accelerated)}"
        )
    model_suffixes = {".onnx", ".safetensors", ".pt", ".pth", ".engine", ".tflite"}
    for file in [wheel, *(entry for entry in resolved if entry.name != wheel.name)]:
        with ZipFile(file) as package:
            if any(
                Path(name).suffix.lower() in model_suffixes
                for name in package.namelist()
            ):
                raise ValueError(
                    f"CPU installation includes model weights in {file.name}"
                )


# Packaged lexicons hold MIT entries, US federal public data and factual names only.
CORE_LICENSE = "MIT"


def check_core_metadata(wheel: Path) -> None:
    # Context lexicons are runtime data for the core detector.
    lexicons = {
        f"veilkit/_lexicons/{name}"
        for name in ("SOURCES.json", "generic.tsv", "kr_financial.tsv", "en_financial.tsv")
    }
    package_data = lexicons | {"veilkit/py.typed"}
    metadata_dir = wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info"
    metadata_files = {
        f"{metadata_dir}/{name}"
        for name in (
            "licenses/LICENSE",
            "licenses/THIRD_PARTY_NOTICES.txt",
            "METADATA",
            "WHEEL",
            "RECORD",
            "top_level.txt",
        )
    }
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{metadata_dir}/METADATA"))
        members = set(archive.namelist())
        if missing := package_data - members:
            raise ValueError(f"Missing core wheel data: {', '.join(sorted(missing))}")
        if f"{metadata_dir}/licenses/THIRD_PARTY_NOTICES.txt" not in members:
            raise ValueError("Missing core wheel data notices")
        if metadata.get("License-Expression") != CORE_LICENSE:
            raise ValueError(f"Unexpected core wheel license: {metadata.get('License-Expression')}")
        for name in sorted(members):
            if name.endswith("/"):
                continue
            if name.startswith("veilkit/") and name.endswith(".py"):
                continue
            if name in metadata_files or name in package_data:
                continue
            raise ValueError(f"Unexpected core wheel payload: {name}")
    if "ner" in (metadata.get_all("Provides-Extra") or []):
        raise ValueError("Core wheel declares a NER extra")
    for requirement in metadata.get_all("Requires-Dist") or []:
        package, _, marker = requirement.partition(";")
        if not re.fullmatch(r'\s*extra == "[a-z0-9-]+"', marker):
            raise ValueError(f"Expected an extra-only requirement: {requirement}")
        if re.match(
            r"(?:onnxruntime|onnx|torch|transformers|tensorflow|spacy|flair)\b",
            package,
            re.IGNORECASE,
        ):
            raise ValueError(f"Unexpected ML runtime requirement: {requirement}")


def check_core_distribution(
    directory: Path, version: str, *, core_only: bool = False
) -> None:
    wheel, sdist = verified_core_files(directory.resolve(), version)
    check_core_metadata(wheel)
    with TemporaryDirectory(prefix="veilkit-release-") as temporary:
        work = Path(temporary)
        python = fresh_python(work / "core")
        print("Checking the dependency-free wheel offline", flush=True)
        report = work / "core-install.json"
        run_pip(
            python,
            work,
            "install",
            "--no-index",
            "--ignore-installed",
            "--report",
            report,
            wheel,
        )
        packages = [
            item["metadata"]["name"]
            for item in json.loads(report.read_text(encoding="utf-8"))["install"]
        ]
        if packages != ["veilkit"]:
            raise ValueError(f"Core wheel resolved unexpected dependencies: {packages}")
        subprocess.run(
            [python, "-I", "-X", "utf8", "-c", OFFLINE + CORE_SMOKE, version],
            cwd=work,
            check=True,
        )
        tests = Path(__file__).resolve().parents[1] / "packages/veilkit/tests"
        for name in (
            "test_public_layout.py",
            "test_text_review_projection.py",
        ):
            subprocess.run(
                [python, "-Im", "unittest", "discover", "-s", tests, "-p", name],
                cwd=work,
                check=True,
            )
        if core_only:
            print(f"Installed core wheel passed on Python {sys.version.split()[0]}.")
            return
        check_cpu_dependencies(python, wheel, work / "office-wheels")

        for artifact in (wheel, sdist):
            print(f"Checking encrypted restoration from {artifact.name}", flush=True)
            case = work / artifact.name
            case.mkdir()
            python = fresh_python(case / "venv")
            run_pip(
                python,
                artifact.parent,
                "install",
                "--no-cache-dir",
                f"./{artifact.name}[encryption]",
            )
            run_pip(python, case, "check")
            subprocess.run(
                [
                    python,
                    "-I",
                    "-X",
                    "utf8",
                    "-c",
                    OFFLINE + CORE_SMOKE + ENCRYPTED_SMOKE,
                    version,
                ],
                cwd=case,
                check=True,
            )
            if artifact == wheel:
                check_readme_quickstarts(python, case)
    print(
        f"Veilkit {version} wheel and sdist passed on Python {sys.version.split()[0]}."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, help="directory with release assets and SHA256SUMS"
    )
    parser.add_argument(
        "version", help="expected package version, without the leading v"
    )
    parser.add_argument(
        "--core-only",
        action="store_true",
        help="Run the offline base wheel, public layout and projection checks",
    )
    arguments = parser.parse_args()
    check_core_distribution(
        arguments.directory, arguments.version, core_only=arguments.core_only
    )
