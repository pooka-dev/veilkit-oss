import contextlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from contextlib import ExitStack, closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from veilkit import Allowlist, GlossaryMatcher, Match, Policy
from veilkit._type_preserving import _rng
from veilkit.gateway import Gateway, _settings
from veilkit.llm import ConversationVeil, UnsafePayloadError, veil_request
from veilkit.llm._requests import remember_response
from veilkit.llm._responses import ResponseStream, restore_response

_EMAIL = "wave5.synthetic@example.test"
_CARD = 4111111111111111
_SECRET = "synthetic-wave5-display-secret-not-for-production"
_HOOK = (
    Path(__file__).resolve().parents[3] / "integrations/claude-code/hooks/display.py"
)


def _numeric_room(**options) -> ConversationVeil:
    options.setdefault("numeric_mode", "preserve_type")
    options.setdefault("numeric_keys", ("amount", "*_id", "ratio", "minimum", "max*"))
    return ConversationVeil(**options)


def _tool_use(values: dict, call: str = "toolu_a") -> dict:
    return {"type": "tool_use", "id": call, "name": "pay", "input": values}


def _decimals(value: float) -> int:
    return len(repr(abs(value)).partition(".")[2])


def _same_shape(test: unittest.TestCase, original, synthetic) -> None:
    test.assertIs(type(synthetic), type(original))
    test.assertNotEqual(synthetic, original)
    test.assertEqual(synthetic < 0, original < 0)
    if type(original) is int:
        test.assertEqual(len(str(abs(synthetic))), len(str(abs(original))))
    else:
        test.assertEqual(_decimals(synthetic), _decimals(original))


class NumericToolDataTests(unittest.TestCase):
    def test_reject_mode_keeps_failing_closed(self):
        for room in (ConversationVeil(), ConversationVeil(numeric_mode="reject")):
            with self.subTest(room=room), room:
                with self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {
                            "messages": [
                                {
                                    "role": "assistant",
                                    "content": [_tool_use({"card": _CARD})],
                                }
                            ]
                        },
                        "anthropic",
                        room,
                    )
                result = veil_request(
                    {
                        "messages": [
                            {
                                "role": "assistant",
                                "content": [_tool_use({"amount": 1250000})],
                            }
                        ]
                    },
                    "anthropic",
                    room,
                )
                self.assertEqual(
                    result["messages"][0]["content"][0]["input"], {"amount": 1250000}
                )
                self.assertEqual(room._number_pairs, [])

    def test_preserve_type_scope_shape_and_untouched_protocol_numbers(self):
        schema = {
            "type": "object",
            "properties": {
                "amount": {"type": "integer", "minimum": 1000000, "maxLength": 64}
            },
        }
        payload = {
            "max_tokens": _CARD,
            "temperature": 0.25,
            "metadata": {"tenant_id": 7},
            "tools": [{"name": "pay", "input_schema": schema}],
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        _tool_use(
                            {
                                "card": _CARD,
                                "amount": 1250000,
                                "customer_id": 42,
                                "ratio": -0.375,
                                "count": 3,
                                "flag": True,
                            }
                        )
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_a",
                            "content": json.dumps({"amount": 1250000, "total": 99.5}),
                        },
                        {"type": "text", "text": f"Card {_CARD}"},
                    ],
                },
            ],
        }
        with _numeric_room() as room:
            result = veil_request(payload, "anthropic", room)
            for key in ("max_tokens", "temperature", "metadata", "tools"):
                self.assertEqual(
                    json.dumps(result[key]), json.dumps(payload[key]), key
                )
            sent = result["messages"][0]["content"][0]["input"]
            for key in ("card", "amount", "customer_id", "ratio"):
                _same_shape(self, payload["messages"][0]["content"][0]["input"][key], sent[key])
            self.assertEqual((sent["count"], sent["flag"]), (3, True))
            tool_result = json.loads(result["messages"][1]["content"][0]["content"])
            self.assertEqual(tool_result, {"amount": sent["amount"], "total": 99.5})
            self.assertNotIn(str(_CARD), json.dumps(result["messages"]))
            self.assertNotIn("1250000", json.dumps(result["messages"]))

    def test_same_original_keeps_its_synthetic_across_turns(self):
        with _numeric_room() as room:
            first = veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"amount": 1250000})]}]},
                "anthropic",
                room,
            )["messages"][0]["content"][0]["input"]["amount"]
            # The local client sends the restored original back in its history.
            second = veil_request(
                {
                    "messages": [
                        {"role": "assistant", "content": [_tool_use({"amount": 1250000})]},
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "toolu_a",
                                    "content": '{"settled": 1250000}',
                                }
                            ],
                        },
                    ]
                },
                "anthropic",
                room,
            )
            self.assertEqual(second["messages"][0]["content"][0]["input"]["amount"], first)
            # A key-matched number is contextual: other keys keep the value.
            self.assertEqual(
                json.loads(second["messages"][1]["content"][0]["content"]),
                {"settled": 1250000},
            )
            self.assertEqual(room._restore_number(first), 1250000)

    def test_number_propagation_across_keys_is_opt_in(self):
        history = {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_a", "content": '{"limit": 100}'}
        ]}
        keyed = {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_b", "content": '{"amount": 100}'}
        ]}

        def limit(room, messages):
            result = veil_request({"messages": messages}, "anthropic", room)
            return json.loads(result["messages"][0]["content"][0]["content"])["limit"]

        with _numeric_room() as room:
            # Earlier history sent unchanged stays unchanged after the value is keyed.
            self.assertEqual(limit(room, [history]), 100)
            self.assertEqual(limit(room, [history, keyed]), 100)
            self.assertEqual(limit(room, [history, keyed]), 100)
        with _numeric_room(repeat_kinds={"NUMBER"}) as room:
            veil_request({"messages": [keyed]}, "anthropic", room)
            synthetic = room._numbers.mask(100)
            self.assertEqual(limit(room, [history]), synthetic)

    def test_number_detected_later_masks_earlier_text(self):
        def detector(text):
            return [Match(0, len(text), "ACCOUNT")] if text == "90210555" else []

        with _numeric_room(detector=detector) as room:
            result = veil_request(
                {
                    "messages": [
                        {"role": "user", "content": "pay 90210555 now"},
                        {"role": "assistant", "content": [_tool_use({"n": 90210555})]},
                    ]
                },
                "anthropic",
                room,
            )
            self.assertNotIn("90210555", json.dumps(result))
            self.assertNotEqual(result["messages"][1]["content"][0]["input"]["n"], 90210555)

    def test_openai_tool_call_formats_and_schema_constants(self):
        parameters = {
            "type": "object",
            "properties": {"amount": {"type": "integer", "minimum": 1000000}},
        }
        with _numeric_room() as room:
            chat = veil_request(
                {
                    "tools": [
                        {
                            "type": "function",
                            "function": {"name": "pay", "parameters": parameters},
                        }
                    ],
                    "messages": [
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call_a",
                                    "type": "function",
                                    "function": {
                                        "name": "pay",
                                        "arguments": '{"amount": 1250000}',
                                    },
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": "call_a",
                            "content": '{"amount": 1250000, "page": 2}',
                        },
                    ],
                },
                "openai-chat",
                room,
            )
            synthetic = room._numbers.mask(1250000)
            self.assertEqual(chat["tools"][0]["function"]["parameters"], parameters)
            arguments = chat["messages"][0]["tool_calls"][0]["function"]["arguments"]
            self.assertEqual(json.loads(arguments), {"amount": synthetic})
            self.assertEqual(
                json.loads(chat["messages"][1]["content"]),
                {"amount": synthetic, "page": 2},
            )
            responses = veil_request(
                {
                    "input": [
                        {
                            "type": "function_call",
                            "call_id": "call_b",
                            "name": "pay",
                            "arguments": '{"amount": 1250000, "ratio": 0.5}',
                        },
                        {
                            "type": "function_call_output",
                            "call_id": "call_b",
                            "output": '{"amount": 1250000}',
                        },
                        {
                            "type": "custom_tool_call",
                            "call_id": "call_c",
                            "name": "ledger",
                            "input": '{"amount": 1250000}',
                        },
                    ],
                },
                "openai-responses",
                room,
            )
            items = responses["input"]
            call = json.loads(items[0]["arguments"])
            self.assertEqual(call["amount"], synthetic)
            _same_shape(self, 0.5, call["ratio"])
            self.assertEqual(json.loads(items[1]["output"]), {"amount": synthetic})
            self.assertEqual(json.loads(items[2]["input"]), {"amount": synthetic})

    def test_value_equal_to_an_issued_synthetic_is_replaced_too(self):
        with _numeric_room() as room:
            synthetic = veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"amount": 1250000})]}]},
                "anthropic",
                room,
            )["messages"][0]["content"][0]["input"]["amount"]
            other = veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"page": synthetic})]}]},
                "anthropic",
                room,
            )["messages"][0]["content"][0]["input"]["page"]
            self.assertNotEqual(other, synthetic)
            self.assertEqual(room._restore_number(other), synthetic)
            self.assertEqual(room._restore_number(synthetic), 1250000)
            # The same value written as the other JSON number type counts too.
            ratio = veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"page": float(synthetic)})]}]},
                "anthropic",
                room,
            )["messages"][0]["content"][0]["input"]["page"]
            self.assertIs(type(ratio), float)
            self.assertNotEqual(ratio, float(synthetic))
            self.assertEqual(room._restore_number(ratio), float(synthetic))

    def test_redraw_avoids_a_number_sent_unchanged(self):
        with _numeric_room(numeric_keys=("code",)) as room:
            veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"page": 7})]}]},
                "anthropic",
                room,
            )
            with patch.object(_rng, "randint", side_effect=[7, 8]):
                result = veil_request(
                    {"messages": [{"role": "assistant", "content": [_tool_use({"code": 3})]}]},
                    "anthropic",
                    room,
                )
            self.assertEqual(result["messages"][0]["content"][0]["input"]["code"], 8)
            self.assertIsNone(room._restore_number(7))
            self.assertEqual(room._restore_number(8), 3)

    def test_failed_request_rolls_back_numbers_and_values(self):
        def detector(text):
            found = re.search(r"Owner: (Rowan Vale)", text)
            return [Match(*found.span(1), "NAME")] if found else []

        with _numeric_room(detector=detector) as room:
            previous = room.veil(_EMAIL)
            numbers = room._numbers
            failing = {
                "messages": [
                    {
                        "role": "assistant",
                        "content": [_tool_use({"amount": 1250000, "Rowan Vale": "x"})],
                    },
                    {"role": "user", "content": "Owner: Rowan Vale"},
                ]
            }
            # The key becomes a known value in the second pass, after the number.
            with self.assertRaises(UnsafePayloadError):
                veil_request(failing, "anthropic", room)
            self.assertEqual(room._number_pairs, [])
            self.assertEqual(room._masked_numbers, set())
            self.assertEqual(room._plain_numbers, {})
            self.assertEqual(room._originals, [_EMAIL])
            self.assertEqual(list(room._repeating), [_EMAIL])
            self.assertIsNot(room._numbers, numbers)
            self.assertEqual(room.restore(previous), _EMAIL)
            result = veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"amount": 1250000})]}]},
                "anthropic",
                room,
            )
            synthetic = result["messages"][0]["content"][0]["input"]["amount"]
            self.assertEqual(room._number_pairs, [(1250000, synthetic)])

    def test_numeric_options_are_validated(self):
        for options, error in (
            ({"numeric_mode": "string"}, ValueError),
            ({"numeric_keys": ("amount",)}, ValueError),
            ({"numeric_mode": "preserve_type", "numeric_keys": "amount"}, TypeError),
            ({"numeric_mode": "preserve_type", "numeric_keys": ("",)}, ValueError),
            ({"repeat_kinds": "DATE"}, TypeError),
            ({"repeat_kinds": ("date",)}, ValueError),
        ):
            with self.subTest(options=options), self.assertRaises(error):
                ConversationVeil(**options)

    def test_restore_with_report_warns_about_synthetic_numbers_in_text(self):
        with ConversationVeil(
            numeric_mode="preserve_type", numeric_keys=("amount",)
        ) as room:
            result = veil_request(
                {"messages": [{"role": "assistant", "content": [_tool_use({"amount": 1234567})]}]},
                "anthropic",
                room,
            )
            fake = result["messages"][0]["content"][0]["input"]["amount"]
            self.assertNotEqual(fake, 1234567)
            text, report = room.restore_with_report(
                f"Paid {fake} (ref 1234567), v{fake}.0, {fake}. and 1.{fake}"
            )
            self.assertEqual(
                [(text[u.start : u.end], u.reason) for u in report.unrestored],
                [(str(fake), "synthetic_number"), (f"{fake}.0", "synthetic_number"), (str(fake), "synthetic_number")],
            )
            self.assertFalse(report.complete)

    def test_restore_with_report_names_tokens_left_without_originals(self):
        for token_mode in ("key", "semantic"):
            with self.subTest(token_mode=token_mode):
                with ConversationVeil(token_mode=token_mode) as room, ConversationVeil(
                    token_mode=token_mode
                ) as other:
                    token = room.veil(_EMAIL)
                    foreign = other.veil("other.synthetic@example.test")
                    unknown = (
                        token.replace(":1]]", ":9]]")
                        if token_mode == "key"
                        else token[:-1] + "9"
                    )
                    damaged = token[:-3]
                    text, report = room.restore_with_report(
                        f"{token} {unknown} {foreign} {damaged}"
                    )
                    self.assertTrue(text.startswith(f"{_EMAIL} {unknown} {foreign} "))
                    reasons = [item.reason for item in report.unrestored]
                    self.assertEqual(reasons[:2], ["missing", "other_keyset"])
                    self.assertIn("malformed", reasons)
                    self.assertFalse(report.complete)
                    self.assertNotIn(_EMAIL, repr(report))
                    for item in report.unrestored[:2]:
                        self.assertIn(text[item.start : item.end], (unknown, foreign))
                    clean, clean_report = room.restore_with_report(token)
                    self.assertEqual(clean, _EMAIL)
                    self.assertTrue(clean_report.complete)


class ResponseNumberTests(unittest.TestCase):
    def setUp(self):
        self.room = self.enterContext(_numeric_room())
        veiled = veil_request(
            {
                "messages": [
                    {
                        "role": "assistant",
                        "content": [
                            _tool_use(
                                {"amount": 1250000, "ratio": -0.375, "email": _EMAIL}
                            )
                        ],
                    }
                ]
            },
            "anthropic",
            self.room,
        )["messages"][0]["content"][0]["input"]
        self.amount = veiled["amount"]
        self.ratio = veiled["ratio"]
        self.token = veiled["email"]

    def test_numbers_restore_only_inside_tool_inputs(self):
        prose = f"Paid {self.amount} at {self.ratio} to {self.token}"
        arguments = json.dumps(
            {"amount": self.amount, "ratio": self.ratio, "note": str(self.amount)}
        )
        restored_arguments = {
            "amount": 1250000,
            "ratio": -0.375,
            "note": str(self.amount),
        }
        anthropic = {
            "content": [
                {"type": "text", "text": prose},
                _tool_use({"amount": self.amount, "email": self.token, "page": 2}),
            ]
        }
        responses = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": prose}],
                },
                {"type": "function_call", "call_id": "c", "arguments": arguments},
            ]
        }
        chat = {
            "choices": [
                {
                    "message": {
                        "content": prose,
                        "tool_calls": [
                            {
                                "id": "c",
                                "type": "function",
                                "function": {"name": "pay", "arguments": arguments},
                            }
                        ],
                    }
                }
            ]
        }
        for mode in ("display", "tools", "full", "none"):
            with self.subTest(mode=mode):
                text = restore_response(anthropic, self.room, mode)["content"]
                expected_text = (
                    prose.replace(self.token, _EMAIL) if mode == "full" else prose
                )
                self.assertEqual(text[0]["text"], expected_text)
                self.assertEqual(
                    text[1]["input"],
                    anthropic["content"][1]["input"]
                    if mode == "none"
                    else {"amount": 1250000, "email": _EMAIL, "page": 2},
                )
                output = restore_response(responses, self.room, mode)["output"]
                self.assertEqual(output[0]["content"][0]["text"], expected_text)
                self.assertEqual(
                    json.loads(output[1]["arguments"]),
                    json.loads(arguments) if mode == "none" else restored_arguments,
                )
                message = restore_response(chat, self.room, mode)["choices"][0]["message"]
                self.assertEqual(message["content"], expected_text)
                self.assertEqual(
                    json.loads(message["tool_calls"][0]["function"]["arguments"]),
                    json.loads(arguments) if mode == "none" else restored_arguments,
                )

    def test_restoring_keeps_the_exact_json_type(self):
        as_float = json.dumps({"amount": float(self.amount)})
        result = restore_response(
            {"output": [{"type": "function_call", "arguments": as_float}]},
            self.room,
            "tools",
        )
        self.assertEqual(result["output"][0]["arguments"], as_float)
        source = '{"ratio": %r, "amount": %d}' % (self.ratio, self.amount)
        result = restore_response(
            {"output": [{"type": "function_call", "arguments": source}]},
            self.room,
            "tools",
        )
        # Only the number lexemes change; spacing stays byte-identical.
        self.assertEqual(
            result["output"][0]["arguments"], '{"ratio": -0.375, "amount": 1250000}'
        )

    def _anthropic_stream(self, mode, chunks, text_chunks=()):
        stream = ResponseStream(self.room, mode)
        events = []
        for chunk in text_chunks:
            events.append(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": chunk},
                }
            )
        for chunk in chunks:
            events.append(
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": chunk},
                }
            )
        output = []
        for event in events:
            output.append(stream.transform("content_block_delta", event))
        for stop in (0, 1):
            output.extend(
                event
                for _, event in stream.flush({"type": "content_block_stop", "index": stop})
            )
        text = "".join(
            event["delta"]["text"] for event in output if event["index"] == 0
        )
        tool = "".join(
            event["delta"]["partial_json"] for event in output if event["index"] == 1
        )
        return text, tool

    def test_stream_number_split_at_every_boundary(self):
        source = json.dumps(
            {
                "amount": self.amount,
                "note": f"{self.amount} \\\" {self.amount}",
                "ratio": self.ratio,
                "email": self.token,
                "list": [self.amount, 3],
            }
        )
        expected = json.dumps(
            {
                "amount": 1250000,
                "note": f"{self.amount} \\\" {self.amount}",
                "ratio": -0.375,
                "email": _EMAIL,
                "list": [1250000, 3],
            }
        )
        prose = f"Total {self.amount}"
        for cut in range(len(source) + 1):
            with self.subTest(cut=cut):
                text, tool = self._anthropic_stream(
                    "full",
                    (source[:cut], source[cut:]),
                    (prose[: cut % len(prose)], prose[cut % len(prose) :]),
                )
                self.assertEqual(tool, expected)
                self.assertEqual(text, prose)
        text, tool = self._anthropic_stream("display", tuple(source))
        self.assertEqual(tool, expected)
        _, tool = self._anthropic_stream("none", (source,))
        self.assertEqual(tool, source)

    def test_openai_streams_restore_tool_arguments_in_tools_mode(self):
        arguments = json.dumps({"amount": self.amount, "email": self.token})
        expected = json.dumps({"amount": 1250000, "email": _EMAIL})
        middle = arguments.index(str(self.amount)) + 3
        pieces = (arguments[:middle], arguments[middle:])
        stream = ResponseStream(self.room, "tools")
        out = []
        for piece in pieces:
            out.append(
                stream.transform(
                    "response.function_call_arguments.delta",
                    {
                        "type": "response.function_call_arguments.delta",
                        "output_index": 1,
                        "delta": piece,
                    },
                )["delta"]
            )
        text = stream.transform(
            "response.output_text.delta",
            {
                "type": "response.output_text.delta",
                "output_index": 0,
                "content_index": 0,
                "delta": f"{self.token} {self.amount}",
            },
        )["delta"]
        done = stream.transform(
            "response.function_call_arguments.done",
            {
                "type": "response.function_call_arguments.done",
                "output_index": 1,
                "arguments": arguments,
            },
        )
        out.extend(event["delta"] for _, event in stream.flush({"type": "response.completed"}))
        self.assertEqual("".join(out), expected)
        self.assertEqual(text, f"{self.token} {self.amount}")
        self.assertEqual(done["arguments"], expected)

        chat = ResponseStream(self.room, "tools")
        out = []
        for piece in pieces:
            event = {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "content": f"{self.amount}",
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": piece}}
                            ],
                        },
                    }
                ]
            }
            result = chat.transform("", event)
            self.assertEqual(result["choices"][0]["delta"]["content"], f"{self.amount}")
            out.append(result["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"])
        for _, event in chat.flush():
            out.append(event["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual("".join(out), expected)
        # Compatible servers may send null tool calls or choices.
        for event in (
            {"choices": [{"index": 0, "delta": {"content": "x", "tool_calls": None}}]},
            {"choices": None},
        ):
            self.assertEqual(ResponseStream(self.room, "tools").transform("", event), event)


class RepeatKindsTests(unittest.TestCase):
    @staticmethod
    def detector(text):
        hits = [
            Match(*found.span(1), "DATE") for found in re.finditer(r"Due: (\S+)", text)
        ]
        hits.extend(
            Match(*found.span(1), "NAME")
            for found in re.finditer(r"Owner: (\w+ \w+)", text)
        )
        return hits

    def test_default_and_explicit_repeat_kinds(self):
        for repeat_kinds, date_repeats, name_repeats in (
            (None, False, True),
            ({"DATE"}, True, False),
            ((), False, False),
        ):
            with self.subTest(repeat_kinds=repeat_kinds), ConversationVeil(
                detector=self.detector, repeat_kinds=repeat_kinds
            ) as room:
                first = room.veil("Due: 2026-12-01 Owner: Rowan Vale")
                self.assertNotIn("2026-12-01", first)
                self.assertNotIn("Rowan Vale", first)
                later = room.veil("2026-12-01 and Rowan Vale")
                self.assertEqual("2026-12-01" not in later, date_repeats)
                self.assertEqual("Rowan Vale" not in later, name_repeats)
                # A contextual value is still masked where detection finds it.
                self.assertNotIn("2026-12-01", room.veil("Due: 2026-12-01"))

    def test_value_repeats_once_any_detection_gives_a_repeating_kind(self):
        def detector(text):
            hits = [
                Match(*found.span(1), "DATE")
                for found in re.finditer(r"Due: (\S+)", text)
            ]
            hits.extend(
                Match(*found.span(1), "ACCOUNT")
                for found in re.finditer(r"Account: (\S+)", text)
            )
            return hits

        with ConversationVeil(detector=detector) as room:
            token = room.veil("Due: 12345678").removeprefix("Due: ")
            self.assertEqual(room.veil("12345678"), "12345678")
            self.assertEqual(room.veil("Account: 12345678"), f"Account: {token}")
            self.assertEqual(room.veil("12345678"), token)

    def test_contextual_value_does_not_fail_a_later_json_key(self):
        request = {
            "messages": [
                {"role": "assistant", "content": [_tool_use({"2026-12-01": "ok"})]}
            ]
        }
        with ConversationVeil(detector=self.detector) as room:
            room.veil("Due: 2026-12-01")
            result = veil_request(request, "anthropic", room)
            self.assertEqual(
                result["messages"][0]["content"][0]["input"], {"2026-12-01": "ok"}
            )
        with ConversationVeil(detector=self.detector, repeat_kinds={"DATE"}) as room:
            room.veil("Due: 2026-12-01")
            with self.assertRaises(UnsafePayloadError):
                veil_request(request, "anthropic", room)

    def test_restored_contextual_value_is_masked_when_sent_back(self):
        user = {"role": "user", "content": "Due: 2026-12-01"}
        for mode in ("tools", "display", "full"):
            with self.subTest(mode=mode), ConversationVeil(detector=self.detector) as room:
                masked = veil_request({"messages": [user]}, "anthropic", room)
                token = masked["messages"][0]["content"].removeprefix("Due: ")
                reply = {"content": [_tool_use({"content": f"until {token}"})]}
                restored = restore_response(reply, room, mode)["content"]
                self.assertIn("2026-12-01", json.dumps(restored))
                later = veil_request(
                    {"messages": [user, {"role": "assistant", "content": restored}]},
                    "anthropic",
                    room,
                )
                self.assertNotIn("2026-12-01", json.dumps(later))
        with ConversationVeil(detector=self.detector) as room:
            token = room.veil("Due: 2026-12-01").removeprefix("Due: ")
            room._restore(f"shown {token}", _promote=False)
            self.assertEqual(room.veil("2026-12-01"), "2026-12-01")
            room.restore(f"shown {token}")
            self.assertEqual(room.veil("2026-12-01"), token)

    def test_restored_value_does_not_make_later_requests_fail_closed(self):
        with ConversationVeil(detector=self.detector) as room:
            user = {"role": "user", "content": "Due: 2026-12-01"}
            masked = veil_request({"messages": [user]}, "anthropic", room)
            token = masked["messages"][0]["content"].removeprefix("Due: ")
            reply = {
                "content": [
                    {"type": "thinking", "thinking": "2026-12-01 again", "signature": "sig"},
                    _tool_use({"content": f"until {token}"}),
                ]
            }
            remember_response(reply, room)
            history = restore_response(reply, room, "display")["content"]
            later = veil_request(
                {
                    "messages": [
                        user,
                        {"role": "assistant", "content": history},
                        {"role": "assistant", "content": [_tool_use({"2026-12-01": "ok"})]},
                    ]
                },
                "anthropic",
                room,
            )
            self.assertEqual(later["messages"][1]["content"][0]["thinking"], "2026-12-01 again")
            self.assertNotIn("until 2026-12-01", json.dumps(later))
            self.assertEqual(later["messages"][2]["content"][0]["input"], {"2026-12-01": "ok"})

    def test_restored_value_in_openai_control_fields_and_arguments(self):
        def detector(text):
            return [Match(*m.span(1), "NUMBER") for m in re.finditer(r"Qty: (\S+)", text)]

        for options in ({}, {"numeric_mode": "preserve_type"}):
            with self.subTest(**options), ConversationVeil(detector=detector, **options) as room:
                token = room.veil("Qty: 31337").removeprefix("Qty: ")
                room.restore(f"x {token}")
                result = veil_request(
                    {
                        "input": [
                            {
                                "type": "function_call",
                                "call_id": "call_31337",
                                "name": "lookup",
                                "arguments": '{"n": 31337, "s": "31337"}',
                            },
                            {"type": "function_call_output", "call_id": "call_31337", "output": "31337 rows"},
                        ]
                    },
                    "openai-responses",
                    room,
                )
                self.assertEqual(result["input"][0]["call_id"], "call_31337")
                self.assertEqual(json.loads(result["input"][0]["arguments"])["s"], token)
                self.assertEqual(result["input"][1]["output"], f"{token} rows")


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, data))
        status, content_type, body = self.server.respond(data)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def json_result(value):
    return 200, "application/json", json.dumps(value).encode()


def stream_result(events):
    body = b"".join(
        b"data: " + json.dumps(event).encode() + b"\n\n" for event in events
    )
    return 200, "text/event-stream", body


class GatewayWave5Tests(unittest.TestCase):
    def pair(self, respond: Callable, **options):
        stack = self.enterContext(ExitStack())
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        upstream.calls = []
        upstream.respond = respond
        stack.enter_context(serving(upstream))
        options.setdefault("provider", "anthropic")
        options.setdefault("display_token", _SECRET)
        gateway = Gateway(
            0, upstream=f"http://127.0.0.1:{upstream.server_port}", **options
        )
        stack.enter_context(serving(gateway))
        return upstream, gateway

    def post(self, gateway, path, value, headers=None):
        with closing(
            http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=10)
        ) as conn:
            conn.request("POST", path, json.dumps(value), headers or {})
            with conn.getresponse() as result:
                return result.status, result.read()

    def write(self, directory: str, name: str, text: str) -> str:
        path = Path(directory) / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_cli_flags_compose_one_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            glossary = self.write(
                directory,
                "glossary.txt",
                "# synthetic terms\n\nProject Nimbus\tPROJECT\nAcme Synthetic\n",
            )
            allow = self.write(directory, "allow.txt", "# keep\nsupport@example.test\n")
            args, policy = _settings(
                [
                    "--provider",
                    "openai",
                    "--upstream",
                    "https://api.example.test",
                    "--regions",
                    "kr,US",
                    "--packs",
                    "secrets, Business_Finance",
                    "--glossary",
                    glossary,
                    "--allow",
                    allow,
                    "--token-mode",
                    "semantic",
                    "--numeric-args",
                    "preserve_type",
                    "--numeric-keys",
                    "amount, *_id",
                ]
            )
        self.assertEqual(policy.regions, ("KR", "US"))
        self.assertEqual(policy.packs, ("secrets", "business_finance"))
        self.assertIsInstance(policy.detectors[0], GlossaryMatcher)
        self.assertIsInstance(policy.allowlist, Allowlist)
        self.assertEqual(
            (args.token_mode, args.numeric_args, args.numeric_keys),
            ("semantic", "preserve_type", ("amount", "*_id")),
        )
        with ConversationVeil(policy=policy, token_mode="semantic") as room:
            masked = room.veil(
                "Project Nimbus for Acme Synthetic, mail support@example.test "
                f"or {_EMAIL}"
            )
            self.assertRegex(masked, r"VK_[0-9a-f]{8}_PROJECT_1")
            self.assertRegex(masked, r"VK_[0-9a-f]{8}_GLOSSARY_2")
            self.assertIn("support@example.test", masked)
            self.assertNotIn(_EMAIL, masked)
        _, default = _settings(["--provider", "anthropic", "--upstream", "https://x.test"])
        self.assertEqual(default, Policy())

    def test_cli_repeat_kinds(self):
        base = ["--provider", "anthropic", "--upstream", "https://x.test"]
        self.assertIsNone(_settings(base)[0].repeat_kinds)
        self.assertEqual(
            _settings([*base, "--repeat-kinds", "email, Date,EMAIL"])[0].repeat_kinds,
            ("EMAIL", "DATE"),
        )
        self.assertEqual(_settings([*base, "--repeat-kinds", "none"])[0].repeat_kinds, ())
        for bad in ("bad kind!", " , ", "none,EMAIL"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    _settings([*base, "--repeat-kinds", bad])
                self.assertEqual(raised.exception.code, 2)

    def test_cli_rejects_bad_values_without_echoing_file_contents(self):
        base = ["--provider", "anthropic", "--upstream", "https://api.example.test"]
        with tempfile.TemporaryDirectory() as directory:
            bad_kind = self.write(directory, "kind.txt", "Fine\nSecret Atlas\tproject\n")
            empty = self.write(directory, "empty.txt", "# only a comment\n\n")
            binary = Path(directory) / "binary.txt"
            binary.write_bytes(b"\xff\xfe\x00Secret Atlas")
            cases = (
                ["--packs", "secrets,nope"],
                ["--token-mode", "length"],
                ["--numeric-args", "string"],
                ["--numeric-keys", " , "],
                ["--numeric-keys", "amount"],
                ["--numeric-args", "preserve_type", "--mode", "none"],
                ["--mode", "display", "--provider", "openai"],
                ["--regions", "KR,JP"],
                ["--glossary", str(Path(directory) / "missing.txt")],
                ["--glossary", bad_kind],
                ["--glossary", empty],
                ["--glossary", str(binary)],
                ["--allow", str(binary)],
            )
            for extra in cases:
                with self.subTest(extra=extra):
                    stderr = io.StringIO()
                    with contextlib.redirect_stderr(stderr), self.assertRaises(
                        SystemExit
                    ) as raised:
                        _settings(base + extra)
                    self.assertEqual(raised.exception.code, 2)
                    self.assertNotIn("Secret Atlas", stderr.getvalue())
                    if extra[-1] == bad_kind:
                        self.assertIn("line 2", stderr.getvalue())

    def test_options_reach_every_room(self):
        _, gateway = self.pair(
            lambda _: json_result({}),
            token_mode="semantic",
            numeric_mode="preserve_type",
            numeric_keys=["amount"],
            repeat_kinds={"NAME"},
        )
        for _ in range(2):
            room = gateway.room
            self.assertEqual(room._token_mode, "semantic")
            self.assertEqual(room._numeric_mode, "preserve_type")
            self.assertTrue(room._numeric_key_matches("Amount"))
            self.assertEqual(room._repeat_kinds, frozenset({"NAME"}))
            gateway.clear_room()
            self.assertIsNot(gateway.room, room)
        for options in (
            {"numeric_mode": "preserve_type", "mode": "none"},
            {"numeric_keys": ["amount"]},
            {"repeat_kinds": ["lower"]},
            {"token_mode": "length"},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Gateway(
                    0,
                    provider="anthropic",
                    upstream="https://api.example.test",
                    display_token=_SECRET,
                    **options,
                )

    def test_openai_defaults_to_tools_mode(self):
        def respond(data):
            output = json.loads(data["input"][0]["output"])
            arguments = json.dumps({"amount": output["amount"], "email": output["email"]})
            return json_result(
                {
                    "object": "response",
                    "status": "completed",
                    "error": None,
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {"type": "output_text", "text": output["email"]}
                            ],
                        },
                        {
                            "type": "function_call",
                            "call_id": "call_b",
                            "name": "pay",
                            "arguments": arguments,
                        },
                    ],
                }
            )

        upstream, gateway = self.pair(
            respond,
            provider="openai",
            display_token=None,
            numeric_mode="preserve_type",
            numeric_keys=["amount"],
        )
        self.assertEqual(gateway.mode, "tools")
        request = {
            "input": [
                {
                    "type": "function_call_output",
                    "call_id": "call_a",
                    "output": json.dumps({"amount": 1250000, "email": _EMAIL}),
                }
            ]
        }
        status, raw = self.post(gateway, "/v1/responses", request)
        self.assertEqual(status, 200)
        output = json.loads(raw)["output"]
        self.assertNotEqual(output[0]["content"][0]["text"], _EMAIL)
        self.assertEqual(
            json.loads(output[1]["arguments"]), {"amount": 1250000, "email": _EMAIL}
        )
        self.assertNotIn(_EMAIL, repr(upstream.calls))
        self.assertNotIn("1250000", repr(upstream.calls))
        self.assertEqual(
            self.post(
                gateway,
                "/veilkit/display",
                {"text": "x"},
                {"X-VeilKit-Display-Token": _SECRET},
            )[0],
            403,
        )

    def test_anthropic_tools_mode_restores_tools_without_a_display_hook(self):
        def respond(data):
            token = data["messages"][0]["content"]
            events = [
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": token},
                },
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": json.dumps({"to": token})[:9],
                    },
                },
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": json.dumps({"to": token})[9:],
                    },
                },
                {"type": "message_stop"},
            ]
            return stream_result(events)

        _, gateway = self.pair(respond, mode="tools", display_token=None)
        status, raw = self.post(
            gateway, "/v1/messages", {"messages": [{"role": "user", "content": _EMAIL}]}
        )
        self.assertEqual(status, 200)
        events = [
            json.loads(frame.removeprefix(b"data: "))
            for frame in raw.strip().split(b"\n\n")
        ]
        text = "".join(e["delta"]["text"] for e in events if e.get("index") == 0)
        tool = "".join(e["delta"]["partial_json"] for e in events if e.get("index") == 1)
        self.assertNotEqual(text, _EMAIL)
        self.assertEqual(json.loads(tool), {"to": _EMAIL})

    def hook(self, gateway, payload):
        result = subprocess.run(
            [sys.executable, str(_HOOK)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
            env={
                **os.environ,
                "VEILKIT_DISPLAY_TOKEN": _SECRET,
                "VEILKIT_GATEWAY_PORT": str(gateway.server_port),
            },
        )
        output = json.loads(result.stdout)
        return output.get("hookSpecificOutput", {}).get("displayContent")

    def test_display_hook_buffers_a_token_across_batches(self):
        _, gateway = self.pair(lambda _: json_result({}))
        token = gateway.room.veil(_EMAIL)
        batch = {"session_id": "session-a", "message_id": "message-a"}
        self.assertEqual(
            self.hook(
                gateway,
                batch | {"index": 0, "final": False, "delta": f"Hi {token[:20]}"},
            ),
            "Hi ",
        )
        self.assertEqual(
            self.hook(
                gateway,
                batch | {"index": 1, "final": False, "delta": f"{token[20:]} ok\n"},
            ),
            f"{_EMAIL} ok\n",
        )
        self.assertEqual(
            self.hook(gateway, batch | {"index": 2, "final": False, "delta": "plain\n"}),
            None,
        )
        # A batch made only of a cut token is shown as it arrived, never emptied.
        self.assertIsNone(
            self.hook(
                gateway, batch | {"index": 3, "final": False, "delta": token[:20]}
            )
        )
        self.assertIsNone(
            self.hook(gateway, batch | {"index": 4, "final": True, "delta": token[20:]})
        )
        self.assertEqual(gateway.display_streams, {})
        # The final batch flushes a held token even when its delta is empty.
        other = {"session_id": "session-a", "message_id": "message-b"}
        self.assertEqual(
            self.hook(gateway, other | {"index": 0, "final": False, "delta": f"A {token}"}),
            f"A {_EMAIL}",
        )
        self.assertEqual(
            self.hook(gateway, other | {"index": 1, "final": False, "delta": f"B {token[:5]}"}),
            "B ",
        )
        self.assertEqual(
            self.hook(gateway, other | {"index": 2, "final": True, "delta": ""}),
            token[:5],
        )
        # Payloads without message identifiers restore each delta alone.
        self.assertEqual(
            self.hook(gateway, {"index": 0, "final": True, "delta": token}), _EMAIL
        )

    def test_display_streams_are_ordered_bounded_and_cleared_with_the_room(self):
        _, gateway = self.pair(lambda _: json_result({}))
        token = gateway.room.veil(_EMAIL)
        self.assertEqual(gateway.display_text("s", 0, f"x {token[:15]}", False), "x ")
        # A skipped batch starts over instead of joining unrelated text.
        self.assertEqual(
            gateway.display_text("s", 2, f"{token[15:]}\n", False), f"{token[15:]}\n"
        )
        for number in range(70):
            gateway.display_text(f"stream-{number}", 0, "line\n", False)
        self.assertEqual(len(gateway.display_streams), 64)
        self.assertNotIn("stream-0", gateway.display_streams)
        gateway.clear_room()
        self.assertEqual(gateway.display_streams, {})
        for body in (
            {"text": "x", "stream": "bad stream id"},
            {"text": "x", "stream": "s", "index": -1},
            {"text": "x", "stream": "s", "final": "yes"},
        ):
            with self.subTest(body=body):
                status, _ = self.post(
                    gateway,
                    "/veilkit/display",
                    body,
                    {"X-VeilKit-Display-Token": _SECRET},
                )
                self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
