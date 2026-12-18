"""The parts of the limits that need no store: who is counted, under which name, against which plan."""

import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from anveshak.core.common.files import PlanLimits, load_tenancy
from anveshak.core.tenancy.limits import Limits, Policy, client_ip, ip_hash, keyed

SECRET, DAY = b"s" * 32, date(2026, 12, 17)
CONFIG = Path(__file__).parents[2] / "config" / "tenancy.yaml"


def test_an_address_is_named_by_a_hash_that_changes_each_day_and_with_the_secret():
    name = ip_hash(SECRET, "203.0.113.7", DAY)

    assert re.fullmatch(r"[0-9a-f]{32}", name)
    assert name == ip_hash(SECRET, "203.0.113.7", DAY)
    assert name != ip_hash(SECRET, "203.0.113.8", DAY)
    assert name != ip_hash(SECRET, "203.0.113.7", date(2026, 12, 18))
    assert name != ip_hash(b"t" * 32, "203.0.113.7", DAY)


def test_an_ipv6_network_of_64_bits_is_one_address():
    name = ip_hash(SECRET, "2001:db8:1:2::1", DAY)

    assert name == ip_hash(SECRET, "2001:db8:1:2:ffff:ffff:ffff:ffff", DAY)
    assert name != ip_hash(SECRET, "2001:db8:1:3::1", DAY)


def test_an_ipv4_address_written_as_ipv6_is_the_same_address():
    assert ip_hash(SECRET, "::ffff:203.0.113.7", DAY) == ip_hash(SECRET, "203.0.113.7", DAY)


def test_something_that_is_not_an_address_still_has_a_name():
    assert re.fullmatch(r"[0-9a-f]{32}", ip_hash(SECRET, "unknown", DAY))


@pytest.mark.parametrize("header", ["x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip"])
def test_the_address_is_the_socket_peer_whatever_the_request_says(header):
    scope = {"type": "http", "client": ("198.51.100.4", 5000), "headers": [(header.encode(), b"203.0.113.9")]}

    assert client_ip(scope) == "198.51.100.4"


def test_a_request_without_a_peer_has_one_shared_name():
    assert client_ip({"type": "http", "client": None, "headers": []}) == "unknown"


def test_a_keyed_hash_depends_on_the_secret_the_purpose_and_every_part():
    base = keyed(SECRET, "cache", ["sql joins", 5])

    assert base == keyed(SECRET, "cache", ["sql joins", 5])
    assert re.fullmatch(r"[0-9a-f]{64}", base)
    others = [
        keyed(b"t" * 32, "cache", ["sql joins", 5]),
        keyed(SECRET, "flood", ["sql joins", 5]),
        keyed(SECRET, "cache", ["sql joins", 3]),
        keyed(SECRET, "cache", ["sql", "joins", 5]),
    ]
    assert len({base, *others}) == 5


PLAN = PlanLimits(searches_per_min=4, searches_per_day=20, live_web_per_day=2, streams=1, max_results=5)
KEYLESS = PlanLimits(searches_per_min=1, searches_per_day=3, live_web_per_day=0, streams=1, max_results=3)


def policy(**flags: bool) -> Policy:
    tenancy = load_tenancy(CONFIG)
    return Policy({"anon": PLAN}, KEYLESS, tenancy.per_ip, flags, 0)


def test_a_session_has_the_anonymous_plan_and_a_caller_without_one_the_keyless_plan():
    assert policy().plan_for(uuid4()) == PLAN
    assert policy().plan_for(None) == KEYLESS


def test_strict_limits_halve_what_can_be_asked_for_and_never_below_one():
    strict = policy(strict_limits=True)

    assert strict.plan_for(uuid4()) == PlanLimits(
        searches_per_min=2, searches_per_day=10, live_web_per_day=1, streams=1, max_results=2
    )
    assert strict.plan_for(None) == PlanLimits(
        searches_per_min=1, searches_per_day=1, live_web_per_day=0, streams=1, max_results=1
    )
    assert replace(strict, flags={"strict_limits": False}).plan_for(uuid4()) == PLAN


class Held:
    """redis-state with a policy already in it."""

    def __init__(self, **flags: bool) -> None:
        self.kept = json.dumps({"plans": {"anon": PLAN.model_dump()}, "flags": flags})

    async def get(self, key: str) -> str:
        return self.kept


@pytest.mark.parametrize("strict, expected", [(False, (200, 60, 10)), (True, (100, 30, 5))])
async def test_strict_limits_halve_what_an_address_may_do(strict, expected):
    limits = Limits(cast(Any, Held(strict_limits=strict)), cast(Any, None), load_tenancy(CONFIG))

    per_ip = (await limits.policy()).per_ip

    assert (per_ip.searches_per_day, per_ip.requests_per_min, per_ip.sessions_per_hour) == expected


def test_the_committed_tenancy_file_is_read():
    tenancy = load_tenancy(CONFIG)

    assert tenancy.keyless == KEYLESS
    assert (tenancy.per_ip.searches_per_day, tenancy.per_ip.sessions_per_hour) == (200, 10)
    assert tenancy.llm_pool.reserve_pct == 20
    assert tenancy.abuse.thresholds.ban_24h == 90


@pytest.mark.parametrize(
    "change",
    [
        {"surprise": 1},
        {"keyless": {"searches_per_min": -1}},
        {"per_ip": {"requests_per_min": 0}},
        {"per_ip": {"searches_per_dya": 200}},
        {"llm_pool": {"reserve_pct": 100}},
        {"abuse": {"half_life_min": 0}},
    ],
)
def test_a_tenancy_file_that_is_misspelt_or_impossible_is_refused(tmp_path, change):
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    for key, value in change.items():
        raw[key] = raw[key] | value if key in raw else value
    path = tmp_path / "tenancy.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValidationError):
        load_tenancy(path)
