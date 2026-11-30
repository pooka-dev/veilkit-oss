"""Selection of regions, languages, kinds, and word masking for detection."""

from collections.abc import Collection
from dataclasses import MISSING, dataclass, fields
from typing import Literal, get_args

from ._fields import FIELD_KINDS
from ._regions import REGIONAL_KINDS

Region = Literal["KR", "EU", "US", "UK", "CA", "AU"]
Language = Literal["en", "ko"]
WordLevel = Literal["none", "low", "medium", "high", "xhigh"]
MaskMode = Literal["pii", "all"]

_KOREAN_PROSE_KINDS = frozenset({"NAME", "ADDRESS", "ORG"})
PII_KINDS = (
    FIELD_KINDS
    | REGIONAL_KINDS
    | _KOREAN_PROSE_KINDS
    | {"RRN", "BIZNO", "CARD", "DICTIONARY", "NUMBER", "PROPER_NOUN", "NOUN", "WORD"}
)


def _select(
    values: Collection[str], allowed: Collection[str], name: str
) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Collection):
        raise TypeError(f"{name} must be a collection of strings")
    if not all(isinstance(value, str) for value in values):
        raise TypeError(f"{name} must be a collection of strings")
    if any(value not in allowed for value in values):
        raise ValueError(f"{name} contains an unsupported value")
    return tuple(dict.fromkeys(values))


@dataclass(frozen=True, slots=True)
class DetectionPolicy:
    """Reusable rules for regional identifiers, record fields, and word masking."""

    regions: Collection[Region] = ("KR",)
    languages: Collection[Language] = ("en", "ko")
    word_level: WordLevel = "none"
    kinds: Collection[str] | None = None
    numbers: bool = False
    sensitive_fields: bool | None = None
    korean_prose: bool = False
    korean_finance: bool = False

    def __setstate__(self, state: object) -> None:
        if not isinstance(state, list):
            raise TypeError("DetectionPolicy pickle state must be a list")
        policy_fields = fields(self)
        # Keep the original six fields mandatory. Later fields are appended in order.
        if not 6 <= len(state) <= len(policy_fields):
            raise ValueError(
                "DetectionPolicy pickle state must contain between 6 and "
                f"{len(policy_fields)} fields"
            )
        for field, value in zip(policy_fields, state):
            object.__setattr__(self, field.name, value)
        for field in policy_fields[len(state) :]:
            value = field.default
            if value is MISSING:
                if field.default_factory is MISSING:
                    raise ValueError(
                        f"DetectionPolicy pickle state is missing {field.name}"
                    )
                value = field.default_factory()
            object.__setattr__(self, field.name, value)
        self.__post_init__()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "regions", _select(self.regions, get_args(Region), "regions")
        )
        object.__setattr__(
            self, "languages", _select(self.languages, get_args(Language), "languages")
        )
        if self.word_level not in get_args(WordLevel):
            raise ValueError("word_level must be none, low, medium, high, or xhigh")
        if not self.languages and self.word_level != "none":
            raise ValueError("Word masking requires at least one language")
        if self.kinds is not None:
            object.__setattr__(
                self, "kinds", frozenset(_select(self.kinds, PII_KINDS, "kinds"))
            )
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


def _check_policy(policy: DetectionPolicy | None) -> None:
    if policy is not None and not isinstance(policy, DetectionPolicy):
        raise TypeError("policy must be a DetectionPolicy or None")


def _whole_mode(mode: MaskMode) -> bool:
    if mode not in ("pii", "all"):
        raise ValueError("mode must be 'pii' or 'all'")
    return mode == "all"
