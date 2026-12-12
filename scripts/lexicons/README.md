# Rebuild the English financial lexicon

`collect_en_banks.py` reads approved local snapshots. The runtime reads the generated TSV and needs no network or collector dependencies.

| Snapshot file | Official source and terms | Included scope |
| --- | --- | --- |
| `fdic.csv` | [FDIC BankFind API](https://api.fdic.gov/banks/docs/) | Active institution names from the NAME field |
| `ncua.zip` | [NCUA active credit union list](https://ncua.gov/analysis/credit-union-corporate-call-report-data) · [NCUA public data policy](https://ncua.gov/news/publication-search/information-resource-management/annual-information-resource-management-strategic-plan) | Credit Union name column of the quarterly workbook |

The [source manifest](../../packages/veilkit/src/veilkit/_lexicons/SOURCES.json) lists exact URLs, fetch date, snapshot hashes and reasons for excluding the PRA, EBA and ECB directories. Obtain the files from those URLs and retain the snapshots outside the repository for an exact rebuild. URLs that point to current registers can yield newer data.

The collector accepts only US federal public data. It does not collect the Australian (APRA, CC BY 4.0) or Canadian (OSFI, Open Government Licence – Canada) registers, because their attribution terms would add to the wheel's MIT license expression. `AU` and `CA` keep the shared account and routing cues.

Install VeilKit's development or document environment with `openpyxl`. Run the collector from the repository root.

```sh
python scripts/lexicons/collect_en_banks.py --snapshots /path/to/snapshots --as-of 2026-12-01
```

The collector lowercases and normalizes names, removes legal suffixes, and deduplicates by region. It emits names up to 36 characters and six words to match the largest supported context window. The manifest records each source checksum and the SHA-256 of the generated TSV.

`strength()` in the collector marks a name as weak when it is a single word, has six characters or fewer, appears in `WEAK`, or has no institution word (`bank`, `banc`, `bancorp`, `bancshares`, `banking`, `banker`, `bankers`, `savings`, `trust`, `credit union`, `fsb`, `fcu`, or `federal`) while it comes from NCUA or contains a one-letter word. A weak name supports an account number only with an attached account or institution cue. The packaged TSV uses the same rule, and a unit test compares them.
