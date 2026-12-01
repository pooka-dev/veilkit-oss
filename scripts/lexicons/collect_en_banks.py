"""Generate the English financial lexicon from locally downloaded approved snapshots."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import unicodedata
from contextlib import closing
from datetime import date
from pathlib import Path
from zipfile import ZipFile

DATA = Path(__file__).resolve().parents[2] / "packages/veilkit/src/veilkit/_lexicons"
SOURCES = {
    "fdic": {
        "region": "US",
        "file": "fdic.csv",
        "url": "https://api.fdic.gov/banks/institutions?filters=ACTIVE%3A1&fields=NAME&limit=10000&format=csv",
        "license": "US-PD",
        "license_url": "https://uscode.house.gov/view.xhtml?req=granuleid:USC-prelim-title17-section105",
        "terms": "https://www.fdic.gov/about/website-policies",
        "attribution": "Source: FDIC BankFind Suite. Active institution names normalized by VeilKit.",
    },
    "ncua": {
        "region": "US",
        "file": "ncua.zip",
        "url": "https://ncua.gov/files/publications/analysis/federally-insured-credit-union-list-june-2026.zip",
        "license": "US-PD",
        "license_url": "https://uscode.house.gov/view.xhtml?req=granuleid:USC-prelim-title17-section105",
        "terms": "https://ncua.gov/news/publication-search/information-resource-management/annual-information-resource-management-strategic-plan",
        "attribution": "Source: NCUA list of active federally insured credit unions. Names normalized by VeilKit.",
    },
    "osfi": {
        "region": "CA",
        "file": "osfi.csv",
        "url": "https://open.canada.ca/data/dataset/b27ec3ef-7338-4e76-a6fd-128339a92df5/resource/945045fa-2de0-47d4-aad2-144d69467824/download/who_we_regulate_fi_eng.csv",
        "license": "OGL-CA-2.0",
        "license_url": "https://open.canada.ca/en/open-government-licence-canada",
        "terms": "https://open.canada.ca/en/open-government-licence-canada",
        "attribution": "Contains information licensed under the Open Government Licence – Canada. Source: OSFI, Who we regulate.",
    },
    "apra": {
        "region": "AU",
        "file": "apra.html",
        "url": "https://www.apra.gov.au/registers/list-registered-authorised-deposit-taking-institutions",
        "license": "CC-BY-4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "terms": "https://www.apra.gov.au/copyright",
        "attribution": "© Australian Prudential Regulation Authority 2024. Institution names normalized by VeilKit.",
    },
    "boe_pra": {
        "region": "UK",
        "url": "https://www.bankofengland.co.uk/prudential-regulation/authorisations/which-firms-does-the-pra-regulate",
        "terms": "https://www.bankofengland.co.uk/legal/",
        "disabled_reason": "Bank of England database OGL terms were not established for this separate PRA directory.",
    },
    "eba": {
        "region": "EU",
        "url": "https://www.eba.europa.eu/risk-and-data-analysis/data/registers",
        "terms": "https://www.eba.europa.eu/find-out-about-us/legal-notice",
        "disabled_reason": "Commercial redistribution of normalized names from the member authorities was not verified.",
    },
    "ecb": {
        "region": "EU",
        "url": "https://www.ecb.europa.eu/stats/financial_corporations/list_of_financial_institutions/html/index.en.html",
        "terms": "https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/usage_policy.en.html",
        "disabled_reason": "Statistics reuse requires unmodified data and excludes third-party data without permission.",
    },
}
ALLOWED = {"US-PD", "OGL-CA-2.0", "CC-BY-4.0"}
REGIONS = ("AU", "CA", "EU", "UK", "US")
SUFFIX = re.compile(
    r"(?:[ ,]+(?:n\.?\s*a\.?|national association|corp\.?|corporation|inc\.?|incorporated|llc|"
    r"llp|plc|ltd\.?|limited|pty(?: ltd\.?| limited)?|company|co\.?))+$",
    re.IGNORECASE,
)
WEAK = {"bank", "credit union", "building society", "first", "citizens", "regions"}
HINTS = (
    "account no",
    "account number",
    "routing number",
    "aba",
    "sort code",
    "bsb",
    "transit number",
)


def normalize(name: str) -> str:
    name = unicodedata.normalize("NFKC", name).casefold().strip(" *.,\t\n")
    name = re.sub(r"\s*\(trading as .*?\)\s*$", "", name)
    name = SUFFIX.sub("", name).strip(" ,.")
    return " ".join(re.findall(r"[^\W_]+", name))


def fdic(data: bytes) -> list[str]:
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    if not rows or len(rows) >= 10_000:
        raise ValueError("unexpected FDIC row count or truncated response")
    return [row["NAME"] for row in rows]


def osfi(data: bytes) -> list[str]:
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    return [row["Company Name"] for row in rows if row["FI Group Name"] == "Banks"]


def ncua(data: bytes) -> list[str]:
    from openpyxl import load_workbook

    with ZipFile(io.BytesIO(data)) as archive:
        [entry] = [
            item for item in archive.infolist() if item.filename.endswith(".xlsx")
        ]
        if entry.file_size > 8 * 1024 * 1024:
            raise ValueError("NCUA workbook exceeds the snapshot limit")
        contents = archive.read(entry)
    with ZipFile(io.BytesIO(contents)) as workbook_archive:
        if (
            sum(item.file_size for item in workbook_archive.infolist())
            > 64 * 1024 * 1024
        ):
            raise ValueError("NCUA workbook exceeds the expanded snapshot limit")
    workbook = load_workbook(io.BytesIO(contents), read_only=True, data_only=True)
    with closing(workbook):
        rows = workbook["FICUs"].values
        column = next(rows).index("Credit Union name")
        return [row[column] for row in rows if isinstance(row[column], str)]


def apra(data: bytes) -> list[str]:
    from lxml import html

    root = html.fromstring(data)
    headings = {
        "Australian-owned authorised deposit-taking institutions",
        "Foreign subsidiary banks",
        "Branches of foreign banks",
    }
    tables = root.xpath(
        '//table[.//th[translate(normalize-space(.),"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="entity name"]]'
    )
    cells = [
        cell
        for table in tables
        if any(
            title.text_content().strip() in headings
            for title in table.xpath("preceding::h2[1]")
        )
        for cell in table.xpath(".//tr/td[1]")
    ]
    return [
        name
        for cell in cells
        if (
            name := next(
                (
                    item.strip()
                    for item in cell.xpath("./text()|./p[1]//text()")
                    if item.strip()
                ),
                "",
            )
        )
    ]


def collect(snapshots: Path, as_of: date) -> tuple[bytes, dict]:
    adapters = {"fdic": fdic, "ncua": ncua, "osfi": osfi, "apra": apra}
    rows: dict[tuple[str, str, str], str] = {}
    records = {}
    for source, meta in SOURCES.items():
        record = {**meta, "checked_on": as_of.isoformat()}
        records[source] = record
        if "disabled_reason" in record:
            continue
        if record["license"] not in ALLOWED:
            raise ValueError("Source license is outside the allowlist")
        path = snapshots / record["file"]
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("Source snapshot exceeds the size limit")
        data = path.read_bytes()
        names = adapters[source](data)
        if not names:
            raise ValueError("No institution names found in a source snapshot")
        record.update(sha256=hashlib.sha256(data).hexdigest(), rows=len(names))
        for raw in names:
            term = normalize(raw)
            if (
                2 <= len(term) <= 36
                and len(term.split()) <= 6
                and any(char.isalpha() for char in term)
            ):
                rows.setdefault((record["region"], "bank", term), source)
    for region in REGIONS:
        for hint in HINTS:
            rows[region, "account_hint", hint] = "manual"
        for term in ("credit union", "building society"):
            rows[region, "institution_hint", term] = "manual"
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    writer.writerow(("term", "strength", "category", "region", "source_id"))
    for (region, category, term), source in sorted(rows.items()):
        strength = (
            "weak"
            if category == "bank" and (term in WEAK or " " not in term)
            else "strong"
        )
        writer.writerow((term, strength, category, region, source))
    return output.getvalue().encode(), records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, default=DATA)
    args = parser.parse_args()
    data, sources = collect(args.snapshots, args.as_of)
    manifest_path = args.output / "SOURCES.json"
    manifest = (
        json.loads(manifest_path.read_bytes())
        if manifest_path.exists()
        else {"version": 1}
    )
    manifest.setdefault("sources", {}).update(sources)
    manifest.setdefault("sha256", {})["en_financial.tsv"] = hashlib.sha256(
        data
    ).hexdigest()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "en_financial.tsv").write_bytes(data)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
