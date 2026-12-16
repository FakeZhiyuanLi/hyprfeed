"""A second model for a purpose whose first choice is often unreachable.

glm-5.2:free answered 1 of 8 spaced requests: it is the only free model probed
with no 256-character cap on a nested string, and it is also mostly busy. A
fallback takes the better writer when it is there and Nemotron when it is not.

A 429 is NOT retried on the same model — the endpoint is out of capacity and
backing off against it just spends wall clock to be refused again. Switching
is the retry.
"""

import pytest

import config
from providers import llm


class _Msg:
    content = '{"n": 1}'


class _Choice:
    message = _Msg()
    finish_reason = "stop"


class _Response:
    choices = [_Choice()]
    usage = None


class _Run:
    run_id = "runtest"
    def __init__(self): self.logged = []
    def write_llm_log(self, label, payload):
        self.logged.append(payload)
        return "path"


class _RateLimited(Exception):
    """A 429 as the code sees it.

    The SDK's own RateLimitError needs a live response object to construct;
    the branch under test reads `status_code`, so this exercises the same
    path without fighting the constructor.
    """

    status_code = 429


def _rate_limited():
    return _RateLimited("429 out of capacity")


@pytest.fixture
def two_models(monkeypatch):
    monkeypatch.setitem(config.MODELS, "probe", ("first/model:free", "low"))
    monkeypatch.setitem(config.FALLBACKS, "probe", ("second/model:free", "low"))
    monkeypatch.setitem(config.MAX_TOKENS, "probe", 1024)


def _client_that(*outcomes):
    """A client whose Nth call raises or returns outcomes[N]."""
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw["model"])
            outcome = outcomes[min(len(calls) - 1, len(outcomes) - 1)]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    client = type("C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})()
    return client, calls


def test_a_rate_limited_primary_falls_back(two_models, monkeypatch):
    client, calls = _client_that(_rate_limited(), _Response())
    monkeypatch.setattr(llm, "_client", lambda: client)
    run = _Run()
    assert llm.json_call("probe", "p", {"type": "object"}, run=run) == {"n": 1}
    assert calls == ["first/model:free", "second/model:free"]


def test_the_primary_is_not_retried_after_a_429(two_models, monkeypatch):
    # Backing off against an endpoint that is out of capacity spends wall
    # clock to be refused again. The switch IS the retry.
    client, calls = _client_that(_rate_limited(), _Response())
    monkeypatch.setattr(llm, "_client", lambda: client)
    llm.json_call("probe", "p", {"type": "object"}, run=_Run())
    assert calls.count("first/model:free") == 1


def test_the_transcript_records_which_model_answered(two_models, monkeypatch):
    client, _ = _client_that(_rate_limited(), _Response())
    monkeypatch.setattr(llm, "_client", lambda: client)
    run = _Run()
    llm.json_call("probe", "p", {"type": "object"}, run=run)
    assert run.logged[-1]["model"] == "second/model:free"
    assert run.logged[-1].get("fell_back_from") == "first/model:free"


def test_without_a_fallback_a_429_still_raises(monkeypatch):
    monkeypatch.setitem(config.MODELS, "probe", ("only/model:free", "low"))
    monkeypatch.delitem(config.FALLBACKS, "probe", raising=False)
    monkeypatch.setitem(config.MAX_TOKENS, "probe", 1024)
    client, _ = _client_that(_rate_limited())
    monkeypatch.setattr(llm, "_client", lambda: client)
    with pytest.raises(Exception):
        llm.json_call("probe", "p", {"type": "object"}, run=_Run())


def test_a_fallback_is_used_only_for_capacity_not_for_bad_output(two_models, monkeypatch):
    # An empty body is the PRIMARY misbehaving, and it is retryable on the
    # same model. Switching models for it would hide a fault behind a
    # different model's output.
    client, calls = _client_that(llm.EmptyResponse("empty"), _Response())
    monkeypatch.setattr(llm, "_client", lambda: client)
    llm.json_call("probe", "p", {"type": "object"}, run=_Run())
    assert calls == ["first/model:free", "first/model:free"]


def test_every_fallback_is_also_free():
    for purpose, (model, _effort) in config.FALLBACKS.items():
        assert model.endswith(":free"), \
            f"fallback for {purpose!r} is not a free endpoint: {model}"


# --- an endpoint that answers nothing --------------------------------------
# run34: 7 of 9 segment calls came back with empty bodies (HTTP 200,
# finish_reason "error"), one story hit five in a row, and the run died.
# CLAUDE.md records this fault at roughly one call in five; at 78% the
# endpoint is simply not answering, and retrying it again cannot help.
#
# An empty body is NOT the model writing badly — it is the provider returning
# nothing — so switching is right where switching on bad output would be
# wrong.

def test_an_endpoint_returning_nothing_falls_back(two_models, monkeypatch):
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw["model"])
            if kw["model"] == "first/model:free":
                return type("R", (), {"choices": [], "usage": None})()
            return _Response()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    assert llm.json_call("probe", "p", {"type": "object"}, run=_Run()) == {"n": 1}
    assert calls[-1] == "second/model:free"
    assert calls.count("first/model:free") == config.RETRIES_BEFORE_FALLBACK, \
        "a short budget on the primary, because the fallback is the retry"


def test_without_a_fallback_an_empty_endpoint_still_raises(monkeypatch):
    monkeypatch.setitem(config.MODELS, "probe", ("only/model:free", "low"))
    monkeypatch.delitem(config.FALLBACKS, "probe", raising=False)
    monkeypatch.setitem(config.MAX_TOKENS, "probe", 1024)

    class _Completions:
        def create(self, **kw):
            return type("R", (), {"choices": [], "usage": None})()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    with pytest.raises(llm.EmptyResponse):
        llm.json_call("probe", "p", {"type": "object"}, run=_Run())


def test_the_writer_has_a_fallback_from_a_different_family():
    # The writer is the one call a run cannot do without.
    assert "segment" in config.FALLBACKS
    primary = config.MODELS["segment"][0]
    second = config.FALLBACKS["segment"][0]
    assert second != primary
    assert second.endswith(":free")


def test_a_purpose_with_a_fallback_switches_early(two_models, monkeypatch):
    """Five attempts against a dead endpoint before switching is backwards:
    the fallback IS the retry. Story 4 spent ten minutes discovering that
    Nemotron had nothing, then Dots answered."""
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw["model"])
            if kw["model"] == "first/model:free":
                return type("R", (), {"choices": [], "usage": None})()
            return _Response()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    llm.json_call("probe", "p", {"type": "object"}, run=_Run())
    assert calls.count("first/model:free") == config.RETRIES_BEFORE_FALLBACK
    assert calls[-1] == "second/model:free"


def test_without_a_fallback_the_full_budget_is_used(monkeypatch):
    # Nothing to switch to, so the only hope is that the endpoint recovers.
    monkeypatch.setitem(config.MODELS, "probe", ("only/model:free", "low"))
    monkeypatch.delitem(config.FALLBACKS, "probe", raising=False)
    monkeypatch.setitem(config.MAX_TOKENS, "probe", 1024)
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw["model"])
            return type("R", (), {"choices": [], "usage": None})()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    with pytest.raises(llm.EmptyResponse):
        llm.json_call("probe", "p", {"type": "object"}, run=_Run())
    assert len(calls) == config.LLM_MAX_RETRIES


def test_an_empty_body_then_a_429_still_reaches_the_fallback(two_models, monkeypatch):
    """The two faults this pipeline actually sees, in sequence.

    An empty body is retried on the same model; a 429 switches. Arriving in
    that order crossed the two switch branches, and the flag guarding the loop
    was assigned in only one of them — so the call raised UnboundLocalError
    from the top of the retry loop instead of falling back. That is a
    NameError, which segment.py re-raises as a code bug: one 429 after one
    empty body killed the whole briefing rather than dropping one story.
    """
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw["model"])
            if kw["model"] == "second/model:free":
                return _Response()
            if len(calls) == 1:
                return type("R", (), {"choices": [], "usage": None})()
            raise _rate_limited()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    assert llm.json_call("probe", "p", {"type": "object"}, run=_Run()) == {"n": 1}
    assert calls[-1] == "second/model:free"


def test_the_fallback_gets_a_full_budget_of_its_own(two_models, monkeypatch):
    """Whatever the primary spent is not the second model's problem.

    The budget used to be compared against a running attempt counter, so a
    fallback entered late inherited the remainder — the model most likely to
    answer got the fewest chances to.
    """
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw["model"])
            return type("R", (), {"choices": [], "usage": None})()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    with pytest.raises(llm.EmptyResponse):
        llm.json_call("probe", "p", {"type": "object"}, run=_Run())

    assert calls.count("first/model:free") == config.RETRIES_BEFORE_FALLBACK
    assert calls.count("second/model:free") == config.LLM_MAX_RETRIES
