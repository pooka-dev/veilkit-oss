"""Benchmark-only caller Detector for the pinned Pooka CPU bundle."""

import bisect
import hashlib
import json
from pathlib import Path

from veilkit import DetectionPolicy, PiiMatch, detect
from veilkit._detection import _merge_matches, _untokenized_ranges

from .fp_reduction import OPTIONS as FP_REDUCTION_OPTIONS, reduce_false_positives
from .improved_rules import improved_matches, public_value

REGIONS = ("KR", "US", "UK")
PROSE = frozenset(("NAME", "ORG", "ADDRESS"))
PROFILES = ("default", "region", "off", "A", "B", "C", "A-plus", "B-public", "C-plus")
MODEL_PROFILES = frozenset(("B", "C", "B-public", "C-plus"))
REVISION = "1e75c01e707232401883cf364151bbe2e560c708"
ARTIFACTS = {
    "manifest.json": (
        1044,
        "61b55b92854ab1742bb3770ba47caf073ec20db1e2177020d09e9c809544a2c0",
    ),
    "model.onnx": (
        14_684_670,
        "53cd2da73867d0a66ea2bec70b582d164115803788438bd63fd8a9ed365868e7",
    ),
    "tokenizer.json": (
        814_948,
        "9bc85a2412ae3694bffac69cb152a9aafd59fd0357e540a343fa9daa62099c38",
    ),
    "config.json": (
        3515,
        "65b1c2e17c4eb6d4f5be29e4374784a03c7b886229af948757e55f3b79444a23",
    ),
    "model-card.md": (
        7904,
        "fdf555f378262369d4f6477e3f2f7a07d4b4404bcbbc65e88c73031c92f21597",
    ),
}
LABEL_MAP = {"PER": "NAME", "ORG": "ORG", "ADDR": "ADDRESS"}
WINDOW = 256
STRIDE = 32


def verified_bundle(directory):
    contents = {}
    for filename, (size, checksum) in ARTIFACTS.items():
        path = directory / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError(f"Missing or unexpected bundle file: {filename}")
        data = path.read_bytes()
        if len(data) != size or hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError(f"Bundle hash mismatch: {filename}")
        contents[filename] = data
    return contents


def decode_bio(tokens):
    active = None
    for label, start, end in tokens:
        prefix, _, raw_kind = label.partition("-")
        kind = LABEL_MAP.get(raw_kind)
        if kind and active and prefix == "I" and active.kind == kind:
            active = PiiMatch(active.start, max(active.end, end), kind)
            continue
        if active:
            yield active
        active = PiiMatch(start, end, kind) if kind else None
    if active:
        yield active


class Model:
    def __init__(self, directory):
        import numpy
        from onnxruntime import (
            InferenceSession,
            SessionOptions,
            disable_telemetry_events,
        )
        from tokenizers import Tokenizer

        files = verified_bundle(directory)
        manifest = json.loads(files["manifest.json"])
        if (
            manifest["source"] != "atonlee/koelectra-ko-pii-ner"
            or manifest["revision"] != REVISION
        ):
            raise ValueError("Unexpected local model revision")
        self.labels = manifest["labels"]
        self.numpy = numpy
        disable_telemetry_events()
        options = SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.session = InferenceSession(
            files["model.onnx"], options, providers=["CPUExecutionProvider"]
        )
        self.inputs = tuple(item.name for item in self.session.get_inputs())
        self.tokenizer = Tokenizer.from_buffer(files["tokenizer.json"])
        self.tokenizer.enable_truncation(max_length=WINDOW, stride=STRIDE)
        self.tokenizer.no_padding()

    def tokens(self, text):
        initial = self.tokenizer.encode(text)
        windows = [initial, *initial.overflowing]
        last = len(windows) - 1
        for index, part in enumerate(windows):
            inputs = {
                "input_ids": part.ids,
                "attention_mask": part.attention_mask,
                "token_type_ids": part.type_ids,
            }
            feed = {
                name: self.numpy.asarray([inputs[name]], dtype=self.numpy.int64)
                for name in self.inputs
            }
            logits = self.session.run(None, feed)[0]
            if (
                logits.shape != (1, len(part.ids), len(self.labels))
                or not self.numpy.isfinite(logits).all()
            ):
                raise ValueError("Unexpected NER logits")
            content = [
                (self.labels[label], start, end)
                for label, (start, end), special in zip(
                    logits.argmax(axis=-1)[0],
                    part.offsets,
                    part.special_tokens_mask,
                    strict=True,
                )
                if not special
            ]
            # Each stride token belongs to the window where it has more context.
            start_index = STRIDE // 2 if index else 0
            stop_index = -STRIDE // 2 if index != last else None
            for label, start, end in content[start_index:stop_index]:
                if not 0 <= start < end <= len(text):
                    raise ValueError("Tokenizer did not return original Python offsets")
                yield label, start, end

    def __call__(self, text):
        for start, end in _untokenized_ranges(text):
            for match in decode_bio(self.tokens(text[start:end])):
                yield PiiMatch(start + match.start, start + match.end, match.kind)


def merge_hybrid(ner, rules):
    starts = [match.start for match in ner]
    extra = []
    for rule in rules:
        index = bisect.bisect_left(starts, rule.start)
        next_start = ner[index].start if index < len(ner) else float("inf")
        if index and ner[index - 1].end > rule.start:
            continue
        if rule.end <= next_start:
            extra.append(rule)
        elif (
            rule.start == next_start
            and rule.kind == ner[index].kind == "ADDRESS"
            and rule.end > ner[index].end
            and (index + 1 == len(ner) or rule.end <= ner[index + 1].start)
        ):
            ner[index] = rule
    return sorted([*ner, *extra], key=lambda match: match.start)


def select_rules(proposals, protected):
    found = []
    index = 0
    for match in proposals:
        while index < len(protected) and protected[index].end <= match.start:
            index += 1
        if index < len(protected) and match.end > protected[index].start:
            continue
        if not found or found[-1].end <= match.start:
            found.append(match)
    return found


def merge_improved(ner, rules):
    """Add disjoint rules and correct one contained NER boundary."""
    ends = [match.end for match in ner]
    extra = []
    for rule in rules:
        index = bisect.bisect_right(ends, rule.start)
        if index == len(ner) or rule.end <= ner[index].start:
            extra.append(rule)
            continue
        prior = ner[index]
        same_kind = rule.kind == prior.kind
        extendable = rule.kind == "ADDRESS" or (
            rule.kind == "ORG" and rule.end == prior.end
        )
        if (
            same_kind
            and extendable
            and rule.start <= prior.start < prior.end <= rule.end
            and (index + 1 == len(ner) or rule.end <= ner[index + 1].start)
        ):
            ner[index] = rule
            ends[index] = rule.end
    return sorted([*ner, *extra], key=lambda match: match.start)


class Candidate:
    def __init__(self, profile, bundle: Path | None = None, *, fp_reduction=None):
        if fp_reduction is not None and (
            profile not in {"B-public", "C-plus"}
            or fp_reduction not in FP_REDUCTION_OPTIONS
        ):
            raise ValueError(
                "FP reduction requires a supported option and B-public or C-plus"
            )
        self.profile = profile
        self.fp_reduction = fp_reduction
        self.rules = DetectionPolicy(regions=REGIONS, korean_prose=True)
        self.off = DetectionPolicy(regions=REGIONS)
        if profile in MODEL_PROFILES:
            if bundle is None:
                raise ValueError(
                    "NER profiles require a verified local --bundle directory"
                )
            self.model = Model(bundle)

    def __call__(self, text, region="KR"):
        if self.profile == "default":
            return detect(text)
        if self.profile == "region":
            return detect(text, policy=DetectionPolicy(regions=(region,)))
        if self.profile == "off":
            return detect(text, policy=self.off)
        if self.profile == "A":
            return detect(text, policy=self.rules)

        base = detect(text, policy=self.off)
        if self.profile in {"A-plus", "C-plus"}:
            rules = select_rules(improved_matches(text), base)
            if self.profile == "A-plus":
                return sorted([*base, *rules], key=lambda match: match.start)

        ends = [match.end for match in base]
        ner = []
        for match in self.model(text):
            index = bisect.bisect_right(ends, match.start)
            if index == len(base) or match.end <= base[index].start:
                ner.append(match)
        if self.profile == "C":
            existing = {(match.kind, match.start, match.end) for match in base}
            rules = [
                match
                for match in detect(text, policy=self.rules)
                if match.kind in PROSE
                and (match.kind, match.start, match.end) not in existing
            ]
            ner = merge_hybrid(ner, rules)
        if self.profile in {"B-public", "C-plus"}:
            ner = [match for match in ner if not public_value(text, match)]
        if self.profile == "C-plus":
            rules = [match for match in rules if not public_value(text, match)]
            ner = merge_improved(_merge_matches(ner), rules)
        if self.fp_reduction is not None:
            ner = reduce_false_positives(text, ner, self.fp_reduction)
        # Exercise the public callback contract for NER profiles.
        return detect(text, policy=self.off, detector=lambda _: ner)
