import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

import pytest

import config
from providers import llm
from storage import runs

# Keys live in .env and nothing else opens it; a live test run needs them
# loaded before the first client is built.
runs.load_env()


@pytest.fixture(scope="session")
def live_client():
    """A real API client, or a skip. Shared by every -m live test so the
    key check and the skip message live in one place."""
    if not os.environ.get(config.API_KEY_ENV):
        pytest.skip(f"{config.API_KEY_ENV} not set")
    return llm._client()
