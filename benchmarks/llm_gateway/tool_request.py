"""Time veil_request on a synthetic Claude Code follow-up request after a tool call.

`--shape claude-code` adds the `caller`, `tool_addition` and `tool_removal` blocks.
`--shape plain` leaves them out so releases that reject them can process the same text.
"""

import argparse
from json import dumps
from math import ceil
from statistics import median
from time import perf_counter

from veilkit import Policy
from veilkit.llm import ConversationVeil, veil_request

_EMAIL = "gateway.benchmark@example.test"
_PHONE = "010-0000-0000"
_SCHEMA = {
    "type": "object",
    "properties": {
        "file_path": {"type": "string", "description": "Absolute path."},
        "content": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1},
    },
    "required": ["file_path"],
}


def tool(index):
    return {
        "name": f"Tool{index:02d}",
        "description": "Reads or writes a local file. " * 40,
        "input_schema": _SCHEMA,
    }


def request(shape):
    call = {
        "type": "tool_use",
        "id": "toolu_benchmark",
        "name": "Write",
        "input": {"file_path": "C:/work/contact.txt", "content": f"{_PHONE}\n{_EMAIL}\n"},
    }
    messages = [
        {"role": "user", "content": [{"type": "text", "text": f"Save {_PHONE}, {_EMAIL}."}]},
        {"role": "assistant", "content": [call]},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "toolu_benchmark", "content": "File created."}],
        },
    ]
    if shape == "claude-code":
        call["caller"] = {"type": "direct"}
        added = [{"type": "tool_addition", "tool": {"type": "tool_definition", "definition": tool(i)}} for i in range(20, 23)]
        removed = [
            {"type": "tool_removal", "tool": {"type": "tool_reference", "name": f"Tool{i:02d}"}} for i in range(20, 23)
        ]
        messages.insert(1, {"role": "system", "content": [{"type": "text", "text": "Tools changed."}, *added]})
        messages.append({"role": "system", "content": [{"type": "text", "text": "Tools changed."}, *removed]})
    return {
        "model": "benchmark",
        "max_tokens": 1024,
        "system": [
            {
                "type": "text",
                "text": "You are a coding assistant. Follow the repository rules. " * 300,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "tools": [tool(i) for i in range(15)],
        "messages": messages,
    }


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--shape", choices=("claude-code", "plain"), required=True)
    args = parser.parse_args()
    payload = request(args.shape)
    samples = []
    for index in range(65):
        with ConversationVeil(policy=Policy.kr()) as conversation:
            start = perf_counter()
            veiled = veil_request(payload, "anthropic", conversation)
            elapsed = 1000 * (perf_counter() - start)
        text = dumps(veiled)
        if _EMAIL in text or _PHONE in text:
            raise RuntimeError("An original value reached the veiled request")
        if index >= 5:
            samples.append(elapsed)

    samples.sort()
    p95 = samples[ceil(0.95 * len(samples)) - 1]
    size = len(dumps(payload).encode())
    print(f"{args.shape}, {size} bytes, {len(samples)} runs, median={median(samples):.2f} ms, p95={p95:.2f} ms")


if __name__ == "__main__":
    run()
