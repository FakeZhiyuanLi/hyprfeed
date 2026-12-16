"""Every model the pipeline runs is a free OpenRouter endpoint.

This is a standing requirement, not an optimisation: the account is on the
free tier, so a purpose silently re-pointed at a paid slug does not degrade
the pipeline, it stops it — a paid call from an unfunded account fails 402
before the model ever runs.

Free endpoints are also DIFFERENT endpoints, not discounts. They carry their
own limits and their own advertised capabilities, so "the paid one supports
it" is not evidence about the one actually being called.
"""

import config
from providers import llm

# OpenRouter marks a free endpoint with this suffix on the slug itself.
FREE_SUFFIX = ":free"


def test_every_configured_model_is_a_free_endpoint():
    paid = {purpose: model for purpose, (model, _effort) in config.MODELS.items()
            if not model.endswith(FREE_SUFFIX)}
    assert not paid, (
        "config.MODELS points at a paid endpoint: "
        + ", ".join(f"{purpose!r} -> {model}" for purpose, model in sorted(paid.items()))
        + f". Every purpose must use a {FREE_SUFFIX} slug.")


def test_every_configured_model_is_priced_at_zero():
    """The suffix is the provider's label; the price is the claim we make in
    costs.jsonl. They must agree, or a run under-reports what it spent."""
    tokens = {"input": 1_000_000, "output": 1_000_000,
              "cached_input": 0, "total": 2_000_000}
    for purpose, (model, _effort) in sorted(config.MODELS.items()):
        assert model in config.PRICES, (
            f"{model} ({purpose}) has no PRICES entry; cost_usd returns 0.0 for an "
            f"unpriced model too, so an omission is indistinguishable from free")
        assert llm.cost_usd(model, tokens) == 0.0, (
            f"{model} ({purpose}) is priced above zero")


def test_no_paid_slug_is_reachable_from_config():
    """The guard is only worth having if it fails on a paid slug.

    config no longer keeps one to assert against — the paid experiment was
    reverted and every slug in the file is free — so the paid slug is
    constructed here rather than left in config where MODELS could reach it.
    """
    paid = "moonshotai/kimi-k2.6"
    assert not paid.endswith(FREE_SUFFIX)
    assert paid not in config.PRICES, (
        "a paid slug is priced in config; nothing should be able to select it")
    for model, _effort in config.MODELS.values():
        assert model != paid, f"{model} is paid"


# --- the empty body a free endpoint answers with ---------------------------
#
# Measured on nvidia/nemotron-3-ultra-550b-a55b:free: about one call in five
# comes back HTTP 200, finish_reason "error", message.content None, having
# billed output tokens. It is a transport failure wearing a success, and the
# checker runs on that endpoint, so the retry is load-bearing.

import json
import types

import pytest


def _response(content, finish_reason="stop"):
    message = types.SimpleNamespace(content=content, reasoning_content=None)
    usage = types.SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                                  total_tokens=15, prompt_tokens_details=None)
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=message, finish_reason=finish_reason)],
        usage=usage)


class _FakeRun:
    run_id = "test"

    def write_llm_log(self, label, payload):
        return f"<{label}>"


class _FakeClient:
    """Replays a fixed list of responses, one per call."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0
        self.chat = types.SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls += 1
        return self._responses.pop(0)


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(config, "LLM_BACKOFF_BASE_SECONDS", 0.0)
    monkeypatch.setattr(config, "LLM_BACKOFF_CAP_SECONDS", 0.0)


@pytest.mark.parametrize("bad", [
    _response(None, "error"),   # what the free endpoint actually returns
    _response(None, "stop"),    # a null body without the error marker
])
def test_an_empty_body_is_retried_not_reported_as_bad_json(bad, monkeypatch, no_backoff):
    good = _response(json.dumps({"ok": True}))
    client = _FakeClient([bad, good])
    monkeypatch.setattr(llm, "_client", lambda: client)

    result = llm.json_call("check", "prompt", {"type": "object"}, run=_FakeRun())

    assert result == {"ok": True}
    assert client.calls == 2, "the empty body should have been retried"


def test_a_persistently_empty_body_raises_naming_the_transport(monkeypatch, no_backoff):
    client = _FakeClient([_response(None, "error")] * config.LLM_MAX_RETRIES)
    monkeypatch.setattr(llm, "_client", lambda: client)

    with pytest.raises(llm.EmptyResponse) as excinfo:
        llm.json_call("check", "prompt", {"type": "object"}, run=_FakeRun())

    # It must not be reported as the model returning bad JSON.
    assert "empty body" in str(excinfo.value)
    assert client.calls == config.LLM_MAX_RETRIES


# --- the markdown fence a free endpoint wraps its JSON in --------------------
#
# Measured on google/gemma-4-26b-a4b-it:free during run10: the 'draft' call
# returned ```json\n{...}\n``` at finish_reason "stop" and 228 output tokens,
# in the same run where its 'rank' call came back bare. `response_format` is
# advice on a free endpoint, not a contract.

def test_a_fenced_body_is_unwrapped(monkeypatch, no_backoff):
    payload = {"beats": [], "caption": "x"}
    fenced = "```json\n" + json.dumps(payload) + "\n```"
    client = _FakeClient([_response(fenced)])
    monkeypatch.setattr(llm, "_client", lambda: client)

    assert llm.json_call("draft", "p", {"type": "object"}, run=_FakeRun()) == payload
    assert client.calls == 1, "unwrapping must not cost a retry"


def test_a_bare_body_is_untouched(monkeypatch, no_backoff):
    payload = {"ok": True}
    client = _FakeClient([_response(json.dumps(payload))])
    monkeypatch.setattr(llm, "_client", lambda: client)
    assert llm.json_call("draft", "p", {"type": "object"}, run=_FakeRun()) == payload


def test_prose_outside_a_fence_still_fails():
    """Unwrapping must not become 'find the JSON somewhere in the reply'. A
    model that wrote commentary alongside the object violated the schema and
    that has to surface, not be salvaged."""
    chatty = 'Here is your script:\n```json\n{"ok": true}\n```\nHope that helps!'
    assert llm._strip_json_fence(chatty, "m", "draft") == chatty


# --- the upstream provider's own error, wrapped in a 400 --------------------
#
# Seen on dots-3-note-preview:free in run16: provider "AtlasCloud" rejected
# the report call with `Provider returned error` inside a 400, on a request
# that had succeeded against the same slug minutes earlier. A free slug is
# multiplexed across providers; one being sick is transient.

class _StatusError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


def test_an_upstream_provider_400_is_retryable():
    err = _StatusError(400, "Error code: 400 - {'error': {'message': "
                            "'Provider returned error', 'metadata': "
                            "{'provider_name': 'AtlasCloud'}}}")
    assert llm._is_retryable(err)


def test_our_own_bad_request_is_not_retryable():
    """A 400 we caused must fail on the first attempt, not five times."""
    err = _StatusError(400, "Error code: 400 - {'error': {'message': "
                            "'invalid schema: additionalProperties'}}")
    assert not llm._is_retryable(err)


def test_a_degenerate_response_is_recorded_before_it_raises(monkeypatch, no_backoff):
    """The responses most worth studying were the only ones never saved: both
    failure checks raise, and the transcript is written after them."""
    written = []

    class _Run:
        run_id = "test"

        def write_llm_log(self, label, payload):
            written.append((label, payload))
            return f"<{label}>"

    whitespace = "{" + " \n" * 3000
    client = _FakeClient([_response(whitespace)] * config.LLM_MAX_RETRIES)
    monkeypatch.setattr(llm, "_client", lambda: client)
    # No second model for this purpose: what is under test is that the
    # transcript is written BEFORE the raise, and a fallback would (rightly)
    # answer instead of raising at all.
    monkeypatch.delitem(config.FALLBACKS, "segment", raising=False)

    with pytest.raises(llm.DegenerateResponse):
        llm.json_call("segment", "p", {"type": "object"}, run=_Run())

    assert written, "the degenerate response must leave a transcript"
    label, payload = written[0]
    assert label.endswith("-FAILED")
    assert payload["failed"] is True
    assert payload["response_chars"] > 2000, "the actual body is kept"
