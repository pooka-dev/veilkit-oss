"""Read only the selected split of the independent public calibration data."""

import json
import re
from collections import defaultdict
from pathlib import Path

from ..evaluate import verified_bytes

DATA = Path(__file__).resolve().parents[1] / "calibration_v3dev"
CORPUS_SHA = "ab112cd71a1b4cf6addf0632b06bd049be8b8a4ce7dbd91f678f66446d232d20"
LABELS_SHA = "99d88a2d2c2c61d6adacd34ade5bbb2239c0df3aeaddd2a7fc044538d5de7f1f"
_DOC = re.compile(rb'^\{"doc_id": "([A-Z0-9-]+)", "split": "(tune|check)", ')
_LABEL = re.compile(rb'^\{"doc_id": "([A-Z0-9-]+)", ')


def read_split(split, *, data=DATA, corpus_sha=CORPUS_SHA, labels_sha=LABELS_SHA):
    if split not in {"tune", "check"}:
        raise ValueError("Expected tune or check")
    documents = {}
    for line in verified_bytes(data / "corpus.jsonl", corpus_sha).splitlines():
        header = _DOC.match(line)
        if header is None:
            raise ValueError("Invalid calibration document header")
        if header[2].decode() == split:
            document = json.loads(line)
            documents[header[1]] = document

    labels = defaultdict(list)
    for line in verified_bytes(data / "labels.jsonl", labels_sha).splitlines():
        header = _LABEL.match(line)
        if header is None:
            raise ValueError("Invalid calibration label header")
        if header[1] in documents:
            labels[header[1]].append(json.loads(line))

    for key, document in documents.items():
        text = document["text"]
        groups = defaultdict(list)
        end = 0
        for span in labels[key]:
            left, right = span["start"], span["end"]
            if not end <= left < right <= len(text) or text[left:right] != span["text"]:
                raise ValueError(f"Invalid calibration span in {document['doc_id']}")
            groups[span["role"]].append((span["type"], left, right))
            end = right
        yield {
            "id": document["doc_id"],
            "family": document["cluster"],
            "author": document.get("author"),
            "text": text,
            "spans": groups["protect"],
            "public": groups["preserve"],
            "dont_care": groups["dont_care"],
        }


def ignore_allowed(candidate, row):
    kind = {"PERSON": "NAME", "ORG_PUBLIC_CONTEXT": "ORG"}
    if any(
        candidate.start < end and start < candidate.end
        for _, start, end in (*row["spans"], *row["public"])
    ):
        return False
    return any(
        candidate.kind == kind[label]
        and start <= candidate.start < candidate.end <= end
        for label, start, end in row["dont_care"]
    )
