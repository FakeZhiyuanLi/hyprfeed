"""Client for the verifier host (services/verifier on rack1): FactCG and Granite Guardian.

    verifiers.factcg([(premise, claim), ...])  -> [float]   P(supported), one per pair
    verifiers.granite(document, claim)         -> {"supported": bool, "raw": str, "seconds": float, ...}
    verifiers.health()                         -> {"ok": bool, "models": {...}, ...}

The pipeline never names a verifier model or URL: the endpoint is
config.ENDPOINTS["verifier"], and the served model and revision come back in
every reply and go into the call record.

Transport policy (the gateway's, narrowed):

- httpx directly, proxies ignored, redirects never followed. The timeout is per
  HTTP attempt (TIMEOUT_SECONDS); ATTEMPT_BUDGET is the one absolute budget.
- Only TRANSPORT faults retry: connection errors, timeouts, and HTTP 503 (the
  host restarting or its llama-server child down). Every 4xx is the request's
  fault and every other 5xx the host's - a deterministic model answers the
  same bytes the same way, so retrying either repeats it.
- A reply that does not have the promised shape (wrong count, a score outside
  [0, 1], a non-boolean verdict) raises BadReply. It is never coerced: these
  are CORRECTNESS checks, and a caller that cannot get a verdict must treat
  the claim as unverified (fail closed), which it can only do if told.
- The shared secret (HYPERFEED_VERIFIER_TOKEN, via config.load_env) goes in
  the X-HyperFeed-Token header and never into a record.
- Every attempt is recorded in the gateway's format: to `recorder(record)`
  when given, else gateway.log_call (one JSON line in VAR_DIR/calls.jsonl).

Tests inject TRANSPORT (an httpx.MockTransport) and SLEEP.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Callable

import httpx

from hyperfeed import config
from hyperfeed.providers import gateway

Recorder = Callable[[dict], None]

TRANSPORT: httpx.BaseTransport | None = None
SLEEP: Callable[[float], None] = time.sleep

ENDPOINT = "verifier"
TOKEN_ENV = "HYPERFEED_VERIFIER_TOKEN"
TOKEN_HEADER = "X-HyperFeed-Token"
# Per HTTP attempt. A Granite check measured 9-14 s on rack1's CPU (M1); a
# FactCG batch of 8 about 2 s. 120 s is a host that is stuck, not busy.
TIMEOUT_SECONDS = 120.0
CONNECT_TIMEOUT_SECONDS = 10.0
HEALTH_TIMEOUT_SECONDS = 15.0
# Pairs per HTTP request. The timeout is per attempt, so an attempt must be
# bounded: one max-length pair (2,048 tokens) measured 9.9 s on rack1, so 8 is
# ~80 s at worst. One request holding a whole story's pairs could outlast
# TIMEOUT_SECONDS, and every retry would queue the same work again behind the
# host's lock while it is still computing the abandoned attempt.
FACTCG_PAIRS_PER_REQUEST = 8
# Small on purpose: a host that is down for three attempts is down for the
# night, and the caller fails the claims closed.
ATTEMPT_BUDGET = 3
# Waits before attempts 2 and 3. They must outlast a RESTART, not a blip: the
# full M1 baseline lost a story when systemd OOM-killed the host and its three
# attempts all landed in the ~21 s it took to come back (RestartSec=10 plus
# ~11 s of model load), the gateway's 2 s and 4 s waits spanning only 6 s of
# it. 15 s then 30 s reaches 45 s past the first failure.
BACKOFF_SECONDS = (15.0, 30.0)
_SNIPPET = 500


# --------------------------------------------------------------------------- errors


class VerifierError(gateway.GatewayError):
    kind = "verifier_error"


class Unavailable(VerifierError, gateway.Retryable):
    """Connection refused, timeout, or 503: another attempt may succeed."""

    def __init__(self, message: str, kind: str):
        super().__init__(message)
        self.kind = kind


class Rejected(VerifierError):
    """4xx: the request is wrong (bad token, over-long premise, bad shape)."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:_SNIPPET]}")
        self.status = status
        self.kind = f"http_{status}"


class HostFault(VerifierError):
    """5xx other than 503, e.g. 502 for an unparseable Guardian verdict."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:_SNIPPET]}")
        self.status = status
        self.kind = f"http_{status}"


class BadReply(VerifierError):
    kind = "bad_reply"


# --------------------------------------------------------------------------- transport


def _token() -> str | None:
    token = os.environ.get(TOKEN_ENV)
    if not token:
        config.load_env(config.ENV_FILE)
        token = os.environ.get(TOKEN_ENV)
    return token or None


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(transport=TRANSPORT, trust_env=False, follow_redirects=False,
                        timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT_SECONDS))


def _backoff(attempt: int) -> float:
    return BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS)) - 1]


def _request(method: str, path: str, *, name: str, body: dict | None, timeout: float,
             recorder: Recorder | None, ok_statuses: tuple[int, ...] = (200,)) -> dict:
    """One verifier call under the absolute attempt budget; returns the JSON body."""
    record = recorder or gateway.log_call
    endpoint = config.ENDPOINTS[ENDPOINT]
    url = endpoint.base_url.rstrip("/") + path
    headers = {"Content-Type": "application/json"}
    token = _token()
    if token:
        headers[TOKEN_HEADER] = token
    last: gateway.GatewayError | None = None

    for attempt in range(1, ATTEMPT_BUDGET + 1):
        rec: dict = {
            "ts": gateway._now(),
            "purpose": f"verify.{path.strip('/')}",
            "name": name,
            "model": None,
            "endpoint": endpoint.name,
            "attempt": attempt,
            "budget": ATTEMPT_BUDGET,
            "status": None,
            "http_status": None,
            "latency_s": None,
            "server_seconds": None,
            "error": None,
            "request": body,
            "response_text": None,
        }
        started = time.monotonic()
        try:
            try:
                with _client(timeout) as client:
                    resp = client.request(method, url, json=body, headers=headers)
            except httpx.TimeoutException as exc:
                raise Unavailable(f"timeout: {exc!r}", "timeout") from exc
            except httpx.RequestError as exc:
                raise Unavailable(f"{type(exc).__name__}: {exc}", "connection") from exc
            rec["latency_s"] = round(time.monotonic() - started, 3)
            rec["http_status"] = resp.status_code
            rec["response_text"] = resp.text
            status = resp.status_code
            if status not in ok_statuses:
                if status == 503:
                    raise Unavailable(f"HTTP 503: {resp.text[:_SNIPPET]}", "http_503")
                if 400 <= status < 500:
                    raise Rejected(status, resp.text)
                raise HostFault(status, resp.text)
            try:
                data = resp.json()
            except ValueError as exc:
                raise BadReply(f"body is not JSON: {resp.text[:_SNIPPET]!r}") from exc
            if not isinstance(data, dict):
                raise BadReply(f"body is not a JSON object: {resp.text[:_SNIPPET]!r}")
            rec["model"] = data.get("model")
            rec["server_seconds"] = data.get("seconds")
        except gateway.Retryable as exc:
            _close(rec, started, exc)
            record(rec)
            last = exc
            if attempt < ATTEMPT_BUDGET:
                SLEEP(_backoff(attempt))
            continue
        except gateway.GatewayError as exc:
            _close(rec, started, exc)
            record(rec)
            raise
        except Exception as exc:  # a bug: record it, never handle it
            _close(rec, started, exc, kind="code_error")
            record(rec)
            raise
        rec["status"] = "ok"
        record(rec)
        return data

    assert last is not None
    raise gateway.BudgetExhausted(ATTEMPT_BUDGET, last) from last


def _close(rec: dict, started: float, exc: Exception, kind: str | None = None) -> None:
    if rec["latency_s"] is None:
        rec["latency_s"] = round(time.monotonic() - started, 3)
    rec["status"] = kind or getattr(exc, "kind", "error")
    rec["error"] = f"{type(exc).__name__}: {exc}"


def _probability(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0.0 <= value <= 1.0)


# --------------------------------------------------------------------------- public API


def factcg(pairs: list[tuple[str, str]], *, name: str = "factcg",
           recorder: Recorder | None = None) -> list[float]:
    """P(claim is supported by premise) for each (premise, claim), in order.

    The premise is the cited source spans (+/- the citation window), never the
    fact sheet. Sent FACTCG_PAIRS_PER_REQUEST pairs per HTTP request; any
    request failing fails the whole call (no partial result). Raises Rejected for an over-long pair (the host refuses rather
    than truncating), BudgetExhausted when the host is unreachable, BadReply on
    a malformed reply.
    """
    items = [{"premise": p, "claim": c} for p, c in pairs]
    out: list[float] = []
    chunks = range(0, len(items), FACTCG_PAIRS_PER_REQUEST)
    for k, start in enumerate(chunks):
        chunk = items[start:start + FACTCG_PAIRS_PER_REQUEST]
        data = _request("POST", "/factcg", name=name if len(chunks) == 1 else f"{name}#{k}",
                        body={"pairs": chunk}, timeout=TIMEOUT_SECONDS, recorder=recorder)
        scores = data.get("scores")
        if not isinstance(scores, list) or len(scores) != len(chunk):
            raise BadReply(f"expected {len(chunk)} scores, got {scores!r:.200}")
        if not all(_probability(s) for s in scores):
            raise BadReply(f"a score is not a probability: {scores!r:.200}")
        out += [float(s) for s in scores]
    return out


def granite(document: str, claim: str, *, name: str = "granite",
            recorder: Recorder | None = None) -> dict:
    """Granite Guardian groundedness: is `claim` grounded in `document`?

    Returns {"supported", "raw", "seconds"} plus the host's extras ("score",
    "prompt_tokens", "cached_tokens", "model"). Send checks for one story
    back to back with the SAME document string: it is the cached prompt prefix.
    """
    data = _request("POST", "/granite", name=name,
                    body={"document": document, "claim": claim},
                    timeout=TIMEOUT_SECONDS, recorder=recorder)
    if not isinstance(data.get("supported"), bool):
        raise BadReply(f"'supported' is not a boolean: {data.get('supported')!r}")
    if not isinstance(data.get("raw"), str):
        raise BadReply("'raw' is not a string")
    if not _number(data.get("seconds")):
        raise BadReply(f"'seconds' is not a number: {data.get('seconds')!r}")
    return data


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def health(*, recorder: Recorder | None = None) -> dict:
    """The host's /health body. A 503 (llama-server down) still returns the
    body, with ok=False, rather than raising: health is a question, not a call
    that must succeed."""
    data = _request("GET", "/health", name="health", body=None, timeout=HEALTH_TIMEOUT_SECONDS,
                    recorder=recorder, ok_statuses=(200, 503))
    if not isinstance(data.get("ok"), bool):
        raise BadReply(f"'ok' is not a boolean: {data.get('ok')!r}")
    return data


if __name__ == "__main__":
    import json
    import sys

    def _mock(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/factcg":
            n = len(json.loads(request.content)["pairs"])
            return httpx.Response(200, json={"scores": [0.9] * n, "seconds": 0.1})
        if request.url.path == "/granite":
            return httpx.Response(200, json={"supported": True, "raw": "<score> no </score>",
                                             "seconds": 1.0})
        return httpx.Response(200, json={"ok": True, "models": {}})

    records: list[dict] = []
    if "--live" not in sys.argv:
        TRANSPORT = httpx.MockTransport(_mock)
    t = time.perf_counter()
    print("health", json.dumps(health(recorder=records.append))[:300])
    print("factcg", factcg([("The vote was 7 to 2.", "The vote was 7 to 2."),
                            ("The vote was 7 to 2.", "The vote was 9 to 0.")],
                           recorder=records.append))
    g = granite("The vote was 7 to 2.", "The council voted 7 to 2.", recorder=records.append)
    print("granite", {k: g[k] for k in ("supported", "raw", "seconds")})
    assert len(records) == 3 and all(r["status"] == "ok" for r in records)
    print(f"verifiers OK ({'live' if TRANSPORT is None else 'mock'}, {time.perf_counter() - t:.1f}s)")
