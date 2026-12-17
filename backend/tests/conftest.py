import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from wsh.api import load_locations  # noqa: E402
from wsh.llm import RuleBasedLLM  # noqa: E402
from wsh.seed import seed  # noqa: E402
from wsh.service import HandoverService  # noqa: E402
from wsh.store import InMemoryStore  # noqa: E402


@pytest.fixture
def svc():
    return HandoverService(InMemoryStore(), load_locations(), RuleBasedLLM())


@pytest.fixture
def seeded(svc):
    ids = seed(svc.store)
    return svc, ids
