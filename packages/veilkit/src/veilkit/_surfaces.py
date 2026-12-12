"""Structured inventory of covered, stripped, omitted, and unsupported surfaces."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SurfaceReport:
    """Report which document surfaces were covered, stripped, omitted, or unsupported."""

    covered: tuple[str, ...] = ()
    stripped: tuple[str, ...] = ()
    omitted: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()

    @property
    def has_unsupported(self) -> bool:
        """Return True when the document contained any unsupported surface."""
        return bool(self.unsupported)


def _normalize_surface_items(items: list[str] | set[str] | tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))
