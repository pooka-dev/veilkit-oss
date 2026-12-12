# Veilkit

[English](README.md) | [한국어](README.ko.md)

Veilkit is a local Python library that veils sensitive values in text, documents, and images on CPU-only machines with no GPU required. Keysets restore the original values or files.

Veilkit is in early development (`0.x`). Public APIs may change.

## Install

Python 3.11 or later. From a repository checkout, run:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install './packages/veilkit[encryption]'
```

On Windows PowerShell, activate the environment with `.\.venv\Scripts\Activate.ps1`.

Add extras for the formats you need, for example `'./packages/veilkit[encryption,docx,image]'`, or use `[all]`. [Versioned installs](RELEASING.md#build-and-release-on-github)

## Performance

Measured on macOS ARM64 (Apple M2 Pro), CPython 3.12.7, CPU only. P95 latency, round trips include encrypted keyset write and restoration.

| Workload | P95 |
| --- | ---: |
| Detection, ~1 MiB text with no matches | 0.38 ms |
| DOCX round trip, 200 paragraphs | 31.8 ms |
| PPTX round trip, 25 slides | 35.1 ms |
| XLSX values-only export, 20,000 rows (Rust) | 1.38 s |
| CSV round trip, 20,000 rows (Rust) | 77.4 ms |
| Image redaction, 1080p (Rust) | 12.7 ms |

One 100,000-row XLSX values-only export peaks at 242 MB (Rust) in a 1 GB, two-core container with no GPU. [Full performance report](PERFORMANCE.md)

## Run the quickstart

### Text

Save as `quickstart.py` and run `python -X utf8 quickstart.py`.

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from veilkit import Policy, SQLiteKeysetStore, detect, unveil, veil

source = "Call +1 202-555-0134 or demo@example.com. 연락처 010-0000-0000"
assert [match.kind for match in detect(source)] == ["PHONE", "EMAIL"]
# The default rules are universal. Policy.kr() adds Korean phone and ID formats.
policy = Policy.kr()
assert [match.kind for match in detect(source, policy=policy)] == ["PHONE", "EMAIL", "PHONE"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = veil(source, SQLiteKeysetStore(db, key=key), policy=policy)
    assert "010-0000-0000" not in masked.text and "demo@example.com" not in masked.text
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert unveil(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

Keep the masked output, keyset ID, and database. Store the key separately, for example in an OS keychain.

### Documents

Requires `[docx]`. `store` is an open keyset store, such as `SQLiteKeysetStore("keysets.sqlite3", key=key)`. XLSX, PPTX, HWPX, PDF, CSV, and Markdown adapters follow the same `veil` / `unveil` pattern. Adapters apply the universal rules by default; pass `policy=Policy.kr()` to also mask Korean phone and ID formats.

```python
from pathlib import Path

from veilkit.documents import docx

masked = docx.veil(Path("input.docx").read_bytes(), store)
Path("masked.docx").write_bytes(masked.data)
restored = docx.unveil(masked.data, masked.keyset_id, store)
```

### Images

Requires `[image]`. Cover explicit pixel regions and restore them with the same `store`.

```python
from pathlib import Path

from veilkit import image

source_image = Path("input.png").read_bytes()
regions = [image.Region(left=20, top=30, right=120, bottom=60)]
masked = image.veil(source_image, store, regions=regions)
assert image.unveil(masked.data, masked.keyset_id, store) == source_image
```

## Supported formats

| Format | Extra |
| --- | --- |
| Text | none |
| DOCX, PPTX, HWPX, XLSX | `[docx]`, `[pptx]`, `[hwpx]`, `[xlsx]` |
| PDF (image-only output) | `[pdf]` |
| CSV, Markdown | `veilkit-native-formats` (same version as Veilkit) |
| PNG, JPEG, WebP | `[image]` |

Detection policies, length mode, LLM requests, OCR, and other options are in the [guide](GUIDE.md).

## Develop

```sh
uv run --locked --package veilkit --all-extras python scripts/test_python.py
uv build --package veilkit
```

Details are in the [guide](GUIDE.md#develop). Releases: [release guide](RELEASING.md).

## License

[MIT](LICENSE). [Third-party licenses](THIRD_PARTY_NOTICES.md)
