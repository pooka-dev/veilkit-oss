# Optional Veilkit native XLSX engines

Use `veilkit.documents.xlsx_bulk` to read and veil selected values in an XLSX workbook. Calamine reads the values and rust_xlsxwriter creates the masked output. The core persists and authenticates the keyset. In key mode, `mode="all"` veils whole text cells in Rust and `unveil` writes a workbook of restored values. `mode="detect"` applies the Python detector in batches. The exporter reads text cells only, so a call or policy that selects numbers raises `ValueError`; use `veilkit.documents.xlsx` to veil numeric cells. Length mode uses the Python batch callback for both scopes and restores the original workbook bytes.

Download the release wheel and `SHA256SUMS` that match your Veilkit version from [GitHub Releases](https://github.com/pooka-dev/veilkit-oss/releases), verify the checksum, and install the local `.whl` file alongside `veilkit[xlsx]==X.Y.Z`. Wheels target CPython 3.11 or later on Linux x64 and ARM64 (glibc 2.28 or later), macOS (universal2) and Windows x64.

To build from source, use Rust 1.94.1 or later, Python 3.11 or later, and `uvx`. Build the wheel from the repository root.

```sh
cargo test --locked --manifest-path native/xlsx/Cargo.toml
uvx --from maturin==1.13.3 maturin build --release --locked \
  --manifest-path native/xlsx/Cargo.toml \
  --interpreter python3 --out dist/native-xlsx
```

Set `bulk_wheel` to the built wheel path and install it alongside Veilkit. The stable ABI targets regular CPython 3.11 and later. Each built wheel targets a specific OS and architecture.

```sh
python -m pip install './packages/veilkit[xlsx,encryption]' "$bulk_wheel"
```

```python
from veilkit import SQLiteKeysetStore
from veilkit.documents import xlsx_bulk


def mask_table(source_xlsx: bytes, key: bytes):
    store = SQLiteKeysetStore("keysets.sqlite3", key=key)
    return xlsx_bulk.veil(source_xlsx, store, columns=(2, 4), mode="all")


def restore_table(masked_xlsx: bytes, keyset_id: str, key: bytes) -> bytes:
    store = SQLiteKeysetStore("keysets.sqlite3", key=key)
    return xlsx_bulk.unveil(masked_xlsx, keyset_id, store)
```

Supply the same 32-byte key from your secret manager when masking and restoring. Use this export for cell values. The standard `veilkit.documents.xlsx` adapter supports editing workbooks with formulas and formatting.

## Edit an existing workbook

The same wheel includes umya-spreadsheet for scoped edits to existing XLSX files. Select it for both operations.

```python
from veilkit.documents import xlsx

masked = xlsx.veil(source_xlsx, store, columns=(2, 4), engine="umya")
restored = xlsx.unveil(masked.data, masked.keyset_id, store, engine="umya")
```

The adapter prunes unused shared strings and invalidates text formula caches before returning the workbook.
Use `xlsx.veil(..., mode="all_cells")` with the default openpyxl engine to veil populated cells of every supported type in scope.
