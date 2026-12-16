"""The model gateway: the ONLY module that talks to a model server.

Stages ask for a PURPOSE (config.PURPOSES), never a model or a URL:

    gateway.json_call("rank", messages, schema, name="rank_batch")  -> parsed JSON
    gateway.text_call("write", messages, name="intro")              -> str
    gateway.timed_stream_call("probe", messages, name="speed")      -> timings (probes only)

Transport policy, each rule a bug v1 shipped:

- httpx directly, no SDK, so no retry loop hides underneath this one. The
  timeout is per HTTP ATTEMPT; config.CALL_ATTEMPT_BUDGET is the ONE absolute
  attempt budget per call, with exponential backoff and no "already switched"
  flags to fall out of sync.
- response_format is sent as {"type": "json_schema", ...} UNCHANGED. Rewriting
  it to json_object silently drops enforcement while finish_reason still reads
  "stop".
- finish_reason == "length" raises Truncated and is never parsed.
- An empty/null/whitespace-only body, or finish_reason "error", is the
  PROVIDER returning nothing: EmptyResponse, retryable.
- 5xx, 429, timeouts and connection errors retry; any other 4xx does not,
  nor does a 1xx/3xx (redirects are never followed). A malformed envelope
  is the provider's fault (EmptyResponse), never an AttributeError.
- Proxies from the environment are ignored (trust_env=False): the key goes
  to the configured endpoint and nowhere else.
- Bad output (BadJSON, SchemaViolation, SchemaNotEnforced) is NOT retried
  here: whether to redraft is the caller's decision, with the defect named.
- TypeError / AttributeError / KeyError / NameError are never caught: they
  mean the code is wrong. Only httpx transport errors and this module's own
  GatewayError family are handled. Any other exception is recorded (status
  "code_error") and re-raised unchanged.
- oMLX sends a `Warning` response header when it could NOT enforce a schema.
  It is captured in every call record; json_call(require_enforced=True)
  raises SchemaNotEnforced on it.

Every attempt, success or failure, is recorded: to `recorder(record)` when one
is given, else as one JSON line in config.VAR_DIR / "calls.jsonl". Records
never contain request headers (the API key lives there).

Tests inject `TRANSPORT` (an httpx.MockTransport) and `SLEEP`.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from hyperfeed import config

Recorder = Callable[[dict], None]

# Injection points. None = a real network transport; tests set a MockTransport.
TRANSPORT: httpx.BaseTransport | None = None
# Backoff sleep; tests replace it so a retry loop costs no wall time.
SLEEP: Callable[[float], None] = time.sleep
# Connect timeout is short: a local server that does not accept in 10s is down.
CONNECT_TIMEOUT_SECONDS = 10.0
# How much of a non-JSON error body to keep in an exception message.
_ERROR_SNIPPET = 500


# --------------------------------------------------------------------------- errors


class GatewayError(Exception):
    """Every fault the gateway reports. `kind` is the record's status string."""

    kind = "error"


class ConfigError(GatewayError):
    kind = "config"


class Retryable(GatewayError):
    """A transport or provider fault: another attempt may succeed."""


class TransportFault(Retryable):
    def __init__(self, message: str, kind: str = "transport"):
        super().__init__(message)
        self.kind = kind


class ServerError(Retryable):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:_ERROR_SNIPPET]}")
        self.status = status
        self.kind = f"http_{status}"


class Overloaded(Retryable):
    """HTTP 429. A local server, so this is load, not a spent quota: back off."""

    kind = "http_429"

    def __init__(self, body: str, retry_after: float | None):
        super().__init__(f"HTTP 429: {body[:_ERROR_SNIPPET]}")
        self.retry_after = retry_after


class EmptyResponse(Retryable):
    """The provider returned nothing usable. Not the model writing badly."""

    kind = "empty"


class RequestRejected(GatewayError):
    """A 4xx other than 429: the request itself is wrong; retrying repeats it."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:_ERROR_SNIPPET]}")
        self.status = status
        self.kind = f"http_{status}"


class Truncated(GatewayError):
    """finish_reason == "length". Raise max_tokens for the purpose; never parse."""

    kind = "truncated"


class BadJSON(GatewayError):
    kind = "bad_json"

    def __init__(self, message: str, raw: str):
        super().__init__(message)
        self.raw = raw


class SchemaViolation(GatewayError):
    kind = "schema_violation"

    def __init__(self, failures: list[str], value: Any):
        super().__init__("; ".join(failures))
        self.failures = failures
        self.value = value


class SchemaNotEnforced(GatewayError):
    """The server said (Warning header) it could not enforce the schema."""

    kind = "schema_not_enforced"

    def __init__(self, warning: str, value: Any):
        super().__init__(f"server did not enforce the schema: {warning}")
        self.warning = warning
        self.value = value


class BudgetExhausted(GatewayError):
    kind = "budget_exhausted"

    def __init__(self, attempts: int, last: GatewayError):
        super().__init__(f"{attempts} attempt(s) failed; last: {type(last).__name__}: {last}")
        self.attempts = attempts
        self.last = last


# --------------------------------------------------------------------------- call log

_LOG_LOCK = threading.Lock()


def log_call(record: dict) -> None:
    """The default recorder: append one JSON line to VAR_DIR/calls.jsonl."""
    path = config.VAR_DIR / "calls.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str)
    with _LOG_LOCK, path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# --------------------------------------------------------------------------- schema check


_PY_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is_type(value: Any, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name in _PY_TYPES:
        return isinstance(value, _PY_TYPES[name])
    # A schema the validator cannot read is a code bug, so a code-bug type.
    raise TypeError(f"unsupported schema type {name!r}")


def _same(a: Any, b: Any) -> bool:
    # JSON equality: True is not 1.
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def validate(value: Any, schema: dict, path: str = "$") -> list[str]:
    """Return every failure of `value` against `schema` ([] = valid).

    Supports type (name or list), enum, const, anyOf, properties, required,
    additionalProperties (false or a schema), items, minItems/maxItems,
    minLength/maxLength, pattern, minimum/maximum. Other keywords are ignored.
    """
    failures: list[str] = []
    _check(value, schema, path, failures)
    return failures


def _check(value: Any, schema: dict, path: str, out: list[str]) -> None:
    if "anyOf" in schema:
        if not any(not validate(value, sub, path) for sub in schema["anyOf"]):
            out.append(f"{path}: matches none of anyOf")
            return
    expected = schema.get("type")
    if expected is not None:
        names = expected if isinstance(expected, list) else [expected]
        if not any(_is_type(value, n) for n in names):
            out.append(f"{path}: expected {'|'.join(names)}, got {_json_type(value)}")
            return
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        out.append(f"{path}: {value!r} not in enum {schema['enum']!r}")
    if "const" in schema and not _same(value, schema["const"]):
        out.append(f"{path}: {value!r} != const {schema['const']!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            out.append(f"{path}: length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            out.append(f"{path}: length {len(value)} > maxLength {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{path}: does not match pattern {schema['pattern']!r}")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{path}: {value} > maximum {schema['maximum']}")
    elif isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            out.append(f"{path}: {len(value)} items < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{path}: {len(value)} items > maxItems {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                _check(item, schema["items"], f"{path}[{i}]", out)
    elif isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                out.append(f"{path}: missing required {key!r}")
        for key, item in value.items():
            if key in props:
                _check(item, props[key], f"{path}.{key}", out)
            else:
                extra = schema.get("additionalProperties", True)
                if extra is False:
                    out.append(f"{path}: unexpected property {key!r}")
                elif isinstance(extra, dict):
                    _check(item, extra, f"{path}.{key}", out)


def _json_type(value: Any) -> str:
    for name in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if _is_type(value, name):
            return name
    return type(value).__name__


# --------------------------------------------------------------------------- parsing


def strip_fence(text: str) -> str:
    """Remove ONE surrounding markdown code fence, if present."""
    s = text.strip()
    if not s.startswith("```"):
        return s
    newline = s.find("\n")
    if newline == -1:
        return s
    body = s[newline + 1 :].rstrip()
    # Only a COMPLETE fence is stripped; an unclosed one is left for the
    # strict parser to refuse rather than quietly half-removed.
    if not body.endswith("```"):
        return s
    return body[:-3].strip()


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-standard JSON constant {name}")


def parse_json(text: str) -> Any:
    try:
        return json.loads(strip_fence(text), parse_constant=_reject_constant)
    except ValueError as exc:  # JSONDecodeError is a ValueError
        raise BadJSON(f"response is not valid JSON: {exc}", text) from exc


# --------------------------------------------------------------------------- transport


def _resolve(purpose_name: str) -> tuple[config.Purpose, config.Endpoint]:
    # An unknown purpose is a KeyError: the caller's code is wrong.
    purpose = config.PURPOSES[purpose_name]
    return purpose, config.ENDPOINTS[purpose.endpoint]


def _headers(endpoint: config.Endpoint) -> dict:
    headers = {"Content-Type": "application/json"}
    if endpoint.api_key_env:
        key = os.environ.get(endpoint.api_key_env)
        if not key:
            config.load_env()  # v1 shipped a pipeline nothing loaded .env for
            key = os.environ.get(endpoint.api_key_env)
        if not key:
            raise ConfigError(f"{endpoint.api_key_env} is not set (environment or {config.ENV_FILE})")
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _client() -> httpx.Client:
    timeout = httpx.Timeout(config.REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
    # trust_env=False: the bearer key and the prompts go to the configured
    # endpoint only, never through a proxy picked up from HTTP(S)_PROXY or
    # macOS system settings. Redirects are not followed (httpx default), and
    # TLS verification stays on.
    return httpx.Client(transport=TRANSPORT, timeout=timeout, trust_env=False, follow_redirects=False)


def _warning(resp: httpx.Response) -> str | None:
    values = resp.headers.get_list("warning")
    return "; ".join(values) if values else None


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        return float(resp.headers.get("retry-after", ""))
    except ValueError:
        return None


def _raise_for_status(resp: httpx.Response) -> None:
    status = resp.status_code
    if status == 429:
        raise Overloaded(resp.text, _retry_after(resp))
    if status >= 500:
        raise ServerError(status, resp.text)
    if not 200 <= status < 300:
        # Any other 4xx, and a 1xx/3xx too: a model server that redirects is
        # misconfigured, and retrying repeats it. Redirects are never followed.
        raise RequestRejected(status, resp.text)


def _backoff(attempt: int, exc: GatewayError) -> float:
    delay = config.BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
    if isinstance(exc, Overloaded) and exc.retry_after:
        delay = max(delay, exc.retry_after)
    return min(delay, config.BACKOFF_CAP_SECONDS)


# oMLX reports its own timings inside `usage`; keep them in the record.
_SERVER_TIMING_KEYS = (
    "time_to_first_token",
    "total_time",
    "prompt_eval_duration",
    "generation_duration",
    "prompt_tokens_per_second",
    "generation_tokens_per_second",
)


def _obj(value: Any) -> dict:
    """A provider-supplied field that should be an object, or {}.

    A malformed envelope is the PROVIDER's fault: it must not surface as an
    AttributeError, which this module reserves for bugs in our own code.
    """
    return value if isinstance(value, dict) else {}


def _usage_extras(usage: dict, rec: dict) -> None:
    details = _obj(usage.get("completion_tokens_details"))
    if details.get("reasoning_tokens") is not None:
        rec["reasoning_tokens"] = details["reasoning_tokens"]
    cached = _obj(usage.get("prompt_tokens_details")).get("cached_tokens")
    if cached is not None:
        rec["cached_tokens"] = cached
    timing = {k: usage[k] for k in _SERVER_TIMING_KEYS if k in usage}
    if timing:
        rec["server_timing"] = timing


def _completion_text(data: Any, rec: dict) -> str:
    """Pull the message text out of a chat.completions envelope, or raise."""
    if not isinstance(data, dict):
        raise EmptyResponse(f"envelope is {type(data).__name__}, not an object")
    usage = _obj(data.get("usage"))
    rec["prompt_tokens"] = usage.get("prompt_tokens")
    rec["completion_tokens"] = usage.get("completion_tokens")
    _usage_extras(usage, rec)
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise EmptyResponse(f"no choices in response (error={data.get('error')!r})")
    choice = choices[0]
    finish = choice.get("finish_reason")
    rec["finish_reason"] = finish
    message = _obj(choice.get("message"))
    content = message.get("content")
    if finish == "length":
        raise Truncated(
            f"finish_reason=length at {rec.get('completion_tokens')} completion tokens; "
            "raise max_tokens for this purpose"
        )
    if finish == "error":
        raise EmptyResponse("finish_reason=error")
    if content is None:
        raise EmptyResponse("message content is null")
    if not isinstance(content, str):
        raise EmptyResponse(f"message content is {type(content).__name__}, not text")
    if not content.strip():
        raise EmptyResponse(f"message content is whitespace only ({len(content)} chars)")
    return content


def _attempt_loop(
    purpose_name: str,
    messages: list[dict],
    *,
    name: str,
    payload_extra: dict,
    temperature: float | None,
    max_tokens: int | None,
    recorder: Recorder | None,
    interpret: Callable[[str, dict], Any],
) -> Any:
    purpose, endpoint = _resolve(purpose_name)
    record = recorder or log_call
    # Snapshot once: every attempt sends the same bytes, and a record kept in
    # memory does not change if the caller later appends a repair turn.
    messages = copy.deepcopy(messages)
    payload = {
        "model": purpose.model,
        "messages": messages,
        "temperature": purpose.temperature if temperature is None else temperature,
        "max_tokens": purpose.max_tokens if max_tokens is None else max_tokens,
        "stream": False,
        **purpose.extra,
        **payload_extra,
    }
    headers = _headers(endpoint)
    url = endpoint.base_url.rstrip("/") + "/chat/completions"
    budget = config.CALL_ATTEMPT_BUDGET
    last: GatewayError | None = None

    for attempt in range(1, budget + 1):
        rec: dict = {
            "ts": _now(),
            "purpose": purpose_name,
            "name": name,
            "model": purpose.model,
            "endpoint": endpoint.name,
            "attempt": attempt,
            "budget": budget,
            "status": None,
            "http_status": None,
            "latency_s": None,
            "prompt_tokens": None,
            "completion_tokens": None,
            "finish_reason": None,
            "warning": None,
            "error": None,
            "request_messages": messages,
            "response_text": None,
        }
        started = time.monotonic()
        try:
            try:
                with _client() as client:
                    resp = client.post(url, json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                raise TransportFault(f"timeout: {exc!r}", "timeout") from exc
            except httpx.RequestError as exc:
                raise TransportFault(f"{type(exc).__name__}: {exc}", "connection") from exc
            rec["latency_s"] = round(time.monotonic() - started, 3)
            rec["http_status"] = resp.status_code
            rec["warning"] = _warning(resp)
            rec["response_text"] = resp.text
            _raise_for_status(resp)
            try:
                data = resp.json()
            except ValueError as exc:
                raise EmptyResponse(f"body is not a JSON envelope: {resp.text[:_ERROR_SNIPPET]!r}") from exc
            content = _completion_text(data, rec)
            result = interpret(content, rec)
        except Retryable as exc:
            _close(rec, started, exc)
            record(rec)
            last = exc
            if attempt < budget:
                SLEEP(_backoff(attempt, exc))
            continue
        except GatewayError as exc:
            _close(rec, started, exc)
            record(rec)
            raise
        except Exception as exc:
            # A bug (ours, or a non-transport library fault). Never handled
            # here - but the attempt is still recorded, then re-raised as is.
            _close_bug(rec, started, exc)
            record(rec)
            raise
        rec["status"] = "ok"
        record(rec)
        return result

    assert last is not None
    raise BudgetExhausted(budget, last) from last


def _close(rec: dict, started: float, exc: GatewayError) -> None:
    if rec["latency_s"] is None:
        rec["latency_s"] = round(time.monotonic() - started, 3)
    rec["status"] = exc.kind
    rec["error"] = f"{type(exc).__name__}: {exc}"


def _close_bug(rec: dict, started: float, exc: Exception) -> None:
    if rec["latency_s"] is None:
        rec["latency_s"] = round(time.monotonic() - started, 3)
    rec["status"] = "code_error"
    rec["error"] = f"{type(exc).__name__}: {exc}"


# --------------------------------------------------------------------------- public API


def json_call(
    purpose: str,
    messages: list[dict],
    schema: dict,
    *,
    name: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
    recorder: Recorder | None = None,
    require_enforced: bool = False,
) -> Any:
    """Ask for JSON matching `schema`; return the parsed, validated value.

    Raises BudgetExhausted (transport/provider faults outlasted the budget),
    RequestRejected, Truncated, BadJSON, SchemaViolation, or - only with
    require_enforced=True - SchemaNotEnforced.
    """
    response_format = {
        "type": "json_schema",
        "json_schema": {"name": name, "schema": schema, "strict": True},
    }

    def interpret(content: str, rec: dict) -> Any:
        value = parse_json(content)
        if require_enforced and rec.get("warning"):
            raise SchemaNotEnforced(rec["warning"], value)
        failures = validate(value, schema)
        if failures:
            raise SchemaViolation(failures, value)
        return value

    return _attempt_loop(
        purpose,
        messages,
        name=name,
        payload_extra={"response_format": response_format},
        temperature=temperature,
        max_tokens=max_tokens,
        recorder=recorder,
        interpret=interpret,
    )


def text_call(
    purpose: str,
    messages: list[dict],
    *,
    name: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
    recorder: Recorder | None = None,
) -> str:
    """Plain-text completion under the same transport policy as json_call."""
    return _attempt_loop(
        purpose,
        messages,
        name=name,
        payload_extra={},
        temperature=temperature,
        max_tokens=max_tokens,
        recorder=recorder,
        interpret=lambda content, rec: content,
    )


def timed_stream_call(
    purpose: str,
    messages: list[dict],
    *,
    name: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
    recorder: Recorder | None = None,
) -> dict:
    """ONE streamed attempt, for measurement only (no retry: a measurement with
    a retry inside it is not a measurement).

    Returns text, ttft_s (time to the first content or reasoning delta),
    total_s, prompt/completion tokens (from the usage chunk when the server
    sends one), chunk count, finish_reason and decode_tok_s =
    (completion_tokens - 1) / (total_s - ttft_s).
    """
    p, endpoint = _resolve(purpose)
    record = recorder or log_call
    messages = copy.deepcopy(messages)
    payload = {
        "model": p.model,
        "messages": messages,
        "temperature": p.temperature if temperature is None else temperature,
        "max_tokens": p.max_tokens if max_tokens is None else max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        **p.extra,
    }
    headers = _headers(endpoint)
    url = endpoint.base_url.rstrip("/") + "/chat/completions"
    rec: dict = {
        "ts": _now(),
        "purpose": purpose,
        "name": name,
        "model": p.model,
        "endpoint": endpoint.name,
        "attempt": 1,
        "budget": 1,
        "stream": True,
        "status": None,
        "http_status": None,
        "latency_s": None,
        "ttft_s": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "finish_reason": None,
        "warning": None,
        "error": None,
        "request_messages": messages,
        "response_text": None,
    }
    text_parts: list[str] = []
    reasoning_chars = 0
    chunks = 0
    usage: dict = {}
    timings: dict | None = None
    started = time.monotonic()
    ttft: float | None = None
    try:
        try:
            with _client() as client, client.stream("POST", url, json=payload, headers=headers) as resp:
                rec["http_status"] = resp.status_code
                rec["warning"] = _warning(resp)
                if not 200 <= resp.status_code < 300:
                    resp.read()
                    rec["response_text"] = resp.text
                    _raise_for_status(resp)
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except ValueError as exc:
                        raise EmptyResponse(f"unparseable stream event: {data[:200]!r}") from exc
                    if not isinstance(event, dict):
                        raise EmptyResponse(f"stream event is not an object: {data[:200]!r}")
                    if event.get("error"):
                        # A server fault mid-stream: the text so far is not a
                        # complete answer and must not be timed as one.
                        raise EmptyResponse(f"stream error event: {str(event['error'])[:_ERROR_SNIPPET]}")
                    if isinstance(event.get("usage"), dict) and event["usage"]:
                        usage = event["usage"]
                    if event.get("timings"):
                        timings = event["timings"]
                    choices = event.get("choices")
                    for choice in choices if isinstance(choices, list) else []:
                        choice = _obj(choice)
                        delta = _obj(choice.get("delta"))
                        piece = delta.get("content") or ""
                        thought = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if not isinstance(piece, str) or not isinstance(thought, str):
                            raise EmptyResponse(f"stream delta is not text: {data[:200]!r}")
                        if (piece or thought) and ttft is None:
                            ttft = time.monotonic() - started
                        if piece or thought:
                            chunks += 1
                        text_parts.append(piece)
                        reasoning_chars += len(thought)
                        if choice.get("finish_reason"):
                            rec["finish_reason"] = choice["finish_reason"]
        except httpx.TimeoutException as exc:
            raise TransportFault(f"timeout: {exc!r}", "timeout") from exc
        except httpx.RequestError as exc:
            raise TransportFault(f"{type(exc).__name__}: {exc}", "connection") from exc
        total = time.monotonic() - started
        text = "".join(text_parts)
        rec["response_text"] = rec["response_text"] or text
        rec["latency_s"] = round(total, 3)
        rec["ttft_s"] = round(ttft, 3) if ttft is not None else None
        rec["prompt_tokens"] = usage.get("prompt_tokens")
        rec["completion_tokens"] = usage.get("completion_tokens")
        _usage_extras(usage, rec)
        if ttft is None:
            raise EmptyResponse("stream carried no content")
    except GatewayError as exc:
        _close(rec, started, exc)
        record(rec)
        raise
    except Exception as exc:
        _close_bug(rec, started, exc)
        record(rec)
        raise
    rec["status"] = "ok"
    record(rec)
    completion =usage.get("completion_tokens") or chunks
    decode_window = total - ttft
    return {
        "text": text,
        "reasoning_chars": reasoning_chars,
        "ttft_s": round(ttft, 3),
        "total_s": round(total, 3),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "chunks": chunks,
        "finish_reason": rec["finish_reason"],
        "warning": rec["warning"],
        "decode_tok_s": round((completion - 1) / decode_window, 2) if decode_window > 0 and completion > 1 else None,
        "prefill_tok_s": round(usage["prompt_tokens"] / ttft, 1) if usage.get("prompt_tokens") and ttft else None,
        "reasoning_tokens": rec.get("reasoning_tokens"),
        "cached_tokens": rec.get("cached_tokens"),
        "server_timing": rec.get("server_timing"),
        "server_timings_event": timings,
    }


# --------------------------------------------------------------------------- __main__


def _selfcheck() -> None:
    """Exercise the loop offline against a MockTransport."""
    global TRANSPORT, SLEEP
    replies = iter(
        [
            httpx.Response(200, json={"choices": [{"finish_reason": "error", "message": {"content": None}}]}),
            httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": '```json\n{"ok": true}\n```'}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 4},
                },
            ),
        ]
    )
    TRANSPORT = httpx.MockTransport(lambda request: next(replies))
    SLEEP = lambda s: None  # noqa: E731
    os.environ.setdefault("HYPERFEED_OMLX_API_KEY", "selfcheck")
    records: list[dict] = []
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}
    value = json_call("probe", [{"role": "user", "content": "ok?"}], schema, name="selfcheck", recorder=records.append)
    assert value == {"ok": True}, value
    assert [r["status"] for r in records] == ["empty", "ok"], records
    print("offline selfcheck OK:", [(r["attempt"], r["status"]) for r in records])


if __name__ == "__main__":
    import sys

    if "--live" in sys.argv:
        # One tiny real call against the configured server.
        config.load_env()
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
            "required": ["answer"],
            "additionalProperties": False,
        }
        records: list[dict] = []
        out = json_call(
            "probe",
            [{"role": "user", "content": "What is 2 + 3? Reply as JSON."}],
            schema,
            name="gateway_main",
            max_tokens=256,
            recorder=lambda r: (records.append(r), log_call(r)),
        )
        r = records[-1]
        print(f"live: {out} latency={r['latency_s']}s tokens={r['prompt_tokens']}/{r['completion_tokens']} "
              f"finish={r['finish_reason']} warning={r['warning']!r}")
    else:
        _selfcheck()
