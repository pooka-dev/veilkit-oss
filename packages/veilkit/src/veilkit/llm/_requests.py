"""Transform text and tool values in supported model request bodies."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from typing import Any, Literal

from ..ocr import Recognizer
from . import _attachments
from ._conversation import ConversationVeil

Provider = Literal["anthropic", "openai-responses", "openai-chat"]
Attachments = Literal["omit", "reject", "mask"]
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
        "server_tool_use",
        "web_search_tool_result",
        "web_search_result",
        "web_search_tool_result_error",
        "web_search_result_location",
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
    "encrypted_content": frozenset({"reasoning", "web_search_result"}),
    "encrypted_index": frozenset({"web_search_result_location"}),
    "data": frozenset({"redacted_thinking"}),
}
_TOOL_TEXT_TYPES = {"tool_result", "function_call_output", "custom_tool_call_output"}
_TOOL_TEXT_FIELDS = {"content", "output", "text", "input"}
_OPTIONS = {
    "cache_control": ("ephemeral",),
    "thinking": ("adaptive", "enabled", "disabled"),
    "format": ("json_schema", "json_object", "text", "grammar"),
}
# Fields that carry text or tool data; a bare number there is not protocol data.
_VALUE_TYPES = {
    "text": (str, dict, type(None)),
    "input": (str, list, dict, type(None)),
    "arguments": (str, dict, type(None)),
}
_DATA_FIELDS = frozenset(
    {"input", "metadata", "input_schema", "parameters", "schema", "arguments"}
)
# Numeric request settings stay unchecked: a random seed can pass Luhn.
_SETTINGS = frozenset(
    {
        "max_tokens",
        "max_output_tokens",
        "max_completion_tokens",
        "max_tool_calls",
        "temperature",
        "top_p",
        "top_k",
        "top_logprobs",
        "seed",
        "n",
        "frequency_penalty",
        "presence_penalty",
    }
)
_CALLERS = frozenset({"tool_use", "server_tool_use", "web_search_tool_result"})
_WEB_SEARCH = re.compile(r"web_search_[0-9]{8}")
_WEB_SEARCH_KEYS = frozenset(
    {
        "type",
        "name",
        "max_uses",
        "allowed_domains",
        "blocked_domains",
        "user_location",
        "cache_control",
    }
)


class UnsafePayloadError(ValueError):
    """The request uses unsupported data or would change a protocol identifier."""


def _fail() -> UnsafePayloadError:
    return UnsafePayloadError("The model request contains unsupported or unsafe data.")


# Claude Code changes its deferred tools with these blocks; nested types are valid only here.
_TOOL_CHANGES = {
    "tool_addition": ("tool_definition", "definition"),
    "tool_removal": ("tool_reference", "name"),
}


def _signed_thinking(value: dict) -> str:
    thinking, signature = value.get("thinking"), value.get("signature")
    if not isinstance(thinking, str) or not isinstance(signature, str) or not signature:
        raise _fail()
    return json.dumps([thinking, signature], ensure_ascii=False)


def remember_response(value: Any, conversation: ConversationVeil) -> None:
    """Allow opaque upstream fields only when the upstream issued them in this room."""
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
                and kind in _UPSTREAM_FIELDS[key]
                and isinstance(item, str)
            ):
                conversation._received(kind, key, item)
            elif isinstance(item, (dict, list)):
                remember_response(item, conversation)


@dataclass(frozen=True, slots=True, eq=False)
class _Pending:
    """An attachment masked after every text field of the request is veiled."""

    block: dict
    media_type: str
    data: bytes
    cache_control: dict


class _Request:
    def __init__(
        self,
        room: ConversationVeil,
        attachments: Attachments,
        recognizer: Recognizer | None,
        notice: str,
    ) -> None:
        self.room = room
        self.attachments = attachments
        self.recognizer = recognizer
        self.notice = notice
        self.pending = False

    def _cache_control(self, value: dict, result: dict, level: int) -> dict:
        if "cache_control" in value:
            result |= self.transform(
                {"cache_control": value["cache_control"]}, protocol=True, level=level
            )
        return result

    def _tool_change(self, value: dict, level: int) -> dict:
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
            changed = tool[field]
            if not isinstance(changed, str) or self.room.veil(changed) != changed:
                raise _fail()
        else:
            if not isinstance(tool[field], dict):
                raise _fail()
            # Checked like an entry of the request's top-level tools list.
            changed = self.transform(tool[field], protocol=True, level=level + 2)
        return self._cache_control(
            value, {"type": kind, "tool": {"type": nested, field: changed}}, level
        )

    def _tool_reference(self, value: dict, level: int) -> dict:
        # Tool search results name a deferred tool for the upstream to load.
        name = value.get("tool_name")
        if (
            not value.keys() <= {"type", "tool_name", "cache_control"}
            or not isinstance(name, str)
            or self.room.veil(name) != name
        ):
            raise _fail()
        return self._cache_control(
            value, {"type": "tool_reference", "tool_name": name}, level
        )

    def _web_search(self, value: dict, level: int) -> dict:
        uses = value.get("max_uses", 1)
        if (
            not value.keys() <= _WEB_SEARCH_KEYS
            or value.get("name") != "web_search"
            or type(uses) is not int
            or uses < 1
        ):
            raise _fail()
        result = {}
        for key, field in value.items():
            if key in ("allowed_domains", "blocked_domains"):
                if field is not None and (
                    not isinstance(field, list)
                    or any(
                        not isinstance(domain, str) or self.room.veil(domain) != domain
                        for domain in field
                    )
                ):
                    raise _fail()
                result[key] = field if field is None else list(field)
            elif key == "user_location":
                if not isinstance(field, (dict, type(None))):
                    raise _fail()
                result[key] = self.transform(field, protocol=False, level=level + 1)
            elif key == "cache_control":
                self._cache_control(value, result, level)
            elif key == "max_uses":
                result[key] = self.transform(field, protocol=True, level=level + 1)
            else:
                result[key] = field
        return result

    def _text_document(self, value: dict, level: int) -> dict | None:
        source = value.get("source")
        citations = value.get("citations")
        if not (
            value.keys()
            <= {"type", "source", "title", "context", "citations", "cache_control"}
            and isinstance(source, dict)
            and source.keys() == {"type", "media_type", "data"}
            and source["type"] == "text"
            and source["media_type"] == "text/plain"
            and isinstance(source["data"], str)
            and isinstance(value.get("title"), (str, type(None)))
            and isinstance(value.get("context"), (str, type(None)))
            and (
                citations is None
                or (
                    isinstance(citations, dict)
                    and citations.keys() == {"enabled"}
                    and type(citations["enabled"]) is bool
                )
            )
        ):
            return None
        result = {
            "type": "document",
            "source": {
                "type": "text",
                "media_type": "text/plain",
                "data": self.room.veil(source["data"]),
            },
        }
        for key in ("title", "context"):
            if isinstance(value.get(key), str):
                result[key] = self.room.veil(value[key])
            elif key in value:
                result[key] = None
        if "citations" in value:
            result["citations"] = citations if citations is None else dict(citations)
        return self._cache_control(value, result, level)

    def _notice(self, label: str, cache_control: dict, reason: str = "") -> dict:
        return {"type": self.notice, "text": f"[VeilKit: {label} omitted{reason}]"} | (
            cache_control
        )

    def _attachment(self, value: dict, level: int) -> Any:
        kind = value["type"]
        if kind == "document" and (
            document := self._text_document(value, level)
        ) is not None:
            return document
        cache_control = self._cache_control(value, {}, level)
        if self.attachments == "mask" and (
            found := _attachments.source(value)
        ) is not None:
            # Register detected names now so the second pass can apply them.
            _attachments.rebuild(value, b"", self.room.veil)
            self.pending = True
            return _Pending(value, *found, cache_control)
        return self._notice(_attachments.LABELS[kind], cache_control)

    def resolve(self, value: Any) -> Any:
        if isinstance(value, _Pending):
            return self._masked(value)
        if isinstance(value, list):
            return [self.resolve(item) for item in value]
        if isinstance(value, dict):
            return {key: self.resolve(item) for key, item in value.items()}
        return value

    def _masked(self, pending: _Pending) -> dict:
        try:
            masked = _attachments.mask(
                self.room, self.recognizer, pending.media_type, pending.data
            )
        except Exception:
            # Leaving the attachment out cannot disclose it.
            return self._notice(
                _attachments.LABELS[pending.block["type"]],
                pending.cache_control,
                " because masking failed",
            )
        return _attachments.rebuild(pending.block, masked, self.room.veil) | (
            pending.cache_control
        )

    def transform(
        self,
        value: Any,
        *,
        protocol: bool,
        tool_text: bool = False,
        level: int = 0,
    ) -> Any:
        if level > 48:
            raise _fail()
        if isinstance(value, str):
            return self.room.veil(value)
        if value is None or type(value) is bool:
            return value
        if type(value) in (int, float):
            if type(value) is float and not math.isfinite(value):
                raise _fail()
            # A number can carry an unquoted card or account number.
            raw = str(value)
            if self.room.veil(raw) != raw:
                raise _fail()
            return value
        if isinstance(value, list):
            return [
                self.transform(
                    item, protocol=protocol, tool_text=tool_text, level=level + 1
                )
                for item in value
            ]
        if not isinstance(value, dict):
            if isinstance(value, _Pending):
                # The second pass veils cache control with what later fields taught.
                return replace(
                    value,
                    cache_control=self.transform(
                        value.cache_control, protocol=True, level=level
                    ),
                )
            raise _fail()

        if protocol:
            kind = value.get("type")
            if isinstance(kind, str):
                if kind in _TOOL_CHANGES:
                    return self._tool_change(value, level)
                if kind == "tool_reference" and tool_text:
                    return self._tool_reference(value, level)
                if kind.startswith("web_search_") and _WEB_SEARCH.fullmatch(kind):
                    return self._web_search(value, level)
                if kind in _attachments.LABELS and self.attachments != "reject":
                    return self._attachment(value, level)
            # Schemas use type names as constraints and are validated in a separate branch.
            if (
                kind is not None
                and (not isinstance(kind, str) or kind not in _SAFE_TYPES)
            ) or _ATTACHMENT_KEYS & value.keys():
                raise _fail()
            if kind == "thinking":
                if set(value) != {
                    "type",
                    "thinking",
                    "signature",
                } or not self.room._may_echo(kind, "signed", _signed_thinking(value)):
                    raise _fail()
                if self.room.veil(value["thinking"]) != value["thinking"]:
                    raise _fail()
                return value.copy()
            tool_text |= kind in _TOOL_TEXT_TYPES or value.get("role") in (
                "tool",
                "function",
            )

        transformed = {}
        for key, field in value.items():
            if not isinstance(key, str) or self.room.veil(key) != key:
                raise _fail()
            if (
                protocol
                and level == 0
                and key in _SETTINGS
                and type(field) in (int, float)
            ):
                if not math.isfinite(field):
                    raise _fail()
                transformed[key] = field
            elif protocol and key in _CONTROL_KEYS and isinstance(field, str):
                if self.room.veil(field) != field:
                    raise _fail()
                transformed[key] = field
            elif (
                protocol
                and key in _UPSTREAM_FIELDS
                and (key != "data" or kind == "redacted_thinking")
            ):
                if (field is not None or key == "data") and (
                    kind not in _UPSTREAM_FIELDS[key]
                    or not isinstance(field, str)
                    or not self.room._may_echo(kind, key, field)
                ):
                    raise _fail()
                transformed[key] = field
            elif protocol and key == "caller":
                # Only direct calls; programmatic callers depend on code execution.
                if kind not in _CALLERS or field != {"type": "direct"}:
                    raise _fail()
                transformed[key] = {"type": "direct"}
            elif protocol and key in _OPTIONS and isinstance(field, dict):
                if field.get("type") not in _OPTIONS[key]:
                    raise _fail()
                transformed[key] = self.transform(
                    field, protocol=False, level=level + 1
                )
            elif protocol and (
                (key in _OPTIONS and not isinstance(field, (str, type(None))))
                or (key in _VALUE_TYPES and not isinstance(field, _VALUE_TYPES[key]))
                or (
                    key == "content"
                    and not isinstance(field, (str, list, type(None)))
                    # A web search error arrives as one object instead of a list.
                    and not (
                        kind == "web_search_tool_result" and isinstance(field, dict)
                    )
                )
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
                    transformed[key] = self.room.veil(field)
                else:
                    converted = self.transform(
                        arguments, protocol=False, level=level + 1
                    )
                    transformed[key] = json.dumps(
                        converted, ensure_ascii=False, separators=(",", ":")
                    )
            elif protocol and key in _DATA_FIELDS and isinstance(field, dict):
                transformed[key] = self.transform(
                    field, protocol=False, level=level + 1
                )
            else:
                transformed[key] = self.transform(
                    field, protocol=protocol, tool_text=tool_text, level=level + 1
                )
        return transformed


def veil_request(
    payload: dict,
    provider: Provider,
    conversation: ConversationVeil,
    *,
    attachments: Attachments = "omit",
    recognizer: Recognizer | None = None,
) -> dict:
    """Return a transformed request for Anthropic Messages or an OpenAI endpoint.

    Image, document, file, and audio blocks become a short notice by default.
    ``attachments="reject"`` refuses them instead. ``attachments="mask"`` covers
    values found by ``recognizer`` in inline PNG, JPEG, WebP, and PDF data and
    omits other attachments.
    """
    if attachments not in ("omit", "reject", "mask"):
        raise ValueError("Choose omit, reject, or mask for attachments.")
    if attachments == "mask" and recognizer is None:
        raise ValueError("Masking attachments needs an OCR recognizer.")
    if provider not in _FIELDS or not isinstance(payload, dict):
        raise _fail()
    field = _FIELDS[provider]
    accepted = (str, list) if provider == "openai-responses" else (list,)
    if not isinstance(payload.get(field), accepted):
        raise _fail()
    request = _Request(
        conversation,
        attachments,
        recognizer,
        "input_text" if provider == "openai-responses" else "text",
    )
    with conversation._lock:
        conversation._require_open()
        entered = len(conversation._originals)
        try:
            transformed = request.transform(payload, protocol=True)
            if len(conversation._originals) != entered:
                # Later fields may identify a value that also appeared without a label.
                transformed = request.transform(transformed, protocol=True)
            if request.pending:
                transformed = request.resolve(transformed)
            return transformed
        except Exception:
            conversation._discard_added(entered)
            raise
