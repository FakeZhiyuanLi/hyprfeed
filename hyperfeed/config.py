"""Every model name, endpoint and tunable number in one place.

Stages ask the gateway for a PURPOSE; only this file maps a purpose to a
server and a model. Swapping a model, or moving to the M5 Ultra, edits this
file and nothing else (enforced by tests/test_architecture.py).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Walk up a FIXED number of parents: v1 once moved a module one level deeper
# and a single .parent silently repointed every path.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAR_DIR = PROJECT_ROOT / "var"
ENV_FILE = Path(os.environ.get("HYPERFEED_ENV_FILE", Path.home() / ".config/hyperfeed/env"))


def load_env(path: Path = ENV_FILE) -> None:
    """Load KEY=VALUE lines into os.environ. A real environment variable wins."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


load_env()      # before anything below reads os.environ


@dataclass(frozen=True)
class Endpoint:
    name: str
    base_url: str
    api_key_env: str | None  # name of the env var holding the key, never the key


@dataclass(frozen=True)
class Purpose:
    endpoint: str
    model: str
    temperature: float = 0.2
    max_tokens: int = 8192
    # Extra request fields passed through unchanged (e.g. reasoning controls).
    extra: dict = field(default_factory=dict)


ENDPOINTS: dict[str, Endpoint] = {
    # ms1's existing oMLX server, shared with other work (decided 2026-12-16).
    # Loopback while HyperFeed runs on ms1; a tailnet URL once rack1 calls it.
    "omlx": Endpoint(
        "omlx",
        os.environ.get("HYPERFEED_OMLX_URL", "http://127.0.0.1:8000/v1"),
        "HYPERFEED_OMLX_API_KEY",
    ),
}

QWEN4 = "Qwen4-35B-A3B-oQ3e-mtp"

# Qwen4 reasons by default and bills reasoning as output: an enum probe took 107
# tokens (95 reasoning) and 12.3 s with it, 8 tokens and 0.5 s without, schema
# enforced both ways (M0 probe, 2026-12-16). Reasoning is OFF except for rank,
# where v1 measured that turning it off reorders the ranking, and for write, read
# and confirm, measured one by one (docs/eval.md). The M1 eval harness decides each
# purpose; max_tokens is sized for reasoning where it is on.
NO_THINKING = {"enable_thinking": False}

PURPOSES: dict[str, Purpose] = {
    "probe": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=4096),
    "compile": Purpose("omlx", QWEN4, temperature=0.2, extra=NO_THINKING),
    # Choosing the night's stories (stages/rank.py). One digit a headline needs
    # no reasoning; which reports are one event, what an event is worth, and
    # what is new in a story told before, do.
    "sift": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=4096, extra=NO_THINKING),
    "group": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=16000),
    "rank": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=16000),
    "since": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=8192),
    "extract": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=8192, extra=NO_THINKING),
    # Reasoning ON, with the whole article in the prompt: blind editors ranked
    # that writer first of five, and the same brief without reasoning made
    # four times the serious errors. The ceiling is sized for the reasoning.
    "write": Purpose("omlx", QWEN4, temperature=0.7, max_tokens=16000),
    "repair": Purpose("omlx", QWEN4, temperature=0.3, max_tokens=4096, extra=NO_THINKING),
    # The judge of every written line, against the whole article (stages/verify.py).
    # Reasoning ON: measured that way, about 8 s a call.
    "read": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=6000),
    # What a listener takes each reference to mean, once per story, without the
    # article. Reasoning OFF: with it on, four times the tokens found no more.
    # Then, with the article, whether it means that: reasoning off for all of
    # them, on for the third that comes back as lost ("confirm").
    "listen": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=4096, extra=NO_THINKING),
    "follow": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=4096, extra=NO_THINKING),
    "confirm": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=8192),
}

# Transport policy. The timeout is per HTTP attempt; the budget is absolute per
# call and is the only retry loop (no SDK retries underneath it).
# Per HTTP attempt. oMLX sends nothing until a non-streamed reply is done, so
# this is a wall clock per attempt: the writer's 16,000 tokens at the ~29 tok/s
# measured under shared load is ~550 s, and 900 s leaves room for the queue.
REQUEST_TIMEOUT_SECONDS = 900.0
CALL_ATTEMPT_BUDGET = 3
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_CAP_SECONDS = 30.0

# Safe fetcher limits.
FETCH_TIMEOUT_SECONDS = 20.0
FETCH_MAX_BYTES = 5_000_000
FETCH_MAX_REDIRECTS = 5
FETCH_PORTS = (80, 443)
FETCH_USER_AGENT = "HyperFeedBot/0.1 (private, non-commercial)"


# Eval data holds copyrighted article snapshots: keep it outside the repo.
EVAL_DIR = Path(os.environ.get("HYPERFEED_EVAL_DIR", Path.home() / "data/hyperfeed-eval"))
V1_DATA_DIR = Path(os.environ.get("HYPERFEED_V1_DIR", Path.home() / "data/hyperfeed-v1"))


# Verification (stages/verify.py).
READER_CONCURRENCY = 3            # reader calls in flight for one story
CITATION_WINDOW = 1               # a sentence may match its cited spans +/- this many
MAX_FACTS_PER_STORY = 12
MIN_FACT_SENTENCES = 2            # fewer verified fact sentences: the story is dropped
MAX_STORY_SENTENCES = 14          # ceiling; per-variant ceiling is min(2 + 2*facts, this)


# The night (hyperfeed/nightly.py) and the reader (hyperfeed/app).
DATA_DIR = Path(os.environ.get("HYPERFEED_DATA_DIR", Path.home() / "data/hyperfeed"))
TIME_ZONE = "America/Los_Angeles"  # the owner's: the date said and shown
FRESH_HOURS = 36
FEED_CONCURRENCY = 8
SIFT_BATCH = 15                   # headlines in one question
ON_TOPIC = 2                      # the least sift score that goes on
MAX_SHORTLIST = 25                # headlines an interest takes to grouping
WORTH_TELLING = 2                 # the least rank score that is told
MAX_STORIES = 8
MAX_TRIED = 14                    # events written up before the night gives up
MEMORY_DAYS = 14                  # how long a told story is remembered
MIN_ARTICLE_WORDS = 120
MAX_PAGES = 8               # of one article told over several pages
PICTURE_DAYS = 30                 # how long an article's picture is shown and kept
REDATED_DAYS = 2                  # a page this much older than its feed entry is old news
READER_HOSTS = ("127.0.0.1", "localhost", *filter(None, os.environ.get("HYPERFEED_HOSTS", "").split(",")))
READER_PORT = 8195                # 8190 on ms1 is relay's


if __name__ == "__main__":
    for name, p in PURPOSES.items():
        assert p.endpoint in ENDPOINTS, name
        print(f"{name:8} -> {p.endpoint}:{p.model} t={p.temperature} max={p.max_tokens}")
    print("config OK")
