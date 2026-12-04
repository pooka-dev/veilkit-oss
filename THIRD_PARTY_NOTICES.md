# Third-party licenses

Veilkit's code is MIT. The Veilkit Python distribution also packages institution names under CC BY 4.0 and the Open Government Licence – Canada ([English financial institution names](#english-financial-institution-names)), so its license expression is `MIT AND CC-BY-4.0 AND OGL-Canada-2.0`. Its base install has no third-party runtime dependencies. Optional Python dependencies are installed as separate upstream distributions. The table describes the locked dependencies for local verification. Each upstream distribution carries its own terms and may contain separate notices for its bundled components.

| Installation | Dependency licenses |
| --- | --- |
| `[encryption]` | cryptography (Apache-2.0 or BSD-3-Clause), cffi (MIT-0), pycparser (BSD-3-Clause) |
| `[rocksdb]` | Encryption dependencies plus RocksDict (MIT). Its embedded RocksDB has an Apache-2.0 option. |
| `[phone]` | [phonenumberslite (Apache-2.0)](https://github.com/daviddrysdale/python-phonenumbers/blob/v9.0.44/LICENSE) |
| `[dictionary]` | pyahocorasick (BSD-3-Clause and public-domain components) |
| `[xlsx]` | openpyxl and et_xmlfile (MIT), defusedxml (PSF License v2), lxml (BSD-3-Clause) |
| `[docx]` | python-docx (MIT), lxml (BSD-3-Clause), typing-extensions (PSF-2.0) |
| `[pptx]`, `[hwpx]` | lxml (BSD-3-Clause) |
| `[image]` | Pillow (MIT-CMU) |
| `[pdf]` | [pypdfium2 (Apache-2.0 or BSD-3-Clause)](https://github.com/pypdfium2-team/pypdfium2#license), PDFium (BSD-style) and the bundled wheel's dependency notices |

For a downstream application that bundles the upstream wheels, consult the notices in the exact platform artifacts, including [lxml's component notices](https://github.com/lxml/lxml/blob/lxml-6.1.3/LICENSES.txt) and [Pillow's bundled libraries](https://pillow.readthedocs.io/en/stable/installation.html#external-libraries). Veilkit wheels do not bundle those Python dependencies. Korean grammar repair can use a separately installed Kiwi analyzer. Its model and dependencies retain their own terms, including [tqdm's MPL-2.0 and MIT terms](https://tqdm.github.io/licence/).

## Native wheels

Veilkit's Rust source is MIT. The native wheels include the dependency license texts and notices for their locked Cargo graphs.

- [CSV, Markdown and PNG](native/formats/THIRD_PARTY_NOTICES.txt)
- [XLSX](native/xlsx/THIRD_PARTY_NOTICES.txt)

Regenerate these files with cargo-about 0.9.3 when changing either Cargo.lock. Run the command from the repository root for `formats` and `xlsx`.

```sh
crate=xlsx
notice="native/$crate/THIRD_PARTY_NOTICES.txt"
cargo about generate --locked --fail --all-features \
  --manifest-path "native/$crate/Cargo.toml" --config native/about.toml \
  native/third-party.hbs --output-file "$notice"
python - "$notice" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
lines = (line.rstrip() for line in path.read_text(encoding="utf-8").splitlines())
path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
PY
```

## Benchmark datasets

Veilkit distributions and this repository do not include third-party benchmark data. [`benchmarks/datasets/fetch.py`](benchmarks/datasets/fetch.py) downloads only the approved open datasets listed in [`sources.json`](benchmarks/datasets/sources.json) to a directory outside the repository and writes each dataset's license and required attribution next to the data. The dataset list, licenses and citations are in the [benchmark dataset guide](benchmarks/datasets/README.ko.md#출처-표기-필수).

## English financial institution names

The packaged [regional financial lexicon](packages/veilkit/src/veilkit/_lexicons/en_financial.tsv) contains selected public institution names. VeilKit normalized legal suffixes, capitalization and spacing, and filtered and deduplicated the names. The [source manifest](packages/veilkit/src/veilkit/_lexicons/SOURCES.json) records the exact source snapshots and terms.

- Source [FDIC BankFind Suite](https://api.fdic.gov/banks/docs/) and [NCUA list of active federally insured credit unions](https://ncua.gov/analysis/credit-union-corporate-call-report-data). US federal public data.
- Contains information licensed under the [Open Government Licence – Canada](https://open.canada.ca/en/open-government-licence-canada). Source [Office of the Superintendent of Financial Institutions, Who we regulate](https://open.canada.ca/data/dataset/b27ec3ef-7338-4e76-a6fd-128339a92df5).
- © Australian Prudential Regulation Authority 2024. Source [APRA register of authorised deposit-taking institutions](https://www.apra.gov.au/registers/list-registered-authorised-deposit-taking-institutions), under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

The wheel carries these notices in `licenses/THIRD_PARTY_NOTICES.txt` ([source](packages/veilkit/THIRD_PARTY_NOTICES.txt)).

## Korean financial institution names

The [Korean financial lexicon](packages/veilkit/src/veilkit/_lexicons/kr_financial.tsv) lists individual Open Banking participant names ([KFTC](https://openapi.kftc.or.kr/service/openBanking)) and card issuer names ([CREFIA](https://m.crefia.or.kr/)) transcribed as factual identifiers. No database export from either source is included. The other entries were written for Veilkit.
