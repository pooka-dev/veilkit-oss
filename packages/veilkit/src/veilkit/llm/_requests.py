"""Transform text and tool values in supported model request bodies."""

from __future__ import annotations

import json
import math
from typing import Any, Literal

from ._conversation import ConversationVeil

Provider = Literal["anthropic", "openai-responses", "openai-chat"]
_FIELDS = {
    "anthropic": "messages",
    "openai-chat": "messages",
    "openai-responses": "input",
}
_SAFE_TYPES = frozenset(
    {
        "text",
        "input_text",
        "output_text",
        "tool_use",
        "tool_result",
        "message",
        "item_reference",
        "function",
        "function_call",
        "function_call_output",
        "custom",
        "custom_tool_call",
        "custom_tool_call_output",
        "namespace",
        "refusal",
        "auto",
        "any",
        "tool",
        "none",
        "required",
        "json_schema",
        "json_object",
        "reasoning",
        "summary_text",
        "reasoning_text",
        "thinking",
        "redacted_thinking",
        "clear_thinking_20251015",
        "clear_tool_uses_20250919",
        "thinking_turns",
        "tool_uses",
        "input_tokens",
    }
)
_CONTROL_KEYS = frozenset(
    {
        "model",
        "role",
        "type",
        "name",
        "id",
        "tool_use_id",
        "tool_call_id",
        "call_id",
        "previous_response_id",
    }
)
_ATTACHMENT_KEYS = frozenset(
    {
        "image_url",
        "file_id",
        "file_url",
        "file_data",
        "input_audio",
        "audio",
        "attachments",
    }
)
_UPSTREAM_FIELDS = {
    "encrypted_content": "reasoning",
    "data": "redacted_thinking",
}
_TOOL_TEXT_TYPES = {"tool_result", "function_call_output", "custom_tool_call_output"}
_TOOL_TEXT_FIELDS = {"content", "output", "text", "input"}
_OPTIONS = {
    "cache_control": ("ephemeral",),
    "thinking": ("adaptive", "enabled", "disabled"),
    "format": ("json_schema", "json_object", "text", "grammar"),
}


class UnsafePayloadError(ValueError):
    """The request uses unsupported data or would change a protocol identifier."""


def _fail() -> UnsafePayloadError:
    return UnsafePayloadError("The model request contains unsupported or unsafe data.")


# Claude Code changes its deferred tools with these blocks; nested types are valid only here.
_TOOL_CHANGES = {
    "tool_addition": ("tool_definition", "definition"),
    "tool_removal": ("tool_reference", "name"),
}


def _tool_change(value: dict, conversation: ConversationVeil, level: int) -> dict:
    kind = value["type"]
    nested, field = _TOOL_CHANGES[kind]
    tool = value.get("tool")
    if (
        not value.keys() <= {"type", "tool", "cache_control"}
        or not isinstance(tool, dict)
        or tool.keys() != {"type", field}
        or tool["type"] != nested
        or not isinstance(value.get("cache_control", {}), dict)
    ):
        raise _fail()
    if field == "name":
        if not isinstance(tool[field], str) or conversation.veil(tool[field]) != tool[field]:
            raise _fail()
        changed = tool[field]
    else:
        if not isinstance(tool[field], dict):
            raise _fail()
        # Checked like an entry of the request's top-level tools list.
        changed = _transform(tool[field], conversation, protocol=True, level=level + 2)
    result = {"type": kind, "tool": {"type": nested, field: changed}}
    if "cache_control" in value:
        result |= _transform(
            {"cache_control": value["cache_control"]},
            conversation,
            protocol=True,
            level=level,
        )
    return result


def _signed_thinking(value: dict) -> str:
    thinking, signature = value.get("thinking"), value.get("signature")
    if not isinstance(thinking, str) or not isinstance(signature, str) or not signature:
        raise _fail()
    return json.dumps([thinking, signature], ensure_ascii=False)


def remember_response(value: Any, conversation: ConversationVeil) -> None:
    """Allow opaque reasoning fields only when the upstream issued them in this room."""
    if isinstance(value, list):
        for item in value:
            remember_response(item, conversation)
    if isinstance(value, dict):
        kind = value.get("type")
        if kind == "thinking" and value.get("signature"):
            conversation._received(kind, "signed", _signed_thinking(value))
        for key, item in value.items():
            if (
                key in _UPSTREAM_FIELDS
                and kind == _UPSTREAM_FIELDS[key]
                and isinstance(item, str)
            ):
                conversation._received(kind, key, item)
            elif isinstance(item, (dict, list)):
                remember_response(item, conversation)


def _transform(
    value: Any,
    conversation: ConversationVeil,
    *,
    protocol: bool,
    tool_text: bool = False,
    level: int = 0,
) -> Any:
    if level > 48:
        raise _fail()
    if isinstance(value, str):
        return conversation.veil(value)
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float):
        if type(value) is float and not math.isfinite(value):
            raise _fail()
        # Tool arguments can carry unquoted financial or numeric identifiers.
        if not protocol:
            raw = str(value)
            if conversation.veil(raw) != raw:
                raise _fail()
        return value
    if isinstance(value, list):
        return [
            _transform(
                item,
                conversation,
                protocol=protocol,
                tool_text=tool_text,
                level=level + 1,
            )
            for item in value
        ]
    if not isinstance(value, dict):
        raise _fail()

    if protocol:
        kind = value.get("type")
        if isinstance(kind, str) and kind in _TOOL_CHANGES:
            return _tool_change(value, conversation, level)
        # Schemas use type names as constraints and are validated in a separate branch.
        if (
            kind is not None and (not isinstance(kind, str) or kind not in _SAFE_TYPES)
        ) or _ATTACHMENT_KEYS & value.keys():
            raise _fail()
        if kind == "thinking":
            if set(value) != {
                "type",
                "thinking",
                "signature",
            } or not conversation._may_echo(kind, "signed", _signed_thinking(value)):
                raise _fail()
            if conversation.veil(value["thinking"]) != value["thinking"]:
                raise _fail()
            return value.copy()
        tool_text |= kind in _TOOL_TEXT_TYPES or value.get("role") in (
            "tool",
            "function",
        )

    transformed = {}
    for key, field in value.items():
        if not isinstance(key, str) or conversation.veil(key) != key:
            raise _fail()
        if protocol and key in _CONTROL_KEYS and isinstance(field, str):
            if conversation.veil(field) != field:
                raise _fail()
            transformed[key] = field
        elif protocol and key in _UPSTREAM_FIELDS and key != "data":
            if field is not None and (
                kind != _UPSTREAM_FIELDS[key]
                or not isinstance(field, str)
                or not conversation._may_echo(kind, key, field)
            ):
                raise _fail()
            transformed[key] = field
        elif protocol and key == "data" and kind == "redacted_thinking":
            if not isinstance(field, str) or not conversation._may_echo(
                kind, key, field
            ):
                raise _fail()
            transformed[key] = field
        elif protocol and key == "caller":
            # Only client-side tool calls; programmatic callers depend on server tools.
            if kind != "tool_use" or field != {"type": "direct"}:
                raise _fail()
            transformed[key] = {"type": "direct"}
        elif protocol and key in _OPTIONS and isinstance(field, dict):
            if field.get("type") not in _OPTIONS[key]:
                raise _fail()
            transformed[key] = _transform(
                field, conversation, protocol=False, level=level + 1
            )
        elif (
            protocol
            and key == "content"
            and not isinstance(field, (str, list, type(None)))
        ):
            raise _fail()
        elif (
            protocol
            and isinstance(field, str)
            and (
                key == "arguments"
                or (tool_text and key in _TOOL_TEXT_FIELDS)
                or (kind == "custom_tool_call" and key == "input")
            )
        ):
            try:
                arguments = json.loads(field)
            except RecursionError as error:
                raise _fail() from error
            except ValueError as error:
                if key == "arguments":
                    raise _fail() from error
                transformed[key] = conversation.veil(field)
            else:
                converted = _transform(
                    arguments, conversation, protocol=False, level=level + 1
                )
                transformed[key] = json.dumps(
                    converted, ensure_ascii=False, separators=(",", ":")
                )
        elif (
            protocol
            and key in {"input", "metadata", "input_schema", "parameters", "schema"}
            and isinstance(field, dict)
        ):
            transformed[key] = _transform(
                field, conversation, protocol=False, level=level + 1
            )
        else:
            transformed[key] = _transform(
                field,
                conversation,
                protocol=protocol,
                tool_text=tool_text,
                level=level + 1,
            )
    return transformed


def veil_request(
    payload: dict,
    provider: Provider,
    conversation: ConversationVeil,
) -> dict:
    """Return a transformed request for Anthropic Messages or an OpenAI text endpoint."""
    if provider not in _FIELDS or not isinstance(payload, dict):
        raise _fail()
    field = _FIELDS[provider]
    accepted = (str, list) if provider == "openai-responses" else (list,)
    if not isinstance(payload.get(field), accepted):
        raise _fail()
    with conversation._lock:
        conversation._require_open()
        entered = len(conversation._originals)
        try:
            transformed = _transform(payload, conversation, protocol=True)
            if len(conversation._originals) != entered:
                # Later fields may identify a value that also appeared without a label.
                transformed = _transform(transformed, conversation, protocol=True)
            return transformed
        except Exception:
            conversation._discard_added(entered)
            raise
