"""Restore local response text and streamed tool arguments without touching request headers."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

from ._conversation import ConversationVeil, StreamUnveiler

Mode = Literal["display", "full", "none"]
Path = tuple[int | str, ...]
_OPAQUE = frozenset({"encrypted_content", "encrypted_index"})


def restore_response(value: Any, room: ConversationVeil, mode: Mode) -> Any:
    def visit(
        value: Any, enabled: bool, *, escaped: bool = False, tool_data: bool = False
    ) -> Any:
        if isinstance(value, str):
            return room._restore(value, escaped=escaped) if enabled else value
        if isinstance(value, list):
            return [
                visit(item, enabled, escaped=escaped, tool_data=tool_data)
                for item in value
            ]
        if isinstance(value, dict):
            if not tool_data and value.get("type") in (
                "thinking",
                "thinking_delta",
                "signature_delta",
                "redacted_thinking",
            ):
                return value
            tool = not tool_data and value.get("type") == "tool_use"
            return {
                key: visit(
                    item,
                    (enabled or (tool and key == "input" and mode == "display"))
                    and (tool_data or key not in _OPAQUE),
                    escaped=not tool_data and key in {"arguments", "partial_json"},
                    tool_data=tool_data or (tool and key == "input"),
                )
                for key, item in value.items()
            }
        return value

    return value if mode == "none" else visit(value, mode == "full")


def _fields(event: dict, mode: Mode):
    kind = event.get("type")
    if kind == "content_block_delta" and isinstance(event.get("delta"), dict):
        delta = event["delta"]
        index = event.get("index")
        if delta.get("type") == "text_delta" and mode == "full":
            yield ("anthropic.text", index), ("delta", "text"), False
        if delta.get("type") == "input_json_delta":
            yield ("anthropic.tool", index), ("delta", "partial_json"), True
    if mode != "full":
        return
    if kind in {
        "response.output_text.delta",
        "response.refusal.delta",
        "response.function_call_arguments.delta",
        "response.custom_tool_call_input.delta",
    }:
        channel = (kind, event.get("output_index"), event.get("content_index"))
        yield channel, ("delta",), kind == "response.function_call_arguments.delta"
    for index, choice in enumerate(event.get("choices", [])):
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        choice_index = choice.get("index", index)
        if isinstance(delta.get("content"), str):
            yield (
                ("chat.text", choice_index),
                ("choices", index, "delta", "content"),
                False,
            )
        if isinstance(delta.get("refusal"), str):
            yield (
                ("chat.refusal", choice_index),
                ("choices", index, "delta", "refusal"),
                False,
            )
        for tool_index, tool in enumerate(delta.get("tool_calls", [])):
            function = tool.get("function")
            if isinstance(function, dict) and isinstance(
                function.get("arguments"), str
            ):
                path = (
                    "choices",
                    index,
                    "delta",
                    "tool_calls",
                    tool_index,
                    "function",
                    "arguments",
                )
                yield (
                    ("chat.tool", choice_index, tool.get("index", tool_index)),
                    path,
                    True,
                )
        function = delta.get("function_call")
        if isinstance(function, dict) and isinstance(function.get("arguments"), str):
            yield (
                ("chat.legacy_tool", choice_index),
                ("choices", index, "delta", "function_call", "arguments"),
                True,
            )


def _parent(value: dict, path: Path):
    for step in path[:-1]:
        value = value[step]
    return value, path[-1]


class ResponseStream:
    def __init__(self, room: ConversationVeil, mode: Mode) -> None:
        self._room = room
        self._mode = mode
        self._channels: dict[tuple, StreamUnveiler] = {}
        self._last: dict[tuple, tuple[str, dict, Path]] = {}

    def transform(self, name: str, event: dict) -> dict:
        if self._mode == "none":
            return event
        result = restore_response(event, self._room, self._mode)
        for channel, path, escaped in _fields(event, self._mode):
            source, key = _parent(event, path)
            target, _ = _parent(result, path)
            if not isinstance(source.get(key), str):
                raise TypeError("Invalid delta.")
            if channel not in self._channels:
                if len(self._channels) >= 256:
                    raise ValueError("Too many response channels.")
                self._channels[channel] = StreamUnveiler(self._room, _escaped=escaped)
            target[key] = self._channels[channel].feed(source[key])
            if self._channels[channel]._pending:
                self._last[channel] = (name, result, path)
            else:
                self._last.pop(channel, None)
        return result

    def flush(self, event: dict | None = None):
        kind = event.get("type") if event is not None else None
        for channel in tuple(self._channels):
            if kind == "content_block_stop" and (
                not channel[0].startswith("anthropic.")
                or channel[1] != event.get("index")
            ):
                continue
            suffix = self._channels.pop(channel).feed("", final=True)
            last_event = self._last.pop(channel, None)
            if suffix and last_event is not None:
                name, last, path = last_event
                result = deepcopy(last)
                for _, other_path, _ in _fields(result, self._mode):
                    target, key = _parent(result, other_path)
                    target[key] = suffix if other_path == path else ""
                yield name, result
