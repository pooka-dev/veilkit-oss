"""Validate the frozen Korean prose holdout with the Python standard library."""

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
DATA_FILE = "holdout.jsonl"
LOCKED_FILES = ("LABEL_GUIDE.md", DATA_FILE)
STYLES = ("minutes", "email", "contract", "case_note", "chat", "report", "notice")
TYPES = ("PERSON", "ORG", "ADDRESS")
NEGATIVE_TYPES = {
    "job_title": {"PERSON"},
    "common_noun": set(TYPES),
    "public_body": {"ORG"},
    "public_code": {"ORG", "ADDRESS"},
    "administrative_area": {"ADDRESS"},
    "date_quantity": {"ADDRESS"},
}


class ValidationError(ValueError):
    """The corpus or its lock violates the dataset format."""


@dataclass
class Statistics:
    sentences: Counter = field(default_factory=Counter)
    spans: Counter = field(default_factory=Counter)
    negative_reasons: Counter = field(default_factory=Counter)
    unannotated: int = 0


def verify_lock(directory):
    lines = (directory / "LOCK").read_text(encoding="utf-8").splitlines()
    if len(lines) != len(LOCKED_FILES):
        raise ValidationError("LOCK must list the guide and corpus exactly once")
    for line, filename in zip(lines, LOCKED_FILES):
        match = re.fullmatch(r"([0-9a-f]{64})  " + re.escape(filename), line)
        if not match:
            raise ValidationError(f"malformed LOCK entry for {filename}")
        digest = hashlib.sha256((directory / filename).read_bytes()).hexdigest()
        if digest != match[1]:
            raise ValidationError(f"SHA-256 mismatch for {filename}")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def validate_span(span, sentence, previous_end):
    required = {"start", "end", "type", "positive", "surface"}
    if not isinstance(span, dict) or not required <= span.keys():
        raise ValidationError("a span is missing required fields")
    positive = span["positive"]
    if type(positive) is not bool:
        raise ValidationError("span polarity must be a JSON boolean")
    expected = required if positive else required | {"reason"}
    if span.keys() != expected:
        raise ValidationError("unexpected or missing span fields for its polarity")
    label = span["type"]
    if label not in TYPES:
        raise ValidationError(f"unknown span type {label!r}")
    if not positive:
        reason = span["reason"]
        if not isinstance(reason, str) or label not in NEGATIVE_TYPES.get(reason, ()):
            raise ValidationError(f"invalid negative reason {reason!r} for {label}")
    start, end = span["start"], span["end"]
    if type(start) is not int or type(end) is not int:
        raise ValidationError("span offsets must be integers")
    if not 0 <= start < end <= len(sentence):
        raise ValidationError("span must have in-range integer code-point offsets")
    if start < previous_end:
        raise ValidationError("spans must be ordered and disjoint")
    surface = span["surface"]
    if surface != sentence[start:end]:
        raise ValidationError("surface does not match the original code-point slice")
    if surface != surface.strip():
        raise ValidationError("span has whitespace at a boundary")


def collect_statistics(lines):
    stats = Statistics()
    identifiers = set()
    texts = set()
    for line_number, line in enumerate(lines, 1):
        try:
            record = json.loads(line, object_pairs_hook=unique_object)
            if not isinstance(record, dict) or record.keys() != {"id", "style", "text", "spans"}:
                raise ValidationError("invalid record fields")
            identifier, style, sentence, spans = (
                record["id"], record["style"], record["text"], record["spans"]
            )
            if not isinstance(identifier, str) or not identifier.strip():
                raise ValidationError("missing record ID")
            if identifier in identifiers:
                raise ValidationError(f"duplicate ID {identifier!r}")
            if style not in STYLES:
                raise ValidationError(f"unknown style {style!r}")
            if not isinstance(sentence, str) or not sentence.strip():
                raise ValidationError("empty or invalid text")
            # Normalize only the duplicate check. Span offsets always refer to the untouched text.
            duplicate_key = " ".join(unicodedata.normalize("NFKC", sentence).casefold().split())
            if duplicate_key in texts:
                raise ValidationError("duplicate sentence")
            if not isinstance(spans, list):
                raise ValidationError("spans must be a JSON array")
            previous_end = 0
            for span in spans:
                validate_span(span, sentence, previous_end)
                previous_end = span["end"]
                stats.spans[style, span["type"], span["positive"]] += 1
                if not span["positive"]:
                    stats.negative_reasons[span["reason"]] += 1
        except ValueError as error:
            raise ValidationError(f"corpus line {line_number}: {error}") from error
        identifiers.add(identifier)
        texts.add(duplicate_key)
        stats.sentences[style] += 1
        if not spans:
            stats.unannotated += 1
    return stats


def require_coverage(stats):
    if sum(stats.sentences.values()) < 300:
        raise ValidationError("expected at least 300 sentences")
    for style in STYLES:
        if not stats.sentences[style]:
            raise ValidationError(f"missing writing style {style}")
    for label in TYPES:
        if sum(stats.spans[style, label, True] for style in STYLES) < 100:
            raise ValidationError(f"expected at least 100 positive {label} spans")
    if sum(stats.negative_reasons.values()) < 100:
        raise ValidationError("expected at least 100 negative spans")
    for reason in NEGATIVE_TYPES:
        if not stats.negative_reasons[reason]:
            raise ValidationError(f"missing negative reason {reason}")


def format_statistics(stats):
    total_sentences = sum(stats.sentences.values())
    total_spans = sum(stats.spans.values())
    total_negative = sum(stats.negative_reasons.values())
    columns = [(label, positive) for label in TYPES for positive in (True, False)]
    headings = ["문체", "문장"] + [
        f"{label} {'양성' if positive else '음성'}" for label, positive in columns
    ]
    lines = [
        "# 한국어 자유문 블라인드 홀드아웃 v1 통계",
        "",
        f"{total_sentences}문장에 양성 {total_spans - total_negative}개, "
        f"음성 {total_negative}개 구간이 있다. 주석이 없는 문장은 {stats.unannotated}개다.",
        "",
        "| " + " | ".join(headings) + " |",
        "| --- | " + " | ".join(["---:"] * (len(headings) - 1)) + " |",
    ]
    for style in STYLES:
        counts = [stats.spans[style, label, positive] for label, positive in columns]
        lines.append("| " + " | ".join(map(str, [style, stats.sentences[style], *counts])) + " |")
    totals = [
        sum(stats.spans[style, label, positive] for style in STYLES)
        for label, positive in columns
    ]
    lines.append("| " + " | ".join(map(str, ["합계", total_sentences, *totals])) + " |")
    lines.extend(["", "| 음성 사유 | 구간 |", "| --- | ---: |"])
    for reason in NEGATIVE_TYPES:
        lines.append(f"| `{reason}` | {stats.negative_reasons[reason]} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stats", action="store_true", help="print the statistics as Markdown")
    args = parser.parse_args()
    try:
        verify_lock(DIRECTORY)
        with (DIRECTORY / DATA_FILE).open(encoding="utf-8") as corpus:
            stats = collect_statistics(corpus)
        require_coverage(stats)
    except (OSError, ValueError) as error:
        print(f"Holdout check failed: {error}", file=sys.stderr)
        return 1
    if args.stats:
        print(format_statistics(stats), end="")
    else:
        print(
            f"Verified LOCK and {sum(stats.sentences.values())} sentences "
            f"({sum(stats.spans.values())} spans)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
