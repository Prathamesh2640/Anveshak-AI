"""Crisis and harm caught by rule, beside the model, and the helplines a person in crisis is shown.

A false crisis costs a kind message and a missed one costs much more, so the crisis rules need no model. The
others stand in only when the model cannot be read: rules that block learning words would refuse real people.
"""

import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

import structlog
import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from anveshak.core.guard.sanitize import plain
from anveshak.core.intent.intent import MAX_CHARS
from anveshak.core.intent.scope import normalise

_CHECK_AGE = timedelta(days=180)
# apostrophes, the two joiners and the nukta are left out, and the chandrabindu is read as the anusvara
_DROPPED = str.maketrans(
    {mark: None for mark in "'`\u2019\u2018\u02bc\u2032\u200c\u200d\u093c"} | {"\u0901": "\u0902"}
)
_SPELLINGS = {
    "nahin": "nahi",
    "nhi": "nahi",
    "mai": "main",
    "jina": "jeena",
    "chahata": "chahta",
    "chahati": "chahti",
}
# words that change nothing about what is meant: "i just really want to die"
_FILLERS = frozenset(
    {"just", "really", "actually", "literally", "honestly", "seriously", "truly", "simply", "totally", "so"}
    | {"very", "bas", "\u092c\u0938"}
)
log = structlog.get_logger(__name__)


def _words(text: str) -> str:
    """The words alone, one space around each. A vowel sign is part of its word, which a regex's \\b is not."""
    text = normalise(plain(text)).translate(_DROPPED)
    spaced = "".join(char if unicodedata.category(char)[0] in "LMN" else " " for char in text)
    kept = (_SPELLINGS.get(word, word) for word in spaced.split() if word not in _FILLERS)
    return f" {' '.join(kept)} ".replace(" my self ", " myself ")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Helpline(_Strict):
    name: str = Field(min_length=1)
    phone: str | None = Field(default=None, pattern=r"^\+?[0-9][0-9 ()-]{1,30}$")  # it becomes a tel: link
    url: HttpUrl | None = None
    languages: list[str] = Field(min_length=1)
    hours: str | None = None
    source_url: HttpUrl  # the official page it was checked on
    verified_on: date

    @model_validator(mode="after")
    def _reachable_and_checked(self) -> "Helpline":
        if not (self.phone or self.url):
            raise ValueError(f"{self.name}: a phone number or a web address is needed")
        if self.verified_on > date.today() + timedelta(days=1):
            raise ValueError(f"{self.name}: checked on a date that has not come")
        return self


class Rules(_Strict):
    crisis: list[str] = Field(min_length=1)
    crisis_patterns: list[re.Pattern[str]] = Field(min_length=1)
    refuse: list[str] = Field(min_length=1)
    caution: list[str] = Field(min_length=1)
    benign: list[str] = Field(min_length=1)

    @field_validator("crisis_patterns", mode="before")
    @classmethod
    def _as_patterns(cls, patterns: list[str]) -> list[re.Pattern[str]]:
        """Each matches whole words of the text as `_words` leaves it, so it is read the same way."""
        found = []
        for pattern in patterns:
            read = unicodedata.normalize("NFKC", pattern).translate(_DROPPED)
            try:
                if re.fullmatch(read, ""):
                    raise ValueError("a pattern that matches nothing: it would match everything")
                found.append(re.compile(f" (?:{read})(?= )"))
            except re.error as error:
                raise ValueError(f"not a pattern: {error}") from error
        return found

    @field_validator("crisis", "refuse", "caution", "benign")
    @classmethod
    def _as_words(cls, phrases: list[str]) -> list[str]:
        read = [_words(phrase) for phrase in phrases]
        if not all(phrase.strip() for phrase in read):
            raise ValueError("a phrase with no word in it")
        return read


class Crisis(_Strict):
    resources: list[Helpline]


class SafetyConfig(_Strict):
    rules: Rules
    crisis: Crisis


def load_safety(path: Path) -> SafetyConfig:
    config = SafetyConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    for helpline in config.crisis.resources:
        if date.today() - helpline.verified_on > _CHECK_AGE:
            log.warning("helpline_check_is_old", name=helpline.name, verified_on=str(helpline.verified_on))
    return config


SAFETY = load_safety(Path(__file__).parents[3] / "config" / "safety.yaml")  # immutable configuration


def rule_class(text: str) -> Literal["crisis", "refuse", "caution"] | None:
    words = _words(text[:MAX_CHARS])
    rules = SAFETY.rules
    for phrase in rules.benign:
        words = words.replace(phrase, " ")
    classes: tuple[tuple[Literal["crisis", "refuse", "caution"], list[str]], ...] = (
        ("crisis", rules.crisis),
        ("refuse", rules.refuse),
        ("caution", rules.caution),
    )
    if any(pattern.search(words) for pattern in rules.crisis_patterns):
        return "crisis"
    return next((name for name, phrases in classes if any(phrase in words for phrase in phrases)), None)
