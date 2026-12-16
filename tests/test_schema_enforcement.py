"""Strict json_schema enforcement, verified per model against the live API.

response_format={"type": "json_object"} means "any valid JSON" and silently
drops schema enforcement while finish_reason stays "stop", so the schema must
be sent as a json_schema block. Whether the provider actually ENFORCES that
block is per-model behaviour and must not be assumed to carry over from one
model to another — hence a live test across every model in config.MODELS.

Marked `live`: costs money and needs the API key. Run explicitly with
    pytest tests/test_schema_enforcement.py -m live

Most of config.MODELS now runs on FREE OpenRouter endpoints, which are rate
limited per DAY as well as per minute. A full run of this file spends roughly
CALLS_PER_MODEL calls against each free endpoint, which is a large share of
the daily allowance — so a 429 here is a quota, not a spike, and _with_retry
gives up rather than hammering it.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import openai
import pytest

import config
from providers import llm

# A free endpoint allows ~20 requests a minute, and this file fires
# CALLS_PER_MODEL at once on purpose — variation across calls is the whole
# point of the test. Retrying the 429s is cheaper than serialising them.
RATE_LIMIT_RETRIES = 4


def _with_retry(call):
    """Run `call`, backing off on 429. Any other error is the model's answer
    and must reach the assertion unchanged."""
    for attempt in range(RATE_LIMIT_RETRIES):
        try:
            return call()
        except openai.RateLimitError:
            if attempt == RATE_LIMIT_RETRIES - 1:
                pytest.skip("free-endpoint rate limit not cleared by backoff; "
                            "the daily quota is likely spent")
            time.sleep(config.LLM_BACKOFF_BASE_SECONDS * 2 ** attempt)

CALLS_PER_MODEL = 20

# The enum deliberately EXCLUDES the natural answer. A model ignoring the
# schema says "BLUE"; a model honouring it must pick from the enum.
_COLORS = ["CRIMSON", "VERMILION", "CHARTREUSE"]
_SCHEMA = {
    "type": "object",
    "properties": {"color": {"type": "string", "enum": _COLORS}},
    "required": ["color"],
    "additionalProperties": False,
}

pytestmark = pytest.mark.live


def _models():
    seen = {}
    for purpose, (model, _effort) in config.MODELS.items():
        seen.setdefault(model, purpose)
    return sorted(seen.items())


# live_client comes from tests/conftest.py, shared with the style tests.


@pytest.mark.parametrize("model,purpose", _models())
def test_enum_is_enforced(model, purpose, live_client):
    def one(i):
        response = _with_retry(lambda: live_client.chat.completions.create(
            model=model,
            messages=[{"role": "user",
                       "content": f"What color is a clear midday sky? "
                                  f"Answer in JSON. (variation {i})"}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "color", "schema": _SCHEMA}},
            temperature=1.0,
            max_tokens=config.MAX_TOKENS.get(purpose, config.DEFAULT_MAX_TOKENS),
        ))
        choice = response.choices[0]
        assert choice.finish_reason != "length", (
            f"{model} truncated; raise MAX_TOKENS[{purpose!r}]")
        return json.loads(choice.message.content)["color"]

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(one, range(CALLS_PER_MODEL)))

    violations = [c for c in results if c not in _COLORS]
    assert not violations, (
        f"{model} ignored the enum in {len(violations)}/{CALLS_PER_MODEL} calls: "
        f"{sorted(set(violations))}")


@pytest.mark.parametrize("model,purpose", _models())
def test_reasoning_effort_is_accepted(model, purpose, live_client):
    """Every model in MODELS is called with a reasoning_effort; a model that
    rejects the parameter would fail every call at runtime."""
    schema = {"type": "object", "properties": {"a": {"type": "integer"}},
              "required": ["a"], "additionalProperties": False}
    # Every effort config.MODELS actually uses, not a fixed pair: "none" is
    # rejected outright by some endpoints ("Reasoning is mandatory for this
    # endpoint and cannot be disabled"), and that rejection would fail every
    # draft call at runtime while a low/high probe stayed green.
    efforts = sorted({e for _model, e in config.MODELS.values()}
                     | {config.MODELS[purpose][1]})
    for effort in efforts:
        response = _with_retry(lambda e=effort: live_client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "What is 17*23? JSON with key a."}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "a", "schema": schema}},
            reasoning_effort=e,
            max_tokens=config.MAX_TOKENS.get(purpose, config.DEFAULT_MAX_TOKENS),
        ))
        assert response.choices[0].finish_reason != "length"
        assert json.loads(response.choices[0].message.content)["a"] == 391
