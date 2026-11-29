"""Text edits shared by masks, restorers, and format parsers."""

from collections.abc import Callable

TextEdit = tuple[int, int, str]
EditText = Callable[[str, bool], list[TextEdit]]


def apply_edits(text: str, edits: list[TextEdit]) -> str:
    parts: list[str] = []
    end = 0
    for start, stop, replacement in edits:
        parts.extend((text[end:start], replacement))
        end = stop
    parts.append(text[end:])
    return "".join(parts)
