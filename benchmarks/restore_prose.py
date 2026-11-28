"""Measure precision-first prose restoration with encrypted SQLite keysets."""

import argparse
from functools import partial
from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from veilkit import SQLiteKeysetStore, restore
from veilkit.prose import ProsePolisher

from .candidate_measurements import Candidate, compare
from .run import _dump_report, _environment, _rss_bytes

_KEYSET = "6" * 32
_VALUES = ("민준", "제주", "IBM", "hour", "university", "MRI", "8", "XQ9")
_CASES = {
    "ko": (
        ("", 1, "는 확인했다.", "민준은 확인했다."),
        ("", 1, "가 들어왔다.", "민준이 들어왔다."),
        ("", 1, "를 불렀다.", "민준을 불렀다."),
        ("", 1, "와 지수가 들어왔다.", "민준과 지수가 들어왔다."),
        ("", 1, "로만 이동했다.", "민준으로만 이동했다."),
        ("", 2, "으로 이동했다.", "제주로 이동했다."),
        ("", 3, "는 확인했다.", "IBM은 확인했다."),
        ("", 1, "이하로 확인했다.", "민준이하로 확인했다."),
        ("", 1, "(대리)는 확인했다.", "민준(대리)는 확인했다."),
        ("", 8, "는 확인했다.", "XQ9는 확인했다."),
    ),
    "en": (
        ("Wait a ", 4, ".", "Wait an hour."),
        ("An ", 5, " replied.", "A university replied."),
        ("Use a ", 6, " scan.", "Use an MRI scan."),
        ("Enter a ", 7, " here.", "Enter an 8 here."),
        ("plan a ", 4, "", "plan a hour"),
        ("model-a ", 4, "", "model-a hour"),
        ("Use a ", 8, " here.", "Use a XQ9 here."),
        ("Section A ", 4, "", "Section A hour"),
    ),
}


def _document(language: str, count: int) -> tuple[str, str, str]:
    cohort = _CASES[language]
    lines = (cohort * ((count + len(cohort) - 1) // len(cohort)))[:count]
    return (
        "\n".join(
            f"{left}[[veilkit:{_KEYSET}:{ordinal}]]{right}"
            for left, ordinal, right, _ in lines
        ),
        "\n".join(
            f"{left}{_VALUES[ordinal - 1]}{right}" for left, ordinal, right, _ in lines
        ),
        "\n".join(expected for *_, expected in lines),
    )


def _verify(expected: str, output: str) -> tuple[str, ...]:
    return () if output == expected else ("restored output differs",)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--cmudict", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args()
    if arguments.samples < 1 or arguments.warmups < 0:
        parser.error("Expected positive samples and nonnegative warmups")
    results = []
    with TemporaryDirectory(prefix="veilkit-prose-") as scratch:
        root = Path(scratch)
        dictionary = arguments.cmudict
        if dictionary is None:
            dictionary = root / "cmudict.dict"
            dictionary.write_text(
                "hour AW1 ER0\nuniversity Y UW2 N AH0 V ER1 S AH0 T IY0\n"
            )
        with dictionary.open("rb") as file:
            dictionary_digest = file_digest(file, "sha256").hexdigest()
        polishers = {
            "ko": ProsePolisher("ko", korean_readings={"IBM": "아이비엠"}),
        }
        started = perf_counter_ns()
        polishers["en"] = ProsePolisher(
            "en", english_vowel_sounds={"MRI": True, "8": True}, cmudict_path=dictionary
        )
        english_setup_ns = perf_counter_ns() - started
        store = SQLiteKeysetStore(root / "keys.sqlite3", key=token_bytes(32))
        store._save(_KEYSET, _VALUES)

        source, _, expected = _document("ko", 1)
        started = perf_counter_ns()
        cold = polishers["ko"].restore(source, _KEYSET, store)
        first_korean_ns = perf_counter_ns() - started
        if cold != expected:
            raise ValueError("Cold Korean grammar output differs")

        for language, polisher in polishers.items():
            for count in (1, 100, 1000):
                source, exact, expected = _document(language, count)
                candidates = (
                    Candidate(
                        "exact",
                        version("veilkit"),
                        partial(restore, source, _KEYSET, store),
                        partial(_verify, exact),
                    ),
                    Candidate(
                        "guarded-prose",
                        version("veilkit"),
                        partial(polisher.restore, source, _KEYSET, store),
                        partial(_verify, expected),
                    ),
                )
                runs = compare(candidates, arguments.samples, arguments.warmups)
                results.append(
                    {"language": language, "restored_values": count, "candidates": runs}
                )
    qualified = all(
        run["status"] == "verified" and run["sample_count"] == arguments.samples
        for workload in results
        for run in workload["candidates"]
    )
    report = {
        "environment": _environment(),
        "kiwipiepy": version("kiwipiepy"),
        "kiwipiepy_model": version("kiwipiepy-model"),
        "samples": arguments.samples,
        "warmups": arguments.warmups,
        "cmudict_bytes": dictionary.stat().st_size if arguments.cmudict else None,
        "cmudict_sha256": dictionary_digest,
        "english_setup_ns": english_setup_ns,
        "first_korean_ns": first_korean_ns,
        "process_peak_rss_bytes": _rss_bytes(),
        "status": "verified" if qualified else "unqualified",
        "workloads": results,
    }
    _dump_report(report, arguments.out)
    return int(not qualified)


if __name__ == "__main__":
    raise SystemExit(main())
