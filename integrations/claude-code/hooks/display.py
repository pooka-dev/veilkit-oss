"""Restore an individual Claude Code display chunk using the loopback gateway."""

import http.client
import json
import os
import sys
from contextlib import closing

_LIMIT = 4 * 1024 * 1024


def display(payload: dict) -> dict:
    delta = payload.get("delta")
    token = os.environ.get("VEILKIT_DISPLAY_TOKEN")
    if not isinstance(delta, str) or not delta or not token:
        return {}
    port = int(os.environ.get("VEILKIT_GATEWAY_PORT", "8765"))
    with closing(
        http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    ) as connection:
        connection.request(
            "POST",
            "/veilkit/display",
            json.dumps({"text": delta}),
            {"Content-Type": "application/json", "X-VeilKit-Display-Token": token},
        )
        with connection.getresponse() as response:
            if response.status != 200:
                return {}
            raw = response.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        return {}
    text = json.loads(raw).get("text")
    if not isinstance(text, str) or text == delta:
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
