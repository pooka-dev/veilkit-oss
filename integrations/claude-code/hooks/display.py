"""Restore Claude Code display batches using the loopback gateway."""

import http.client
import json
import os
import sys
from contextlib import closing
from hashlib import sha256

_LIMIT = 4 * 1024 * 1024


def display(payload: dict) -> dict:
    delta = payload.get("delta")
    final = payload.get("final")
    token = os.environ.get("VEILKIT_DISPLAY_TOKEN")
    if not isinstance(delta, str) or not token:
        return {}
    body: dict = {"text": delta}
    session = payload.get("session_id")
    message = payload.get("message_id")
    index = payload.get("index")
    if (
        isinstance(session, str)
        and isinstance(message, str)
        and type(index) is int
        and type(final) is bool
    ):
        # The gateway keeps a token cut between batches of the same message.
        stream = sha256(f"{session}\0{message}".encode()).hexdigest()[:32]
        body |= {"stream": stream, "index": index, "final": final}
    elif not delta:
        return {}
    port = int(os.environ.get("VEILKIT_GATEWAY_PORT", "8765"))
    with closing(
        http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    ) as connection:
        connection.request(
            "POST",
            "/veilkit/display",
            json.dumps(body),
            {"Content-Type": "application/json", "X-VeilKit-Display-Token": token},
        )
        with connection.getresponse() as response:
            if response.status != 200:
                return {}
            raw = response.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        return {}
    text = json.loads(raw).get("text")
    # An empty displayContent is not documented, so the batch is shown as is.
    if not isinstance(text, str) or not text or text == delta:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "MessageDisplay",
            "displayContent": text,
        }
    }


if __name__ == "__main__":
    try:
        payload = json.loads(sys.stdin.buffer.read(_LIMIT + 1))
        output = display(payload) if isinstance(payload, dict) else {}
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
        http.client.HTTPException,
    ):
        output = {}
    print(json.dumps(output))
