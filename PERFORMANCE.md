# Performance

[English README](README.md) · [한국어 README](README.ko.md)

These synthetic benchmarks were run on November 27–28, 2026. The tables cover paths available in the open-source build. The timings describe the measured fixtures and machine.

## Latency on macOS

Latency was measured directly on **macOS ARM64, Apple M2 Pro**. The Python runtime was CPython 3.12.7. P95 uses nearest rank across sequential samples for each workload and engine, after warmup. The output of every timed sample was checked outside the timing interval.

### Document round trips

The clock starts with the input bytes in memory. It includes parsing, pseudonymizing and serializing the document, writing the encrypted SQLite keyset, reopening the store, and restoring and serializing the document. Round-trip P95 is computed from the total elapsed time of each sample.

| Synthetic workload | Engine | Round-trip P95 | Samples |
| --- | --- | ---: | ---: |
| DOCX, 200 paragraphs with split runs | python-docx | 31.81 ms | 20 |
| XLSX, 20,000 rows, one column targeted | openpyxl | 2.945 s | 20 |
| XLSX, 20,000 rows, one column targeted | umya + shared-string cleanup | 3.216 s | 20 |
| XLSX, 20,000 rows, text in four columns targeted | openpyxl | 4.007 s | 20 |
| XLSX, 20,000 rows, text in four columns targeted | Rust values-only export | 1.378 s | 20 |
| CSV, 20,000 rows | Rust | 77.38 ms | 20 |
| Markdown, 500 blocks | Rust | 3.83 ms | 20 |

Both XLSX comparisons used `mode="all"` below the header. The scoped edit targeted the first column of a workbook with formulas and styles. On that fixture, umya preserved numeric formula caches and openpyxl dropped them. The bulk comparison targeted the first four columns of a seven-column values-only workbook. The Rust bulk API generated a fresh workbook. The document runs used two warmups per engine, with one warmup per engine for the values-only XLSX comparison. [Native XLSX build](native/xlsx/README.md) · [Native format build](native/formats/README.md)

### Detection and explicit image redaction

| Synthetic workload | Timed operation | P95 | Samples |
| --- | --- | ---: | ---: |
| Approximately 1 MiB of text with no matches | Python pattern detection | 3.029 ms | 60 |
| Approximately 1 MiB of text with one email at the end | Python pattern detection | 33.411 ms | 60 |
| Rotated 1080p image | Pillow decode, orient, redact explicit regions, and encode PNG | 19.69 ms | 20 |
| Rotated 1080p image | Rust decode, orient, redact explicit regions, and encode PNG | 12.69 ms | 20 |

The text workloads timed detection on Python strings already in memory and used ten warmups per fixture. The image workloads used two warmups per engine and received the redaction coordinates as input.

### Encrypted local keysets

| Backend | Values per keyset | Operation | P95 |
| --- | ---: | --- | ---: |
| SQLite | 2 | Write | 0.369 ms |
| SQLite | 2 | Reopen and read | 0.204 ms |
| SQLite | 128 | Write | 0.590 ms |
| SQLite | 128 | Reopen and read | 0.373 ms |

Each SQLite workload used 20 samples and three warmups with application-layer AES-256-GCM. The public quickstart uses SQLite. Callers pass the store to the masking and restoration APIs.

## CPU-only memory on a macOS host

The memory runs used a **Linux ARM64 container on macOS ARM64, Apple M2 Pro**, with a decimal 1 GB limit, a two-core CPU quota, and no swap or GPU. Peak cgroup memory includes the workload and charged filesystem cache. The fixture was a synthetic XLSX with 100,000 data rows, eight columns, and one unique email per row. Each job masked detected PII, persisted the encrypted keyset, and restored the workbook. The Rust path exported values only. Concurrent workers used threads and shared one RocksDB store in the same process.

| Workload | Keyset backend | Result | Peak cgroup memory |
| --- | --- | --- | ---: |
| One XLSX job with openpyxl | SQLite | Verified | 582 MB |
| One XLSX job with Rust | SQLite | Verified | 242 MB |
| Two simultaneous XLSX jobs with openpyxl | RocksDB | Out of memory | At limit |
| Two simultaneous XLSX jobs with Rust | RocksDB | Verified | 384–415 MB |

These figures apply to the selected container workloads. The host OS, Docker VM overhead, agents, and application servers are outside the measured budget.

## Verification

The release checkout includes [correctness checks](README.md#develop). The timing and memory tables summarize archived benchmarks.
