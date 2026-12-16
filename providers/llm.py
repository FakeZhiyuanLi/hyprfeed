"""All model calls. The ONLY module that imports a model SDK.

Stages call json_call() with a PURPOSE — "rank", "report", "draft", "check" —
never a model name. config.MODELS maps purpose to (model, reasoning_effort),
so re-pointing a stage at a different model is a config edit and no stage
changes.

The client is built from base_url + model + key and knows nothing about any
particular vendor. A self-hosted vLLM or SGLang deployment exposes the same
OpenAI-compatible interface, so migrating off a hosted provider is a change
to config.BASE_URL and the slugs, and nothing more.

Every call leaves two traces:
  - one line in costs.jsonl (timestamp, run_id, purpose, model, tokens, cost)
  - the full prompt and raw response in runs/<run_id>/llm/<NN>-<purpose>.json,
    so a bad script can be traced to the exact prompt that produced it.

Prompt caching is automatic on repeated prefixes, so the stable instructions
go in a system message and the per-run material in the user message. The
cached fraction is reported in usage and costed at the cached rate.
"""

import datetime as _dt
import json
import logging
import os
import re
import time

import openai

import config
from storage import runs

log = logging.getLogger(__name__)

_client_instance: openai.OpenAI | None = None


class LLMError(RuntimeError):
    """A model call failed after retries, or returned unusable output."""


class DegenerateResponse(LLMError):
    """The model emitted a body that is almost entirely whitespace.

    Free endpoints fall into this. One returned `{` followed by 1,475,776
    characters of whitespace — the full 65,536-token ceiling, with
    `reasoning_content` empty, so none of it was thinking. Another did the
    same after `{"scores": [`. Which models is config's business; that it
    happens at all is this module's.

    It arrives as finish_reason "length", which reads as "the answer did not
    fit" and sends the operator to raise MAX_TOKENS — buying nothing but more
    whitespace. The two cases must be told apart before that advice is given,
    and this one is retryable.
    """


class EmptyResponse(LLMError):
    """The provider answered HTTP 200 with no content.

    A free endpoint signals its own failures in the BODY, not the status: a
    Nemotron Ultra free call returns finish_reason "error" and a null
    message about one time in five, having billed output tokens. There is no
    exception to catch and finish_reason is not "length", so without this
    the call falls through to json.loads(None) and dies as "returned
    non-JSON" — blaming the model for a transport failure that a retry
    clears.
    """


def _client() -> openai.OpenAI:
    global _client_instance
    if _client_instance is None:
        key = os.environ.get(config.API_KEY_ENV)
        if not key:
            raise LLMError(f"{config.API_KEY_ENV} is not set; add it to .env")
        _client_instance = openai.OpenAI(
            base_url=config.BASE_URL, api_key=key,
            timeout=config.REQUEST_TIMEOUT_SECONDS,
            # THE SDK RETRIES TOO, twice by default, and its attempts sit
            # INSIDE ours: one json_call attempt became three HTTP attempts of
            # up to 300s each, so a "300 second timeout" logged 446s and a
            # single story burned forty minutes across five attempts. This
            # module owns the retry policy — backoff, the 429 switch, the
            # fallback — and two policies fighting is worse than either.
            max_retries=0)
    return _client_instance


# A fenced body: ```json\n{...}\n``` wrapping the WHOLE response, nothing else
# outside it. Anchored at both ends on purpose — a fence around part of the
# body means the model wrote prose as well, which is a real violation and must
# still fail.
_JSON_FENCE_RE = re.compile(r"\A\s*```(?:json)?\s*\n(?P<body>.*?)\n?\s*```\s*\Z",
                            re.DOTALL | re.IGNORECASE)


def _strip_json_fence(text: str, model: str, purpose: str) -> str:
    """Unwrap a markdown code fence around an otherwise valid JSON body.

    A free endpoint honours `response_format` as advice, not as a contract:
    the writer's endpoint returned a fenced body for 'draft' in the same run
    where its 'rank' call came back bare, at finish_reason "stop" and well
    inside max_tokens. The JSON inside conformed to the schema, so losing the
    run over the wrapper is the wrong trade — but it is a provider defect, so
    it is logged every time rather than normalised in silence. The model name
    is deliberately absent here: which model writes is config's business.
    """
    match = _JSON_FENCE_RE.match(text)
    if not match:
        return text
    log.warning("%s wrapped its %r response in a markdown fence despite a "
                "json_schema response_format; unwrapping", model, purpose)
    return match.group("body")


def fallback_for(purpose: str) -> tuple[str, str] | None:
    """The second choice for a purpose, if it has one."""
    return config.FALLBACKS.get(purpose)


def _switch_to_fallback(purpose: str, model: str, fell_back_from: str | None,
                        attempt: int, because: str):
    """The ONE place a purpose changes model mid-call.

    Two faults switch — a 429, and a primary that answered nothing — and each
    used to do it inline. The blocks were identical but for the trigger and
    the log line, which is how the budget refill came to be written twice: a
    switch that forgot it left the second model running on whatever the first
    had not spent. Returning the whole new state means neither caller can
    refill it differently, and neither can skip it.

    Returns (fell_back_from, (model, effort), budget), or None when there is
    nothing to switch to — already switched once, or no fallback configured.
    A SECOND 429 means the fallback is busy too, and there is nothing left.
    """
    if fell_back_from is not None:
        return None
    second = fallback_for(purpose)
    if second is None:
        return None
    log.warning("%s %s for %r; falling back to %s",
                model, because, purpose, second[0])
    # A FULL budget from here. The second model's chances must not depend on
    # how many attempts the first happened to use.
    return model, second, attempt + 1 + config.LLM_MAX_RETRIES


def _resolve(purpose: str) -> tuple[str, str]:
    try:
        return config.MODELS[purpose]
    except KeyError:
        raise LLMError(
            f"unknown purpose {purpose!r}; config.MODELS defines "
            f"{sorted(config.MODELS)}") from None


def cost_usd(model: str, tokens: dict) -> float:
    """Price one call from config.PRICES, charging the cached fraction of the
    input at the cached rate."""
    price = config.PRICES.get(model)
    if not price:
        return 0.0
    cached = tokens.get("cached_input", 0)
    fresh_input = max(0, tokens["input"] - cached)
    return round((fresh_input * price["input"]
                  + cached * price["cached_input"]
                  + tokens["output"] * price["output"]) / 1_000_000, 8)


def _usage_tokens(usage) -> dict:
    details = getattr(usage, "prompt_tokens_details", None)
    return {
        "input": getattr(usage, "prompt_tokens", 0) or 0,
        "output": getattr(usage, "completion_tokens", 0) or 0,
        "total": getattr(usage, "total_tokens", 0) or 0,
        "cached_input": (getattr(details, "cached_tokens", 0) or 0) if details else 0,
    }


def _is_upstream_provider_fault(error: Exception) -> bool:
    """A 400 that came from the UPSTREAM provider, not from our request.

    A free slug is multiplexed across several providers, and a sick one
    rejects with its own error wrapped in a 400: `"Provider returned error"`
    with a `provider_name` in the metadata. The identical request succeeds on
    the next provider, so this is transient — but a 400 for a request we
    genuinely built wrong must still fail immediately, which is why this
    matches the wrapper text rather than the status alone.
    """
    if getattr(error, "status_code", None) != 400:
        return False
    return "provider returned error" in str(error).lower()


# A body this sparse is a decode failure, not an answer. A real JSON payload
# runs well above half non-whitespace even when pretty-printed; the observed
# degenerate bodies were under one part in a thousand.
_DEGENERATE_MIN_CHARS = 2000
_DEGENERATE_CONTENT_RATIO = 0.1


def _is_degenerate(text: str | None) -> bool:
    """Almost nothing but whitespace, and long enough that that is deliberate."""
    if not text or len(text) < _DEGENERATE_MIN_CHARS:
        return False
    return len("".join(text.split())) / len(text) < _DEGENERATE_CONTENT_RATIO


def _is_out_of_capacity(error: Exception) -> bool:
    """A 429: this endpoint has nothing left to give right now.

    Retrying the SAME model is what the backoff loop would do, and it is
    wrong here — capacity does not return in two seconds. A purpose with a
    fallback switches; one without still raises.
    """
    return getattr(error, "status_code", None) == 429


def _is_retryable(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    return (status is not None and 500 <= status < 600) \
        or _is_upstream_provider_fault(error) \
        or isinstance(error, (openai.APIConnectionError, openai.APITimeoutError,
                              EmptyResponse, DegenerateResponse))


def _provider_of(response) -> str | None:
    """Which upstream actually served this call.

    A free slug is ONE NAME IN FRONT OF SEVERAL PROVIDERS, and they do not
    fail alike: `_is_upstream_provider_fault` already treats a 400 from a sick
    one as transient because the identical request succeeds on the next. The
    empty bodies were never attributable the same way, because nothing
    recorded who answered — 26 failed transcripts said only that Nemotron
    returned nothing. OpenRouter puts the name in a non-standard top-level
    field, so it arrives as a pydantic extra rather than an attribute.
    """
    direct = getattr(response, "provider", None)
    if isinstance(direct, str):
        return direct
    extra = getattr(response, "model_extra", None) or {}
    value = extra.get("provider")
    return value if isinstance(value, str) else None


def _record_failed_call(run, label, purpose, model, effort, temperature,
                        max_tokens, system, prompt, schema, choice, response):
    """Write a transcript for a response that is about to raise.

    Best-effort: this runs on the failure path, and a logging problem must
    never replace the real error with its own.
    """
    try:
        body = getattr(getattr(choice, "message", None), "content", None)
        run.write_llm_log(f"{label}-FAILED", {
            "purpose": purpose, "model": model, "reasoning_effort": effort,
            "temperature": temperature, "max_tokens": max_tokens,
            "system": system, "prompt": prompt, "schema": schema,
            "finish_reason": getattr(choice, "finish_reason", None),
            "provider": _provider_of(response),
            "response_text": body,
            "response_chars": len(body) if body else 0,
            "tokens": _usage_tokens(response.usage) if response.usage else {},
            "failed": True,
        })
    except Exception:  # pragma: no cover - never mask the real failure
        pass


def model_for(purpose: str) -> str:
    """The model slug a purpose runs on.

    Exists so a caller can RECORD which model made a decision without reading
    config.MODELS itself — `test_no_module_references_model_constants_outside_config`
    keeps that literal in one place, and a provenance field is not a reason to
    put it in two.
    """
    return _resolve(purpose)[0]


def json_call(purpose: str, prompt: str, schema: dict, *, run,
              temperature: float = config.DEFAULT_TEMPERATURE,
              system: str | None = None, label: str | None = None):
    """Make one structured-output call for `purpose` and return parsed JSON.

    purpose selects the model via config.MODELS. label only names the
    transcript file — callers making several calls for one purpose (bench
    variants, check retries) pass it to keep the transcripts apart, and it
    never affects which model runs.

    schema is a plain JSON Schema dict, sent as a strict json_schema response
    format — NOT json_object, which means "any valid JSON" and silently drops
    schema enforcement while finish_reason stays "stop".
    """
    model, effort = _resolve(purpose)
    fell_back_from = None
    max_tokens = config.MAX_TOKENS.get(purpose, config.DEFAULT_MAX_TOKENS)
    messages = []
    if system:
        # Stable prefix first: prompt caching keys on the leading tokens.
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    response = None
    # A purpose with somewhere else to go gives the primary a short budget;
    # one with nowhere to go uses the full one, because waiting is all it has.
    #
    # ABSOLUTE, not per-model: `budget` is the total number of attempts this
    # call may make, counted from attempt 0, and switching models REFILLS it.
    # A per-model budget compared against a running attempt counter gave the
    # fallback only whatever the primary had left — and the flag that patched
    # over that was READ at the top of this loop while being ASSIGNED in only
    # one of the two switch branches, so a primary that answered nothing and
    # then hit a 429 raised UnboundLocalError here instead of falling back.
    # That is a NameError, which segment.py re-raises as a code bug, so it
    # killed the whole briefing rather than dropping one story: the exact
    # outcome the fallback exists to prevent.
    budget = (config.RETRIES_BEFORE_FALLBACK if fallback_for(purpose)
              else config.LLM_MAX_RETRIES)
    attempt = -1
    while True:
        attempt += 1
        if attempt >= budget:
            break
        started = None
        try:
            # BEFORE the request, never after. This is the longest thing the
            # pipeline does, and logging only on return means a stalled call
            # and a slow one look identical: silence. The line names what is
            # blocking so a tail of the log answers "where is it stuck".
            # Against the BUDGET, which a fallback refills — not against
            # LLM_MAX_RETRIES, which the counter now legitimately passes.
            attempt_note = (f" attempt {attempt + 1}/{budget}"
                            if attempt else "")
            log.info("→ %s: %s effort=%s max_tokens=%s prompt=%s chars%s",
                     label or purpose, model, effort, max_tokens,
                     f"{len(prompt):,}", attempt_note)
            started = time.perf_counter()
            response = _client().chat.completions.create(
                model=model,
                messages=messages,
                response_format={"type": "json_schema",
                                 "json_schema": {"name": purpose.replace("-", "_"),
                                                 "schema": schema}},
                reasoning_effort=effort,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            # A provider-side failure arrives as a 200 with an empty body, so
            # it has to be detected here rather than caught. Retryable.
            first = response.choices[0] if response.choices else None
            # `.message` ITSELF CAN BE NULL, not only its content. The fault
            # this module already documents — HTTP 200, finish_reason "error",
            # null message — parses into a choice whose `message` is None,
            # because the SDK constructs responses without validating them.
            # Reading `.content` off that raised AttributeError, which is one
            # of the four exceptions segment.py re-raises as a code bug: the
            # whole briefing died on the exact fault the fallback exists to
            # absorb. Read the body through getattr ONCE and test that.
            body = getattr(getattr(first, "message", None), "content", None)
            finish = getattr(first, "finish_reason", None)
            # RECORD THE FAILURE BEFORE RAISING. Both checks below raise, and
            # the transcript is written much further down — so the responses
            # most worth studying, the empty and the degenerate ones, were the
            # only ones never saved. Diagnosing them meant reading log lines
            # because the evidence did not exist on disk.
            if body is None or finish == "error" or _is_degenerate(body):
                _record_failed_call(run, label or purpose, purpose, model,
                                    effort, temperature, max_tokens, system,
                                    prompt, schema, first, response)
            if body is None or finish == "error":
                raise EmptyResponse(
                    f"{model} returned an empty body for {purpose!r} "
                    f"(finish_reason={finish!r})")
            # Checked BEFORE the truncation error below, which would otherwise
            # blame max_tokens for a body that carries no answer at all.
            if _is_degenerate(body):
                raise DegenerateResponse(
                    f"{model} returned {len(body):,} "
                    f"characters of near-pure whitespace for {purpose!r} "
                    f"(finish_reason={finish!r}) — a decode "
                    "failure, not an answer. Raising MAX_TOKENS buys more "
                    "whitespace.")
            log.info("← %s: %.1fs, %s in / %s out, finish=%s",
                     label or purpose, time.perf_counter() - started,
                     f"{_usage_tokens(response.usage).get('input', 0):,}",
                     f"{_usage_tokens(response.usage).get('output', 0):,}",
                     first.finish_reason)
            break
        except Exception as e:
            if started is not None:
                # How long it burned before failing: a timeout that fires at
                # the ceiling and a refusal that returns instantly are very
                # different faults wearing the same exception.
                log.warning("✗ %s failed after %.1fs: %s",
                            label or purpose, time.perf_counter() - started,
                            type(e).__name__)
            # 402 is not a transient failure and must not be retried. The
            # provider reserves max_tokens against the account balance BEFORE
            # running the call, so a purpose whose typical answer is a few
            # hundred tokens still fails on a ceiling sized for reasoning.
            # The fix is credit, never a smaller ceiling: MAX_TOKENS is sized
            # for the reasoning, and undersizing it truncates mid-JSON.
            # OUT OF CAPACITY: switch models rather than wait. Only once —
            # a second 429 means the fallback is busy too, and there is
            # nothing left to try.
            # OUT OF CAPACITY: switch models rather than wait.
            if _is_out_of_capacity(e):
                switched = _switch_to_fallback(purpose, model, fell_back_from,
                                               attempt, "is out of capacity")
                if switched is not None:
                    fell_back_from, (model, effort), budget = switched
                    continue
            if getattr(e, "status_code", None) == 402:
                raise LLMError(
                    f"{model} refused the {purpose!r} call: the account balance "
                    f"cannot cover the {max_tokens}-token reservation that "
                    f"config.MAX_TOKENS[{purpose!r}] asks for. Add credit rather "
                    f"than lowering the ceiling. ({e})") from e
            if not _is_retryable(e) or attempt >= budget - 1:
                # THE PRIMARY HAS NOTHING LEFT TO GIVE. An empty body is the
                # provider returning nothing, not the model writing badly, so
                # switching is right here where switching on bad output would
                # hide a fault behind a second model. One story hit five
                # empties in a row and killed a run that had four good
                # reports already paid for.
                switched = _switch_to_fallback(
                    purpose, model, fell_back_from, attempt,
                    f"answered nothing after {attempt + 1} attempts") \
                    if _is_retryable(e) else None
                if switched is not None:
                    fell_back_from, (model, effort), budget = switched
                    continue
                raise
            wait = min(config.LLM_BACKOFF_CAP_SECONDS,
                       config.LLM_BACKOFF_BASE_SECONDS * 2 ** attempt)
            log.warning("%s from %s (attempt %d/%d): backing off %.1fs",
                        getattr(e, "status_code", type(e).__name__), model,
                        attempt + 1, budget, wait)
            time.sleep(wait)
    if response is None:  # pragma: no cover - loop always breaks or raises
        raise LLMError(f"no response from {model} after {config.LLM_MAX_RETRIES} attempts")

    choice = response.choices[0]
    tokens = _usage_tokens(response.usage)
    cost = cost_usd(model, tokens)
    transcript_path = run.write_llm_log(label or purpose, {
        "purpose": purpose,
        "model": model,
        # Which model actually answered, and what it replaced. Without this a
        # transcript cannot say why two runs of the same purpose read
        # differently.
        "fell_back_from": fell_back_from,
        "reasoning_effort": effort,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "system": system,
        "prompt": prompt,
        "schema": schema,
        "finish_reason": choice.finish_reason,
        # WHICH UPSTREAM ANSWERED. The slug is shared across providers that
        # fail at different rates, so a transcript without this cannot say
        # whether a bad day was the model or the machine it landed on.
        "provider": _provider_of(response),
        "response_text": choice.message.content,
        "reasoning_content": getattr(choice.message, "reasoning_content", None),
        "tokens": tokens,
        "cost_usd": cost,
    })
    runs.append_jsonl(config.COSTS_FILE, {
        "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "run_id": run.run_id,
        "purpose": purpose,
        "model": model,
        "tokens": tokens,
        "cost_usd": cost,
    })

    # Truncated output is invalid JSON, and the failure is worth naming
    # precisely: it means max_tokens was too small, not that the model erred.
    if choice.finish_reason == "length":
        raise LLMError(
            f"{model} hit the {max_tokens}-token ceiling for {purpose!r} and was "
            f"truncated mid-output (transcript: {transcript_path}). Raise "
            f"config.MAX_TOKENS[{purpose!r}] — reasoning tokens count against it.")

    try:
        return json.loads(_strip_json_fence(choice.message.content, model, purpose))
    except (TypeError, json.JSONDecodeError) as e:
        raise LLMError(
            f"{model} returned non-JSON for {purpose!r} "
            f"(finish_reason={choice.finish_reason}, transcript: {transcript_path}): {e}"
        ) from e


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    print(f"base_url: {config.BASE_URL}")
    for purpose, (model, effort) in config.MODELS.items():
        price = config.PRICES[model]
        free = " FREE" if price["input"] == price["output"] == 0 else ""
        print(f"  {purpose:7} -> {model:42} effort={effort:6} "
              f"${price['input']}/${price['output']} per Mtok "
              f"(cached ${price['cached_input']}, as of {price['as_of']}){free}")

    # Every model in MODELS must be priced, or costs.jsonl silently under-reports.
    for purpose, (model, _) in config.MODELS.items():
        assert model in config.PRICES, f"no price for {model} ({purpose})"

    tokens = {"input": 10_000, "output": 1_000, "cached_input": 9_000, "total": 11_000}
    # Costed against a SYNTHETIC price, injected here and removed again.
    # Every model the pipeline runs is free, so costing a real one proves
    # nothing about the arithmetic — and config must not keep a paid slug
    # around just to exercise it, because MODELS could then reach for it.
    priced = "test/priced-model"
    config.PRICES[priced] = {"input": 0.95, "output": 4.00, "cached_input": 0.16,
                             "as_of": "test", "source": "synthetic"}
    try:
        expected = (1_000 * 0.95 + 9_000 * 0.16 + 1_000 * 4.00) / 1_000_000
        assert abs(cost_usd(priced, tokens) - expected) < 1e-9
        print(f"\ncosting with 90% cache hit: ${cost_usd(priced, tokens):.6f} "
              f"(vs ${cost_usd(priced, dict(tokens, cached_input=0)):.6f} "
              "uncached) — synthetic prices; the pipeline itself is all free")
    finally:
        del config.PRICES[priced]

    # A free endpoint costs nothing, which must read as an explicit 0.0 price
    # rather than as an unpriced model: cost_usd returns 0.0 for both, so the
    # assertion above cannot tell them apart and this one does.
    for _purpose, (_model, _) in config.MODELS.items():
        assert _model in config.PRICES, f"free models still need a price entry: {_model}"
        assert cost_usd(_model, tokens) == 0.0, f"{_model} is not free"

    try:
        _resolve("nonexistent")
    except LLMError as e:
        print(f"unknown purpose rejected: {e}")
    print("llm OK (no live call made; json_call needs "
          f"{config.API_KEY_ENV})")
