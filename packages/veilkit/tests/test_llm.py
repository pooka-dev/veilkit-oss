import base64
import json
import re
import unittest
from io import BytesIO
from unittest.mock import patch
from uuid import UUID

from PIL import Image

try:
    from pypdf import PdfReader
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas
except ModuleNotFoundError as error:
    if error.name not in {"pypdf", "reportlab"}:
        raise
    PdfReader = ImageReader = Canvas = None

_HAS_PDF_DEV = PdfReader is not None and ImageReader is not None and Canvas is not None
from veilkit import Policy, KeysetClosedError, Match, ocr
from veilkit.llm import (
    ConversationVeil,
    StreamUnveiler,
    UnsafePayloadError,
    veil_request,
)
from veilkit.llm._requests import remember_response

_EMAIL = "synthetic@example.test"
_PHONE = "010-1234-5678"


def _png(size=(200, 60), color="white", image_format="PNG") -> str:
    output = BytesIO()
    Image.new("RGB", size, color).save(output, image_format)
    return base64.b64encode(output.getvalue()).decode()


def _pdf(text: str) -> str:
    output = BytesIO()
    canvas = Canvas(output, pagesize=(300, 120), invariant=1)
    canvas.drawString(20, 60, text)
    canvas.showPage()
    canvas.save()
    return base64.b64encode(output.getvalue()).decode()


def _scanned_pdf() -> str:
    output = BytesIO()
    canvas = Canvas(output, pagesize=(300, 120), invariant=1)
    page = Image.new("RGB", (300, 120), "white")
    canvas.drawImage(ImageReader(page), 0, 0, 300, 120)
    canvas.showPage()
    canvas.save()
    return base64.b64encode(output.getvalue()).decode()


def _image_block(data: str, media_type="image/png") -> dict:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": data},
    }


def _pixels(data: str) -> Image.Image:
    return Image.open(BytesIO(base64.b64decode(data)))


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
                [Match(4, len(source), "NAME")] if source == original else []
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
            return [Match(*match.span(1), "NAME")] if match is not None else []

        with ConversationVeil(detector=detector) as room:
            token = room.veil(_EMAIL)
            with self.assertRaisesRegex(
                ValueError, "crosses an existing Veilkit token"
            ):
                room.veil(f"Patient: Synthetic Person {token}")

    def test_explicit_policy_keeps_labeled_field_detection_next_to_token(self):
        policy = Policy(languages=("en",), regions=("EU",))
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
        with ConversationVeil(policy=Policy.kr()) as room:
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
            attachments = (
                {"type": "image", "source": {"type": "base64", "data": "fake"}},
                {"type": "input_file", "file_id": "file_01"},
                {"type": "document", "source": {"type": "text", "data": _EMAIL}},
            )
            unsafe = (
                {"type": "tool_use", "id": _EMAIL, "input": {}},
                {"type": "container_upload", "file_id": "file_01"},
                {"type": "text", "text": _EMAIL, "file_id": "file_01"},
            )
            for mode, cases in (
                ("reject", attachments + unsafe),
                ("omit", unsafe),
                ("mask", unsafe),
            ):
                for block in cases:
                    with (
                        self.subTest(mode=mode, block=block),
                        self.assertRaises(UnsafePayloadError),
                    ):
                        veil_request(
                            {"messages": [{"role": "user", "content": [block]}]},
                            "anthropic",
                            room,
                            attachments=mode,
                            recognizer=lambda _: (),
                        )
            with self.assertRaises(ValueError):
                veil_request({"messages": []}, "anthropic", room, attachments="mask")
            with self.assertRaises(ValueError):
                veil_request({"messages": []}, "anthropic", room, attachments="keep")

    def test_protocol_text_and_tool_fields_reject_bare_numbers(self):
        card = 4111111111111111
        rejected = (
            {"type": "text", "text": card},
            {"type": "tool_use", "id": "toolu_a", "name": "lookup", "input": card},
            {"type": "text", "text": "synthetic", "cache_control": card},
            {
                "type": "function",
                "function": {"name": "lookup", "arguments": {"card": card}},
            },
            {"type": "function", "function": {"name": "lookup", "arguments": card}},
            {"type": "tool_use", "id": "toolu_a", "name": "lookup", "input": [card]},
            {"type": "text", "text": {"value": card}},
            {"type": "text", "text": "synthetic", "extra": card},
            {"type": "tool_result", "tool_use_id": "toolu_a", "content": [card]},
            {
                "type": "web_search_tool_result",
                "tool_use_id": "srvtoolu_a",
                "content": {"type": "web_search_tool_result_error", "error_code": card},
            },
        )
        with ConversationVeil() as room:
            for block in rejected:
                with self.subTest(block=block), self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {"messages": [{"role": "user", "content": [block]}]},
                        "anthropic",
                        room,
                    )
            for key in ("system", "user", "x_custom"):
                with self.subTest(key=key), self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {key: card, "messages": [{"role": "user", "content": "Hi"}]},
                        "anthropic",
                        room,
                    )
            accepted = veil_request(
                {
                    "max_tokens": card,
                    "seed": card,
                    "thinking": None,
                    "messages": [
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "lookup",
                                        "arguments": {"count": 3, "email": _EMAIL},
                                    },
                                }
                            ],
                        }
                    ],
                },
                "openai-chat",
                room,
            )
            self.assertEqual((accepted["max_tokens"], accepted["seed"]), (card, card))
            arguments = accepted["messages"][0]["tool_calls"][0]["function"]["arguments"]
            self.assertEqual(arguments, {"count": 3, "email": room.veil(_EMAIL)})

    def test_default_policy_matches_an_explicit_universal_policy(self):
        foreign = "[[veilkit:" + "0" * 32 + ":1]]"
        for policy in (None, Policy()):
            with self.subTest(policy=policy), ConversationVeil(policy=policy) as room:
                token = room.veil(_EMAIL)
                for text in (f"Name: {token} Rowan", f"{foreign} Phone: +1 202 555 0134"):
                    masked = room.veil(text)
                    self.assertNotIn("Rowan", masked)
                    self.assertNotIn("202 555 0134", masked)

    def test_mask_follows_the_conversation_policy(self):
        def recognize(png):
            return [ocr.Word(_EMAIL, (10, 5, 150, 20), 1)]

        payload = {
            "messages": [{"role": "user", "content": [_image_block(_png())]}]
        }
        for policy, color in ((Policy(kinds={"PHONE"}), (255, 255, 255)), (None, (0, 0, 0))):
            with self.subTest(policy=policy), ConversationVeil(policy=policy) as room:
                (image,) = veil_request(
                    payload, "anthropic", room, attachments="mask", recognizer=recognize
                )["messages"][0]["content"]
                with _pixels(image["source"]["data"]) as pixels:
                    self.assertEqual(pixels.getpixel((40, 12)), color)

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
        with ConversationVeil(policy=Policy.kr()) as room:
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


class AttachmentTests(unittest.TestCase):
    def test_default_omits_attachments_in_every_format(self):
        png = _png()
        url = f"data:image/png;base64,{png}"
        anthropic = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        _image_block(png) | {"cache_control": {"type": "ephemeral"}},
                        {
                            "type": "document",
                            "source": {
                                "type": "base64",
                                "media_type": "application/pdf",
                                "data": (
                                    _pdf(_EMAIL)
                                    if _HAS_PDF_DEV
                                    else base64.b64encode(
                                        b"%PDF-1.4\n" + _EMAIL.encode()
                                    ).decode()
                                ),
                            },
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_a",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {"type": "url", "url": "https://x.test"},
                                }
                            ],
                        },
                        {
                            "type": "document",
                            "source": {
                                "type": "text",
                                "media_type": "text/plain",
                                "data": f"Contact {_EMAIL}",
                            },
                            "title": _PHONE,
                        },
                    ],
                }
            ]
        }
        chat = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": url}},
                        {"type": "input_audio", "input_audio": {"data": png}},
                        {"type": "file", "file": {"file_id": "file_a"}},
                    ],
                }
            ]
        }
        responses = {
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_image", "image_url": url},
                        {"type": "input_file", "file_id": "file_a"},
                    ],
                }
            ]
        }
        with ConversationVeil() as room:
            image, pdf, tool, document = veil_request(
                anthropic, "anthropic", room
            )["messages"][0]["content"]
            self.assertEqual(
                image,
                {
                    "type": "text",
                    "text": "[VeilKit: image omitted]",
                    "cache_control": {"type": "ephemeral"},
                },
            )
            self.assertEqual(pdf, {"type": "text", "text": "[VeilKit: document omitted]"})
            self.assertEqual(
                tool["content"], [{"type": "text", "text": "[VeilKit: image omitted]"}]
            )
            self.assertEqual(
                document["source"]["data"], f"Contact {room.veil(_EMAIL)}"
            )
            self.assertEqual(document["title"], room.veil(_PHONE))
            self.assertEqual(
                veil_request(chat, "openai-chat", room)["messages"][0]["content"],
                [
                    {"type": "text", "text": f"[VeilKit: {label} omitted]"}
                    for label in ("image", "audio", "file")
                ],
            )
            self.assertEqual(
                veil_request(responses, "openai-responses", room)["input"][0][
                    "content"
                ],
                [
                    {"type": "input_text", "text": f"[VeilKit: {label} omitted]"}
                    for label in ("image", "file")
                ],
            )

    def test_mask_covers_ocr_values_including_known_names(self):
        calls = []

        def recognize(png):
            calls.append(png)
            return [
                ocr.Word(_EMAIL, (10, 5, 150, 20), 1),
                ocr.Word("Rowan", (10, 30, 60, 45), 2),
                ocr.Word("Example", (65, 30, 120, 45), 2),
            ]

        def names(text):
            label = "Client: "
            if text.startswith(label):
                return [Match(len(label), len(text), "NAME")]
            return []

        png = _png()
        payload = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        # The name is found only after the image block is first seen.
                        _image_block(png)
                        | {"cache_control": {"type": "ephemeral", "ttl": "Rowan Example"}},
                        {"type": "text", "text": "Client: Rowan Example"},
                    ],
                }
            ]
        }
        with ConversationVeil(detector=names) as room:
            first, second = (
                veil_request(
                    payload, "anthropic", room, attachments="mask", recognizer=recognize
                )
                for _ in range(2)
            )
            self.assertEqual(first, second)
            image, text = first["messages"][0]["content"]
            self.assertEqual(text["text"], f"Client: {room.veil('Rowan Example')}")
            self.assertEqual(
                image["cache_control"],
                {"type": "ephemeral", "ttl": room.veil("Rowan Example")},
            )
            self.assertEqual(image["source"]["media_type"], "image/png")
            with _pixels(image["source"]["data"]) as pixels:
                self.assertEqual(pixels.getpixel((40, 12)), (0, 0, 0))
                self.assertEqual(pixels.getpixel((90, 38)), (0, 0, 0))
                self.assertEqual(pixels.getpixel((190, 55)), (255, 255, 255))
            self.assertEqual(len(calls), 1)

            chat = veil_request(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": f"data:image/jpeg;base64,{_png(image_format='JPEG')}",
                                        "detail": "low",
                                    },
                                }
                            ],
                        }
                    ]
                },
                "openai-chat",
                room,
                attachments="mask",
                recognizer=recognize,
            )
            (part,) = chat["messages"][0]["content"]
            self.assertEqual(part["image_url"]["detail"], "low")
            prefix = "data:image/png;base64,"
            self.assertTrue(part["image_url"]["url"].startswith(prefix))
            with _pixels(part["image_url"]["url"].removeprefix(prefix)) as pixels:
                self.assertEqual(pixels.getpixel((40, 12)), (0, 0, 0))

    @unittest.skipUnless(
        _HAS_PDF_DEV, "Install the dev dependency group for PDF fixtures"
    )
    def test_mask_rasterizes_pdf_and_falls_back_to_omission(self):
        def nothing(_png):
            return []

        def broken(_png):
            raise ocr.OCRError("synthetic failure")

        document = {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": _pdf(f"Contact {_EMAIL}"),
            },
            "title": f"Notes for {_EMAIL}",
        }
        gif = _image_block(_png(image_format="GIF"), "image/gif")
        with ConversationVeil() as room:
            masked, other = veil_request(
                {"messages": [{"role": "user", "content": [document, gif]}]},
                "anthropic",
                room,
                attachments="mask",
                recognizer=nothing,
            )["messages"][0]["content"]
            self.assertEqual(masked["title"], f"Notes for {room.veil(_EMAIL)}")
            output = PdfReader(BytesIO(base64.b64decode(masked["source"]["data"])))
            self.assertNotIn(_EMAIL, output.pages[0].extract_text())
            self.assertEqual(len(output.pages[0].images), 1)
            self.assertEqual(other, {"type": "text", "text": "[VeilKit: image omitted]"})

        def found(_png):
            return [ocr.Word(_EMAIL, (40, 100, 300, 140), 1)]

        scanned = {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": _scanned_pdf(),
            },
        }
        for recognizer, expected in ((nothing, (255, 255, 255)), (found, (0, 0, 0))):
            with self.subTest(expected=expected), ConversationVeil() as room:
                (block,) = veil_request(
                    {"messages": [{"role": "user", "content": [scanned]}]},
                    "anthropic",
                    room,
                    attachments="mask",
                    recognizer=recognizer,
                )["messages"][0]["content"]
                page = PdfReader(BytesIO(base64.b64decode(block["source"]["data"])))
                (image,) = page.pages[0].images
                with image.image.convert("RGB") as pixels:
                    self.assertEqual(pixels.size, (600, 240))
                    self.assertEqual(pixels.getpixel((100, 120)), expected)

        with ConversationVeil() as room:
            (failed,) = veil_request(
                {"messages": [{"role": "user", "content": [_image_block(_png())]}]},
                "anthropic",
                room,
                attachments="mask",
                recognizer=broken,
            )["messages"][0]["content"]
            self.assertEqual(
                failed,
                {"type": "text", "text": "[VeilKit: image omitted because masking failed]"},
            )


class ServerToolTests(unittest.TestCase):
    def test_tool_search_reference_inside_tool_result(self):
        reference = {"type": "tool_reference", "tool_name": "WebSearch"}
        with ConversationVeil() as room:
            result = veil_request(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "toolu_a",
                                    "content": [reference],
                                }
                            ],
                        }
                    ]
                },
                "anthropic",
                room,
            )
            self.assertEqual(result["messages"][0]["content"][0]["content"], [reference])
            for block in (
                reference | {"name": "WebSearch"},
                {"type": "tool_reference", "tool_name": 4111111111111111},
            ):
                with self.subTest(block=block), self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {
                            "messages": [
                                {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "tool_result",
                                            "tool_use_id": "toolu_a",
                                            "content": [block],
                                        }
                                    ],
                                }
                            ]
                        },
                        "anthropic",
                        room,
                    )

    def test_web_search_tool_and_echo_of_upstream_results(self):
        tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 8}
        result = {
            "type": "web_search_result",
            "url": "https://example.test/page",
            "title": f"Page for {_EMAIL}",
            "encrypted_content": "synthetic-encrypted-content",
            "page_age": None,
        }
        citation = {
            "type": "web_search_result_location",
            "url": "https://example.test/page",
            "title": "Page",
            "encrypted_index": "synthetic-encrypted-index",
            "cited_text": f"Write to {_EMAIL}",
        }
        history = [
            {"role": "user", "content": "Perform a web search for the query: veilkit"},
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "server_tool_use",
                        "id": "srvtoolu_a",
                        "name": "web_search",
                        "input": {"query": "veilkit"},
                        "caller": {"type": "direct"},
                    },
                    {
                        "type": "web_search_tool_result",
                        "tool_use_id": "srvtoolu_a",
                        "content": [result],
                        "caller": {"type": "direct"},
                    },
                    {"type": "text", "text": "Found it.", "citations": [citation]},
                ],
            },
        ]
        with ConversationVeil() as room:
            payload = {"tools": [tool], "messages": history}
            with self.assertRaises(UnsafePayloadError):
                veil_request(payload, "anthropic", room)
            remember_response({"content": history[1]["content"]}, room)
            veiled = veil_request(payload, "anthropic", room)
            self.assertEqual(veiled["tools"], [tool])
            call, search, text = veiled["messages"][1]["content"]
            self.assertEqual(call["input"], {"query": "veilkit"})
            self.assertEqual(
                search["content"][0]["encrypted_content"], result["encrypted_content"]
            )
            self.assertEqual(search["content"][0]["title"], f"Page for {room.veil(_EMAIL)}")
            self.assertEqual(
                text["citations"][0]["encrypted_index"], citation["encrypted_index"]
            )
            self.assertNotIn(_EMAIL, json.dumps(veiled))
            error = {
                "type": "web_search_tool_result",
                "tool_use_id": "srvtoolu_a",
                "content": {
                    "type": "web_search_tool_result_error",
                    "error_code": "max_uses_exceeded",
                },
            }
            veil_request(
                {"messages": [{"role": "assistant", "content": [error]}]},
                "anthropic",
                room,
            )
            for variant in (
                tool | {"name": "search"},
                tool | {"max_uses": 0},
                tool | {"max_uses": 4111111111111111},
                tool | {"allowed_domains": [_EMAIL]},
                tool | {"user_location": "Seoul"},
                tool | {"citations": True},
                {"type": "web_fetch_20250910", "name": "web_fetch"},
            ):
                with self.subTest(tool=variant), self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {"tools": [variant], "messages": history[:1]},
                        "anthropic",
                        room,
                    )
            for block in (
                result | {"encrypted_content": "other"},
                citation | {"encrypted_index": "other"},
            ):
                with self.subTest(block=block), self.assertRaises(UnsafePayloadError):
                    veil_request(
                        {
                            "messages": [
                                {
                                    "role": "assistant",
                                    "content": [
                                        {
                                            "type": "web_search_tool_result",
                                            "tool_use_id": "srvtoolu_a",
                                            "content": [block],
                                        }
                                    ],
                                }
                            ]
                        },
                        "anthropic",
                        room,
                    )


if __name__ == "__main__":
    unittest.main()
