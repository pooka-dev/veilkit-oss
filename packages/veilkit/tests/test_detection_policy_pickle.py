import pickle
import unittest
from dataclasses import dataclass, field
from unittest.mock import patch

from veilkit import DetectionPolicy, PiiMatch, detect

# Protocol 4 pickles from the six-field DetectionPolicy at 2c1c5c5.
_LEGACY_DEFAULT = bytes.fromhex(
    "8004954c000000000000008c0f7665696c6b69742e5f706f6c696379948c0f4465"
    "74656374696f6e506f6c6963799493942981945d94288c024b529485948c02656e"
    "948c026b6f9486948c046e6f6e65944e894e65622e"
)
_LEGACY_CONFIGURED = bytes.fromhex(
    "8004955e000000000000008c0f7665696c6b69742e5f706f6c696379948c0f4465"
    "74656374696f6e506f6c6963799493942981945d94288c024555948c024b529486"
    "948c026b6f9485948c036c6f7794288c05454d41494c948c064e554d4245529491"
    "94888965622e"
)
_TEXT = "별오름재단 a@example.test 자료 42"
_EMAIL = PiiMatch(6, 20, "EMAIL")


class DetectionPolicyPickleTests(unittest.TestCase):
    def test_legacy_policies_keep_their_fields_and_leave_korean_prose_off(self):
        cases = (
            ("default", _LEGACY_DEFAULT, DetectionPolicy(), [_EMAIL]),
            (
                "configured",
                _LEGACY_CONFIGURED,
                DetectionPolicy(
                    ("EU", "KR"), ("ko",), "low", ("EMAIL", "NUMBER"), True, False
                ),
                [_EMAIL, PiiMatch(24, 26, "NUMBER")],
            ),
        )
        for name, payload, expected_policy, expected_matches in cases:
            with self.subTest(policy=name):
                policy = pickle.loads(payload)
                self.assertEqual(detect(_TEXT, policy=policy), expected_matches)
                self.assertIs(policy.korean_prose, False)
                self.assertEqual(policy, expected_policy)

    def test_current_policies_round_trip_with_korean_prose_off_and_on(self):
        for korean_prose, expected_matches in (
            (False, [_EMAIL]),
            (True, [PiiMatch(0, 5, "ORG"), _EMAIL]),
        ):
            with self.subTest(korean_prose=korean_prose):
                original = DetectionPolicy(korean_prose=korean_prose)
                policy = pickle.loads(pickle.dumps(original))
                self.assertEqual(policy, original)
                self.assertEqual(detect(_TEXT, policy=policy), expected_matches)

    def test_rejects_invalid_pickle_state_and_policy_values(self):
        states = DetectionPolicy().__getstate__()
        legacy = states[:6]
        cases = (
            (legacy[:5], ValueError, "between 6 and 7 fields"),
            ([], ValueError, "between 6 and 7 fields"),
            ([*states, None], ValueError, "between 6 and 7 fields"),
            ({}, TypeError, "state must be a list"),
            ([("XX",), *legacy[1:]], ValueError, "regions"),
            (["KR", *legacy[1:]], TypeError, "regions"),
            ([*legacy, 1], TypeError, "korean_prose"),
        )
        for state, error, message in cases:
            with self.subTest(state=state):
                with patch.object(DetectionPolicy, "__getstate__", return_value=state):
                    payload = pickle.dumps(DetectionPolicy())
                with self.assertRaisesRegex(error, message):
                    pickle.loads(payload)

    def test_current_pickle_uses_default_for_an_appended_field(self):
        @dataclass(frozen=True, slots=True)
        class ExtendedPolicy(DetectionPolicy):
            review_kinds: tuple[str, ...] = field(default_factory=lambda: ("NAME",))
            __setstate__ = DetectionPolicy.__setstate__

        payload = pickle.dumps(DetectionPolicy(korean_prose=True))
        with patch("veilkit._policy.DetectionPolicy", ExtendedPolicy):
            policy = pickle.loads(payload)

        self.assertEqual(policy, ExtendedPolicy(korean_prose=True))
