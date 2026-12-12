"""robots.txt as sites write it (RFC 9309): the longest matching rule wins, `*` and a final `$` are wildcards.

The standard library's parser takes the first match and reads no wildcard, so it would fetch what a site forbids.
"""

import re
from urllib.parse import unquote

_MAX_RULES = 2000


def _token(name: str) -> str:
    """The product name alone, as a group is matched: "AnveshakBot/0.1" is "anveshakbot"."""
    return re.split(r"[^a-z_-]", name.lower(), maxsplit=1)[0]


def _rules(text: str, agent: str) -> list[tuple[str, bool]]:
    """(pattern, allowed) for the groups that name the agent, else for `*`."""
    ours = _token(agent)
    named: list[tuple[str, bool]] = []
    general: list[tuple[str, bool]] = []
    for_us = for_all = in_rules = found = False  # two flags, not a list: a file may name very many agents
    for raw in text.lstrip("\ufeff").splitlines():
        field, _, value = raw.split("#")[0].partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if in_rules:
                for_us = for_all = in_rules = False
            if value == "*":
                for_all = True
            elif _token(value) == ours:
                for_us = found = True
        elif field in ("allow", "disallow"):
            in_rules = True
            rule = (unquote(value), field == "allow")
            if for_us:
                named.append(rule)
            elif for_all:
                general.append(rule)
    rules = named if found else general
    # too many to check on every page: dropping some could drop a "no", so the whole site is left alone
    return rules if len(rules) <= _MAX_RULES else [("/", False)]


def _matches(pattern: str, path: str) -> bool:
    # found piece by piece, so no pattern a site writes can make this backtrack
    anchored = pattern.endswith("$")
    first, *rest = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not anchored or position == len(path)
    for piece in rest[:-1]:
        position = path.find(piece, position)
        if position < 0:
            return False
        position += len(piece)
    last = rest[-1]
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= position
    return path.find(last, position) >= 0


def allowed(text: str, agent: str, path: str) -> bool:
    """Whether the agent may fetch this path, query included. An empty file allows everything."""
    decoded = unquote(path)
    matching = [(len(p), allow) for p, allow in _rules(text, agent) if p and _matches(p, decoded)]
    return max(matching)[1] if matching else True  # on equal length Allow (True) wins
