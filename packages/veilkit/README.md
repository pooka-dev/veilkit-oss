# veilkit

Use `detect` to find sensitive spans, `veil` to mask them, and `unveil` to recover the originals from a local keyset. `detect_pii`, `pseudonymize`, and `restore` remain available during migration. The base package uses the Python 3.11+ standard library.

Optional extras add XLSX, DOCX, PPTX, HWPX, and image masking and restoration. `[all]` installs these adapters and keyset encryption. `[dictionary]` enables literal dictionary matching. CSV, Markdown and the Rust PNG engine use a separate native format wheel. PDF and automatic OCR are in development. Binary HWP is unsupported.

SQLite keysets use AES-256-GCM by default. Install `veilkit[encryption]` and open `SQLiteKeysetStore(path, key=key)` with a 32-byte random key from an OS keychain or secrets manager. Use the same key to reopen the store and keep it separate from the database and backups. `SQLiteKeysetStore(path, plaintext=True)` explicitly selects plaintext and can reopen legacy plaintext files. `migrate_keyset_store(old_path, new_path, key=key)` copies a legacy database into a new encrypted file while preserving keyset IDs.

**RocksDB is a single-instance option.** Install `veilkit[rocksdb]` for repeated encrypted reads and writes with `RocksDBKeysetStore(directory, key=key)`. Each database directory supports one open store instance in one process at a time. Threads in that process can share the instance. Use `store.create_checkpoint(backup_directory)` for a point-in-time encrypted backup of an open store. Pass `backend="rocksdb"` to `migrate_keyset_store` to copy and verify an existing SQLite store in a new directory.

SQLite is the default storage choice for POOKA. Applications pass a store explicitly to the Veilkit API. Independent local processes can use the same encrypted SQLite keyset file. To use another database, provide an adapter that implements `KeysetStore` and pass it as `store` to the text, document, and image APIs.

For short-lived local chat work, use `LocalKeysetSession` with the encryption extra. Give `veil` a task's `writer` and `unveil` its `reader`. Each task uses an independent, in-memory key and an expiration timer. The default task context destroys the keyset after completion. For `retention="room"`, the application calls `room.close()` when the room closes. Whole-file copies require `allow_file_snapshots=True`. For reversible image masking with covered pixel data only, use `image.veil(..., restore_mode="pixels")`.

Use `unveil_with_spans` to get exact text and offsets. Set `numbers=True` to veil digit-based values or install `kiwipiepy` and set `nouns=True` to veil Korean nouns. For edited prose, `veilkit.prose.ProsePolisher` can optionally repair adjacent particles or articles using confirmed pronunciation.

For position-based review, use `analyze_text(text, policy_version=...)`, `approve_text_review(text, plan, policy_version=..., keep=..., add=...)`, and `apply_text_review(text, approval, store, policy_version=...)`. The result reports half-open Python string offsets into the source and output, kind, origin, and the decision for each reviewed range. A `keep` entry is an exact candidate `(start, end)` and an `add` entry is a `PiiMatch` for a disjoint range. See the repository README for a synthetic example and the review contract.

Text and document APIs default to `token_mode="key"`, which uses scoped tokens. For text and adapters that support it, set `token_mode="length"` on `veil` and `unveil` to use one `X` per selected character. Length restoration requires the exact masked text or file bytes and the keyset ID. For documents, this mode stores and restores the whole original file, including metadata. The store's encryption settings apply to both modes.

Pass a `DetectionPolicy` to `detect`, `veil`, or a reversible file adapter to select Korean, EU, US, UK, Canadian, and Australian formats and English or Korean field labels. The `word_level` settings are `none`, `low`, `medium`, `high`, and `xhigh`. The middle two levels use local part-of-speech analysis through optional Kiwi or NLTK. Use `PII_KINDS` to discover selectable categories.

`[phone]` adds the optional `PhoneMatcher("GB")`. Pass a matcher or a callable yielding `PiiMatch` values as `detector=`. The default email and IP rules retain original offsets, including Unicode mailboxes and IPv6. `[pptx]` supports editable slide text, tables and speaker notes in key mode and preserves embedded pictures.

Use `veil(text, store, mode="all")` to veil an entire nonempty string. File adapters provide whole masking within their supported text or field scopes.

Import document adapters from `veilkit.documents`. Use `xlsx.veil(data, store, mode="all_cells")` with the default openpyxl engine to veil populated data rows below the first header row, then `xlsx.unveil` to restore the cell values and types. For images, `image.veil(data, store, regions=[image.Region(20, 30, 120, 60)])` returns a veiled PNG and saves the original file. Pass the exact PNG bytes and keyset ID to `image.unveil` to recover the original. Use `image.redact` for permanent masking.

See the [veilkit repository](https://github.com/pooka-dev/veilkit-oss) for the quickstart and roadmap.
