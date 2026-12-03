import json
import re
import unittest
from unittest.mock import patch
from uuid import UUID

from veilkit import DetectionPolicy, KeysetClosedError, PiiMatch
from veilkit.llm import (
    ConversationVeil,
    StreamUnveiler,
    UnsafePayloadError,
    veil_request,
)

_EMAIL = "synthetic@example.test"
_PHONE = "010-1234-5678"


class ConversationTests(unittest.TestCase):
    def test_scope_lifetime_and_repetition(self):
        with ConversationVeil() as room, ConversationVeil() as other:
            first = room.veil(_EMAIL)
            self.assertNotEqual(first, _EMAIL)
            self.assertEqual(room.veil(f"{first} {_EMAIL}"), f"{first} {first}")
            self.assertEqual(room.restore(f"{first} {_PHONE}"), f"{_EMAIL} {_PHONE}")
            self.assertEqual(other.restore(first), first)
            self.assertNotEqual(other.veil(_EMAIL), first)
        with self.assertRaises(KeysetClosedError):
            room.restore(first)

    def test_known_value_is_protected_without_repeated_context(self):
        original = "명시 합성값"
        with ConversationVeil(
            detector=lambda source: (
                [PiiMatch(4, len(source), "NAME")] if source == original else []
            ),
        ) as room:
            masked = room.veil(original)
            self.assertEqual(room.veil("합성값"), masked.removeprefix("명시 "))
            self.assertEqual(room.restore(masked), original)

    def test_all_token_chunk_boundaries(self):
        with ConversationVeil() as room:
            masked = room.veil(f"{_PHONE}와 {_EMAIL}")
            for index in range(len(masked) + 1):
                stream = StreamUnveiler(room)
                restored = stream.feed(masked[:index]) + stream.feed(
                    masked[index:], final=True
                )
                self.assertEqual(restored, f"{_PHONE}와 {_EMAIL}")
            stream = StreamUnveiler(room)
            restored = "".join(stream.feed(char) for char in masked) + stream.feed(
                "", final=True
            )
            self.assertEqual(restored, f"{_PHONE}와 {_EMAIL}")

    def test_custom_detector_cannot_silently_cross_prior_token(self):
        def detector(text):
            match = re.search(r"Patient: ([^\n]+)", text)
            return [PiiMatch(*match.span(1), "NAME")] if match is not None else []

        with ConversationVeil(detector=detector) as room:
            token = room.veil(_EMAIL)
            with self.assertRaisesRegex(
                ValueError, "crosses an existing Veilkit token"
            ):
                room.veil(f"Patient: Synthetic Person {token}")

    def test_explicit_policy_keeps_labeled_field_detection_next_to_token(self):
        policy = DetectionPolicy(languages=("en",), regions=("EU",))
        with ConversationVeil(policy=policy) as room:
            token = room.veil(_EMAIL)
            original = f"Patient name: Synthetic Person {token}"
            result = room.veil(original)
            self.assertNotIn("Synthetic Person", result)
            self.assertTrue(result.endswith(token))
            self.assertEqual(
                room.restore(result), f"Patient name: Synthetic Person {_EMAIL}"
            )


class RequestTests(unittest.TestCase):
    def test_three_formats_keep_tools_and_redact_text(self):
        with ConversationVeil() as room:
            inputs = {
                "anthropic": {
                    "model": "demo",
                    "system": [{"type": "text", "text": _EMAIL}],
                    "messages": [
                        {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "toolu_a",
                                    "name": "lookup",
                                    "input": {"name": _EMAIL},
                                },
                            ],
                        },
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "toolu_a",
                                    "content": _PHONE,
                                },
                            ],
                        },
                    ],
                },
                "openai-chat": {
                    "model": "demo",
                    "messages": [
                        {"role": "system", "content": _EMAIL},
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call_a",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup",
                                        "arguments": json.dumps({"email": _EMAIL}),
                                    },
                                },
                            ],
                        },
                        {"role": "tool", "tool_call_id": "call_a", "content": _PHONE},
                    ],
                },
                "openai-responses": {
                    "model": "demo",
                    "instructions": _EMAIL,
                    "input": [
                        {
                            "type": "function_call",
                            "name": "lookup",
                            "call_id": "call_a",
                            "arguments": json.dumps({"value": _EMAIL}),
                        },
                        {
                            "type": "function_call_output",
                            "call_id": "call_a",
                            "output": _PHONE,
                        },
                    ],
                },
            }
            for provider, payload in inputs.items():
                encoded = json.dumps(veil_request(payload, provider, room))
                self.assertNotIn(_EMAIL, encoded)
                self.assertNotIn(_PHONE, encoded)
                self.assertIn("lookup", encoded)
                self.assertIn(room.veil(_EMAIL), encoded)
                self.assertIn(room.veil(_PHONE), encoded)
                self.assertIn(_EMAIL, json.dumps(payload))

    def test_attachments_and_unsafe_controls_fail_closed(self):
        with ConversationVeil() as room:
            cases = (
                {"type": "image", "source": {"type": "base64", "data": "fake"}},
                {"type": "input_file", "file_id": "file_01"},
                {"type": "tool_use", "id": _EMAIL, "input": {}},
            )
            for block in cases:
                with self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {"messages": [{"role": "user", "content": [block]}]},
                        "anthropic",
                        room,
                    )

    def test_new_value_is_masked_in_earlier_fields_without_context(self):
        account = "119-77-123456"
        identifier = UUID("58de9809801948b09cb0c59e00ef638c")
        with (
            patch("veilkit.llm._conversation.uuid4", return_value=identifier),
            ConversationVeil() as room,
        ):
            result = veil_request(
                {
                    "messages": [{"role": "user", "content": f"Check {account}."}],
                    "system": f"계좌 {account}",
                },
                "anthropic",
                room,
            )
            token = result["system"].removeprefix("계좌 ")
            self.assertEqual(result["messages"][0]["content"], f"Check {token}.")
            self.assertEqual(room.restore(token), account)

    def test_tool_results_with_json_escaped_contact(self):
        raw = json.dumps({"email": _EMAIL}).replace("@", "\\u0040")
        with ConversationVeil() as room:
            anthropic = veil_request(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "call_a",
                                    "content": [
                                        {"type": "text", "text": raw},
                                    ],
                                }
                            ],
                        }
                    ]
                },
                "anthropic",
                room,
            )
            chat_message = {"role": "tool", "tool_call_id": "call_a", "content": raw}
            chat = veil_request({"messages": [chat_message]}, "openai-chat", room)
            responses = veil_request(
                {
                    "input": [
                        {
                            "type": "function_call_output",
                            "call_id": "call_a",
                            "output": [
                                {"type": "input_text", "text": raw},
                            ],
                        }
                    ]
                },
                "openai-responses",
                room,
            )
            outputs = (
                anthropic["messages"][0]["content"][0]["content"][0]["text"],
                chat["messages"][0]["content"],
                responses["input"][0]["output"][0]["text"],
            )
            self.assertNotEqual(room.veil(_EMAIL), _EMAIL)
            for output in outputs:
                self.assertEqual(json.loads(output)["email"], room.veil(_EMAIL))

    def test_request_failure_keeps_previously_issued_tokens(self):
        with ConversationVeil() as room:
            previous = room.veil(_EMAIL)
            account = "119-77-123456"
            with self.assertRaises(UnsafePayloadError):
                veil_request(
                    {
                        "messages": [{"role": "user", "content": f"계좌 {account}"}],
                        "model": _EMAIL,
                    },
                    "anthropic",
                    room,
                )
            self.assertEqual(room.veil(account), account)
            self.assertEqual(room.restore(previous), _EMAIL)

    def test_duplicate_tool_json_members_do_not_reach_the_model(self):
        with ConversationVeil() as room:
            for email in (_EMAIL, _EMAIL.replace("@", "\\u0040")):
                source = f'{{"email":"{email}","email":null}}'
                result = veil_request(
                    {"messages": [{"role": "tool", "content": source}]},
                    "openai-chat",
                    room,
                )
                self.assertEqual(result["messages"][0]["content"], '{"email":null}')

    def test_openai_custom_local_tool_grammar_and_numeric_privacy(self):
        with ConversationVeil() as room:
            tool = {
                "type": "custom",
                "name": "apply_patch",
                "format": {
                    "type": "grammar",
                    "syntax": "lark",
                    "definition": 'start: "patch"',
                },
            }
            result = veil_request(
                {"input": _EMAIL, "tools": [tool]}, "openai-responses", room
            )
            self.assertEqual(result["tools"], [tool])
            with self.assertRaises(UnsafePayloadError):
                veil_request(
                    {
                        "messages": [
                            {
                                "role": "assistant",
                                "content": [
                                    {
                                        "type": "tool_use",
                                        "name": "lookup",
                                        "input": {"card": 4111111111111111},
                                    }
                                ],
                            }
                        ]
                    },
                    "anthropic",
                    room,
                )

    def test_claude_code_direct_caller_and_tool_addition(self):
        schema = {"type": "object", "properties": {"file_path": {"type": "string"}}}
        definition = {
            "name": "Read",
            "description": f"Read files for {_EMAIL}",
            "input_schema": schema,
        }
        with ConversationVeil() as room:
            result = veil_request(
                {
                    "messages": [
                        {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "toolu_a",
                                    "name": "Write",
                                    "input": {"content": _PHONE},
                                    "caller": {"type": "direct"},
                                }
                            ],
                        },
                        {
                            "role": "system",
                            "content": [
                                {
                                    "type": "tool_addition",
                                    "tool": {
                                        "type": "tool_definition",
                                        "definition": definition,
                                    },
                                    "cache_control": {"type": "ephemeral", "ttl": "1h"},
                                },
                                {
                                    "type": "tool_removal",
                                    "tool": {"type": "tool_reference", "name": "Read"},
                                },
                            ],
                        },
                    ]
                },
                "anthropic",
                room,
            )
            encoded = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(_EMAIL, encoded)
            self.assertNotIn(_PHONE, encoded)
            call, addition = (message["content"][0] for message in result["messages"])
            self.assertEqual(
                result["messages"][1]["content"][1],
                {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "Read"}},
            )
            self.assertEqual(call["caller"], {"type": "direct"})
            self.assertEqual(addition["tool"]["type"], "tool_definition")
            self.assertEqual(addition["tool"]["definition"]["name"], "Read")
            self.assertEqual(addition["tool"]["definition"]["input_schema"], schema)
            self.assertEqual(
                addition["tool"]["definition"]["description"],
                f"Read files for {room.veil(_EMAIL)}",
            )

            rejected = [
                {"type": "tool_use", "id": "toolu_b", "name": "Write", "input": {}, "caller": caller}
                for caller in (
                    {"type": "code_execution_20250825", "tool_id": "srvtoolu_a"},
                    {"type": "direct", "tool_id": "srvtoolu_a"},
                    "direct",
                    None,
                )
            ]
            rejected += [
                {"type": "text", "text": "synthetic", "caller": caller}
                for caller in ({"type": "direct"}, "direct", {}, None)
            ]
            rejected += [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_a",
                    "content": [{"type": "tool_reference", "tool_name": "lookup_01012345678"}],
                },
                {"type": "tool_definition", "definition": definition},
                {"type": "tool_reference", "name": "Read"},
                {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "Read"}, "n": 4111111111111111},
                {
                    "type": "tool_removal",
                    "tool": {"type": "tool_reference", "name": "Read"},
                    "cache_control": 4111111111111111,
                },
                {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "Read", "tool_name": "Read"}},
                {"type": "tool_removal", "tool": {"type": "tool_definition", "definition": definition}},
                {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": "Read"}},
                {
                    "type": "tool_addition",
                    "tool": {"type": "tool_definition", "definition": {**definition, "name": _EMAIL}},
                },
                {
                    "type": "tool_addition",
                    "tool": {"type": "tool_definition", "definition": {**definition, "file_id": "file_a"}},
                },
                {"type": "tool_removal", "tool": {"type": "tool_reference", "name": _EMAIL}},
            ]
            for block in rejected:
                with self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {"messages": [{"role": "assistant", "content": [block]}]},
                        "anthropic",
                        room,
                    )


if __name__ == "__main__":
    unittest.main()
