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
| PPTX, 25 slides with split runs, tables, notes and an embedded picture | Veilkit (lxml) | 35.10 ms | 20 |
| XLSX, 20,000 rows, one column targeted | openpyxl | 2.945 s | 20 |
| XLSX, 20,000 rows, one column targeted | umya + shared-string cleanup | 3.216 s | 20 |
| XLSX, 20,000 rows, text in four columns targeted | openpyxl | 4.007 s | 20 |
| XLSX, 20,000 rows, text in four columns targeted | Rust values-only export | 1.378 s | 20 |
| CSV, 20,000 rows | Rust | 77.38 ms | 20 |
| Markdown, 500 blocks | Rust | 3.83 ms | 20 |

For PPTX, python-pptx 1.0.2 independently reopened every masked and restored presentation. Checks covered all 25 slides, including text split across formatting runs, table cells, speaker notes and byte-for-byte picture preservation. The timer includes encrypted SQLite storage and restoration. It excludes fixture creation and verification.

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

## International detection

A separately generated synthetic set contained 120 positives and 120 negatives per family. Results use exact original offsets and category. The phone rows used the named region with `phonenumberslite` 9.0.44 in the candidate. The baseline used the default rules from `7b319f1`.

| Family | Baseline exact | Candidate exact | Candidate negatives left clear |
| --- | ---: | ---: | ---: |
| Email | 40/120 | 120/120 | 120/120 |
| IPv6 | 0/120 | 120/120 | 120/120 |
| Korean phone | 120/120 | 120/120 | 120/120 |
| US phone | 0/120 | 120/120 | 120/120 |
| UK phone | 0/120 | 100/120 | 120/120 |

The candidate produced no partial, overmasked, wrong-category or spurious detections on this set. The 20 UK misses were in a reserved drama mobile block that libphonenumber rejected. The UK geographic subset was 100/100. These figures describe the synthetic cases. [Ofcom drama numbers](https://www.ofcom.org.uk/phones-and-broadband/phone-numbers/numbers-for-drama)

### International detector P95 on macOS

The paired comparison used macOS ARM64, Apple M2 Pro and CPython 3.12.7. Each text row used 20 measured runs after two warmups. The XLSX row used 10 measured runs after two warmups. The mask time includes writing encrypted SQLite. Restore time includes reopening it. Each run checked exact restored text or cell values.

| Synthetic input | Detect baseline → candidate | Mask baseline → candidate | Restore baseline → candidate |
| --- | ---: | ---: | ---: |
| 1 MiB, no matches | 5.55 → 5.96 ms | 6.39 → 6.74 ms | 0.75 → 0.71 ms |
| 1 MiB, one late email | 50.49 → 5.96 ms | 52.78 → 7.21 ms | 1.15 → 1.02 ms |
| 1 MiB, 16,131 email matches | 53.95 → 37.08 ms | 57.31 → 40.82 ms | 8.19 → 5.94 ms |
| XLSX, 20,000 rows, one email column | — | 800.45 → 841.16 ms | 658.25 → 654.41 ms |

Peak process RSS across the macOS text workload was 69.81 MiB on baseline and 70.66 MiB on candidate. The separate XLSX candidate run peaked at 113.1 MiB process RSS. The candidate XLSX run also completed with a peak of 79.75 MB cgroup memory in a network-disabled, CPU-only Linux ARM64 container on the same Mac, under a decimal 1 GB cap and a two-core CPU quota.

The opt-in Korean prose profile has a separate same-host comparison for default and multi-region policies. It covers three fixed 1 MiB detection workloads and 10,000 Korean characters. [Korean prose accuracy, timing, and reproduction](benchmarks/ko_prose/README.ko.md#cpu-성능)
