"""Load and verify the frozen 022 development fixtures."""

import json
from hashlib import sha256
from pathlib import Path

CORPORA = {
    "corpus.jsonl": "a35163631a8f7e76e5293bd5b22d37e55d3ff4a5322b6c3757cc882a37763010",
    "corpus.v2.jsonl": "a1a65ef6e8808574a008e0a527af65f2a3fe9180d03d625642e4761a9cfdb135",
}


def load_corpus(filename):
    data = Path(__file__).with_name(filename).read_bytes()
    if sha256(data).hexdigest() != CORPORA[filename]:
        raise ValueError(f"Frozen corpus SHA-256 mismatch: {filename}")
    return [json.loads(line) for line in data.decode("utf-8").splitlines()]
