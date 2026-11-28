# Optional Veilkit native XLSX engines

Use `veilkit.xlsx_bulk` to read an XLSX workbook, pseudonymize or restore selected values, and write a freshly generated XLSX. Calamine reads the values and rust_xlsxwriter creates the output. The core persists and authenticates the keyset. `mode="all"` masks whole text cells in Rust. `mode="pii"` applies the existing detector in Python batches between the Rust reader and writer.

Use Rust 1.94.1 or later, Python 3.11 or later, and `uvx`. Build the wheel from the repository root.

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
from veilkit import SQLiteKeysetStore, xlsx_bulk


def mask_table(source_xlsx: bytes, key: bytes):
    store = SQLiteKeysetStore("keysets.sqlite3", key=key)
    return xlsx_bulk.pseudonymize(source_xlsx, store, columns=(2, 4), mode="all")


def restore_table(masked_xlsx: bytes, keyset_id: str, key: bytes) -> bytes:
    store = SQLiteKeysetStore("keysets.sqlite3", key=key)
    return xlsx_bulk.restore(masked_xlsx, keyset_id, store)
```

Supply the same 32-byte key from your secret manager when masking and restoring. Use this export for cell values. The standard `veilkit.xlsx` adapter supports editing workbooks with formulas and formatting.

## Edit an existing workbook

The same wheel includes umya-spreadsheet for scoped edits to existing XLSX files. Select it for both operations.

```python
from veilkit import xlsx

masked = xlsx.pseudonymize(source_xlsx, store, columns=(2, 4), engine="umya")
restored = xlsx.restore(masked.data, masked.keyset_id, store, engine="umya")
```

The adapter prunes unused shared strings and invalidates text formula caches before returning the workbook.

## Replay the workbook benchmark

Run the verified public API replay from the repository root. The locked development group provides XlsxWriter for synthetic fixture generation.

```sh
uv run --locked --package veilkit --extra all --with "$bulk_wheel" \
  python -m benchmarks.format_engine_replay --rows 2000 --samples 3 --warmups 1 \
  --out /tmp/veilkit-format-replay.json
```
