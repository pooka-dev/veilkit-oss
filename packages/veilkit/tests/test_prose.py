"""Regression coverage for exact restore spans and opt-in grammar repair."""

import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from veilkit import (
    RestoredSpan,
    SQLiteKeysetStore,
    markdown,
    restore,
    restore_with_spans,
)
from veilkit.prose import ProsePolisher, _Patch, _safe_patches

_KEYSET = "f" * 32
_VALUES = (
    "민준",
    "제주",
    "apple",
    "university",
    "hour",
    "MRI",
    "8",
    "XQ9",
    "ambiguous",
    "Zone",
    "2026-01",
    "",
    "🙂빛",
    "A/Path",
    "IBM",
    "테헤란",
    "세종",
    "홍익",
)


def _token(ordinal):
    return f"[[veilkit:{_KEYSET}:{ordinal}]]"


def _md(ordinal):
    return f"veilkit-{_KEYSET}-{ordinal}-token"


class ExactSpanTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = SQLiteKeysetStore(self.directory / "keys.sqlite3", plaintext=True)
        self.store._save(_KEYSET, _VALUES)

    def test_spans_track_order_repetition_emoji_and_empty_values(self):
        unknown = _token(999)
        other = f"[[veilkit:{'e' * 32}:1]]"
        source = f"🙂{_token(13)} {_token(1)}{_token(12)}{_token(1)} {unknown} {other}"
        exact = restore_with_spans(source, _KEYSET, self.store)
        self.assertEqual(exact.text, f"🙂🙂빛 민준민준 {unknown} {other}")
        self.assertEqual(exact.text, restore(source, _KEYSET, self.store))
        self.assertEqual(
            exact.spans,
            (
                RestoredSpan(1, 3, "🙂빛"),
                RestoredSpan(4, 6, "민준"),
                RestoredSpan(6, 6, ""),
                RestoredSpan(6, 8, "민준"),
            ),
        )
        for candidate in exact.spans:
            self.assertEqual(
                exact.text[candidate.start : candidate.end], candidate.original
            )
        self.assertNotIn("민준", repr(exact))

    def test_conflicts_and_intersections_are_discarded_before_reverse_apply(self):
        text = "a apple / a hour."
        spans = (RestoredSpan(2, 7, "apple"), RestoredSpan(12, 16, "hour"))
        patches = [
            _Patch(0, 1, "a", "an"),
            _Patch(0, 3, "a a", "replacement"),
            _Patch(3, 4, "p", "x"),
            _Patch(10, 11, "a", "an"),
            _Patch(16, 17, "?", "!"),
        ]
        self.assertEqual(_safe_patches(text, spans, patches), "a apple / an hour.")


class ProsePolishTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = SQLiteKeysetStore(self.directory / "keys.sqlite3", plaintext=True)
        self.store._save(_KEYSET, _VALUES)
        dictionary = self.directory / "cmudict.dict"
        dictionary.write_text(
            "apple AE1 P AH0 L\nuniversity Y UW2 N AH0 V ER1 S AH0 T IY0\n"
            "hour AW1 ER0\nambiguous AE1 M\nambiguous(2) Y UW1\nzone Z OW1 N\n",
            encoding="ascii",
        )
        self.english = ProsePolisher(
            "en", cmudict_path=dictionary, english_vowel_sounds={"MRI": True, "8": True}
        )

    def test_english_confirmed_articles_and_real_sentence_starts(self):
        cases = (
            (f"Request a {_token(6)} scan.", "Request an MRI scan."),
            (f"An {_token(4)} replied.", "A university replied."),
            (f"Wait a {_token(5)}.", "Wait an hour."),
            (f"Done. A {_token(3)} arrived.", "Done. An apple arrived."),
            (f"Done.\nA {_token(3)} arrived.", "Done.\nAn apple arrived."),
            (f"He said “A {_token(3)} arrived.”", "He said “An apple arrived.”"),
            (f"He said 'A {_token(3)} arrived.'", "He said 'An apple arrived.'"),
            (
                f"He said “Done.”\nA {_token(3)} arrived.",
                "He said “Done.”\nAn apple arrived.",
            ),
            (f"Use a {_token(7)} here.", "Use an 8 here."),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(
                    self.english.restore(source, _KEYSET, self.store), expected
                )

    def test_english_abstains_on_ambiguous_pronunciation_and_identifier_context(self):
        cases = (
            f"plan a {_token(3)}",
            f"plan (a {_token(3)})",
            f"grade a {_token(3)}",
            f"vitamin a {_token(3)}",
            f"part a {_token(3)}",
            f"appendix a {_token(3)}",
            f"Section A {_token(3)}",
            f"Dr. A {_token(3)}",
            f"Signed by Capt. A {_token(3)}",
            f"Confirmed; A {_token(3)}",
            f"model-a {_token(3)}",
            f"Type-A {_token(3)}",
            f"model_a {_token(3)}",
            f"model/a {_token(3)}",
            f"model.a {_token(3)}",
            f"model'a {_token(3)}",
            f"model‿a {_token(3)}",
            f"a. {_token(3)}",
            f"A ({_token(3)})",
            f"a {_token(3)}.ini",
            f"a {_token(3)}{_token(10)}",
            f"a {_token(8)}",
            f"a {_token(9)}",
            f"Label {_token(3)} A {_token(3)}",
            f"a {_token(14)}",
            f"3 × a {_token(3)}",
            f"3 - a {_token(3)}",
            f"3 · a {_token(3)}",
            f"x - a {_token(3)}",
            f"2e3 - a {_token(3)}",
            f"total - a {_token(3)}",
            f"f(a {_token(3)})",
            f"Enter “A {_token(3)}” as the code.",
            f"The password is “A {_token(3)} arrived”.",
            f"Save “A {_token(3)} arrived” as the code.",
            f"The identifier is “Arrival. A {_token(3)} arrived”.",
            f"The password is “Arrival.\nA {_token(3)} arrived”.",
            f"Save “Arrival.\nA {_token(3)} arrived” as the code.",
            f'Enter "Don\'t change.\nA {_token(3)} arrived" verbatim.',
            f"Paste ‘Don’t change.\nA {_token(3)} arrived’ verbatim.",
            f"Paste 'Read the teams' decisions.\nA {_token(3)} arrived' verbatim.",
            f"‘Remember ’90s music.\nA {_token(3)} arrived’.",
            f"Paste 'Read the teams'\nA {_token(3)} arrived' verbatim.",
            f"‘The sign above the stores’\na {_token(3)} boxes is temporary’.",
            f"He said 'Done.'\nA {_token(3)} arrived.",
            f'Use "a {_token(3)} or an orange" as the search query.',
            f'"A {_token(3)}"',
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertEqual(
                    self.english.restore(source, _KEYSET, self.store),
                    restore(source, _KEYSET, self.store),
                )

    def test_protected_raw_content_never_invokes_kiwi(self):
        token = _token(1)
        echo = f"{token}는 확인했다."
        cases = (
            f"```text\n{echo}\n```\n",
            f"`{echo}`",
            f"prefix `\n{echo}\ncode`",
            f"https://example.org/{echo}",
            f"{token}는@example.org",
            f"/tmp/{echo}",
            f"=SUM({echo})",
            f'{{"{echo}": "value"}}',
            f"| ID | {echo} |",
            f"{token}(대리)는 확인했다.",
            f"{token} 는 확인했다.",
            f"{token}이하를 확인했다.",
            f"{token}가상 계좌였다.",
            f"{token}이자 비용이다.",
            f"{token}는도시였다.",
            f"    {echo}",
            f"주소는 {_token(16)}로 152입니다.",
            f"{_token(17)}로 175에서 만났다.",
            f"{_token(18)}로 입구에서 만났다.",
            f"{_token(17)}로 통행을 제한했다.",
            f"{_token(17)}로 이동통신 기지국을 점검했다.",
            f"{_token(17)}로 출발지 주변을 정리했다.",
            f"{_token(16)}로 이동식 작업대를 설치했다.",
        )
        korean = ProsePolisher("ko")
        with patch(
            "veilkit.prose._tokenize", side_effect=AssertionError("unsafe analysis")
        ):
            for source in cases:
                with self.subTest(source=source):
                    self.assertEqual(
                        korean.restore(source, _KEYSET, self.store),
                        restore(source, _KEYSET, self.store),
                    )

    def test_korean_rejects_token_surface_tag_offset_and_length_disagreement(self):
        source = f"{_token(1)}는 확인했다."
        model_token = lambda form, tag, start, length: SimpleNamespace(
            form=form, tag=tag, start=start, len=length
        )
        wrong = (
            [model_token("제주", "NNG", 0, 2), model_token("는", "JX", 2, 1)],
            [model_token("제주", "NNP", 0, 2), model_token("는", "ETM", 2, 1)],
            [model_token("제주", "NNP", 0, 2), model_token("은", "JX", 2, 1)],
            [model_token("제주", "NNP", 0, 2), model_token("는", "JX", 3, 1)],
            [model_token("제주", "NNP", 0, 2), model_token("는", "JX", 2, 2)],
        )
        for tokens in wrong:
            with (
                self.subTest(tokens=tokens),
                patch("veilkit.prose._tokenize", return_value=tokens) as tokenize,
            ):
                self.assertEqual(
                    ProsePolisher("ko").restore(source, _KEYSET, self.store),
                    "민준는 확인했다.",
                )
                tokenize.assert_called_once_with("제주는 확인했다.")

    @unittest.skipUnless(find_spec("kiwipiepy"), "Install veilkit[polish-ko]")
    def test_real_kiwi_checks_five_families_hints_and_supplements(self):
        korean = ProsePolisher(
            "ko", korean_readings={"IBM": "아이비엠", "2026-01": "이천이십육년 일월"}
        )
        cases = (
            (f"{_token(1)}는 확인했다.", "민준은 확인했다."),
            (f"{_token(1)}가 들어왔다.", "민준이 들어왔다."),
            (f"{_token(1)}를 불렀다.", "민준을 불렀다."),
            (f"{_token(1)}와 지수가 들어왔다.", "민준과 지수가 들어왔다."),
            (f"{_token(1)}로만 이동했다.", "민준으로만 이동했다."),
            (f"{_token(15)}는 확인했다.", "IBM은 확인했다."),
            (f"{_token(11)}으로 이동했다.", "2026-01로 이동했다."),
            (f"{_token(8)}는 확인했다.", "XQ9는 확인했다."),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(korean.restore(source, _KEYSET, self.store), expected)

    @unittest.skipUnless(
        find_spec("veilkit_native_formats"), "Build the native format wheel"
    )
    def test_markdown_polishes_complete_prose_lines_and_preserves_excluded_parts(self):
        token = _md(3)
        source = (
            f"A {token} arrived.\n\n`A {token} arrived.`\n\n"
            f"```text\nA {token} arrived.\n```\n\n[A {token}](https://example.org)\n"
        ).encode()
        exact = markdown.restore(source, _KEYSET, self.store)
        self.assertEqual(exact, source.replace(token.encode(), b"apple", 1))
        self.assertEqual(
            markdown.restore(source, _KEYSET, self.store, polisher=self.english),
            exact.replace(b"A apple", b"An apple", 1),
        )
        for newline in ("\n", "\r\n", "\r"):
            source = (f"A {token} arrived.{newline}{newline}" * 2).encode()
            expected = (f"An apple arrived.{newline}{newline}" * 2).encode()
            self.assertEqual(
                markdown.restore(source, _KEYSET, self.store, polisher=self.english),
                expected,
            )
        blanks = b"\r\n" * 128
        self.assertEqual(
            markdown.restore(
                blanks + f"A {token} arrived.\r\n".encode(),
                _KEYSET,
                self.store,
                polisher=self.english,
            ),
            blanks + b"An apple arrived.\r\n",
        )
        for formatted in (
            f"| ID |\n| --- |\n| A {token} |\n",
            f"$$\nA {token}\n$$\n",
            f"A {token} and `ID`\n",
            f"A {token} arrived.\n==============\n",
            f"> Quoted source\nA {token} arrived.\n",
            f'+++\nname = """first line\nA {token} arrived.\nlast line"""\n+++\n',
            f"---\nname: |\n  A {token} arrived.\n---\n\nA {token} arrived.\n",
            f"The password is “Arrival.\nA {token} arrived”.\n",
            f"Save “Arrival.\nA {token} arrived” as the code.\n",
            f"Paste ‘Don’t change.\nA {token} arrived’ verbatim.\n",
            f"Paste 'Read the teams' decisions.\nA {token} arrived' verbatim.\n",
            f"‘Remember ’90s music.\nA {token} arrived’.\n",
            f"Paste 'Read the teams'\nA {token} arrived' verbatim.\n",
            f"‘The sign above the stores’\na {token} boxes is temporary’.\n",
            f"He said 'Done.'\nA {token} arrived.\n",
            f"2e3 - a {token}\n",
            f"total - a {token}\n",
        ):
            encoded = formatted.encode()
            self.assertEqual(
                markdown.restore(encoded, _KEYSET, self.store, polisher=self.english),
                markdown.restore(encoded, _KEYSET, self.store),
            )
