# Rebuild the English financial lexicon

`collect_en_banks.py` reads approved local snapshots. The runtime reads the generated TSV and needs no network or collector dependencies.

| Snapshot file | Official source and terms | Included scope |
| --- | --- | --- |
| `fdic.csv` | [FDIC BankFind API](https://api.fdic.gov/banks/docs/) | Active institution names from the NAME field |
| `ncua.zip` | [NCUA active credit union list](https://ncua.gov/analysis/credit-union-corporate-call-report-data) · [NCUA public data policy](https://ncua.gov/news/publication-search/information-resource-management/annual-information-resource-management-strategic-plan) | Credit Union name column of the quarterly workbook |
| `osfi.csv` | [OSFI open data](https://open.canada.ca/data/dataset/b27ec3ef-7338-4e76-a6fd-128339a92df5) · [OGL Canada](https://open.canada.ca/en/open-government-licence-canada) | Company Name for the Banks group |
| `apra.html` | [APRA ADI register](https://www.apra.gov.au/registers/list-registered-authorised-deposit-taking-institutions) · [Copyright terms](https://www.apra.gov.au/copyright) | Entity names for domestic ADIs, foreign subsidiaries and foreign branches |

The [source manifest](../../packages/veilkit/src/veilkit/_lexicons/SOURCES.json) lists exact URLs, fetch date, snapshot hashes and reasons for excluding the PRA, EBA and ECB directories. Obtain the files from those URLs and retain the snapshots outside the repository for an exact rebuild. URLs that point to current registers can yield newer data.

Install VeilKit's development or document environment with `openpyxl` and `lxml`. Run the collector from the repository root.

```sh
python scripts/lexicons/collect_en_banks.py --snapshots /path/to/snapshots --as-of 2026-12-01
```

The collector lowercases and normalizes names, removes legal suffixes, and deduplicates by region. It emits names up to 36 characters and six words to match the largest supported context window. The manifest records each source checksum and the SHA-256 of the generated TSV.
