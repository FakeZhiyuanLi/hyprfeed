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
    # FactCG on rack1's hyperfeed container (services/verifier).
    # Reached from ms1 through an SSH tunnel during development (docs/verifier.md).
    "verifier": Endpoint(
        "verifier",
        os.environ.get("HYPERFEED_VERIFIER_URL", "http://127.0.0.1:18090"),
        None,
    ),
}

QWEN4 = "Qwen4-35B-A3B-oQ3e-mtp"

# Qwen4 reasons by default and bills reasoning as output: an enum probe took 107
# tokens (95 reasoning) and 12.3 s with it, 8 tokens and 0.5 s without, schema
# enforced both ways (M0 probe, 2026-12-16). Reasoning is OFF except for rank,
# where v1 measured that turning it off reorders the ranking, and read. The M1 eval
# harness decides each purpose; max_tokens is sized for reasoning where it is on.
NO_THINKING = {"enable_thinking": False}

PURPOSES: dict[str, Purpose] = {
    "probe": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=4096),
    "compile": Purpose("omlx", QWEN4, temperature=0.2, extra=NO_THINKING),
    "rank": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=8192),
    "extract": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=8192, extra=NO_THINKING),
    "write": Purpose("omlx", QWEN4, temperature=0.7, max_tokens=4096, extra=NO_THINKING),
    "repair": Purpose("omlx", QWEN4, temperature=0.3, max_tokens=4096, extra=NO_THINKING),
    # The second look at a written line against the whole article (stages/verify.py).
    # Reasoning ON: measured that way, about 8 s a call.
    "read": Purpose("omlx", QWEN4, temperature=0.0, max_tokens=6000),
}

# Transport policy. The timeout is per HTTP attempt; the budget is absolute per
# call and is the only retry loop (no SDK retries underneath it).
# Per HTTP attempt. oMLX sends nothing until a non-streamed reply is done, so
# this is a wall clock per attempt: 8,192 tokens at the ~29 tok/s measured
# under shared load is ~280 s, and 600 s leaves room for a slow night.
REQUEST_TIMEOUT_SECONDS = 600.0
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


# Verification thresholds. Uncalibrated until the owner labels ~200 claim/span
# pairs (M1); the harness reports how sensitive results are to them.
FACTCG_SUPPORTED = 0.5            # FactCG score at or above: supported
FACTCG_BORDERLINE = (0.35, 0.65)  # scores in this band also go to the reader
# A context or transition sentence the classifier calls a claim cites no fact,
# so it is checked against RETRIEVED source sentences and must clear a higher
# bar. Measured 2026-12-18 on 158 sentences (51 true and 7 false real
# deletions, 100 confirmed-false written ones): at 0.85, 37/51 true pass and
# 6/7 real and 96/100 written false ones are blocked; at 0.5, 5 of the 7 real
# false ones passed. The second judge of that day (Granite) changed nothing at
# 0.85, and the reader is not asked here.
CONTEXT_CLAIM_SUPPORTED = 0.85
CONTEXT_PREMISE_TOP_K = 6         # best-matching source sentences
CONTEXT_PREMISE_LEDE = 3          # plus the article's opening sentences
CONTEXT_PREMISE_MAX_WORDS = 1200  # inside FactCG's 2,048-token window
CITATION_WINDOW = 1               # a sentence may match its cited spans +/- this many
MAX_FACTS_PER_STORY = 12
MIN_FACT_SENTENCES = 2            # fewer verified fact sentences: the story is dropped
MAX_STORY_SENTENCES = 14          # ceiling; per-variant ceiling is min(2 + 2*facts, this)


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


if __name__ == "__main__":
    for name, p in PURPOSES.items():
        assert p.endpoint in ENDPOINTS, name
        print(f"{name:8} -> {p.endpoint}:{p.model} t={p.temperature} max={p.max_tokens}")
    print("config OK")
