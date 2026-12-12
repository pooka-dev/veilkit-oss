"""Type-preserving reversible transforms for numbers and dates.

Promoted from ``xlsx-dashboard`` into core so spreadsheets (Wave 3) and LLM
numeric tool arguments (Wave 5) share one collision-free bijection engine.
"""

from __future__ import annotations

import datetime as dt
import math
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

_rng = secrets.SystemRandom()
_MIN_EXCEL_DATE = dt.date(1900, 1, 2)
_MAX_EXCEL_DATE = dt.date(9999, 12, 31)


def _numeric_key(value: int | float) -> tuple[str, int | float]:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise TypeError("Expected an int or float (not bool)")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite float cannot be masked")
        # Normalize -0.0 to 0.0 for deterministic bijection keying.
        if value == 0.0:
            return ("float", 0.0)
        return ("float", value)
    return ("int", value)


def _sample_int(value: int, *, extra_digits: int = 0) -> int:
    negative = value < 0
    magnitude = abs(value)
    digits = len(str(magnitude)) + extra_digits
    if magnitude == 0 and extra_digits == 0:
        # Keep non-negative single digit (avoiding sign flip).
        return _rng.randint(0, 9)
    low = 1 if digits == 1 else 10 ** (digits - 1)
    high = 10**digits - 1
    fake = _rng.randint(low, high)
    return -fake if negative else fake


def _decimal_shape(value: float) -> tuple[int, int]:
    """Return (integer_digits, fractional_digits) for a finite float."""
    abs_val = abs(value)
    text = repr(abs_val)
    if "e" in text or "E" in text:
        dec = format(Decimal(text), "f")
        whole, _, frac = dec.partition(".")
        frac_clean = frac.rstrip("0")
        digits = len(whole.lstrip("0"))
        return digits, max(1, min(len(frac_clean) or 1, 10))
    whole, _, frac = text.partition(".")
    decimals = max(1, min(len(frac.rstrip("0")) or 1, 10))
    digits = len(whole.lstrip("0"))
    return digits, decimals


def _sample_float(value: float, *, extra_digits: int = 0) -> float:
    negative = value < 0
    abs_val = abs(value)
    text = repr(abs_val)
    if abs_val == 0.0:
        decimals = 1 + extra_digits
        scale = 10**decimals
        part = _rng.randint(1, scale - 1)
        while part % 10 == 0:
            part = _rng.randint(1, scale - 1)
        return round(part / scale, decimals)
    if ("e" in text or "E" in text) and (abs_val >= 1e15 or abs_val < 1e-6):
        if abs_val >= 1e300:
            factor = _rng.uniform(0.5, 0.999999)
        elif abs_val < 1e-300:
            # Avoid subnormal underflow to 0.0 or fixed points on tiny floats (e.g. 5e-324).
            factor = float(_rng.randint(2, 1000)) * (10.0**extra_digits)
        else:
            factor = _rng.uniform(0.5, 1.5)
        fake = abs_val * factor
        if fake == 0.0 or not math.isfinite(fake):
            fake = abs_val * 2.0
        return -fake if negative else fake
    digits, decimals = _decimal_shape(abs_val)
    if digits == 0:
        # Keep (0, 1) ratios strictly inside (0, 1) by widening decimal precision.
        decimals = min(decimals + extra_digits, 12)
    else:
        digits += extra_digits
    low_int = 0 if digits == 0 else (1 if digits == 1 else 10 ** (digits - 1))
    high_int = 0 if digits == 0 else (10**digits - 1)
    integer = _rng.randint(low_int, high_int) if high_int > 0 else 0
    scale = 10**decimals
    part = _rng.randint(1, scale - 1)
    while part % 10 == 0:
        part = _rng.randint(1, scale - 1)
    fake = round(integer + part / scale, decimals)
    if fake == 0.0:
        fake = round(1 / scale, decimals)
    return -fake if negative else fake


class NumericBijection:
    """Collision-free 1:1 shape-preserving numeric mapping for one keyset/session.

    Preserves exact Python type (``int`` vs ``float``), sign (positive values
    stay strictly positive so division denominators never turn into ``0``),
    digit count (widening only when a tiny domain is exhausted), and decimal
    precision.
    """

    def __init__(self) -> None:
        self._forward: dict[tuple[str, int | float], int | float] = {}
        self._reverse: dict[tuple[str, int | float], int | float] = {}

    def mask(self, value: int | float) -> int | float:
        key = _numeric_key(value)
        existing = self._forward.get(key)
        if existing is not None:
            return existing
        py_type = key[0]
        # Avoid fixed points (fake == original) when domain size allows, and guarantee
        # strict collision-free bijection across all masked values in this session.
        for extra_digits in range(0, 8):
            attempts = 64 if extra_digits == 0 else 128
            for _ in range(attempts):
                candidate: int | float = (
                    _sample_int(int(key[1]), extra_digits=extra_digits)
                    if py_type == "int"
                    else _sample_float(float(key[1]), extra_digits=extra_digits)
                )
                cand_key = _numeric_key(candidate)
                if cand_key in self._reverse:
                    continue
                if cand_key == key and attempts > 1:
                    continue
                self._forward[key] = candidate
                self._reverse[cand_key] = key[1]
                return candidate
        raise ValueError("Unable to allocate a unique type-preserving numeric mask")

    def restore(self, masked: int | float) -> int | float | None:
        key = _numeric_key(masked)
        return self._reverse.get(key)

    def register(self, original: int | float, masked: int | float) -> None:
        orig_key = _numeric_key(original)
        mask_key = _numeric_key(masked)
        if orig_key[0] != mask_key[0]:
            raise ValueError("Type mismatch in numeric bijection")
        if orig_key in self._forward and _numeric_key(self._forward[orig_key]) != mask_key:
            raise ValueError("Conflicting forward numeric mapping")
        if mask_key in self._reverse and _numeric_key(self._reverse[mask_key]) != orig_key:
            raise ValueError("Conflicting reverse numeric mapping")
        self._forward[orig_key] = masked
        self._reverse[mask_key] = original


@dataclass(frozen=True, slots=True)
class DateShiftConfig:
    """Secret reversible date/time shift parameters for one keyset."""

    days: int
    clock_seconds: int
    time_seconds: int

    def to_dict(self) -> dict[str, int]:
        return {
            "days": self.days,
            "clock_seconds": self.clock_seconds,
            "time_seconds": self.time_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DateShiftConfig":
        days = data.get("days")
        clock_seconds = data.get("clock_seconds")
        time_seconds = data.get("time_seconds")
        if (
            type(days) is not int
            or type(clock_seconds) is not int
            or type(time_seconds) is not int
            or not -3650 <= days <= 3650
            or days == 0
            or not 0 <= clock_seconds < 86400
            or not 0 <= time_seconds < 86400
        ):
            raise ValueError("Invalid date shift metadata in keyset")
        return cls(days=days, clock_seconds=clock_seconds, time_seconds=time_seconds)


class DateShifter:
    """Reversible secret-offset shifter for Excel dates, datetimes, and times."""

    def __init__(
        self,
        config: DateShiftConfig | None = None,
        *,
        min_date: dt.date = _MIN_EXCEL_DATE,
    ) -> None:
        if config is None:
            sign = -1 if _rng.randrange(2) else 1
            days = sign * _rng.randint(30, 365)
            clock_seconds = _rng.randint(60, 86339)
            time_seconds = _rng.randint(60, 86339)
            config = DateShiftConfig(
                days=days, clock_seconds=clock_seconds, time_seconds=time_seconds
            )
        self.config = config
        self.min_date = min_date

    def mask_date(
        self, value: dt.date, *, min_date: dt.date | None = None
    ) -> dt.date:
        floor_date = self.min_date if min_date is None else min_date
        delta = dt.timedelta(days=self.config.days)
        shifted: dt.date | None = None
        for candidate_delta in (delta, -delta):
            try:
                cand = value + candidate_delta
            except OverflowError:
                continue
            if floor_date <= cand <= _MAX_EXCEL_DATE:
                shifted = cand
                break
        if shifted is None:
            raise ValueError("Date value cannot be shifted within valid Excel range")
        return shifted

    def mask_datetime(
        self,
        value: dt.datetime,
        *,
        timed: bool = True,
        min_date: dt.date | None = None,
    ) -> dt.datetime:
        floor_date = self.min_date if min_date is None else min_date
        delta = dt.timedelta(
            days=self.config.days,
            seconds=self.config.clock_seconds if timed else 0,
        )
        shifted: dt.datetime | None = None
        for candidate_delta in (delta, -delta):
            try:
                cand = value + candidate_delta
            except OverflowError:
                continue
            if floor_date <= cand.date() <= _MAX_EXCEL_DATE:
                shifted = cand
                break
        if shifted is None:
            raise ValueError("Datetime value cannot be shifted within valid Excel range")
        return shifted

    def mask_time(self, value: dt.time) -> dt.time:
        total = (
            value.hour * 3600 + value.minute * 60 + value.second + self.config.time_seconds
        ) % 86400
        hours, rem = divmod(total, 3600)
        minutes, seconds = divmod(rem, 60)
        return dt.time(hours, minutes, seconds, value.microsecond)
