# veilkit

Use `detect` to find sensitive spans, `veil` to mask them, and `unveil` to recover the originals from a local keyset. The base package uses the Python 3.11+ standard library.

## Quickstart

For a package index with a stable release, run `python -m pip install 'veilkit[encryption]'`. Veilkit is `0.x` and its API can change between minor versions, so pin applications with `~=`, for example `'veilkit[encryption]~=0.2.0'`. For a release candidate, pin the full version with `==` or install its wheel after checking the published checksum. [Versioned wheel installation](https://github.com/pooka-dev/veilkit-oss/blob/develop/RELEASING.md#build-and-release-on-github)

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from veilkit import Policy, SQLiteKeysetStore, detect, unveil, veil

source = "Call +1 202-555-0134 or demo@example.com. 연락처 010-0000-0000"
assert [match.kind for match in detect(source)] == ["PHONE", "EMAIL"]
policy = Policy.kr()
assert [match.kind for match in detect(source, policy=policy)] == ["PHONE", "EMAIL", "PHONE"]
key = token_bytes(32)
with TemporaryDirectory() as directory:
    db = Path(directory) / "keysets.sqlite3"
    masked = veil(source, SQLiteKeysetStore(db, key=key), policy=policy)
    assert "010-0000-0000" not in masked.text and "demo@example.com" not in masked.text
    assert unveil(masked.text, masked.keyset_id, SQLiteKeysetStore(db, key=key)) == source
```

[English quickstart](https://github.com/pooka-dev/veilkit-oss#run-the-quickstart) · [한국어 빠른 시작](https://github.com/pooka-dev/veilkit-oss/blob/develop/README.ko.md#%EC%8B%A4%ED%96%89)

## Optional adapters and policies

Optional extras add XLSX, DOCX, PPTX, HWPX, PDF, and image masking and restoration. `[all]` installs these adapters and keyset encryption. `[dictionary]` enables literal dictionary matching. CSV, Markdown and the Rust PNG engine use the optional `veilkit-native-formats` wheel, and the umya XLSX engine and `xlsx_bulk` use the optional `veilkit-native-xlsx` wheel. PyPI distributes the `veilkit` core package first; download the matching native wheels and `SHA256SUMS` for the same Veilkit version from [GitHub Releases](https://github.com/pooka-dev/veilkit-oss/releases) and install the verified wheel files alongside Veilkit. They target CPython 3.11 or later on Linux x64 and ARM64 (glibc 2.28 or later), macOS (universal2) and Windows x64. The 0.2.0 release has native wheels for Linux x64 and macOS ARM64 only. On Intel Macs, cryptography 49 and later publish no wheels, so pin `cryptography<49` or install a Rust toolchain to build it. PDF and image OCR can return candidate regions for review. Binary HWP is unsupported.

Install `[pdf]` for `veilkit.documents.pdf`. It detects text on supported digital pages, covers explicit regions on scans, and writes a fresh image-only PDF. A file snapshot in the keyset store enables exact restoration.

`docx.preview`, `hwpx.preview` and `xlsx.preview` report locations and categories for review. With Tesseract installed separately, use `pdf.preview_ocr` with `[pdf,image]` or `image.preview_ocr` with `[image]` to locate candidate regions before applying a mask.

SQLite keysets use AES-256-GCM by default. Install `veilkit[encryption]` and open `SQLiteKeysetStore(path, key=key)` with a 32-byte random key from an OS keychain or secrets manager. Use the same key to reopen the store and keep it separate from the database and backups. `SQLiteKeysetStore(path, plaintext=True)` explicitly selects plaintext. Keyset stores written by veilkit 0.3 or earlier cannot be opened by 0.4.

**RocksDB is a single-instance option.** Install `veilkit[rocksdb]` for repeated encrypted reads and writes with `RocksDBKeysetStore(directory, key=key)`. Each database directory supports one open store instance in one process at a time. Threads in that process can share the instance. Use `store.create_checkpoint(backup_directory)` for a point-in-time encrypted backup of an open store.

SQLite is the default storage choice for POOKA. Applications pass a store explicitly to the Veilkit API. Independent local processes can use the same encrypted SQLite keyset file. To use another database, provide an adapter that implements `KeysetStore` and pass it as `store` to the text, document, and image APIs.

For short-lived local chat work, use `LocalKeysetSession` with the encryption extra. Give `veil` a task's `writer` and `unveil` its `reader`. Each task uses an independent, in-memory key and an expiration timer. The default task context destroys the keyset after completion. For `retention="room"`, the application calls `room.close()` when the room closes. Whole-file copies require `allow_file_snapshots=True`. For reversible image masking with covered pixel data only, use `image.veil(..., restore_mode="pixels")`.

Use `unveil_with_spans` to get exact text and offsets. Set `numbers=True` to veil digit-based values or install `veilkit[ko]` and set `nouns=True` to veil Korean nouns. For edited prose, `veilkit.prose.ProsePolisher` can optionally repair adjacent particles or articles using confirmed pronunciation.

For position-based review, use `analyze_text(text, policy_version=...)`, `approve_text_review(text, plan, policy_version=..., keep=..., add=...)`, and `apply_text_review(text, approval, store, policy_version=...)`. The result reports half-open Python string offsets into the source and output, kind, origin, and the decision for each reviewed range. A `keep` entry is an exact candidate `(start, end)` and an `add` entry is a `Match`. Manual ranges may overlap kept candidates to adjust their boundaries, while the ranges that will be veiled must be disjoint. See the [repository guide](https://github.com/pooka-dev/veilkit-oss/blob/develop/GUIDE.md#review-text-before-veiling) for a synthetic example and the review contract.

For caller-owned replacements, use `project_text_review(text, approval, policy_version=..., replace=...)` (unreleased, available from `develop` and the next canary prerelease). The callback receives `(original, candidate)` for each veiled occurrence and returns a string. `TextReviewProjection` contains the projected text and both sets of offsets. Projection validates the approval before calling the callback and performs no keyset or temporary-file writes. It raises `TextReviewValidationError` for failed approval validation and passes callback exceptions through unchanged.

Text and document APIs default to `token_mode="key"`, which uses scoped tokens. For text and adapters that support it, set `token_mode="length"` on `veil` and `unveil` to use one `X` per selected character. Length restoration requires the exact masked text or file bytes and the keyset ID. For documents, this mode stores and restores the whole original file, including metadata. The store's encryption settings apply to both modes.

Without a policy, detection applies the universal rules: email, IP and MAC addresses, Luhn-valid cards that start with 2–6 or 9, EU, EEA and UK IBANs, phone numbers with a `+` country code, account numbers after cues such as `account` or `계좌`, Korean-format passport numbers after `passport` or `여권`, English and Korean field labels, and labeled national IDs such as `SSN:` and `주민등록번호:`. Pass `Policy.kr()`, `Policy.us()`, `Policy.uk()`, `Policy.eu()`, `Policy.ca()`, `Policy.au()`, or `Policy.for_regions(...)` to `detect`, `veil`, or a reversible file adapter to add national identifiers and local phone formats. The `word_level` settings are `none`, `low`, `medium`, `high`, and `xhigh`. The middle two levels use local part-of-speech analysis through `veilkit[ko]` (Kiwi) or `veilkit[en]` (NLTK). `BUILTIN_KINDS` lists the built-in categories. `kinds` also accepts custom names, such as `PROJECT_CODE`, for matches from a custom detector.

Use `detect(text, policy=Policy.kr(korean_prose=True))` to propose Korean `NAME`, `ORG`, and `ADDRESS` ranges for review. This opt-in option needs the `KR` region and the `ko` language and requires no model or dependency. Offsets slice the original string. The candidates exclude existing Veilkit tokens.

`[phone]` adds the optional `PhoneMatcher("GB")`. Pass a matcher or a callable yielding `Match` values as `detector=`. The default email and IP rules retain original offsets, including Unicode mailboxes and IPv6. `[pptx]` supports editable slide text, tables and speaker notes in key mode and preserves embedded pictures.

Use `veil(text, store, mode="all")` to veil an entire nonempty string. File adapters provide whole masking within their supported text or field scopes.

Import document adapters from `veilkit.documents`. Use `xlsx.veil(data, store, mode="all_cells")` with the default openpyxl engine to veil populated data rows below the first header row, then `xlsx.unveil` to restore the cell values and types. For images, `image.veil(data, store, regions=[image.Region(20, 30, 120, 60)])` returns a veiled PNG and saves the original file. Pass the exact PNG bytes and keyset ID to `image.unveil` to recover the original. Use `image.redact` for permanent masking.

See the [veilkit repository](https://github.com/pooka-dev/veilkit-oss) for the quickstart and roadmap.

DOCX, HWPX and XLSX propagate known originals across supported document text before saving their keysets. Applications with their own vaults can use `KnownValueMatcher(values).spans(text)` for recognized replacements and `residues(text)` for conservative replacement and verification, including complete two-syllable Korean values joined to words, titles or identifiers. [Matching and scope](https://github.com/pooka-dev/veilkit-oss/blob/develop/GUIDE.md#repeated-originals-in-office-documents)
