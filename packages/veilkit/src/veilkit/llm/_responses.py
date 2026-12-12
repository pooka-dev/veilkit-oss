"""Restore local response text and tool-call inputs without touching request headers."""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from typing import Any, Literal

from ._conversation import ConversationVeil, StreamUnveiler

Mode = Literal["display", "tools", "full", "none"]
Path = tuple[int | str, ...]
_OPAQUE = frozenset({"encrypted_content", "encrypted_index"})
_THINKING = frozenset(
    {"thinking", "thinking_delta", "signature_delta", "redacted_thinking"}
)
_CALLS = frozenset({"function_call", "response.function_call_arguments.done"})
_CUSTOM_CALLS = frozenset(
    {"custom_tool_call", "response.custom_tool_call_input.done"}
)
_DELTAS = {
    "response.output_text.delta": "text",
    "response.refusal.delta": "text",
    "response.function_call_arguments.delta": "json",
    "response.custom_tool_call_input.delta": "raw",
}
_JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_NUMBER_RUN = re.compile(r"[0-9+\-.eE]*")
_STRING_STOP = re.compile(r'["\\]')
_VALUE_STOP = re.compile(r'["\-0-9]')
# Python refuses longer integer literals, so no synthetic number is longer.
_MAX_NUMBER = 4400


class _JsonNumbers:
    """Restore synthetic numbers among streamed JSON values.

    Characters inside strings and all characters other than a number lexeme
    pass through unchanged. A number at the end of a chunk is held until a
    delimiter or the final chunk shows that it is complete.
    """

    def __init__(self, room: ConversationVeil) -> None:
        self._room = room
        self._in_string = False
        self._escape = False
        self._number = ""
        self._skipping = False

    @property
    def _pending(self) -> str:
        return self._number

    def _lexeme(self, lexeme: str) -> str:
        if _JSON_NUMBER.fullmatch(lexeme) is None:
            return lexeme
        try:
            value: int | float = (
                float(lexeme) if any(char in lexeme for char in ".eE") else int(lexeme)
            )
        except ValueError:
            return lexeme
        if isinstance(value, float) and not math.isfinite(value):
            return lexeme
        original = self._room._restore_number(value)
        return lexeme if original is None else json.dumps(original)

    def _hold(self, lexeme: str, parts: list[str]) -> None:
        if len(lexeme) > _MAX_NUMBER:
            parts.append(lexeme)
            self._number = ""
            self._skipping = True
        else:
            self._number = lexeme

    def feed(self, delta: str, *, final: bool = False) -> str:
        parts: list[str] = []
        index, size = 0, len(delta)
        if self._number or self._skipping:
            run = _NUMBER_RUN.match(delta)
            assert run is not None
            index = run.end()
            complete = index < size or final
            if self._skipping:
                parts.append(run[0])
                self._skipping = not complete
            elif complete:
                parts.append(self._lexeme(self._number + run[0]))
                self._number = ""
            else:
                self._hold(self._number + run[0], parts)
        while index < size:
            if self._in_string:
                if self._escape:
                    self._escape = False
                    parts.append(delta[index])
                    index += 1
                    continue
                stop = _STRING_STOP.search(delta, index)
                if stop is None:
                    parts.append(delta[index:])
                    break
                parts.append(delta[index : stop.end()])
                if stop[0] == '"':
                    self._in_string = False
                else:
                    self._escape = True
                index = stop.end()
                continue
            stop = _VALUE_STOP.search(delta, index)
            if stop is None:
                parts.append(delta[index:])
                break
            parts.append(delta[index : stop.start()])
            if stop[0] == '"':
                self._in_string = True
                parts.append('"')
                index = stop.end()
                continue
            run = _NUMBER_RUN.match(delta, stop.start())
            assert run is not None
            index = run.end()
            if index < size or final:
                parts.append(self._lexeme(run[0]))
            else:
                self._hold(run[0], parts)
        return "".join(parts)


class _ToolInput:
    """Restore synthetic numbers, then tokens, in streamed JSON tool input."""

    def __init__(self, room: ConversationVeil) -> None:
        self._numbers = _JsonNumbers(room)
        self._text = StreamUnveiler(room, _escaped=True)

    @property
    def _pending(self) -> str:
        return self._text._pending + self._numbers._pending

    def feed(self, delta: str, *, final: bool = False) -> str:
        return self._text.feed(self._numbers.feed(delta, final=final), final=final)


def _restore_input(value: Any, room: ConversationVeil) -> Any:
    if isinstance(value, str):
        return room._restore(value)
    if type(value) in (int, float):
        original = room._restore_number(value)
        return value if original is None else original
    if isinstance(value, list):
        return [_restore_input(item, room) for item in value]
    if isinstance(value, dict):
        return {key: _restore_input(item, room) for key, item in value.items()}
    return value


def _restore_arguments(text: str, room: ConversationVeil) -> str:
    return room._restore(_JsonNumbers(room).feed(text, final=True), escaped=True)


def restore_response(value: Any, room: ConversationVeil, mode: Mode) -> Any:
    """Restore a parsed response for the local client.

    ``display`` and ``tools`` restore tool-call inputs, ``full`` also restores
    text, and ``none`` returns the response unchanged. Synthetic numbers are
    restored only as JSON numbers inside tool-call inputs.
    """
    if mode == "none":
        return value
    full = mode == "full"

    def visit(value: Any, *, escaped: bool = False, parent: str | None = None) -> Any:
        if isinstance(value, str):
            return room._restore(value, escaped=escaped) if full else value
        if isinstance(value, list):
            return [visit(item, escaped=escaped, parent=parent) for item in value]
        if not isinstance(value, dict):
            return value
        kind = value.get("type")
        if kind in _THINKING:
            return value
        result = {}
        for key, item in value.items():
            if kind == "tool_use" and key == "input":
                result[key] = _restore_input(item, room)
            elif (
                key == "arguments"
                and isinstance(item, str)
                and (kind in _CALLS or parent in ("function", "function_call"))
            ):
                result[key] = _restore_arguments(item, room)
            elif key == "input" and isinstance(item, str) and kind in _CUSTOM_CALLS:
                result[key] = room._restore(item)
            elif key in _OPAQUE:
                result[key] = item
            else:
                result[key] = visit(
                    item, escaped=key in ("arguments", "partial_json"), parent=key
                )
        return result

    return visit(value)


def _fields(event: dict, mode: Mode):
    full = mode == "full"
    kind = event.get("type")
    if kind == "content_block_delta" and isinstance(event.get("delta"), dict):
        delta = event["delta"]
        index = event.get("index")
        if delta.get("type") == "text_delta" and full:
            yield ("anthropic.text", index), ("delta", "text"), "text"
        if delta.get("type") == "input_json_delta":
            yield ("anthropic.tool", index), ("delta", "partial_json"), "json"
    stream = _DELTAS.get(kind) if isinstance(kind, str) else None
    if stream is not None and (full or stream != "text"):
        channel = (kind, event.get("output_index"), event.get("content_index"))
        yield channel, ("delta",), stream
    choices = event.get("choices")
    for index, choice in enumerate(choices if isinstance(choices, list) else ()):
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if not isinstance(delta, dict):
            continue
        choice_index = choice.get("index", index)
        if full and isinstance(delta.get("content"), str):
            yield (
                ("chat.text", choice_index),
                ("choices", index, "delta", "content"),
                "text",
            )
        if full and isinstance(delta.get("refusal"), str):
            yield (
                ("chat.refusal", choice_index),
                ("choices", index, "delta", "refusal"),
                "text",
            )
        tools = delta.get("tool_calls")
        for tool_index, tool in enumerate(tools if isinstance(tools, list) else ()):
            function = tool.get("function") if isinstance(tool, dict) else None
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
                    "json",
                )
        function = delta.get("function_call")
        if isinstance(function, dict) and isinstance(function.get("arguments"), str):
            yield (
                ("chat.legacy_tool", choice_index),
                ("choices", index, "delta", "function_call", "arguments"),
                "json",
            )


def _parent(value: dict, path: Path):
    for step in path[:-1]:
        value = value[step]
    return value, path[-1]


class ResponseStream:
    def __init__(self, room: ConversationVeil, mode: Mode) -> None:
        self._room = room
        self._mode = mode
        self._channels: dict[tuple, StreamUnveiler | _ToolInput] = {}
        self._last: dict[tuple, tuple[str, dict, Path]] = {}

    def transform(self, name: str, event: dict) -> dict:
        if self._mode == "none":
            return event
        result = restore_response(event, self._room, self._mode)
        for channel, path, stream in _fields(event, self._mode):
            source, key = _parent(event, path)
            target, _ = _parent(result, path)
            if not isinstance(source.get(key), str):
                raise TypeError("Invalid delta.")
            if channel not in self._channels:
                if len(self._channels) >= 256:
                    raise ValueError("Too many response channels.")
                self._channels[channel] = (
                    _ToolInput(self._room)
                    if stream == "json"
                    else StreamUnveiler(self._room)
                )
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
