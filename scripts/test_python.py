import hashlib
import ssl
import sys
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import certifi
from nltk import data, pos_tag

_MODEL = "averaged_perceptron_tagger_eng"
_MODEL_URL = (
    "https://raw.githubusercontent.com/nltk/nltk_data/"
    f"304a3c5432dd2fe08ae8b436dc6eec54c3593445/packages/taggers/{_MODEL}.zip"
)
_MODEL_SHA256 = "6025f530624335c67d6547d44757b357b4e79bae030a0383e9887a92c1718f0b"


def _prepare_model(data_dir: Path) -> Path:
    archive = data_dir / "taggers" / f"{_MODEL}.zip"
    if archive.is_file():
        with archive.open("rb") as cached:
            if hashlib.file_digest(cached, "sha256").hexdigest() == _MODEL_SHA256:
                return archive

    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    with urlopen(_MODEL_URL, timeout=30, context=context) as response:
        model = response.read(2 * 1024 * 1024)
    if hashlib.sha256(model).hexdigest() != _MODEL_SHA256:
        raise ValueError(f"SHA-256 mismatch for the NLTK model {_MODEL}")

    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive.parent.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=archive.parent) as directory:
        download = Path(directory) / archive.name
        download.touch(mode=0o600)
        download.write_bytes(model)
        download.replace(archive)
    return archive


if __name__ == "__main__":
    if find_spec("kiwipiepy") is None:
        raise SystemExit("Install the Veilkit dev dependency group before running tests.")

    data_dir = Path(sys.prefix) / "share" / "veilkit" / "nltk_data"
    archive = _prepare_model(data_dir)
    data.path[:] = [str(data_dir)]
    model = data.find(f"taggers/{_MODEL}/")
    if (
        not isinstance(model, data.ZipFilePathPointer)
        or Path(model.zipfile.filename).resolve() != archive.resolve()
    ):
        raise SystemExit(f"Move {model} out of {data_dir} to use the pinned model.")
    pos_tag(["Veilkit"], lang="eng")

    tests = Path(__file__).resolve().parents[1] / "packages" / "veilkit" / "tests"
    unittest.main(
        module=None,
        argv=[sys.argv[0], "discover", "-s", str(tests), *sys.argv[1:]],
    )
