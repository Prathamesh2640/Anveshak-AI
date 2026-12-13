"""The committed document is the API contract: every change to the API shows up in review.

After an intended change: UPDATE_OPENAPI=1 uv run pytest tests/contract
"""

import json
import os
from pathlib import Path

from anveshak.api.app import create_app

SNAPSHOT = Path(__file__).with_name("openapi.json")


def test_the_api_matches_the_committed_contract(settings):
    actual = json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True) + "\n"
    if os.getenv("UPDATE_OPENAPI"):
        SNAPSHOT.write_text(actual, encoding="utf-8", newline="\n")

    assert actual == SNAPSHOT.read_text(encoding="utf-8")


def test_every_v1_route_declares_its_rate_limit_class(settings):
    paths = create_app(settings).openapi()["paths"]
    operations = [op for path, item in paths.items() if path.startswith("/v1") for op in item.values()]

    assert operations
    assert all(op.get("x-rate-limit-class") in {"session", "search", "read", "write"} for op in operations)
