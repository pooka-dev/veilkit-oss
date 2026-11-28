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

from veilkit import SQLiteKeysetStore, detect, unveil, veil

source = "연락처 010-0000-0000, demo@example.com"
assert [match.kind for match in detect(source)] == ["PHONE", "EMAIL"]
key = token_bytes(32)

with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = veil(source, SQLiteKeysetStore(db, key=key))
    print(masked.text)

    reopened = SQLiteKeysetStore(db, key=key)
    assert unveil(masked.text, masked.keyset_id, reopened) == source
    print("Exact restoration verified")
```

```sh
python quickstart.py
```

SQLite keysets use AES-256-GCM by default. Install `[encryption]` and supply a 32-byte random key. For later restoration, retain the masked text, keyset ID, and database. Keep the key separately in an OS keychain or secrets manager.

`SQLiteKeysetStore(path, plaintext=True)` explicitly opts into plaintext and can reopen legacy plaintext files. Use `migrate_keyset_store(old_path, new_path, key=key)` to copy a legacy database to a new encrypted file while preserving keyset IDs.

`[rocksdb]` adds an encrypted, single-instance-per-directory backend. Use `unveil_with_spans` for offsets and `veilkit.prose.ProsePolisher` for optional grammar repair in rewritten prose.

`detect_pii`, `pseudonymize`, `restore`, and `restore_with_spans` remain available as compatibility aliases. The reversible file adapters also accept both names, and `unveil` can use existing keysets.

## Choose what to veil

By default, `detect` and `veil` look for email addresses, Korean phone numbers, resident and business registration numbers, payment cards, IPv4 addresses, and context-based matches for Korean bank accounts and passports.

- Supply `dictionary=DictionaryMatcher([...])` for known names, addresses, and organization-specific identifiers. Install `veilkit[dictionary]`.
- Set `nouns=True` to veil Korean common, proper, and dependent nouns tagged by Kiwi. Install `kiwipiepy` separately for local analysis. [Kiwi documentation](https://bab2min.github.io/kiwipiepy/)
- Set `numbers=True` to veil spans written with Unicode decimal digits, including signed values, grouped decimals, and scientific notation.

The options can be combined and apply to supported text in the reversible file adapters' detection modes. When an AI needs to summarize meaning, compare amounts, or calculate totals, prefer structured detection with a dictionary or a targeted column range. General noun and number masking removes information needed for those tasks.

Addresses and postal codes, dates of birth, employee and customer IDs, and health or financial records linked to a person are additional candidates for protection. Use a known dictionary or select the relevant fields. [NIST guidance on identifying personal information](https://csrc.nist.gov/pubs/sp/800/122/final)

## Formats and options

| Format | Install | Scope |
| --- | --- | --- |
| XLSX | `[xlsx]` | Scoped cell editing. A native wheel adds `engine="umya"` and `veilkit.xlsx_bulk` for values-only export. |
| DOCX | `[docx]` | Text in supported paragraphs, tables, headers and footers. |
| HWPX | `[hwpx]` | Native OWPML section text and stale preview cleanup. |
| CSV and Markdown | Native format wheel | Scoped CSV fields and literal CommonMark prose. |
| Image | `[image]` | Permanent redaction of explicit pixel regions. |

Korean grammar repair also uses Kiwi. PDF and automatic OCR are in development. PPTX and binary HWP are unsupported. [Native XLSX build](native/xlsx/README.md) · [Native CSV, Markdown and PNG build](native/formats/README.md)

Import the DOCX adapter with `from veilkit import docx` and call `docx.veil(path.read_bytes(), store)`. Write `result.data` and save `result.keyset_id`. Call `docx.unveil(result.data, result.keyset_id, store)` with the same store.

### Veil XLSX data rows

```python
from veilkit import xlsx

masked = xlsx.veil(source_xlsx, store, mode="all_cells", header_rows=1)
restored = xlsx.unveil(masked.data, masked.keyset_id, store)
```

With the default openpyxl engine, `mode="all_cells"` veils every populated cell below the headers, including numbers, dates, booleans, errors, and formulas. `unveil` restores the value and its cell type from each complete token. Where needed, it adjusts the number format to preserve the restored type. Set `sheet`, `rows`, or `columns` to narrow the scope. Review comments, links, validation dropdowns, chart caches, and other workbook metadata separately before sharing.

`mode="all"` covers whole text cells. In detection mode, `numbers=True` also veils numeric cells with openpyxl. The optional umya and bulk engines apply detection options to text cells.

## Performance

See the [performance report](PERFORMANCE.md) for macOS P95 latency, CPU-only memory measurements, and the workloads behind them.

## Develop

```sh
uv run --locked --package veilkit --all-extras python -m unittest discover -s packages/veilkit/tests
uv build --package veilkit
```

## Releases

Build and release instructions for GitHub, TestPyPI and PyPI are in the [release guide](RELEASING.md).

## License

Veilkit is [MIT licensed](LICENSE). Optional Python dependencies are installed separately under their own terms. The native wheels include notices for their Rust dependencies. [Third-party licenses](THIRD_PARTY_NOTICES.md)
