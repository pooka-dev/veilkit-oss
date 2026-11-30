"""Packaged context terms for the built-in rules."""

import csv
import re
from importlib.resources import files


def legacy_context_patterns() -> dict[str, re.Pattern[str]]:
    """Preserve substring matching for the original account and passport cues."""
    terms: dict[str, list[str]] = {}
    with (
        files(__package__)
        .joinpath("generic.tsv")
        .open(encoding="utf-8", newline="") as data
    ):
        for row in csv.DictReader(data, delimiter="\t"):
            terms.setdefault(row["category"], []).append(re.escape(row["term"]))
    return {
        category: re.compile("|".join(cues), re.IGNORECASE)
        for category, cues in terms.items()
    }
