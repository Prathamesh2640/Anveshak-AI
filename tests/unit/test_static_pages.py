"""The pages and files the site serves without the app: what the privacy page must say, and security.txt."""

import re
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path

import pytest
import yaml

from anveshak.admin.purge import _OLD, _STEPS
from anveshak.core.common.config import Settings

ROOT = Path(__file__).parents[2]
PUBLIC = ROOT / "web" / "public"


def _read(name: str) -> str:
    return (PUBLIC / name).read_text(encoding="utf-8")


def _words(name: str) -> str:
    """What a reader sees, in one line."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", _read(name))).split()).casefold()


@pytest.mark.parametrize("page", ["privacy.html", "takedown.html"])
def test_runs_no_script_and_has_no_inline_style(page: str) -> None:
    assert not re.search(r"<script|<style|\sstyle=|\son\w+=|javascript:", _read(page), re.IGNORECASE)


def _providers() -> list[str]:
    keyed = {f.removesuffix("_api_key") for f in Settings.model_fields if f.endswith("_api_key")}
    router = yaml.safe_load((ROOT / "config" / "router.yaml").read_text(encoding="utf-8"))
    routed = {model["provider"] for tier in router["tiers"].values() for model in tier["models"]}
    # a local model is our own server, not someone who handles a request; "workers_ai" is written "Workers AI"
    names = (keyed | routed | set(router["providers"])) - {"local"}
    return sorted(name.replace("_", " ") for name in names)


@pytest.mark.parametrize("provider", [*_providers(), "cloudflare", "tailscale"])
def test_privacy_names_everyone_who_handles_a_request(provider: str) -> None:
    assert re.search(rf"\b{re.escape(provider)}\b", _words("privacy.html"))


def test_the_providers_are_found() -> None:
    assert {"groq", "gemini", "tavily", "exa"} <= set(_providers())


@pytest.mark.parametrize(
    "said",
    [
        "coordinates from your device are never stored or logged",
        "kept at most 30 days",  # anything from a video platform's API
        "30 days after you last used",  # the session, sliding
        "never more than 90 days",  # the session, at most
        "searches of the last 30 days",  # what history lists
        "kept for 1 day",  # cached answers
        "a search that means nearly the same may be given a stored answer",  # the semantic cache
        "a numeric form of the search and keyed hashes of its words",  # what that keeps
        "the topic read from it and the summary points can repeat some of your words",  # both copies
        "for at most 30 days after",  # cards and quoted passages
        "until you delete your data or your session ends",  # searches and feedback
        "a clean-up that runs every hour deletes it",  # purge.py: the expired session and what it owns
        "deleted after 90 days",  # purge.py: model and provider call records
        "the session id together with a hash of your ip address",  # abuse.py: what an abuse event holds
        "the log is kept for 90 days",  # purge.py: abuse events
        "delete my data does not remove it",  # abuse events have no foreign key to the session
        "gone within 2 days",  # the limit counters in redis-state
        "set by hand lasts until it ends, at most 30 days",  # admin ban
        "kept with no end date yet",  # audit_log is never purged
        "deleted about 30 days after it was made",  # infra/host/backup.sh
        "export my data",
        "delete my data",
    ],
)
def test_privacy_says(said: str) -> None:
    assert said in _words("privacy.html")


def test_the_purge_keeps_logs_as_long_as_the_privacy_page_says() -> None:
    assert "90 days" in _OLD
    logs = {table for table, condition in _STEPS if condition == _OLD}
    assert logs == {"abuse_events", "llm_calls", "provider_calls"}
    assert ("principals", "kind = 'session' AND expires_at < now()") in _STEPS


def test_privacy_says_which_coordinates_are_removed() -> None:
    # The scrubber only takes out pairs with three or more decimal places.
    assert "three or more decimal places" in _words("privacy.html")


def test_privacy_leads_to_a_contact() -> None:
    assert 'href="/takedown.html"' in _read("privacy.html")
    assert "mailto:" in _read("takedown.html")


def _fields(name: str) -> list[str]:
    return re.findall(rf"^{name}: (.+)$", _read(".well-known/security.txt"), re.MULTILINE)


def test_security_txt_says_where_to_report() -> None:
    contacts = _fields("Contact")
    assert contacts
    assert contacts[0].startswith("https://github.com/")
    assert contacts[0].endswith("/security/advisories/new")
    assert _fields("Policy") == ["https://anveshak-ai.pages.dev/privacy.html#security"]
    assert _fields("Canonical") == ["https://anveshak-ai.pages.dev/.well-known/security.txt"]
    assert 'id="security"' in _read("privacy.html")


def test_security_txt_has_not_expired_and_expires_within_a_year() -> None:
    """Turns red once the date has passed, on purpose: someone must look at the file again and move it."""
    (value,) = _fields("Expires")
    expires = datetime.fromisoformat(value)
    now = datetime.now(UTC)
    assert now < expires <= now + timedelta(days=365)


def test_robots_keeps_crawlers_off_the_api() -> None:
    assert _read("robots.txt").splitlines() == ["User-agent: *", "Disallow: /v1/"]


@pytest.mark.skipif(not (ROOT / "web" / "dist").is_dir(), reason="the web app has not been built here")
@pytest.mark.parametrize("name", [".well-known/security.txt", "privacy.html", "robots.txt", "_headers"])
def test_the_build_output_has(name: str) -> None:
    assert (ROOT / "web" / "dist" / name).read_bytes() == (PUBLIC / name).read_bytes()
