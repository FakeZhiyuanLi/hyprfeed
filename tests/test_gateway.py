"""Gateway tests. Offline by default (httpx.MockTransport); the probe wrappers
at the bottom are @pytest.mark.live and call the real shared oMLX server."""

from __future__ import annotations

import json

import httpx
import pytest

from hyperfeed import config
from hyperfeed.providers import gateway

SCHEMA = {
    "type": "object",
    "properties": {
        "colour": {"type": "string", "enum": ["green", "purple"]},
        "items": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}},
                "required": ["i"],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string", "maxLength": 10},
    },
    "required": ["colour", "items"],
    "additionalProperties": False,
}
GOOD = {"colour": "green", "items": [{"i": 1}], "note": "fine"}
MESSAGES = [{"role": "user", "content": "hello"}]


def completion(content, finish="stop", usage=None):
    return {
        "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": content}}],
        "usage": usage or {"prompt_tokens": 7, "completion_tokens": 3},
    }


class Server:
    """A scripted MockTransport: each request consumes the next reply."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if callable(reply):
            return reply(request)
        return reply

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"offline test reached the network: {request.method} {request.url}")


@pytest.fixture(autouse=True)
def offline_guard(request, monkeypatch, tmp_path):
    """An offline test that forgets install() must fail, not call the SHARED
    oMLX with the real key, and must never append to the real call log."""
    if request.node.get_closest_marker("live"):
        return
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(_no_network))
    monkeypatch.setattr(config, "VAR_DIR", tmp_path)


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("HYPERFEED_OMLX_API_KEY", "test-key-123")
    monkeypatch.setattr(config, "VAR_DIR", tmp_path)
    sleeps: list[float] = []
    monkeypatch.setattr(gateway, "SLEEP", sleeps.append)
    return sleeps


def install(monkeypatch, *replies) -> Server:
    server = Server(*replies)
    monkeypatch.setattr(gateway, "TRANSPORT", httpx.MockTransport(server))
    return server


def call(records, **kw):
    return gateway.json_call("rank", MESSAGES, SCHEMA, name="t", recorder=records.append, **kw)


# --------------------------------------------------------------------------- happy path


def test_success_returns_parsed_and_sends_schema_unchanged(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD))))
    records: list[dict] = []
    assert call(records) == GOOD

    (req,) = server.requests
    assert str(req.url) == config.ENDPOINTS["omlx"].base_url.rstrip("/") + "/chat/completions"
    assert req.headers["authorization"] == "Bearer test-key-123"
    body = json.loads(req.content)
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "t", "schema": SCHEMA, "strict": True},
    }
    purpose = config.PURPOSES["rank"]
    assert body["model"] == purpose.model
    assert body["temperature"] == purpose.temperature
    assert body["max_tokens"] == purpose.max_tokens
    assert body["stream"] is False

    (rec,) = records
    assert rec["status"] == "ok" and rec["attempt"] == 1 and rec["http_status"] == 200
    assert rec["purpose"] == "rank" and rec["model"] == purpose.model and rec["endpoint"] == "omlx"
    assert rec["prompt_tokens"] == 7 and rec["completion_tokens"] == 3 and rec["finish_reason"] == "stop"
    assert rec["request_messages"] == MESSAGES
    assert json.loads(rec["response_text"])["choices"][0]["message"]["content"] == json.dumps(GOOD)
    assert isinstance(rec["latency_s"], float) and rec["ts"]
    assert "test-key-123" not in json.dumps(rec)


def test_overrides_reach_the_request(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD))))
    call([], temperature=0.9, max_tokens=123)
    body = server.bodies()[0]
    assert body["temperature"] == 0.9 and body["max_tokens"] == 123


def test_fence_is_stripped(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion("```json\n" + json.dumps(GOOD) + "\n```")))
    assert call([]) == GOOD


def test_server_timing_and_reasoning_recorded(env, monkeypatch):
    usage = {
        "prompt_tokens": 34,
        "completion_tokens": 21,
        "completion_tokens_details": {"reasoning_tokens": 10},
        "prompt_tokens_details": {"cached_tokens": 0},
        "time_to_first_token": 0.22,
        "generation_tokens_per_second": 55.1,
    }
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD), usage=usage)))
    records: list[dict] = []
    call(records)
    assert records[0]["reasoning_tokens"] == 10 and records[0]["cached_tokens"] == 0
    assert records[0]["server_timing"] == {"time_to_first_token": 0.22, "generation_tokens_per_second": 55.1}


def test_text_call_returns_content(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(200, json=completion("Plain words.")))
    out = gateway.text_call("write", MESSAGES, name="x", recorder=lambda r: None)
    assert out == "Plain words."
    assert "response_format" not in server.bodies()[0]


def test_default_recorder_appends_jsonl(env, monkeypatch, tmp_path):
    install(
        monkeypatch,
        httpx.Response(200, json=completion("")),
        httpx.Response(200, json=completion(json.dumps(GOOD))),
    )
    gateway.json_call("rank", MESSAGES, SCHEMA, name="t")
    lines = (tmp_path / "calls.jsonl").read_text().splitlines()
    assert [json.loads(l)["status"] for l in lines] == ["empty", "ok"]
    assert "test-key-123" not in "".join(lines)


# --------------------------------------------------------------------------- output faults (not retried)


def test_schema_violation_lists_failures(env, monkeypatch):
    bad = {"colour": "blue", "items": [{"i": "1"}, {"i": 2, "j": 3}, {"i": 3}, {"i": 4}], "note": "x" * 11, "extra": 1}
    server = install(monkeypatch, httpx.Response(200, json=completion(json.dumps(bad))))
    records: list[dict] = []
    with pytest.raises(gateway.SchemaViolation) as info:
        call(records)
    text = " | ".join(info.value.failures)
    assert "$.colour: 'blue' not in enum" in text
    assert "$.items: 4 items > maxItems 3" in text
    assert "$.items[0].i: expected integer, got string" in text
    assert "$.items[1]: unexpected property 'j'" in text
    assert "$.note: length 11 > maxLength 10" in text
    assert "$: unexpected property 'extra'" in text
    assert info.value.value == bad
    assert len(server.requests) == 1
    assert records[0]["status"] == "schema_violation"


def test_missing_required_and_min_items(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps({"items": []}))))
    with pytest.raises(gateway.SchemaViolation) as info:
        call([])
    assert "$: missing required 'colour'" in info.value.failures
    assert "$.items: 0 items < minItems 1" in info.value.failures


def test_length_truncation_raises_and_is_never_parsed(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD), finish="length")))
    records: list[dict] = []
    with pytest.raises(gateway.Truncated):
        call(records)
    assert len(server.requests) == 1
    assert records[0]["status"] == "truncated" and records[0]["finish_reason"] == "length"


def test_bad_json_not_retried(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(200, json=completion('{"colour": "green",')))
    with pytest.raises(gateway.BadJSON) as info:
        call([])
    assert info.value.raw == '{"colour": "green",'
    assert len(server.requests) == 1


def test_nan_is_not_json(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion('{"colour": NaN, "items": []}')))
    with pytest.raises(gateway.BadJSON):
        call([])


def test_bool_is_not_integer():
    schema = {"type": "integer", "enum": [1]}
    assert gateway.validate(True, schema)
    assert gateway.validate(1, schema) == []


def test_unsupported_schema_type_is_a_code_bug():
    with pytest.raises(TypeError):
        gateway.validate(1, {"type": "decimal"})


# --------------------------------------------------------------------------- retries


def test_empty_body_then_success_on_attempt_2(env, monkeypatch):
    sleeps = env
    server = install(
        monkeypatch,
        httpx.Response(200, json={"choices": [{"finish_reason": "error", "message": None}]}),
        httpx.Response(200, json=completion(json.dumps(GOOD))),
    )
    records: list[dict] = []
    assert call(records) == GOOD
    assert len(server.requests) == 2
    assert [(r["attempt"], r["status"]) for r in records] == [(1, "empty"), (2, "ok")]
    assert sleeps == [config.BACKOFF_BASE_SECONDS]
    # The retried request is identical: a retry must not rebind the request.
    assert server.bodies()[0] == server.bodies()[1]


@pytest.mark.parametrize(
    "first,kind",
    [
        (httpx.Response(200, json=completion("   \n\n  ")), "empty"),
        (httpx.Response(200, json=completion(None)), "empty"),
        (httpx.Response(200, json={"choices": []}), "empty"),
        (httpx.Response(200, text="<html>gateway hiccup</html>"), "empty"),
        # Malformed envelopes are the provider's fault, never an AttributeError.
        (httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": "oops"}]}), "empty"),
        (httpx.Response(200, json={"choices": {"0": {}}}), "empty"),
        (httpx.Response(200, json={"usage": "n/a", "choices": []}), "empty"),
        (httpx.Response(200, json={"usage": {"completion_tokens_details": 5}, "choices": []}), "empty"),
        (httpx.Response(503, text="busy"), "http_503"),
        (httpx.Response(429, text="slow down"), "http_429"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("refused"), "connection"),
    ],
    ids=["whitespace", "null", "no-choices", "non-json", "message-str", "choices-obj", "usage-str",
         "details-int", "503", "429", "timeout", "connect"],
)
def test_retryable_faults_retry(env, monkeypatch, first, kind):
    server = install(monkeypatch, first, httpx.Response(200, json=completion(json.dumps(GOOD))))
    records: list[dict] = []
    assert call(records) == GOOD
    assert len(server.requests) == 2
    assert [r["status"] for r in records] == [kind, "ok"]


def test_budget_exhaustion(env, monkeypatch):
    sleeps = env
    budget = config.CALL_ATTEMPT_BUDGET
    server = install(monkeypatch, *[httpx.Response(500, text="boom")] * budget)
    records: list[dict] = []
    with pytest.raises(gateway.BudgetExhausted) as info:
        call(records)
    assert info.value.attempts == budget
    assert isinstance(info.value.last, gateway.ServerError)
    assert len(server.requests) == budget
    assert [r["attempt"] for r in records] == list(range(1, budget + 1))
    assert all(r["status"] == "http_500" for r in records)
    # Backoff between attempts, none after the last; exponential and capped.
    assert len(sleeps) == budget - 1
    assert sleeps == [min(config.BACKOFF_BASE_SECONDS * 2**i, config.BACKOFF_CAP_SECONDS) for i in range(budget - 1)]


def test_mixed_faults_share_one_budget(env, monkeypatch):
    # v1: an empty body followed by a 429 crashed on a flag set in one branch.
    budget = config.CALL_ATTEMPT_BUDGET
    replies = [httpx.Response(200, json=completion("")), httpx.Response(429, text="busy")]
    replies += [httpx.ReadTimeout("slow")] * (budget - 2)
    install(monkeypatch, *replies)
    with pytest.raises(gateway.BudgetExhausted):
        call([])


def test_429_honours_retry_after(env, monkeypatch):
    sleeps = env
    install(
        monkeypatch,
        httpx.Response(429, text="busy", headers={"Retry-After": "7"}),
        httpx.Response(200, json=completion(json.dumps(GOOD))),
    )
    call([])
    assert sleeps == [min(7.0, config.BACKOFF_CAP_SECONDS)]


def test_400_not_retried(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(400, text="bad schema"))
    records: list[dict] = []
    with pytest.raises(gateway.RequestRejected) as info:
        call(records)
    assert info.value.status == 400
    assert len(server.requests) == 1
    assert records[0]["status"] == "http_400" and records[0]["response_text"] == "bad schema"


@pytest.mark.parametrize("status", [401, 404, 422])
def test_other_4xx_not_retried(env, monkeypatch, status):
    server = install(monkeypatch, httpx.Response(status, text="no"))
    with pytest.raises(gateway.RequestRejected):
        call([])
    assert len(server.requests) == 1


def test_redirect_is_neither_followed_nor_retried(env, monkeypatch):
    # A 302 carrying the bearer key elsewhere, or burning the budget on retries,
    # are both wrong: a model server that redirects is misconfigured.
    server = install(monkeypatch, httpx.Response(302, headers={"Location": "http://169.254.169.254/"}))
    with pytest.raises(gateway.RequestRejected) as info:
        call([])
    assert info.value.status == 302
    assert [r.url.host for r in server.requests] == [httpx.URL(config.ENDPOINTS["omlx"].base_url).host]


def test_client_ignores_environment_proxies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    with gateway._client() as client:
        assert client.trust_env is False
        assert client.follow_redirects is False


@pytest.mark.parametrize("bug", [TypeError("x"), AttributeError("x"), KeyError("x"), NameError("x")])
def test_code_bug_exception_propagates(env, monkeypatch, bug):
    server = install(monkeypatch, bug)
    records: list[dict] = []
    with pytest.raises(type(bug)):
        call(records)
    assert len(server.requests) == 1
    # Not handled, not retried - but the attempt still reaches the call log.
    assert [r["status"] for r in records] == ["code_error"]
    assert records[0]["error"].startswith(type(bug).__name__)


def test_request_messages_are_snapshotted(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD))))
    messages = [{"role": "user", "content": "hello"}]
    records: list[dict] = []
    gateway.json_call("rank", messages, SCHEMA, name="t", recorder=records.append)
    messages.append({"role": "user", "content": "repair turn"})
    messages[0]["content"] = "edited"
    assert records[0]["request_messages"] == [{"role": "user", "content": "hello"}]


def test_unclosed_fence_is_not_half_stripped(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion("```json\n" + json.dumps(GOOD))))
    with pytest.raises(gateway.BadJSON):
        call([])
    assert gateway.strip_fence("```\n[1]\n```") == "[1]"
    assert gateway.strip_fence('  {"a": 1}  ') == '{"a": 1}'


def test_recorder_bug_propagates(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD))))

    def broken(rec):
        raise KeyError("recorder")

    with pytest.raises(KeyError):
        gateway.json_call("rank", MESSAGES, SCHEMA, name="t", recorder=broken)


def test_unknown_purpose_is_a_key_error(env):
    with pytest.raises(KeyError):
        gateway.json_call("no-such-purpose", MESSAGES, SCHEMA, name="t")


def test_missing_key_is_a_config_error(env, monkeypatch, tmp_path):
    monkeypatch.delenv("HYPERFEED_OMLX_API_KEY")
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "absent-env")
    monkeypatch.setattr(config.load_env, "__defaults__", (tmp_path / "absent-env",))
    install(monkeypatch)
    with pytest.raises(gateway.ConfigError):
        call([])


# --------------------------------------------------------------------------- warning header


def test_warning_header_captured(env, monkeypatch):
    warn = '299 omlx "response_format schema could not be enforced"'
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD)), headers={"Warning": warn}))
    records: list[dict] = []
    assert call(records) == GOOD  # not required: captured, not raised
    assert records[0]["warning"] == warn


def test_require_enforced_raises_on_warning(env, monkeypatch):
    warn = '299 omlx "schema not enforced"'
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD)), headers={"Warning": warn}))
    records: list[dict] = []
    with pytest.raises(gateway.SchemaNotEnforced) as info:
        call(records, require_enforced=True)
    assert info.value.value == GOOD and info.value.warning == warn
    assert records[0]["status"] == "schema_not_enforced"


def test_require_enforced_passes_without_warning(env, monkeypatch):
    install(monkeypatch, httpx.Response(200, json=completion(json.dumps(GOOD))))
    assert call([], require_enforced=True) == GOOD


# --------------------------------------------------------------------------- streaming timer


def test_timed_stream_call_parses_sse(env, monkeypatch):
    events = [
        {"choices": [{"delta": {"reasoning_content": "hm"}}]},
        {"choices": [{"delta": {"content": "Hello"}}]},
        {"choices": [{"delta": {"content": " world"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 6000, "completion_tokens": 3, "time_to_first_token": 1.5}},
    ]
    sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    server = install(monkeypatch, httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"}))
    records: list[dict] = []
    out = gateway.timed_stream_call("probe", MESSAGES, name="s", recorder=records.append)
    assert out["text"] == "Hello world" and out["reasoning_chars"] == 2
    assert out["prompt_tokens"] == 6000 and out["completion_tokens"] == 3
    assert out["finish_reason"] == "stop" and out["chunks"] == 3
    assert out["server_timing"] == {"time_to_first_token": 1.5}
    assert server.bodies()[0]["stream"] is True
    assert records[0]["status"] == "ok" and records[0]["ttft_s"] is not None


@pytest.mark.parametrize(
    "bad",
    [{"error": {"message": "out of memory"}}, [1, 2], {"choices": [{"delta": {"content": ["x"]}}]}],
    ids=["error-event", "non-object", "non-text-delta"],
)
def test_timed_stream_call_rejects_bad_events(env, monkeypatch, bad):
    # A mid-stream server error after real content must not be timed as a
    # complete answer, and a malformed event is the provider's fault.
    events = [{"choices": [{"delta": {"content": "Hello"}}]}, bad]
    sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    install(monkeypatch, httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"}))
    records: list[dict] = []
    with pytest.raises(gateway.EmptyResponse):
        gateway.timed_stream_call("probe", MESSAGES, name="s", recorder=records.append)
    assert [r["status"] for r in records] == ["empty"]


def test_timed_stream_call_does_not_retry(env, monkeypatch):
    server = install(monkeypatch, httpx.Response(503, text="busy"))
    with pytest.raises(gateway.ServerError):
        gateway.timed_stream_call("probe", MESSAGES, name="s", recorder=lambda r: None)
    assert len(server.requests) == 1


# --------------------------------------------------------------------------- live probes


@pytest.mark.live
def test_live_enum_trap():
    from probes import probe

    out = probe.enum_trap()
    assert out["error"] is None, out
    print(out)


@pytest.mark.live
def test_live_long_string_trap():
    from probes import probe

    out = probe.long_string_trap()
    assert out["error"] is None, out
    print(out)


@pytest.mark.live
def test_live_array_trap():
    from probes import probe

    out = probe.array_trap()
    assert out["error"] is None, out
    print(out)


@pytest.mark.live
def test_live_speed():
    from probes import probe

    out = probe.speed()
    assert not out["single"].get("error") and out["single"].get("decode_tok_s"), out
    print(out)
