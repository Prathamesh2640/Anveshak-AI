"""Every command the docs give must start the way they give it: imports differ between `-m` and a path."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("module", ["scripts.providers", "evals.run", "evals.grade", "evals.scope"])
def test_the_command_starts(module):
    done = subprocess.run(
        [sys.executable, "-m", module, "--help"], cwd=ROOT, capture_output=True, timeout=60, check=False
    )

    assert done.returncode == 0, done.stderr.decode(errors="replace")
    assert module.encode() in done.stdout  # its own usage text, not something that ran
