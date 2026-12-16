"""Logging that makes a hang findable.

A model call is the longest thing this pipeline does and it logged NOTHING
until it returned, so a stalled call and a slow one looked identical from the
outside — one probe sat blocked for thirty minutes on a request with no
timeout, and the log said nothing at all.
"""

import logging

import pytest

import config
from providers import llm


class _Choice:
    def __init__(self):
        self.message = type("M", (), {"content": '{"ok": 1}'})()
        self.finish_reason = "stop"


class _Response:
    choices = [_Choice()]
    usage = None


class _Run:
    run_id = "runtest"
    def write_llm_log(self, *a, **kw): return "path"


def test_a_call_announces_itself_before_it_blocks(monkeypatch, caplog):
    """The line must be emitted BEFORE the request, or a hang logs nothing."""
    seen = []

    class _Completions:
        def create(self, **kw):
            seen.append([r.getMessage() for r in caplog.records])
            return _Response()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    with caplog.at_level(logging.INFO, logger="providers.llm"):
        llm.json_call("rank", "prompt", {"type": "object"}, run=_Run())

    assert seen, "the request was never made"
    before = " ".join(seen[0])
    assert "rank" in before, "the purpose must be logged before the call blocks"


def test_a_finished_call_reports_how_long_it_took(monkeypatch, caplog):
    class _Completions:
        def create(self, **kw):
            return _Response()

    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    with caplog.at_level(logging.INFO, logger="providers.llm"):
        llm.json_call("rank", "prompt", {"type": "object"}, run=_Run())
    done = [r.getMessage() for r in caplog.records if "rank" in r.getMessage()]
    assert any("s " in m or "s," in m or m.rstrip().endswith("s")
               for m in done), f"no elapsed time in {done}"


def test_a_request_timeout_is_configured():
    # Without one, a stalled endpoint blocks forever: an unbounded call is
    # indistinguishable from a slow model and never fails, so no retry fires.
    assert getattr(config, "REQUEST_TIMEOUT_SECONDS", None), \
        "config.REQUEST_TIMEOUT_SECONDS must exist"
    assert 30 <= config.REQUEST_TIMEOUT_SECONDS <= 900


def test_the_client_is_built_with_that_timeout(monkeypatch):
    captured = {}

    class _FakeOpenAI:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(llm.openai, "OpenAI", _FakeOpenAI)
    monkeypatch.setattr(llm, "_client_instance", None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    llm._client()
    assert captured.get("timeout") == config.REQUEST_TIMEOUT_SECONDS


# --- the domain's logs must survive being run inside a flow ----------------
# The lines above are useless if Prefect throws them away. It attaches a
# handler to each extra logger but leaves the logger at NOTSET, so it inherits
# the root level — which Prefect sets to WARNING. A whole dry run emitted zero
# `providers.llm` lines that way: the handler was there, the level dropped the
# record before it arrived.

def test_the_flow_asks_prefect_to_carry_the_domain_loggers():
    import os
    import flows.daily  # noqa: F401 - sets the variable on import
    extra = os.environ.get("PREFECT_LOGGING_EXTRA_LOGGERS", "")
    for package in ("providers", "stages", "checks"):
        assert package in extra, f"{package} logs would vanish inside a flow"


def test_domain_loggers_are_set_to_info():
    import flows.daily
    logging.getLogger("providers").setLevel(logging.NOTSET)
    flows.daily._configure_domain_logging()
    assert logging.getLogger("providers").level == logging.INFO
    # A child at NOTSET inherits it, which is what carries providers.llm.
    assert logging.getLogger("providers.llm").getEffectiveLevel() == logging.INFO


def test_off_context_thread_logs_do_not_warn_per_line():
    # verify and the report fan-out log from worker threads, where there is no
    # flow-run context. Prefect's API handler warns once PER LINE — with a
    # source-code traceback line — and buried the model-call log it carried.
    import os
    import flows.daily  # noqa: F401
    assert os.environ.get("PREFECT_LOGGING_TO_API_WHEN_MISSING_FLOW") == "ignore"


# --- retries must not multiply ---------------------------------------------
# A call logged 446s under a 300s timeout, and one story burned 40 minutes.
# The SDK retries internally (max_retries defaults to 2) on top of this
# module's own loop, so one json_call attempt was up to 3 HTTP attempts and a
# full call up to 15. The timeout is per HTTP attempt, not per call.

def test_the_sdk_does_not_retry_underneath_us(monkeypatch):
    captured = {}

    class _FakeOpenAI:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(llm.openai, "OpenAI", _FakeOpenAI)
    monkeypatch.setattr(llm, "_client_instance", None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    llm._client()
    assert captured.get("max_retries") == 0, \
        "llm.py owns the retry policy; the SDK retrying too multiplies it"


def test_the_worst_case_wait_is_bounded():
    # With the SDK quiet, one call is at most LLM_MAX_RETRIES attempts of
    # REQUEST_TIMEOUT_SECONDS each, plus backoff — knowable, not open-ended.
    worst = config.LLM_MAX_RETRIES * config.REQUEST_TIMEOUT_SECONDS
    assert worst <= 1800, f"a single call could block {worst}s"
