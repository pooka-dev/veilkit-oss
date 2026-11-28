# Veilkit

[English](README.md) | [한국어](README.ko.md)

Veilkit is a local Python library for reversible pseudonymization of text and documents. It detects structured PII, including Korean identifiers, replaces it with scoped tokens, and restores the original values from a local keyset. Image redaction overwrites selected pixels.

Veilkit is in early development (`0.x`). Public APIs may change.

## Install

Use Python 3.11 or later. Run these commands from a checkout of this repository.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install './packages/veilkit[encryption]'
```

On Windows PowerShell, activate the environment with `.\.venv\Scripts\Activate.ps1`. Install `./packages/veilkit` for the standard-library text core, or install `./packages/veilkit[all]` for the base format adapters and keyset encryption. Extras can be combined, for example `./packages/veilkit[encryption,docx,hwpx]`.

## Run the quickstart

Save this as `quickstart.py`.

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from veilkit import SQLiteKeysetStore, detect_pii, pseudonymize, restore

source = "연락처 010-0000-0000, demo@example.com"
assert [match.kind for match in detect_pii(source)] == ["PHONE", "EMAIL"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = pseudonymize(source, SQLiteKeysetStore(db, key=key))
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert restore(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

```sh
python quickstart.py
```

SQLite keysets use AES-256-GCM by default. Install `[encryption]` and supply a 32-byte random key. For later restoration, retain the masked text, keyset ID, and database. Keep the key separately in an OS keychain or secrets manager.

`SQLiteKeysetStore(path, plaintext=True)` explicitly opts into plaintext and can reopen legacy plaintext files. Use `migrate_keyset_store(old_path, new_path, key=key)` to copy a legacy database to a new encrypted file while preserving keyset IDs.

`[rocksdb]` adds an encrypted, single-instance-per-directory backend. Use `restore_with_spans` for offsets and `veilkit.prose.ProsePolisher` for optional grammar repair in rewritten prose.

## Formats and options

| Format | Install | Scope |
| --- | --- | --- |
| XLSX | `[xlsx]` | Scoped cell editing. A native wheel adds `engine="umya"` and `veilkit.xlsx_bulk` for values-only export. |
| DOCX | `[docx]` | Text in supported paragraphs, tables, headers and footers. |
| HWPX | `[hwpx]` | Native OWPML section text and stale preview cleanup. |
| CSV and Markdown | Native format wheel | Scoped CSV fields and literal CommonMark prose. |
| Image | `[image]` | Permanent redaction of explicit pixel regions. |

`[dictionary]` adds literal dictionary matching. Korean grammar repair uses a separately installed Kiwi analyzer. PDF and automatic OCR are in development. PPTX and binary HWP are unsupported. [Native XLSX build](native/xlsx/README.md) · [Native CSV, Markdown and PNG build](native/formats/README.md)

Import the DOCX adapter with `from veilkit import docx` and call `docx.pseudonymize(path.read_bytes(), store)`. Write `result.data` and save `result.keyset_id`. Call `docx.restore(result.data, result.keyset_id, store)` with the same store.

### DOCX performance

In a synthetic 200-paragraph round trip on macOS ARM64 (Apple M2 Pro), P95 was **31.81 ms** with python-docx, with 20/20 output checks passing. The timed path includes encrypted SQLite keyset storage and restoration.

## Develop

```sh
uv run --locked --package veilkit --all-extras python -m unittest discover -s packages/veilkit/tests
uv build --package veilkit
```

## Releases

Build and release instructions for GitHub, TestPyPI and PyPI are in the [release guide](RELEASING.md).

## License

Veilkit is [MIT licensed](LICENSE). Optional Python dependencies are installed separately under their own terms. The native wheels include notices for their Rust dependencies. [Third-party licenses](THIRD_PARTY_NOTICES.md)
