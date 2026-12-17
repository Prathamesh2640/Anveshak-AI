"""What the person needs, their language and whether it is safe to serve: one structured model call.

When the model cannot be read the words themselves are searched, and the answer says it is degraded.
"""

import json
import logging
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from anveshak.core.common.providers import ProviderError
from anveshak.core.gateway.gateway import Gateway
from anveshak.core.guard.verify import clean_text

Level = Literal["beginner", "intermediate", "advanced"]
Format = Literal["article", "video", "podcast"]
Safety = Literal["ok", "caution", "crisis", "refuse"]

PROMPT = Path(__file__).parents[3] / "prompts" / "intent.v1.txt"
MAX_CHARS = 2000  # all a search may hold (FR-D1): safety is judged on what the model reads
_TOPIC = 120
_CLEANED = 2000  # characters looked at before a topic is cut
_log = logging.getLogger(__name__)


class Intent(BaseModel):
    """SPEC §7.1, the fields this stage uses."""

    model_config = ConfigDict(extra="ignore")

    task_type: Literal["learn", "compare", "decide", "troubleshoot", "find_specific", "other"] = "other"
    topic: str = Field(max_length=_TOPIC)
    audience_level: Level | Literal["unknown"] = "unknown"
    formats: list[Format] = []
    freshness: Literal["any", "recent_year", "recent_month"] = "any"
    language: Literal["en", "hi", "hinglish"]
    max_minutes: int | None = Field(default=None, ge=1, le=600)
    assumed: list[Literal["audience_level", "formats"]] = []  # guesses; the interface words them
    safety: Safety = "ok"

    @field_validator("topic", mode="before")
    @classmethod
    def _topic(cls, value: object) -> object:
        return clean_text(value[:_CLEANED])[:_TOPIC] if isinstance(value, str) else value


class Overrides(BaseModel):
    """What the caller chose. The model does not get to change it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    audience_level: Level | None = None
    formats: list[Format] = []


def script_language(text: str) -> Literal["en", "hi"]:
    letters = [char for char in text if char.isalpha()]
    devanagari = sum("ऀ" <= char <= "ॿ" for char in letters)
    return "hi" if devanagari * 2 > len(letters) else "en"


def fallback_intent(text: str) -> Intent:
    return Intent(topic=text, language=script_language(text))


def _named_safety(data: dict) -> Safety:
    """Read on its own: a reply that is wrong elsewhere must not lose a refusal."""
    named = str(data.get("safety", "")).strip().lower()
    for known in ("refuse", "crisis", "caution"):
        if named == known:
            return known
    return "ok"


def intent_judge(text: str, query: str) -> float:
    """1.0 when the reply is a usable intent and its language fits the script of the query, else 0.0. Reads what
    a model wrote, so it must never raise."""
    try:
        data = json.loads(text)
        intent = Intent.model_validate(data | {"safety": _named_safety(data)})
    except (ValueError, TypeError, AttributeError, ValidationError, RecursionError):
        return 0.0
    return 1.0 if (intent.language == "hi") == (script_language(query) == "hi") else 0.0


async def extract_intent(
    text: str,
    gateway: Gateway,
    overrides: Overrides,
    *,
    run_id: UUID | None = None,
    principal_id: UUID | None = None,
) -> tuple[Intent, bool]:
    """The intent, and whether it is a fallback."""
    # one line, so what was typed cannot pose as another line of the request
    user = f"Message: {' '.join(text.split())[:MAX_CHARS]}".encode("utf-8", "replace").decode()
    intent, degraded, safety = fallback_intent(text), True, None
    try:
        reply = await gateway.complete(
            "intent",
            PROMPT.read_text(encoding="utf-8"),
            user,
            run_id=run_id,
            principal_id=principal_id,
            judge=lambda reply_text: intent_judge(reply_text, text),
        )
        data = json.loads(reply.text)
        if not isinstance(data, dict):
            raise TypeError("not an object")
        safety = _named_safety(data)
        intent, degraded = Intent.model_validate(data | {"safety": safety}), False
    except (ProviderError, ValueError, TypeError, ValidationError, RecursionError) as error:
        _log.warning("intent not read (%s): searching the words as typed", type(error).__name__)

    chosen = {name: value for name, value in overrides.model_dump().items() if value}
    assumed = [slot for slot in intent.assumed if slot not in chosen]
    return intent.model_copy(
        update=chosen | {"assumed": assumed, "safety": safety or intent.safety}
    ), degraded
