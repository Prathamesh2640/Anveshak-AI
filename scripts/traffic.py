"""Sends a few real searches to the drill's api, so that its dashboards have something to show:
`uv run python -m scripts.traffic 20`. They spend real quota, so it says how much and asks first.
"""

import argparse
import json
import time
from collections.abc import Callable
from pathlib import Path

import httpx

URL = "http://127.0.0.1:8001"
QUERIES = Path(__file__).parents[1] / "evals" / "datasets" / "d1" / "queries.jsonl"
_MOST = 20  # a session's searches in a day
_A_MINUTE = 60  # a longer wait is the day's limit: not waited for


def queries(n: int) -> list[str]:
    return [json.loads(line)["text"] for line in QUERIES.read_text(encoding="utf-8").splitlines()[:n]]


def send(
    n: int,
    client: httpx.Client,
    ask: Callable[[str], str] = input,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """0 when every search was answered."""
    print(
        f"{n} real searches to {URL}: about {3 * n} model calls and at most 2 live web lookups, "
        "from today's free quotas."
    )
    if ask("Type yes to send them: ").strip() != "yes":
        print("nothing sent")
        return 1
    token = client.post("/v1/sessions").raise_for_status().json()["token"]
    for number, text in enumerate(queries(n), 1):
        while True:
            answer = client.post(
                "/v1/search", json={"text": text, "stream": False}, headers={"X-Session-Token": token}
            )
            wait = int(answer.headers.get("retry-after", 0))
            if answer.status_code != 429 or wait > _A_MINUTE:
                break
            sleep(wait)
        print(number, answer.status_code, answer.json().get("state", "") if answer.is_success else "")
        if not answer.is_success:
            return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("n", type=int, choices=range(1, _MOST + 1), metavar=f"N (1 to {_MOST})")
    n = parser.parse_args().n
    with httpx.Client(base_url=URL, timeout=60) as client:
        raise SystemExit(send(n, client))


if __name__ == "__main__":
    main()
