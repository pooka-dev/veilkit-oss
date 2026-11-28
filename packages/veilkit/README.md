# veilkit

Detect structured PII in plain text, replace it with scoped tokens, and restore it from a local keyset. The base package uses the Python 3.11+ standard library.

Optional extras add XLSX, PDF, DOCX, HWPX, and image adapters. `[all]` installs these base adapters and keyset encryption. Install `[dictionary]`, `[pdf-oxide]` or `[docx-oxide]` to enable their optional engine selectors. CSV, Markdown and the Rust PNG engine use a separate native format wheel. The image adapter is in development. Install `[ocr]` for automatic Apple Vision on macOS and RapidOCR ONNX word regions on Windows and Linux. RapidOCR requires two locally provisioned ONNX models. PPTX is deferred, and binary HWP is excluded. The `[pdf]`, `[pdf-oxide]`, and `[all]` extras install PyMuPDF under AGPL-3.0 or Artifex commercial terms.

SQLite keysets use AES-256-GCM by default. Install `veilkit[encryption]` and open `SQLiteKeysetStore(path, key=key)` with a 32-byte random key from an OS keychain or secrets manager. Use the same key to reopen the store and keep it separate from the database and backups. `SQLiteKeysetStore(path, plaintext=True)` explicitly selects plaintext and can reopen legacy plaintext files. `migrate_keyset_store(old_path, new_path, key=key)` copies a legacy database into a new encrypted file while preserving keyset IDs.

**RocksDB is a single-instance option.** Install `veilkit[rocksdb]` for repeated encrypted reads and writes with `RocksDBKeysetStore(directory, key=key)`. Each database directory supports one open store instance in one process at a time. Threads in that process can share the instance. Use `store.create_checkpoint(backup_directory)` for a point-in-time encrypted backup of an open store. Pass `backend="rocksdb"` to `migrate_keyset_store` to copy and verify an existing SQLite store in a new directory.

SQLite is the default storage choice for POOKA. Applications pass a store explicitly to the Veilkit API. Independent local processes can use the same encrypted SQLite keyset file. To use another database, provide an adapter that implements `KeysetStore` and pass it as `store` to the text and document APIs.

Use `restore_with_spans` to get exact text and offsets. For edited prose, `veilkit.prose.ProsePolisher` can optionally repair adjacent particles or articles using confirmed pronunciation. Install `[polish-ko]` for Korean analysis.

See the [veilkit repository](https://github.com/pooka-dev/veilkit-oss) for the quickstart and roadmap.
