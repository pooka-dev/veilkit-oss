# Performance

[English README](README.md) · [한국어 README](README.ko.md)

The document fixtures were measured on November 27–28, 2026. The Korean detection results below were measured on December 1, 2026. The tables describe the tested inputs and environment.

## Korean phone and financial detection

These results use the public Python detector on the pinned KDPII test split. An exact match requires the correct type and both original boundaries. The expanded account and card rules use `DetectionPolicy(regions=("KR",), korean_finance=True)`. Phone coverage applies to both default and opt-in detection.

| Type | Previous KR finance recall | Current KR finance recall | Current exact precision |
| --- | ---: | ---: | ---: |
| Bank account | 591/654 (90.37%) | 653/654 (99.85%) | 97.46% |
| Payment card | 608/671 (90.61%) | 665/671 (99.11%) | 99.55% |
| Fixed, internet and national service phone | 577/581 (99.31%) | 577/581 (99.31%) | — |
| Mobile phone | 506/506 (100%) | 506/506 (100%) | — |

The default profile produced the same original spans as before the financial change on all 43,442 test sentences. The expanded profile added 119 exact matches and preserved existing exact matches and non-financial spans. E0, CP-04 and the 22 synthetic confounders produced the same outputs. KDPII was also used during development. [Korean results and reproduction](benchmarks/kdpii/README.ko.md#실제-탐지-경로)

On macOS 26.5.2 ARM64, Apple M2 Pro and CPython 3.12.7, the recheck alternated the opt-in detector at `033b4b5` and `1dd1053` for 25 pairs after two warmups. Time covers detection on in-memory strings. P95 uses nearest rank. Positive changes indicate longer elapsed time.

| Input | Previous → current p50 | Previous → current p95 | p50 change |
| --- | ---: | ---: | ---: |
| KDPII test, 43,442 sentences | 487.04 → 504.16 ms | 518.26 → 540.87 ms | +3.5% |
| E0 holdout, 2,160 inputs | 408.04 → 459.20 ms | 425.64 → 527.56 ms | +12.5% |
| CP-04, 120 inputs | 1.53 → 1.54 ms | 1.70 → 1.62 ms | +0.6% |
| Dense finance text, 84 KB | 97.81 → 114.35 ms | 102.92 → 139.66 ms | +16.9% |
| Mixed text, approximately 120 KB | 99.47 → 103.93 ms | 104.70 → 113.09 ms | +4.5% |
| Numeric chain, 6,400 groups | 21.89 → 21.98 ms | 22.28 → 22.61 ms | +0.4% |

Public API round trips with KR finance enabled used 20 pairs after two warmups. The timer includes masking, writing the encrypted SQLite keyset and restoration. The fixtures cover account and card spans, Korean phone, a visible quantity and a valid trailing card digit that must be masked and restored.

| Input | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: |
| Text, five lines | 0.83 → 1.04 ms | 1.07 → 1.43 ms |
| XLSX, five text cells in one targeted column | 11.68 → 12.25 ms | 14.80 → 14.19 ms |

### Regression recheck

The default policies at `033b4b5` and `1dd1053` returned identical spans on KDPII, E0 and CP-04. Both snapshots passed the package suite with one optional NER skip (345 and 349 passed), the full 10,000-case synthetic privacy corpus, and all 23 KDPII harness tests. Package suite runtime was 18.42 → 18.01 s in one run per snapshot. A separate isolated wheel check ran the current public detector and text round trip without benchmark code or data. [Test commands](README.md#develop)

| Default detector input | Pairs | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: | ---: |
| KDPII test | 25 | 168.98 → 169.73 ms | 174.22 → 175.50 ms |
| E0 holdout | 25 | 270.75 → 270.36 ms | 274.59 → 307.69 ms |
| E0 holdout, repeat | 25 | 267.90 → 268.07 ms | 283.73 → 276.16 ms |
| 1 MiB, no matches | 60 | 7.29 → 7.26 ms | 7.57 → 7.49 ms |
| 1 MiB, one late email, repeat | 60 | 6.98 → 7.00 ms | 7.58 → 7.46 ms |
| 1 MiB, dense email, repeat | 30 | 317.19 → 317.60 ms | 416.75 → 421.20 ms |
| Korean prose fixture, 10,000 characters | 20 | 2.80 → 2.81 ms | 2.88 → 2.94 ms |
| Mixed text, approximately 120 KB, repeat | 30 | 39.08 → 39.12 ms | 132.96 → 132.09 ms |

The first runs measured 8.40 → 7.73 ms p50 and 19.19 → 22.77 ms p95 for one late email, 333.43 → 359.77 ms p50 for dense email, and 40.76 → 137.08 ms p95 for mixed text. Their repeats show how much the measured differences moved between runs. The repeats for dense email and mixed text also showed small differences in process CPU time. With Korean prose enabled under the KR, US and UK policy, the 10,000-character input took 7.97 → 8.04 ms p50 and 8.36 → 8.31 ms p95. [Fixed text fixtures](benchmarks/ko_prose/benchmark.py)

The cumulative comparison from before the phone change (`caecc50` → `1dd1053`, 25 pairs) measured default p50 increases of 9.6% on KDPII (165.37 → 181.22 ms) and 6.6% on E0 (264.66 → 282.25 ms). KDPII exact recall for fixed, internet and national service phone went from 540/581 (92.94%) to 577/581 (99.31%). Mobile stayed at 506/506.

The repeated-name Office benchmark times masking and the plaintext SQLite write. Every masked and restored output was checked outside the timer. A separate synthetic workbook contains 20,000 data rows, eight columns, and one email per row in the first column. Its round trip uses `mode="pii"` with only that column selected, and includes encryption, reopening the keyset store, and restoration. Masked and restored cell values were checked outside the timer. [Repeated-name fixtures](benchmarks/office_repeats/measure.py)

| Workload | Pairs | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: | ---: |
| DOCX repeated names, 6,000 paragraphs, repeat | 15 | 0.200 → 0.204 s | 0.262 → 0.270 s |
| XLSX repeated names, 20,000 rows | 5 | 0.854 → 0.859 s | 0.858 → 0.886 s |
| XLSX round trip, openpyxl | 5 | 7.762 → 7.747 s | 9.274 → 8.408 s |
| XLSX round trip, umya | 5 | 7.760 → 7.840 s | 7.962 → 8.207 s |

The first five-pair DOCX run took 0.194 → 0.209 s p50. With five pairs, p95 is the slowest sample. The 32 KiB loopback gateway benchmark measured overhead relative to a direct request for each snapshot over 60 pairs. Added time was 6.35 → 6.41 ms p50 and 6.89 → 6.97 ms p95. [Loopback fixture](benchmarks/llm_gateway/latency.py)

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
