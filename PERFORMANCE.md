# Performance

[English README](README.md) · [한국어 README](README.ko.md)

The document fixtures were measured on November 27–28, 2026. The Korean detection results below were measured on December 1, 2026. The Windows rerun was measured on December 3, 2026. The tables describe the tested inputs and environment.

## Korean phone and financial detection

These results use the public Python detector on the pinned KDPII test split. An exact match requires the correct type and both original boundaries. The expanded account and card rules use `Policy(regions=("KR",), korean_finance=True)`. In 0.3, phone coverage applied to both default and opt-in detection. From 0.4, the Korean phone rules need `Policy.kr()` or another policy with `KR`.

| Type | Previous KR finance recall | Current KR finance recall | Current exact precision |
| --- | ---: | ---: | ---: |
| Bank account | 591/654 (90.37%) | 653/654 (99.85%) | 97.46% |
| Payment card | 608/671 (90.61%) | 665/671 (99.11%) | 99.55% |
| Fixed, internet and national service phone | 577/581 (99.31%) | 577/581 (99.31%) | — |
| Mobile phone | 506/506 (100%) | 506/506 (100%) | — |

The default profile, which applied the Korean rules in 0.3, produced the same original spans as before the financial change on all 43,442 test sentences. The expanded profile added 119 exact matches and preserved existing exact matches and non-financial spans. E0, CP-04 and the 22 synthetic confounders produced the same outputs. KDPII was also used during development. [Korean results and reproduction](benchmarks/kdpii/README.ko.md#실제-탐지-경로)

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

The default policies at `033b4b5` and `1dd1053` returned identical spans on KDPII, E0 and CP-04. Both snapshots passed the package suite with one optional NER skip (345 and 349 passed), the full 10,000-case synthetic privacy corpus, and all 23 KDPII harness tests. Package suite runtime was 18.42 → 18.01 s in one run per snapshot. A separate isolated wheel check ran the current public detector and text round trip without benchmark code or data. [Test commands](GUIDE.md#develop)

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

The repeated-name Office benchmark times masking and the plaintext SQLite write. Every masked and restored output was checked outside the timer. A separate synthetic workbook contains 20,000 data rows, eight columns, and one email per row in the first column. Its round trip uses `mode="detect"` with only that column selected, and includes encryption, reopening the keyset store, and restoration. Masked and restored cell values were checked outside the timer. [Repeated-name fixtures](benchmarks/office_repeats/measure.py)

| Workload | Pairs | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: | ---: |
| DOCX repeated names, 6,000 paragraphs, repeat | 15 | 0.200 → 0.204 s | 0.262 → 0.270 s |
| XLSX repeated names, 20,000 rows | 5 | 0.854 → 0.859 s | 0.858 → 0.886 s |
| XLSX round trip, openpyxl | 5 | 7.762 → 7.747 s | 9.274 → 8.408 s |
| XLSX round trip, umya | 5 | 7.760 → 7.840 s | 7.962 → 8.207 s |

The first five-pair DOCX run took 0.194 → 0.209 s p50. With five pairs, p95 is the slowest sample. The 32 KiB loopback gateway benchmark measured overhead relative to a direct request for each snapshot over 60 pairs. Added time was 6.35 → 6.41 ms p50 and 6.89 → 6.97 ms p95. [Loopback fixture](benchmarks/llm_gateway/latency.py)

### Detector optimizations

The paired comparison uses `ae30a7a` as the baseline on the same macOS ARM64 host and CPython 3.12.7. Detection runs in the first table alternate snapshots on the same in-memory strings for 25 pairs after two warmups. The 1 MiB clear and late-email fixtures use 60 pairs and ten warmups. Dense email uses 20 pairs and two warmups, and the dense-finance repeat uses 30 pairs and two warmups. [Fixed text fixtures](benchmarks/ko_prose/benchmark.py) · [Korean corpora](benchmarks/kdpii/README.ko.md#실제-탐지-경로)

- Phone matching exposes the literal prefixes to the regex engine so it can skip unrelated characters. The median candidate scan for non-geographic numbers took 1.38 → 0.63 ms on 1,385 KDPII inputs and 13.98 → 3.13 ms on 1,449 E0 inputs (30 pairs). Number boundaries, identifier checks and collision precedence are unchanged.
- Institution lookup normalizes each word once per phrase and skips the particle-stripping loop when the word has no known suffix. It still returns offsets in the original input.
- The financial option rejects impossible digit groupings before scanning their surrounding record. It builds overlap indexes only when a proposal exists and counts digits only when an established match contains multiple numeric runs.

| Detection input | Policy | Previous → current p50 | Previous → current p95 | p50 change |
| --- | --- | ---: | ---: | ---: |
| KDPII test | Default | 176.76 → 165.16 ms | 211.09 → 190.40 ms | −6.6% |
| E0 holdout | Default | 271.86 → 249.47 ms | 288.27 → 277.01 ms | −8.2% |
| 1 MiB, no matches | Default | 7.01 → 7.01 ms | 7.23 → 7.20 ms | 0.0% |
| 1 MiB, one late email | Default | 6.99 → 7.01 ms | 7.16 → 7.21 ms | +0.3% |
| 1 MiB, dense email | Default | 317.16 → 320.31 ms | 361.71 → 369.22 ms | +1.0% |
| KDPII test | KR finance | 503.82 → 488.24 ms | 545.33 → 497.31 ms | −3.1% |
| E0 holdout | KR finance | 447.64 → 413.29 ms | 482.74 → 422.73 ms | −7.7% |
| Dense finance text, 84 KB | KR finance | 110.27 → 88.11 ms | 114.94 → 130.51 ms | −20.1% |
| Dense finance text, 84 KB, repeat | KR finance | 113.46 → 91.24 ms | 123.26 → 94.76 ms | −19.6% |

The first dense-finance run measured a higher p95 and the 30-pair repeat measured a lower p95. On mixed 120 KB text, the first p95 was 42.37 → 89.88 ms for default detection and 115.62 → 137.27 ms with KR finance enabled. The 30-pair repeats measured 39.02 → 39.19 ms p50 and 42.51 → 44.71 ms p95 by default, and 100.76 → 96.39 ms p50 and 109.19 → 102.79 ms p95 with KR finance enabled.

For each of seven policies, both snapshots returned identical types and offsets on KDPII test, E0 holdout, CP-04 and 12,000 seeded synthetic boundary cases. The policies covered default, KR finance, finance with account-only or card-only filters, phone plus generic numbers, multiple regions, and Korean prose. Exact KDPII recall remains 653/654 for accounts, 665/671 for cards and 577/581 for fixed, internet and national service phone.

In a separate 25-pair comparison with `caecc50` from before the telephone coverage expansion, default p50 was 159.19 → 160.36 ms on KDPII (+0.7%) and 262.04 → 257.09 ms on E0 (−1.9%). The 10,000-character Korean prose workload with the prose option enabled took 7.98 → 8.00 ms p50 against `ae30a7a` over 20 pairs.

| Workload | Pairs | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: | ---: |
| DOCX repeated names, 6,000 paragraphs | 5 | 208.91 → 208.42 ms | 236.54 → 233.29 ms |
| XLSX repeated names, 20,000 rows | 5 | 865.25 → 868.50 ms | 921.59 → 902.15 ms |
| KR finance XLSX round trip, five text cells | 20 | 12.16 → 12.18 ms | 12.83 → 12.80 ms |
| KR finance text round trip, five lines | 20 | 0.80 → 0.82 ms | 1.11 → 0.98 ms |
| Gateway overhead, 32 KiB loopback request | 60 | 7.04 → 6.73 ms | 11.35 → 7.99 ms |

The repeated Office inputs time masking and the plaintext SQLite write. The small finance inputs include encryption and restoration. A separate profile of a 20,000-row openpyxl round trip showed that workbook loading, serialization and XML inspection account for most of the runtime. Gateway pairs alternate a direct and a relayed request within each snapshot and time the difference. The Office and gateway implementations were untouched by this detector change. [Office fixture](benchmarks/office_repeats/measure.py) · [Loopback fixture](benchmarks/llm_gateway/latency.py)

The package suite passed 349 tests with one optional NER skip. The full 10,000-case synthetic privacy corpus and all 23 KDPII harness tests passed. [Test commands](GUIDE.md#develop)

### Default detection follow-up

The detector reuses its ASCII digit check to skip the non-geographic phone scan for text without ASCII digits. For long text, it can also rule out financial institution cues in the existing candidate windows before scanning the whole text. The document-wide lookup handles possible nearby cues, ambiguous Unicode windows, and inputs that exhaust the local check budget.

The recheck ran `develop` (`3484514`), the previous PR head (`ead7ade`), and the updated code in a shuffled order per round after two warmup rounds on macOS ARM64, Apple M2 Pro, and CPython 3.12.7. Measurements are elapsed milliseconds. [Fixed text fixtures](benchmarks/ko_prose/benchmark.py) · [Korean corpora](benchmarks/kdpii/README.ko.md#실제-탐지-경로)

| Default detection workload | Rounds | p50, develop → previous PR → updated | p95, develop → previous PR → updated |
| --- | ---: | ---: | ---: |
| KDPII test | 24 | 125.75 → 158.83 → 154.01 | 136.03 → 161.49 → 155.48 |
| E0 holdout | 24 | 196.48 → 245.77 → 242.17 | 215.92 → 263.77 → 286.93 |
| 1 MiB, no matches | 60 | 5.12 → 6.92 → 5.16 | 5.40 → 7.34 → 5.36 |
| 1 MiB, one late email | 60 | 5.14 → 6.97 → 5.10 | 5.31 → 7.22 → 5.30 |
| Korean prose fixture without numbers | 20 | 0.54 → 0.95 → 0.53 | 0.57 → 1.06 → 0.58 |
| Dense numeric text without financial cues | 20 | 19.22 → 21.49 → 21.54 | 20.03 → 21.93 → 22.52 |

Median default latency is still 22.5% higher on KDPII and 23.3% higher on E0 than on `develop`. On default dense finance text it was 17.88 → 40.03 → 40.26 ms. With KR finance enabled, the follow-up measured 418.04 → 411.69 ms p50 on E0 and 11.14 → 11.22 ms p50 for the encrypted five-cell XLSX round trip.

In a 25-round E0 repeat, the default p50 was 248.65 → 244.14 ms and p95 was 261.63 → 271.72 ms from the previous PR head to the update. The local cue check reduced the repeat p50 from 251.26 ms when disabled to 244.14 ms when enabled. E0 p95 increased in both runs.

The updated detector returned identical types and offsets to `ead7ade` under seven policies on KDPII test, E0, CP-04, and 12,000 seeded synthetic inputs plus their long-prefixed variants. A targeted test covers fullwidth institution names, Korean particles, and detection after the candidate budget is exhausted. The package suite passed 350 tests with one optional NER skip. The full 10,000-case synthetic privacy corpus, 41 benchmark tests, and the offline build passed. [Test commands](GUIDE.md#develop)

### KDPII, E0, and XLSX recheck

Four account and card candidate patterns now expose their required first ASCII digit to the regex engine. The patterns keep the same Unicode decimal boundaries, digit widths and captured separators. The four prototype patterns produced identical match offsets and capture groups on 50,000 generated boundary inputs. [Korean corpus and scoring procedure](benchmarks/kdpii/README.ko.md#실제-탐지-경로)

Timings use 25 measured rounds with two warmups per snapshot on Apple M2 Pro with macOS ARM64 and CPython 3.12.7. Each round shuffled `develop` (`3484514`), the previous PR (`9751dc2`), and the updated code on the same inputs. The opt-in policy timings compare the previous PR and the updated code.

| Default detection workload | p50, develop → previous PR → updated | p95, develop → previous PR → updated |
| --- | ---: | ---: |
| KDPII test, 43,442 inputs | 132.48 → 161.52 → 153.43 ms | 208.82 → 216.39 → 187.84 ms |
| E0 holdout, 2,160 inputs | 199.53 → 245.72 → 210.16 ms | 239.40 → 274.13 → 261.95 ms |

Compared with the previous PR, median default latency fell by 5.0% on KDPII and 14.5% on E0. The remaining median difference from `develop` is +15.8% on KDPII and +5.3% on E0. With KR finance enabled, E0 p50 was 414.29 → 377.81 ms and p95 was 446.66 → 414.18 ms.

Exact spans on KDPII, E0 and CP-04 matched the previous PR in the default and KR finance profiles. KDPII exact recall counts follow.

| KDPII label | Develop default | Updated default | Updated KR finance |
| --- | ---: | ---: | ---: |
| Account | 2/654 | 472/654 | 653/654 |
| Card | 37/671 | 91/671 | 665/671 |
| Fixed, internet and national service phone | 540/581 | 577/581 | 577/581 |
| Mobile phone | 506/506 | 506/506 | 506/506 |

On E0, both default profiles found 3,372/12,800 exact spans. The updated explicit KR finance profile found 5,588/12,800. The same 76 of 14,400 public annotations overlapped a prediction in each profile.

XLSX used a synthetic two-sheet workbook with eight labelled spans and six negative controls. With openpyxl and umya, default PII mode masked five exact spans and two shorter spans and missed one. The KR finance policy masked all eight exact spans and left all six negative cells clear. The scoped PII run also masked the same email on a hidden sheet. The run reopened the encrypted SQLite keyset and restored original cell values and types. Checks inspected parsed XML and relationship content for the selected originals.

In `mode="all"`, openpyxl masked the 14 selected text cells. In `mode="all_cells"`, it masked 70 selected cells including numbers, dates, booleans and formulas. Both runs restored the original values and types, and `token_mode="length"` restored the original workbook bytes. Native bulk verified eight token-bearing cells, removal of the corresponding originals from XML, and value restoration. A custom regex was verified on a single selected cell. [XLSX options](GUIDE.md#veil-xlsx-data-rows)

On the 20,000-row, eight-column XLSX with one email per row, the openpyxl PII round trip took 7.22 s p50 on `develop` and 7.44 s on the update. Three pairs followed one warmup pair. The timer includes masking the first column, encrypted SQLite writing and reopening, and restoration. Every sample preserved the header and the other seven columns and restored all original cell values. The package suite passed 351 tests, including all 52 XLSX tests, with one optional NER skip. The full 10,000-case synthetic privacy corpus and all 23 KDPII benchmark tests passed. [Test commands](GUIDE.md#develop)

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

The text workloads timed detection on Python strings already in memory and used ten warmups per fixture. These text rows predate later detector changes. The December 1 recheck measured a 5.36 ms p95 for 1 MiB with no matches. [Default detection follow-up](#default-detection-follow-up) The image workloads used two warmups per engine and received the redaction coordinates as input.

### Encrypted local keysets

| Backend | Values per keyset | Operation | P95 |
| --- | ---: | --- | ---: |
| SQLite | 2 | Write | 0.369 ms |
| SQLite | 2 | Reopen and read | 0.204 ms |
| SQLite | 128 | Write | 0.590 ms |
| SQLite | 128 | Reopen and read | 0.373 ms |

Each SQLite workload used 20 samples and three warmups with application-layer AES-256-GCM. The public quickstart uses SQLite. Callers pass the store to the masking and restoration APIs.

## Latency on Windows

The Windows rerun used **Windows 11 Pro x64 (build 26200), AMD Ryzen 7 5700X** with eight cores and 48 GB of memory. The runtime was CPython 3.12.16 (MSVC build) with the locked dependencies and native wheels built from the same checkout. The source was `6236c79`, which has the same detector as `a75a8f8`. Defender real-time protection was on. The power plan was Power saver with processor boost active. In the first pass, processor utility was below 3% when most workloads started and 12–15% before the gateway and XLSX round-trip runs. The second pass started some workloads at up to 48% utility.

Each workload used the sample and warmup counts of the matching macOS rows unless a table states otherwise. Outside the timer, detection samples were compared with the first output and round-trip samples with the original input. The repeated-name Office and gateway scripts check only that each call succeeds. P95 uses nearest rank. The workloads ran in two consecutive passes, and the tables show the first pass unless noted. The macOS values repeat the closest earlier rows in this report. They come from other commits and runs, so the comparison is approximate.

### Detection on Windows

| Fixed text workload | Default p50 / p95 | KR, US and UK p50 / p95 | With Korean prose p50 / p95 | macOS default p50 |
| --- | ---: | ---: | ---: | ---: |
| 1 MiB, no matches | 3.28 / 4.24 ms | 247.51 / 291.29 ms | 246.11 / 254.28 ms | 5.16 ms |
| 1 MiB, one late email | 3.40 / 6.54 ms | 246.99 / 322.38 ms | 250.64 / 320.76 ms | 5.10 ms |
| 1 MiB, dense email | 289.29 / 336.66 ms | 617.64 / 682.97 ms | 647.11 / 704.06 ms | 320.31 ms |
| Korean prose fixture, 10,000 characters | 1.89 / 1.94 ms | 5.37 / 5.99 ms | 8.02 / 9.14 ms | 2.81 ms |

The 1 MiB clear and late-email inputs used 60 runs after ten warmups. The others used 20 runs after two warmups. In the second pass, default dense email took 329.52 ms p50 and the other default rows moved by at most 0.14 ms. On macOS, the 10,000-character input with Korean prose enabled took 8.04 ms p50. Peak working set was 42.1 MiB for the default process and 49.6 MiB with three regions. [Fixed text fixtures](benchmarks/ko_prose/benchmark.py)

| Detection input | Policy | Rounds | Windows p50 / p95 | Second pass p50 | macOS p50 / p95 |
| --- | --- | ---: | ---: | ---: | ---: |
| KDPII test, 43,442 inputs | Default | 25 | 219.33 / 313.31 ms | 225.56 ms | 153.43 / 187.84 ms |
| KDPII test, 43,442 inputs | KR finance | 25 | 732.98 / 794.41 ms | 784.31 ms | 488.24 / 497.31 ms |
| CP-04, 120 inputs | Default | 25 | 0.66 / 0.99 ms | 1.16 ms | — |
| CP-04, 120 inputs | KR finance | 25 | 1.88 / 2.56 ms | 3.59 ms | 1.54 / 1.62 ms |
| Mixed text, approximately 120 KB | Default | 30 | 44.27 / 62.71 ms | 43.15 ms | 39.19 / 44.71 ms |
| Mixed text, approximately 120 KB | KR finance | 30 | 122.97 / 135.71 ms | 118.93 ms | 96.39 / 102.79 ms |

Each round followed two warmups and ran the public detector over in-memory strings. The macOS KDPII default row is from `a75a8f8`. The macOS KR finance row predates that commit's faster account and card scans. KDPII and CP-04 spans were identical in both passes. KDPII exact recall matched the macOS counts: 472/654 accounts and 91/671 cards by default, and 653/654 and 665/671 with KR finance. Both profiles found 577/581 fixed, internet and national service phone numbers and 506/506 mobile numbers. [Korean corpora](benchmarks/kdpii/README.ko.md#실제-탐지-경로)

### Documents, keysets and gateway on Windows

| Workload | Samples | Windows p50 / p95 | Other run p50 | macOS p50 / p95 |
| --- | ---: | ---: | ---: | ---: |
| DOCX repeated names, 6,000 paragraphs | 15 | 0.317 / 0.429 s | 0.291 s | 0.204 / 0.270 s |
| XLSX repeated names, 20,000 rows | 15 | 1.573 / 1.693 s | 1.549 s | 0.859 / 0.886 s |
| XLSX round trip, openpyxl | 5 | 13.00 / 14.01 s | 14.58 s | 7.747 / 8.408 s |
| XLSX round trip, umya | 5 | 13.04 / 13.73 s | 14.56 s | 7.840 / 8.207 s |
| Gateway overhead, 32 KiB loopback request | 6 × 60 pairs | 8.60–10.26 / 9.50–18.08 ms | — | 6.41 / 6.97 ms |

The repeated-name rows time masking and the plaintext SQLite write. They used 15 samples on Windows, where the macOS XLSX row used five pairs. [Repeated-name fixtures](benchmarks/office_repeats/measure.py) The XLSX round trip used a synthetic workbook with a header, 20,000 data rows, eight columns and a unique email in the first column. It applied `mode="detect"` to that column with an encrypted SQLite store, and timed masking, reopening the store and restoration after one warmup per engine. Masked emails, the other seven columns and the restored values were checked outside the timer. The table shows a dedicated rerun. In the full pass, samples ranged from 11.9 to 24.8 s. The gateway row gives the range over six processes. [Loopback fixture](benchmarks/llm_gateway/latency.py)

| Storage workload | Samples | Windows p50 / p95 | macOS p95 |
| --- | ---: | ---: | ---: |
| SQLite keyset, 2 values, write | 20 | 4.84 / 5.44 ms | 0.369 ms |
| SQLite keyset, 2 values, reopen and read | 20 | 1.62 / 1.77 ms | 0.204 ms |
| SQLite keyset, 128 values, write | 20 | 4.95 / 5.23 ms | 0.590 ms |
| SQLite keyset, 128 values, reopen and read | 20 | 1.76 / 1.97 ms | 0.373 ms |
| 1 MiB text, no matches, mask | 20 | 14.74 / 15.51 ms | 6.74 ms |
| 1 MiB text, no matches, restore | 20 | 2.08 / 2.58 ms | 0.71 ms |
| 1 MiB text, one late email, mask | 20 | 15.99 / 18.58 ms | 7.21 ms |
| 1 MiB text, one late email, restore | 20 | 2.60 / 2.87 ms | 1.02 ms |

The keyset rows used three warmups with application-layer AES-256-GCM and synthetic email values. The write timer starts after the store is opened. The text rows used two warmups. Mask time includes detection, creating a new SQLite store file and the encrypted write. Restore time includes reopening the store. The macOS text rows come from the [international detector comparison](#international-detector-p95-on-macos).

Compared with the macOS rows, the default fixed text workloads took 10–36% less time at p50. The corpus, Office and gateway workloads took 1.1–1.8 times as long. Encrypted SQLite keyset writes took about 5 ms regardless of size, 9–15 times the macOS P95. Detection accounts for about 3.3 ms of the 1 MiB mask time.

This rerun did not cover the E0 holdout, whose evaluator and corpus are outside the repository. It also did not cover the dense finance and numeric chain inputs, the November document and image round trips, the five-line and five-cell KR finance round trips, or the container memory run, whose fixtures are not in the repository. `benchmarks/ko_prose/benchmark.py` imports the Unix `resource` module. The Windows run supplied the peak working set through a stand-in module.

### Claude Code tool-use blocks

The gateway change that accepts Claude Code's tool-use blocks was compared on the same PC against `ddb2df8`. The two snapshots ran in separate processes in alternating order. Requests without the new blocks add one lookup per protocol object.

| Workload | Rounds | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: | ---: |
| Gateway overhead, 32 KiB loopback request | 4 × 60 pairs | 9.23–9.65 → 8.91–9.09 ms | 14.04–24.87 → 10.36–16.35 ms |
| `veil_request`, 39,573-byte follow-up without the new blocks | 4 × 60 | 9.65–10.03 → 9.47–9.96 ms | 10.73–11.80 → 10.97–15.98 ms |
| `veil_request`, 44,608-byte follow-up with the new blocks | 4 × 60 | rejected → 12.07–12.48 ms | rejected → 13.05–16.97 ms |

The follow-up fixture has a 17 KB system prompt, 15 tool definitions, a tool call that writes a synthetic phone number and email, and its result. The second shape adds `caller`, three tool definitions in `tool_addition` blocks and three `tool_removal` blocks. Each run checked outside the timer that neither synthetic value remained. Default fixed-text detection and the repeated-name Office runs, whose code did not change, stayed within run-to-run variation over two alternating rounds. [Loopback fixture](benchmarks/llm_gateway/latency.py) · [Tool-use fixture](benchmarks/llm_gateway/tool_request.py)

### Attachments and web search in the gateway

The change that omits or masks attachments and accepts tool search and web search blocks was compared on the same PC against `b81d31f`. The two snapshots ran in separate processes in alternating order.

| Workload | Rounds | Previous → current p50 | Previous → current p95 |
| --- | ---: | ---: | ---: |
| Gateway overhead, 32 KiB loopback request | 4 × 60 pairs | 9.14–9.49 → 9.28–9.71 ms | 10.27–24.35 → 10.51–22.06 ms |
| `veil_request`, 39,573-byte follow-up without Claude Code blocks | 4 × 60 | 9.59–10.52 → 9.81–10.48 ms | 11.36–12.97 → 11.48–12.03 ms |
| `veil_request`, 44,608-byte follow-up with Claude Code blocks | 4 × 60 | 11.71–12.71 → 12.59–13.05 ms | 12.79–16.73 → 13.66–17.00 ms |

Attachment handling was timed on the current code with a Read tool result that holds a 900 × 260 PNG or a one-page PDF. Both files show four lines, including a synthetic email and phone number. Masking used Tesseract 5.4.0 with English data. A new conversation runs OCR. A repeated request in the same conversation reuses the masked copy.

| Attachment workload | Runs | p50 | p95 |
| --- | ---: | ---: | ---: |
| Omit the PNG | 60 | 0.10 ms | 0.18 ms |
| Mask the PNG, new conversation | 10 | 148.70 ms | 152.10 ms |
| Mask the PNG, repeated request | 30 | 0.21 ms | 0.36 ms |
| Mask the PDF, new conversation | 10 | 205.36 ms | 210.41 ms |
| Mask the PDF, repeated request | 30 | 0.18 ms | 0.25 ms |

Outside the timer, Tesseract read the masked PNG and PDF again and found neither synthetic value. The PDF lost the whole lines that held a value, because automatic PDF redaction removes matched text objects. The payment card rule that now requires a first digit of 2–6 or 9 left the KDPII dev and test reports identical in the default and KR finance profiles. [Attachment fixture](benchmarks/llm_gateway/attachments.py) · [Tool-use fixture](benchmarks/llm_gateway/tool_request.py)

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

The release checkout includes [correctness checks](GUIDE.md#develop). The timing and memory tables summarize archived benchmarks.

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

## Policy detection pre-scans

On December 11, 2026 (18:57–19:30 UTC), a macOS ARM64 host (Apple M2 Pro) with CPython 3.12.7 ran `benchmarks/ko_prose/benchmark.py --profile default`, `kr`, `us` and `multi` from the 0.4 release candidate working tree, once with the 0.4 package and once with the `v0.3.0` package on `PYTHONPATH`. With a 0.3 package, the script builds the profiles from `DetectionPolicy`, and every result records which API it measured. Each profile ran in its own process, four rounds with the versions interleaved; rounds 2 and 4 ran 0.4 first. Before each process the script waited until the one-minute load average was 2.0 or lower, and it set aside and repeated a round in which a process ended above 2.5. Three rounds were repeated; the kept processes started at loads of 1.88–1.99 and ended at 1.95–2.47. Each 1 MiB clear and late-email row used 60 runs after ten warmups. The others used 20 runs after two warmups. A row gives the mean p50 of the four rounds and the highest p95, and the ratio compares those p95 values. Every row except US log lines is within 1.2 times the 0.3.0 p95, and so is every round of those rows. US log lines have a table ratio of 1.19 and per-round p95 ratios of 1.17, 1.15, 1.15 and 1.21; their per-round p50 ratios are 1.15, 1.15, 1.15 and 1.21. In round 4 the 0.4 US process had a p50 3.9 to 4.8% higher than the mean of the other rounds on dense email, Korean prose, log and CSV inputs, while its paired 0.3.0 process stayed within 0.6%. Four more US-only rounds about 12 minutes later, with the same script limited to the US profile and the same load limits, after changes only to modules that `detect()` does not call (19:42–19:47 UTC, loads 1.59–1.99 at start and 1.97–2.18 at end, none repeated), gave US log p95 ratios of 1.14, 1.15, 1.16 and 1.15 and a table ratio of 1.15. The 0.4 default applies the universal rules, while the 0.3.0 default applied the Korean rules. Default compares 0.3.0 `detect(text)` with 0.4 `detect(text)`; KR compares 0.3.0 `DetectionPolicy()` with 0.4 `Policy.kr()`; US compares 0.3.0 `DetectionPolicy(regions=("US",))` with 0.4 `Policy.us()`; KR, US and UK compares 0.3.0 `DetectionPolicy(regions=("KR", "US", "UK"))` with 0.4 `Policy.for_regions("KR", "US", "UK")`. [Raw results, script and summary](benchmarks/ko_prose/v04-policy-perf/)

| Fixed text workload | Profile | 0.3.0 p50 / p95 | 0.4 p50 / p95 | p95 ratio |
| --- | --- | ---: | ---: | ---: |
| 1 MiB, no matches | Default | 5.07 / 5.27 ms | 0.36 / 0.47 ms | 0.09 |
| 1 MiB, no matches | KR | 97.03 / 97.89 ms | 0.36 / 0.40 ms | 0.00 |
| 1 MiB, no matches | US | 147.37 / 154.44 ms | 0.36 / 0.37 ms | 0.00 |
| 1 MiB, no matches | KR, US and UK | 209.50 / 216.83 ms | 0.36 / 0.37 ms | 0.00 |
| 1 MiB, one late email | Default | 5.10 / 5.54 ms | 0.36 / 0.57 ms | 0.10 |
| 1 MiB, one late email | KR | 97.02 / 98.03 ms | 0.36 / 0.38 ms | 0.00 |
| 1 MiB, one late email | US | 147.44 / 153.37 ms | 0.36 / 0.37 ms | 0.00 |
| 1 MiB, one late email | KR, US and UK | 209.53 / 211.49 ms | 0.36 / 0.38 ms | 0.00 |
| 1 MiB, dense email | Default | 246.24 / 251.75 ms | 271.95 / 291.99 ms | 1.16 |
| 1 MiB, dense email | KR | 381.24 / 388.72 ms | 362.18 / 369.52 ms | 0.95 |
| 1 MiB, dense email | US | 332.43 / 338.65 ms | 341.49 / 361.82 ms | 1.07 |
| 1 MiB, dense email | KR, US and UK | 519.71 / 538.04 ms | 483.68 / 489.91 ms | 0.91 |
| Korean prose fixture, 10,000 characters | Default | 1.94 / 2.05 ms | 0.98 / 1.01 ms | 0.49 |
| Korean prose fixture, 10,000 characters | KR | 2.88 / 3.10 ms | 1.99 / 2.04 ms | 0.66 |
| Korean prose fixture, 10,000 characters | US | 2.81 / 2.86 ms | 2.14 / 2.24 ms | 0.78 |
| Korean prose fixture, 10,000 characters | KR, US and UK | 5.04 / 5.11 ms | 3.88 / 3.94 ms | 0.77 |
| 1 MiB log lines with times and `key=value` pairs | Default | 236.29 / 239.35 ms | 185.50 / 189.11 ms | 0.79 |
| 1 MiB log lines with times and `key=value` pairs | KR | 297.89 / 302.37 ms | 285.96 / 289.03 ms | 0.96 |
| 1 MiB log lines with times and `key=value` pairs | US | 225.39 / 229.38 ms | 262.57 / 272.28 ms | 1.19 |
| 1 MiB log lines with times and `key=value` pairs | KR, US and UK | 439.98 / 443.14 ms | 410.94 / 416.96 ms | 0.94 |
| 1 MiB CSV rows with dates and amounts | Default | 236.68 / 238.60 ms | 166.29 / 168.03 ms | 0.70 |
| 1 MiB CSV rows with dates and amounts | KR | 312.88 / 314.30 ms | 256.52 / 258.23 ms | 0.82 |
| 1 MiB CSV rows with dates and amounts | US | 246.51 / 247.74 ms | 258.01 / 267.90 ms | 1.08 |
| 1 MiB CSV rows with dates and amounts | KR, US and UK | 467.75 / 472.38 ms | 395.49 / 397.04 ms | 0.84 |

Each row compares the same profile. Code that called 0.3 `detect(text)` without a policy matches the 0.3.0 Default rows. If it passes `Policy.kr()` in 0.4 to keep the Korean rules, compare it with the 0.4 KR rows: 1 MiB dense email p95 went from 251.75 to 369.52 ms (1.47 times), log lines from 239.35 to 289.03 ms (1.21 times) and CSV rows from 238.60 to 258.23 ms (1.08 times). 0.3 skipped form labels and regional rules when no policy was given. US log lines are slower because 0.4 runs the generic account and passport rules and IBAN in every policy, while 0.3 limited a policy without `KR` to the email, card and IP rules next to its regional, form-label and English account rules. On this input the account rule takes the date at the start of every line as a candidate and checks the text before it for an account keyword, and the passport and IBAN scans read the whole input. These four rounds replace the earlier two-round table, whose load was not logged, and the reruns that logged one-minute loads of 2.6 to 4.2. One round of the main run exceeds 1.2. On December 12, 2026 the 0.4 release was approved with this result, because the supplementary rounds show a steady cost of about 1.15 times; an optimization of this path is planned for a 0.4.x release.

Policy detection skips rules that need an ASCII digit when the input has none, skips field labels when no `:`, `=`, `：` or `＝` is present, finds MAC addresses from separator pairs, looks for IBAN check digits before their country letters, and replaces existing tokens only when the input contains a digit and `veilkit`. Randomized comparisons found no difference from the full scans: 200,000 inputs for the MAC search and 50,000 digit-free inputs for the regional rules in ad hoc runs, and 20,000 seeded inputs for the IBAN search in `test_iban_search_matches_a_scan_of_every_country_code`. The dense email row is dominated by per-match field, email and merge work. The 0.4 default also reads the `Email:` labels that the 0.3.0 default skipped.

An ad hoc check on the same host used 1 MiB of contact rows such as `Kim,+82 70 1234 5678,+44 20 7946 0958,ok`, ten runs after two warmups per version, twice. 0.4 masks 51,150 numbers where 0.3.0 masked 25,575, because the universal rule also covers the `+44` numbers. The default took 358–360 ms p50 (0.3.0 default: 600–606 ms) and `Policy.kr()` took 805–808 ms (0.3.0 `DetectionPolicy()`: 669–670 ms, 1.20 to 1.21 times per paired round). In a profile, the Korean account candidates for each spaced number took about 60% of the KR time. Another ad hoc check used 1 MiB of `Card: 4111 1111 1111 1111, jane@example.com` rows: the p50 of ten runs after two warmups, in three rounds that alternated the versions in one session, with a one-minute load average of about 3.2 to 3.3 logged before and after. Each ratio below is the range of the three per-round ratios. `Policy.kr()` took 407.37–409.87 ms against 415.85–416.63 ms for 0.3.0 `DetectionPolicy()` (0.98 times). `Policy.us()` took 387.35–400.36 ms against 341.26–343.26 ms for 0.3.0 `DetectionPolicy(regions=("US",))` (1.13 to 1.17 times). With a policy that does not include `KR`, 0.3 limited its base rule set to the email, card and IP rules, next to the regional, form-label and English account rules, and found IBANs only with `EU` or `UK`. 0.4 also runs the generic account and passport rules and IBAN in every policy, and checks cards before English bank accounts. Without a policy, 0.3.0 took 326.31–328.12 ms and the 0.4 default took 309.68–311.43 ms (0.95 times). Code that switches from 0.3 without a policy to `Policy.kr()` takes 1.25 times as long here, because 0.3 skipped form labels and regional rules when no policy was given.
