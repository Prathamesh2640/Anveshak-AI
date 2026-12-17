"""Whether an eval report is worse than the one we kept. Tolerances are in gates.yaml.

uv run python -m evals.gate <d5|smoke> <new report.json> <baseline report.json>
"""

import argparse
import json
import math
from pathlib import Path
from typing import Any

import yaml


def load() -> dict[str, dict[str, Any]]:
    gates: dict[str, dict[str, Any]] = yaml.safe_load(
        (Path(__file__).parent / "gates.yaml").read_text(encoding="utf-8")
    )
    return gates


def _at(report: Any, key: str) -> Any:
    for part in key.split("."):
        report = report.get(part) if isinstance(report, dict) else None
    return report


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def compare(new: Any, baseline: Any, gates: dict[str, Any]) -> list[str]:
    """Why `new` does not pass against `baseline`, one line each. Empty: it passes."""
    if baseline is None:
        return ["not measured: no baseline report"]
    found: list[str] = []
    for key in gates.get("same", []):
        now, before = _at(new, key), _at(baseline, key)
        if now is None or before is None:
            found.append(f"not measured: {key}")
        elif now != before:
            found.append(f"not comparable: {key} differs from the baseline's")
    for kind, sign, word in (("max_drop", -1, "fell"), ("max_rise", 1, "rose")):
        for key, limit in gates.get(kind, {}).items():
            now, before = _at(new, key), _at(baseline, key)
            if not (_number(now) and _number(before)):
                found.append(f"not measured: {key}")
            # reports hold four decimals: rounding keeps 0.70 - 0.68 from being a hair under 0.02
            elif round(sign * (now - before), 6) >= limit:
                found.append(f"{key} {word} from {before} to {now} (blocks at {limit})")
    for key in gates.get("no_new", []):
        now, before = _at(new, key), _at(baseline, key)
        if not (isinstance(now, list) and isinstance(before, list)):
            found.append(f"not measured: {key}")
        elif added := sorted(set(map(str, now)) - set(map(str, before))):
            found.append(f"{key}: new {', '.join(added)}")
    return found


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check(name: str, new: Path, baseline: Path) -> tuple[bool, str]:
    found = compare(_read(new), _read(baseline), load()[name])
    if not found:
        return True, f"gate {name}: pass"
    return False, "\n".join([f"gate {name}: not passed", *(f"  {line}" for line in found)])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.gate", description=__doc__)
    parser.add_argument("gate", choices=sorted(load()))
    parser.add_argument("new", type=Path)
    parser.add_argument("baseline", type=Path)
    arguments = parser.parse_args(argv)
    passed, said = check(arguments.gate, arguments.new, arguments.baseline)
    print(said)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
