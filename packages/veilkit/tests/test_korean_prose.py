import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from veilkit import (
    Policy,
    Match,
    SQLiteKeysetStore,
    detect,
    unveil,
    veil,
)


def _span(text, value, kind):
    start = text.index(value)
    return Match(start, start + len(value), kind)


class KoreanProseTests(unittest.TestCase):
    def test_administrative_candidates_have_exact_boundaries(self):
        text = (
            "📝 e\u0301 작성자 조해온씨는 별오름재단 자료를 읽었다. "
            "회의에서 임새봄은 준비 내용을 발표했다. "
            "사본은 경기도 수원시 팔달구 작은별길 130-4에 두었다. "
            "별도 송달지는 수원시 팔달구 달빛동 산7이다."
        )
        expected = [
            _span(text, "조해온", "NAME"),
            _span(text, "별오름재단", "ORG"),
            _span(text, "임새봄", "NAME"),
            _span(text, "경기도 수원시 팔달구 작은별길 130-4", "ADDRESS"),
            _span(text, "수원시 팔달구 달빛동 산7", "ADDRESS"),
        ]
        self.assertEqual(
            detect(text, policy=Policy.kr(korean_prose=True)), expected
        )
        for match in expected:
            encoded = text.encode("utf-16-le")
            start = len(text[: match.start].encode("utf-16-le"))
            end = len(text[: match.end].encode("utf-16-le"))
            self.assertEqual(
                encoded[start:end].decode("utf-16-le"), text[match.start : match.end]
            )

    def test_opt_in_region_language_and_kind_selection(self):
        text = "작성자 한새봄 씨 / 별오름재단 / 서울시 성북구 달빛길 25"
        for policy in (
            None,
            Policy.kr(),
            Policy.kr(korean_prose=True, kinds=("EMAIL",)),
        ):
            with self.subTest(policy=policy):
                self.assertEqual(detect(text, policy=policy), [])
        self.assertEqual(
            detect(text, policy=Policy.kr(korean_prose=True, kinds=("ORG",))),
            [_span(text, "별오름재단", "ORG")],
        )
        with self.assertRaisesRegex(TypeError, "korean_prose"):
            Policy.kr(korean_prose=1)
        with self.assertRaisesRegex(ValueError, "KR region"):
            Policy(korean_prose=True)
        with self.assertRaisesRegex(ValueError, "KR region"):
            Policy.us(korean_prose=True)
        with self.assertRaisesRegex(ValueError, "ko language"):
            Policy.kr(korean_prose=True, languages=("en",))

    def test_protected_numbers_and_false_name_context(self):
        text = (
            "신청서를 제출했다. 이사회가 자료를 검토했다. "
            "임시안은 보관한다. 다른 안건을 확인했다. "
            "안내센터와 정기 회의에 대한 수량 42, 날짜 2026-11-30. "
            "서울시 성북구 달빛길 2026-11-30은 날짜 예시다."
        )
        self.assertEqual(detect(text, policy=Policy.kr(korean_prose=True)), [])

    def test_legacy_field_and_custom_merge_semantics_with_prose(self):
        text = "주소: 서울시 성북구 달빛길 25\n작성자 김다온 님"
        custom = _span(text, "다온 님", "REVIEWED")
        self.assertEqual(
            detect(
                text,
                policy=Policy.kr(korean_prose=True),
                detector=lambda _: (custom,),
            ),
            [
                _span(text, "서울시 성북구 달빛길 25", "ADDRESS"),
                _span(text, "김다온 님", "NAME"),
            ],
        )
        numbers = Policy.kr(korean_prose=True, numbers=True)
        address = "서울시 성북구 달빛길 25"
        self.assertEqual(
            detect(address, policy=numbers), [_span(address, "25", "NUMBER")]
        )

    def test_tokens_are_boundaries_and_survive_both_masking_modes(self):
        directory = self.enterContext(TemporaryDirectory())
        store = SQLiteKeysetStore(Path(directory) / "keysets.sqlite3", plaintext=True)
        previous = veil("original@example.org", store)
        text = (
            f"e\u0301📝 김다온님 {previous.text} 박새봄 팀장 "
            f"서울시 {previous.text} 성북구 달빛길 25. 주소는 서울시 성북구 달빛길 42이다."
        )
        policy = Policy.kr(korean_prose=True)
        self.assertEqual(
            detect(text, policy=policy),
            [
                _span(text, "김다온", "NAME"),
                _span(text, "박새봄", "NAME"),
                _span(text, "서울시 성북구 달빛길 42", "ADDRESS"),
            ],
        )
        for token_mode in ("key", "length"):
            with self.subTest(token_mode=token_mode):
                result = veil(text, store, policy=policy, token_mode=token_mode)
                self.assertEqual(result.text.count(previous.text), 2)
                self.assertEqual(
                    unveil(result.text, result.keyset_id, store, token_mode=token_mode),
                    text,
                )
                self.assertEqual(
                    unveil(previous.text, previous.keyset_id, store),
                    "original@example.org",
                )

    def test_token_contents_custom_boundaries_and_whole_mode(self):
        token_id = "a" * 32
        for token in (
            f"[[veilkit:{token_id}:12005]]",
            f"[[veilkit:{token_id}:cell:12005]]",
            f"veilkit-{token_id}-12005-token",
        ):
            with self.subTest(token=token):
                text = f"📝 e\u0301 김다온님{token}박새봄 팀장 자료 42"
                policy = Policy.kr(korean_prose=True, numbers=True)
                expected = [
                    _span(text, "김다온", "NAME"),
                    _span(text, "박새봄", "NAME"),
                    _span(text, "42", "NUMBER"),
                ]
                inner = _span(text, "12005", "NUMBER")
                self.assertEqual(
                    detect(text, policy=policy, detector=Mock(return_value=(inner,))),
                    expected,
                )
                crossing = Match(text.index(token) - 1, inner.end, "NAME")
                with self.assertRaisesRegex(
                    ValueError, "crosses an existing Veilkit token"
                ):
                    detect(text, policy=policy, detector=Mock(return_value=(crossing,)))
                detector = Mock(
                    side_effect=AssertionError("detector called in whole mode")
                )
                self.assertEqual(
                    detect(text, policy=policy, mode="all", detector=detector),
                    [Match(0, len(text), "ALL")],
                )
                detector.assert_not_called()

    def test_one_argument_detect_uses_universal_rules(self):
        text = (
            "김다온님은 별오름재단에 서울시 성북구 달빛길 25를 확인했다. "
            "user@example.org 010-0000-1234 계좌: 000-2300-999999 901201-1999999"
        )
        self.assertEqual(
            detect(text),
            [
                _span(text, "user@example.org", "EMAIL"),
                _span(text, "000-2300-999999", "ACCOUNT"),
            ],
        )
        self.assertEqual(
            detect(text, policy=Policy.kr()),
            [
                _span(text, "user@example.org", "EMAIL"),
                _span(text, "010-0000-1234", "PHONE"),
                _span(text, "000-2300-999999", "ACCOUNT"),
                _span(text, "901201-1999999", "RRN"),
            ],
        )
