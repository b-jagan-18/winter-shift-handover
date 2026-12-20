"""Runs the page logic tests (frontend/tests, Node's built-in test runner, no packages) with the backend suite."""
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[2] / "frontend" / "tests"


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_frontend_logic():
    files = sorted(str(p) for p in TESTS.glob("*.test.js"))
    assert files
    r = subprocess.run(["node", "--test", *files], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
