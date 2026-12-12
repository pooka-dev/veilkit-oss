"""Selection of regions, languages, kinds, and word masking for detection."""

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any, Literal, get_args

from ._custom_rules import Allowlist
from ._fields import FIELD_KINDS
from ._packs import PACK_KINDS, PACK_NAMES, PackName
from ._regions import REGIONAL_KINDS

Region = Literal["KR", "EU", "US", "UK", "CA", "AU"]
Language = Literal["en", "ko"]
WordLevel = Literal["none", "low", "medium", "high", "xhigh"]
MaskMode = Literal["detect", "all"]

_KOREAN_PROSE_KINDS = frozenset({"NAME", "ADDRESS", "ORG"})
BUILTIN_KINDS = (
    FIELD_KINDS
    | REGIONAL_KINDS
    | PACK_KINDS
    | _KOREAN_PROSE_KINDS
    | {"RRN", "BIZNO", "CARD", "DICTIONARY", "NUMBER", "PROPER_NOUN", "NOUN", "WORD"}
)


_KIND_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


def _strings(values: Collection[str], name: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Collection):
        raise TypeError(f"{name} must be a collection of strings")
    if not all(isinstance(value, str) for value in values):
        raise TypeError(f"{name} must be a collection of strings")
    return tuple(dict.fromkeys(values))


def _select(
    values: Collection[str], allowed: Collection[str], name: str
) -> tuple[str, ...]:
    selected = _strings(values, name)
    if any(value not in allowed for value in selected):
        raise ValueError(f"{name} contains an unsupported value")
    return selected


def _kind_names(values: Collection[str], name: str) -> tuple[str, ...]:
    selected = _strings(values, name)
    if not all(_KIND_NAME.fullmatch(value) for value in selected):
        raise ValueError(
            f"{name} must contain kind names of uppercase ASCII letters, digits, "
            "and underscores, starting with a letter"
        )
    return selected


@dataclass(frozen=True, slots=True)
class Policy:
    """Reusable detection rules.

    The default policy applies only the universal rules. Add regions to enable
    their national identifiers, phone formats, and financial context.
    """

    regions: Collection[Region] = ()
    languages: Collection[Language] = ("en", "ko")
    word_level: WordLevel = "none"
    kinds: Collection[str] | None = None
    numbers: bool = False
    sensitive_fields: bool | None = None
    korean_prose: bool = False
    korean_finance: bool = False
    builtins: bool = True
    priority: Collection[str] | None = None
    detectors: Collection[Callable[..., Any]] = ()
    allowlist: Allowlist | None = None
    packs: Collection[PackName] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "regions", _select(self.regions, get_args(Region), "regions")
        )
        object.__setattr__(
            self, "languages", _select(self.languages, get_args(Language), "languages")
        )
        object.__setattr__(
            self, "packs", _select(self.packs, PACK_NAMES, "packs")
        )
        if self.word_level not in get_args(WordLevel):
            raise ValueError("word_level must be none, low, medium, high, or xhigh")
        if not self.languages and self.word_level != "none":
            raise ValueError("Word masking requires at least one language")
        if self.kinds is not None:
            object.__setattr__(
                self, "kinds", frozenset(_kind_names(self.kinds, "kinds"))
            )
        if self.priority is not None:
            object.__setattr__(
                self, "priority", _kind_names(self.priority, "priority")
            )
        if type(self.builtins) is not bool:
            raise TypeError("builtins must be a boolean")
        if type(self.numbers) is not bool:
            raise TypeError("numbers must be a boolean")
        if type(self.korean_prose) is not bool:
            raise TypeError("korean_prose must be a boolean")
        if type(self.korean_finance) is not bool:
            raise TypeError("korean_finance must be a boolean")
        if (
            self.sensitive_fields is not None
            and type(self.sensitive_fields) is not bool
        ):
            raise TypeError("sensitive_fields must be a boolean or None")
        if not self.builtins and (
            self.word_level != "none"
            or self.numbers
            or self.korean_prose
            or self.korean_finance
            or self.sensitive_fields
            or self.packs
        ):
            raise ValueError("builtins=False cannot enable built-in detectors")
        if (self.korean_prose or self.korean_finance) and "KR" not in self.regions:
            raise ValueError("korean_prose and korean_finance need the KR region")
        if self.korean_prose and "ko" not in self.languages:
            raise ValueError("korean_prose needs the ko language")
        if isinstance(self.detectors, (str, bytes)) or not isinstance(
            self.detectors, Collection
        ):
            raise TypeError("detectors must be a collection of callables")
        collected = tuple(self.detectors)
        if not all(callable(item) for item in collected):
            raise TypeError("detectors must contain only callables")
        object.__setattr__(self, "detectors", collected)
        if self.allowlist is not None and not isinstance(self.allowlist, Allowlist):
            raise TypeError("allowlist must be an Allowlist or None")

    @classmethod
    def universal(cls, **options: Any) -> "Policy":
        """Return a policy without regional rules. This is the default."""
        return cls(regions=(), **options)

    @classmethod
    def for_regions(cls, *regions: Region, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the named regions."""
        return cls(regions=regions, **options)

    @classmethod
    def kr(cls, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the South Korea rules."""
        return cls(regions=("KR",), **options)

    @classmethod
    def us(cls, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the United States rules."""
        return cls(regions=("US",), **options)

    @classmethod
    def uk(cls, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the United Kingdom rules."""
        return cls(regions=("UK",), **options)

    @classmethod
    def eu(cls, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the European Union rules."""
        return cls(regions=("EU",), **options)

    @classmethod
    def ca(cls, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the Canada rules."""
        return cls(regions=("CA",), **options)

    @classmethod
    def au(cls, **options: Any) -> "Policy":
        """Return a policy with the universal rules and the Australia rules."""
        return cls(regions=("AU",), **options)


def _check_policy(policy: Policy | None) -> None:
    if policy is not None and not isinstance(policy, Policy):
        raise TypeError("policy must be a Policy or None")


UNIVERSAL = Policy()


def _resolve_policy(policy: Policy | None) -> Policy:
    _check_policy(policy)
    return UNIVERSAL if policy is None else policy


def _whole_mode(mode: MaskMode) -> bool:
    if mode not in ("detect", "all"):
        raise ValueError("mode must be 'detect' or 'all'")
    return mode == "all"
