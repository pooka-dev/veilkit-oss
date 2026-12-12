import base64
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import unittest
from collections.abc import Callable
from contextlib import ExitStack, closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

from PIL import Image
from veilkit import Policy, ocr
from veilkit.gateway import Gateway, _regions

_EMAIL = "gateway.synthetic@example.test"
_SECRET = "synthetic-display-secret-not-for-production"
_HOOK = (
    Path(__file__).resolve().parents[3] / "integrations/claude-code/hooks/display.py"
)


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
        self.server.calls.append((self.path, self.headers.get("Authorization"), data))
        status, content_type, body = self.server.respond(data)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def json_result(value, status=200):
    return status, "application/json", json.dumps(value).encode()


def stream_result(events):
    body = b"".join(
        b"data: " + json.dumps(event).encode() + b"\n\n" for event in events
    )
    return 200, "text/event-stream", body


class GatewayTests(unittest.TestCase):
    def pair(self, respond: Callable, *, provider="anthropic", mode=None, **options):
        stack = self.enterContext(ExitStack())
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        upstream.calls = []
        upstream.respond = respond
        stack.enter_context(serving(upstream))
        gateway = Gateway(
            0,
            provider=provider,
            upstream=f"http://127.0.0.1:{upstream.server_port}",
            mode=mode,
            display_token=_SECRET,
            **options,
        )
        stack.enter_context(serving(gateway))
        return upstream, gateway

    def request_json(self, gateway, path, value, headers=None):
        with closing(
            http.client.HTTPConnection("127.0.0.1", gateway.server_port, timeout=10)
        ) as conn:
            conn.request("POST", path, json.dumps(value), headers or {})
            with conn.getresponse() as result:
                return result.status, result.read()

    def test_veils_two_turns_and_restores_display_tool_locally(self):
        def respond(data):
            value = data["messages"][-1]["content"]
            if isinstance(value, list):
                value = value[0]["content"]
            return json_result(
                {
                    "content": [
                        {"type": "text", "text": value},
                        {
                            "type": "tool_use",
                            "name": "lookup",
                            "input": {"type": "thinking", "email": value},
                        },
                    ]
                }
            )

        upstream, gateway = self.pair(respond)
        first = {
            "model": "demo",
            "max_tokens": 128,
            "thinking": {"type": "adaptive"},
            "context_management": {
                "edits": [{"type": "clear_thinking_20251015", "keep": "all"}]
            },
            "system": [
                {
                    "type": "text",
                    "text": "Use tools if needed.",
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": _EMAIL}],
        }
        status, raw = self.request_json(
            gateway,
            "/v1/messages?beta=true",
            first,
            {"Authorization": "Bearer synthetic"},
        )
        self.assertEqual(status, 200)
        blocks = json.loads(raw)["content"]
        token = blocks[0]["text"]
        self.assertNotEqual(token, _EMAIL)
        self.assertEqual(blocks[1]["input"]["email"], _EMAIL)
        second = {
            "messages": [
                {"role": "user", "content": _EMAIL},
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_test",
                            "name": "lookup",
                            "input": {"email": _EMAIL},
                        }
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_test",
                            "content": _EMAIL,
                        }
                    ],
                },
            ]
        }
        status, raw = self.request_json(gateway, "/v1/messages", second)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["content"][0]["text"], token)
        self.assertEqual(upstream.calls[0][1], "Bearer synthetic")
        self.assertEqual(upstream.calls[0][2]["thinking"], first["thinking"])
        self.assertEqual(
            upstream.calls[0][2]["context_management"], first["context_management"]
        )
        self.assertEqual(upstream.calls[0][2]["system"], first["system"])
        self.assertNotIn(_EMAIL, repr(upstream.calls))
        self.assertEqual(
            self.request_json(gateway, "/veilkit/display", {"text": token})[0], 403
        )
        status, raw = self.request_json(
            gateway,
            "/veilkit/display",
            {"text": token},
            {"X-VeilKit-Display-Token": _SECRET},
        )
        self.assertEqual((status, json.loads(raw)), (200, {"text": _EMAIL}))
        hook = subprocess.run(
            [sys.executable, str(_HOOK)],
            input=json.dumps({"index": 0, "final": True, "delta": token}),
            capture_output=True,
            text=True,
            check=True,
            timeout=3,
            env={
                **os.environ,
                "VEILKIT_DISPLAY_TOKEN": _SECRET,
                "VEILKIT_GATEWAY_PORT": str(gateway.server_port),
            },
        )
        self.assertEqual(
            json.loads(hook.stdout),
            {
                "hookSpecificOutput": {
                    "hookEventName": "MessageDisplay",
                    "displayContent": _EMAIL,
                }
            },
        )

    def test_regions_apply_to_every_conversation_room(self):
        phone = "010-1234-5678"
        _, universal = self.pair(lambda _: json_result({}))
        self.assertIn(phone, universal.room.veil(f"call {phone}"))
        _, korean = self.pair(lambda _: json_result({}), policy=Policy.kr())
        for _ in range(2):
            masked = korean.room.veil(f"call {phone}")
            self.assertNotIn(phone, masked)
            self.assertEqual(korean.room.restore(masked), f"call {phone}")
            korean.clear_room()
        with self.assertRaises(TypeError):
            self.pair(lambda _: json_result({}), policy="KR")
        self.assertEqual(_regions("kr, US"), ("KR", "US"))
        self.assertEqual(_regions(""), ())
        with self.assertRaises(Exception) as raised:
            _regions("KR,JP")
        self.assertIn("KR, US, UK, EU, CA, and AU", str(raised.exception))

    def test_unsupported_inputs_and_upstream_error_clear_room(self):
        upstream, gateway = self.pair(
            lambda _: json_result({"error": _EMAIL}, status=403)
        )
        masked = gateway.room.veil(_EMAIL)
        bad = {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "video", "source": {"data": _EMAIL}}],
                }
            ]
        }
        status, raw = self.request_json(gateway, "/v1/messages", bad)
        self.assertEqual(status, 502)
        self.assertNotIn(_EMAIL.encode(), raw)
        self.assertEqual(upstream.calls, [])
        self.assertEqual(gateway.room.restore(masked), masked)

        status, raw = self.request_json(
            gateway, "/v1/messages", {"messages": [{"role": "user", "content": _EMAIL}]}
        )
        self.assertEqual(status, 502)
        self.assertNotIn(_EMAIL.encode(), raw)
        self.assertNotIn(_EMAIL, repr(upstream.calls))

    def test_disconnected_client_clears_room(self):
        accepted = threading.Event()
        disconnected = threading.Event()

        def respond(_):
            accepted.set()
            disconnected.wait(2)
            return json_result({"content": []})

        upstream, gateway = self.pair(respond)
        closed = threading.Event()
        clear_room = gateway.clear_room

        def clear_and_signal():
            clear_room()
            closed.set()

        gateway.clear_room = clear_and_signal
        original_room = gateway.room
        token = original_room.veil(_EMAIL)
        body = json.dumps({"messages": [{"role": "user", "content": _EMAIL}]}).encode()

        with socket.create_connection(
            ("127.0.0.1", gateway.server_port), timeout=3
        ) as client:
            client.sendall(
                f"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1:{gateway.server_port}\r\n"
                f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            self.assertTrue(accepted.wait(2))
            client.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
        disconnected.set()
        self.assertTrue(closed.wait(2))
        self.assertIsNot(gateway.room, original_room)
        self.assertEqual(gateway.room.restore(token), token)
        self.assertNotIn(_EMAIL, repr(upstream.calls))

    def test_error_as_first_event_is_a_generic_502(self):
        upstream, gateway = self.pair(
            lambda _: stream_result([{"type": "error", "error": {"message": _EMAIL}}])
        )
        token = gateway.room.veil(_EMAIL)
        status, raw = self.request_json(
            gateway, "/v1/messages", {"messages": [{"role": "user", "content": _EMAIL}]}
        )
        self.assertEqual(status, 502)
        self.assertNotIn(_EMAIL.encode(), raw)
        self.assertNotIn(_EMAIL, repr(upstream.calls))
        self.assertEqual(gateway.room.restore(token), token)

    def test_openai_responses_echo_only_upstream_issued_reasoning(self):
        opaque = "synthetic-upstream-opaque-value"
        entry = {"type": "reasoning", "encrypted_content": opaque, "summary": []}
        upstream, gateway = self.pair(
            lambda _: json_result(
                {
                    "object": "response",
                    "status": "completed",
                    "error": None,
                    "output": [entry],
                }
            ),
            provider="openai",
        )
        path = "/v1/responses"
        status, _ = self.request_json(gateway, path, {"input": _EMAIL})
        self.assertEqual(status, 200)
        status, _ = self.request_json(
            gateway,
            path,
            {
                "input": [
                    entry,
                    {
                        "type": "function_call_output",
                        "call_id": "call_test",
                        "output": json.dumps({"email": _EMAIL}).replace("@", "\\u0040"),
                    },
                ]
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn(_EMAIL, repr(upstream.calls))
        self.assertEqual(upstream.calls[-1][2]["input"][0], entry)
        tool_body = json.loads(upstream.calls[-1][2]["input"][1]["output"])
        self.assertEqual(tool_body["email"], gateway.room.veil(_EMAIL))
        status, _ = self.request_json(
            gateway, path, {"input": [{**entry, "encrypted_content": "arbitrary"}]}
        )
        self.assertEqual((status, len(upstream.calls)), (502, 2))

    def test_signed_anthropic_thinking_is_replayed_exactly(self):
        events = []
        upstream, gateway = self.pair(lambda _: stream_result(events))
        signed = {
            "type": "thinking",
            "thinking": f"Check {gateway.room.veil(_EMAIL)}",
            "signature": "synthetic signature",
        }
        events.extend(
            [
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "thinking", "thinking": ""},
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": signed["thinking"]},
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {
                        "type": "signature_delta",
                        "signature": signed["signature"],
                    },
                },
                {"type": "content_block_stop", "index": 0},
                {"type": "message_stop"},
            ]
        )
        path = "/v1/messages"
        status, _ = self.request_json(
            gateway, path, {"messages": [{"role": "user", "content": _EMAIL}]}
        )
        self.assertEqual(status, 200)
        self.assertNotIn(_EMAIL, repr(upstream.calls))
        msg = {"role": "assistant", "content": [signed]}
        status, _ = self.request_json(gateway, path, {"messages": [msg]})
        self.assertEqual(status, 200)
        self.assertEqual(upstream.calls[-1][2]["messages"], [msg])
        self.assertNotIn(_EMAIL, repr(upstream.calls))
        changed = {**signed, "thinking": "Client-injected text"}
        status, _ = self.request_json(
            gateway, path, {"messages": [{"role": "assistant", "content": [changed]}]}
        )
        self.assertEqual((status, len(upstream.calls)), (502, 2))

    def test_claude_code_tool_follow_up_reaches_upstream(self):
        def respond(data):
            if len(upstream.calls) > 1:
                return json_result({"content": [{"type": "text", "text": "done"}]})
            token = gateway.room.veil(_EMAIL)
            return json_result(
                {
                    "content": [
                        {"type": "thinking", "thinking": "", "signature": "synthetic"},
                        {
                            "type": "tool_use",
                            "id": "toolu_cc",
                            "name": "Write",
                            "input": {"content": token},
                            "caller": {"type": "direct"},
                        },
                    ]
                }
            )

        upstream, gateway = self.pair(respond)
        opening = {"role": "user", "content": _EMAIL}
        status, raw = self.request_json(
            gateway, "/v1/messages?beta=true", {"messages": [opening]}
        )
        self.assertEqual(status, 200)
        thinking, call = json.loads(raw)["content"]
        self.assertEqual(call["input"], {"content": _EMAIL})
        addition = {
            "type": "tool_addition",
            "tool": {
                "type": "tool_definition",
                "definition": {
                    "name": "Read",
                    "description": "Read a local file.",
                    "input_schema": {"type": "object"},
                },
            },
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        }
        follow_up = {
            "messages": [
                opening,
                {"role": "assistant", "content": [thinking, call]},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_cc",
                            "content": f"Wrote {_EMAIL}",
                        }
                    ],
                },
                {"role": "system", "content": [addition]},
            ]
        }
        status, _ = self.request_json(gateway, "/v1/messages?beta=true", follow_up)
        self.assertEqual(status, 200)
        sent = upstream.calls[-1][2]["messages"]
        self.assertEqual(sent[1]["content"][1]["caller"], {"type": "direct"})
        self.assertEqual(sent[3]["content"], [addition])

        removal = {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "Read"}}
        next_turn = {
            "messages": [
                *follow_up["messages"],
                {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
                {"role": "user", "content": _EMAIL},
                {"role": "system", "content": [removal]},
            ]
        }
        status, _ = self.request_json(gateway, "/v1/messages?beta=true", next_turn)
        self.assertEqual(status, 200)
        self.assertEqual(upstream.calls[-1][2]["messages"][-1]["content"], [removal])
        self.assertNotIn(_EMAIL, repr(upstream.calls))

    def test_openai_full_stream_restores_refusal_and_custom_tool_input(self):
        for path, payload in (
            ("/v1/responses", {"input": _EMAIL}),
            (
                "/v1/chat/completions",
                {"messages": [{"role": "user", "content": _EMAIL}]},
            ),
        ):
            with self.subTest(path=path):
                is_responses = path.endswith("responses")

                def respond(data, is_responses=is_responses):
                    token = (
                        data["input"]
                        if is_responses
                        else data["messages"][0]["content"]
                    )
                    deltas = (token[:14], token[14:])
                    if is_responses:
                        events = [
                            {
                                "type": "response.custom_tool_call_input.delta",
                                "output_index": 0,
                                "delta": delta,
                            }
                            for delta in deltas
                        ] + [{"type": "response.completed"}]
                        return stream_result(events)
                    events = [
                        {"choices": [{"index": 0, "delta": {"refusal": delta}}]}
                        for delta in deltas
                    ]
                    status, content_type, body = stream_result(events)
                    return status, content_type, body + b"data: [DONE]\n\n"

                upstream, gateway = self.pair(respond, provider="openai", mode="full")
                status, raw = self.request_json(gateway, path, payload)
                self.assertEqual(status, 200)
                self.assertNotIn(_EMAIL, repr(upstream.calls))
                self.assertIn(_EMAIL.encode(), raw)

    def test_streamed_tool_and_text_restore_by_mode(self):
        for mode in ("display", "full", "none"):
            with self.subTest(mode=mode):

                def respond(data):
                    token = data["messages"][0]["content"]
                    pieces = [token[:14], token[14:]]
                    events = []
                    for piece in pieces:
                        events.append(
                            {
                                "type": "content_block_delta",
                                "index": 0,
                                "delta": {"type": "text_delta", "text": piece},
                            }
                        )
                        events.append(
                            {
                                "type": "content_block_delta",
                                "index": 1,
                                "delta": {
                                    "type": "input_json_delta",
                                    "partial_json": piece,
                                },
                            }
                        )
                    events.append({"type": "message_stop"})
                    return stream_result(events)

                _, gateway = self.pair(respond, mode=mode)
                status, raw = self.request_json(
                    gateway,
                    "/v1/messages",
                    {"messages": [{"role": "user", "content": _EMAIL}]},
                )
                self.assertEqual(status, 200)
                events = [
                    json.loads(frame.removeprefix(b"data: "))
                    for frame in raw.strip().split(b"\n\n")
                ]
                text = "".join(
                    event["delta"]["text"]
                    for event in events
                    if event.get("index") == 0
                )
                args = "".join(
                    event["delta"]["partial_json"]
                    for event in events
                    if event.get("index") == 1
                )
                self.assertEqual(text == _EMAIL, mode == "full")
                self.assertEqual(args == _EMAIL, mode != "none")

    def test_attachments_are_omitted_by_default_and_masked_on_request(self):
        output = BytesIO()
        Image.new("RGB", (200, 60), "white").save(output, "PNG")
        image = {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.b64encode(output.getvalue()).decode(),
            },
        }
        # Larger than the response limit, which used to bound requests as well.
        large = {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.b64encode(os.urandom(5 * 1024 * 1024)).decode(),
            },
        }
        payload = {
            "messages": [
                {"role": "user", "content": [image, large, {"type": "text", "text": _EMAIL}]}
            ]
        }

        def respond(_data):
            return json_result({"content": [{"type": "text", "text": "ok"}]})

        def recognize(_png):
            return [ocr.Word(_EMAIL, (10, 5, 150, 20), 1)]

        upstream, gateway = self.pair(respond)
        status, _ = self.request_json(gateway, "/v1/messages", payload)
        self.assertEqual(status, 200)
        sent = upstream.calls[-1][2]["messages"][0]["content"]
        self.assertEqual(sent[:2], [{"type": "text", "text": "[VeilKit: image omitted]"}] * 2)

        upstream, gateway = self.pair(respond, attachments="mask", recognizer=recognize)
        status, _ = self.request_json(gateway, "/v1/messages", payload)
        self.assertEqual(status, 200)
        masked, failed, _ = upstream.calls[-1][2]["messages"][0]["content"]
        self.assertEqual(
            failed,
            {"type": "text", "text": "[VeilKit: image omitted because masking failed]"},
        )
        with Image.open(BytesIO(base64.b64decode(masked["source"]["data"]))) as pixels:
            self.assertEqual(pixels.getpixel((40, 12)), (0, 0, 0))
        self.assertNotIn(_EMAIL, repr(upstream.calls))

        upstream, gateway = self.pair(respond, attachments="reject")
        status, _ = self.request_json(gateway, "/v1/messages", payload)
        self.assertEqual(status, 502)
        self.assertEqual(upstream.calls, [])

        def missing(_png):
            raise ocr.OCRError("Install the Tesseract command and its language data")

        for options in ({"recognizer": missing}, {}):
            with self.subTest(options=options), self.assertRaises((ocr.OCRError, ValueError)):
                Gateway(
                    0,
                    provider="anthropic",
                    upstream="https://api.anthropic.com",
                    mode="none",
                    attachments="mask",
                    **options,
                )

    def test_web_search_results_stream_and_echo(self):
        result = {
            "type": "web_search_result",
            "url": "https://example.test/page",
            "title": "Page",
            "encrypted_content": "synthetic-encrypted-content",
            "page_age": None,
        }
        citation = {
            "type": "web_search_result_location",
            "url": "https://example.test/page",
            "title": "Page",
            "encrypted_index": "synthetic-encrypted-index",
            "cited_text": "Synthetic page text.",
        }

        def respond(data):
            if len(upstream.calls) > 1:
                return json_result({"content": [{"type": "text", "text": "done"}]})
            return stream_result(
                [
                    {"type": "message_start", "message": {"content": []}},
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {
                            "type": "server_tool_use",
                            "id": "srvtoolu_a",
                            "name": "web_search",
                            "input": {},
                            "caller": {"type": "direct"},
                        },
                    },
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {
                            "type": "input_json_delta",
                            "partial_json": '{"query": "veilkit"}',
                        },
                    },
                    {"type": "content_block_stop", "index": 0},
                    {
                        "type": "content_block_start",
                        "index": 1,
                        "content_block": {
                            "type": "web_search_tool_result",
                            "tool_use_id": "srvtoolu_a",
                            "content": [result],
                            "caller": {"type": "direct"},
                        },
                    },
                    {"type": "content_block_stop", "index": 1},
                    {
                        "type": "content_block_start",
                        "index": 2,
                        "content_block": {"type": "text", "text": "", "citations": []},
                    },
                    {
                        "type": "content_block_delta",
                        "index": 2,
                        "delta": {"type": "citations_delta", "citation": citation},
                    },
                    {
                        "type": "content_block_delta",
                        "index": 2,
                        "delta": {"type": "text_delta", "text": "Found it."},
                    },
                    {"type": "content_block_stop", "index": 2},
                    {"type": "message_stop"},
                ]
            )

        upstream, gateway = self.pair(respond)
        tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 8}
        opening = {"role": "user", "content": f"Search for {_EMAIL}"}
        status, raw = self.request_json(
            gateway, "/v1/messages", {"tools": [tool], "messages": [opening]}
        )
        self.assertEqual(status, 200)
        self.assertIn(b"synthetic-encrypted-index", raw)
        self.assertEqual(upstream.calls[-1][2]["tools"], [tool])
        history = [
            opening,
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
            {"role": "user", "content": "Thanks."},
        ]
        status, _ = self.request_json(
            gateway, "/v1/messages", {"tools": [tool], "messages": history}
        )
        self.assertEqual(status, 200)
        self.assertEqual(upstream.calls[-1][2]["messages"][1], history[1])
        self.assertNotIn(_EMAIL, repr(upstream.calls))
