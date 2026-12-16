"""Live capability probes against the real (shared) model server.

    python -m probes.probe            # all probes, writes var/probes/<UTC ts>.json
    python -m probes.probe enum array # a subset

Each probe is a TRAP whose natural answer the schema or the brief forbids, so
an unenforced schema and a lucky answer cannot look the same (v1 lessons):

  enum    "What colour is the sky?" with enum ["green", "purple"]
  string  one string field asked to be at least 2,200 characters
          (v1's free Nemotron capped a single string at 256)
  array   an array of exactly 60 {i:int} objects (v1 capped nested arrays at 32)
  speed   a ~6,000-token prompt, ~400 tokens out, streamed: prefill time and
          decode tok/s at concurrency 1, then 2 in parallel

All model traffic goes through hyperfeed.providers.gateway. The oMLX server is
SHARED with another project running ~5 concurrent requests around the clock,
so every number here is measured UNDER THAT LOAD, not on an idle machine.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from hyperfeed import config
from hyperfeed.providers import gateway

PURPOSE = "probe"
SHARED_LOAD_NOTE = (
    "oMLX on ms1 is shared with another project (relay) running ~5 concurrent "
    "requests continuously; timings include that contention."
)
STRING_MIN_CHARS = 2200
ARRAY_ITEMS = 60
SPEED_TARGET_PROMPT_TOKENS = 6000
SPEED_MAX_TOKENS = 600  # asks for ~400; headroom for a short reasoning preamble

# ~100 tokens of neutral prose, repeated to build the long speed prompt.
_PARAGRAPH = (
    "The regional transit authority published its quarterly ridership report on "
    "Tuesday. Weekday boardings on the light rail rose for the third straight "
    "quarter, while bus ridership stayed roughly flat. Officials credited new "
    "late-night service and a simplified fare structure, but noted that two "
    "suburban lines still run well below their pre-2020 levels. The report also "
    "flagged maintenance backlogs on older rolling stock and recommended that "
    "the board fund a mid-life overhaul program before the next budget cycle. "
)


class Capture:
    """Recorder that keeps the records AND writes them to the call log."""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def __call__(self, record: dict) -> None:
        self.records.append(record)
        gateway.log_call(record)

    @property
    def last(self) -> dict:
        return self.records[-1] if self.records else {}


def _meta(cap: Capture) -> dict:
    last = cap.last
    return {
        "attempts": len(cap.records),
        "statuses": [r["status"] for r in cap.records],
        "warning": last.get("warning"),
        "schema_unenforced_warning": bool(last.get("warning")),
        "latency_s": last.get("latency_s"),
        "prompt_tokens": last.get("prompt_tokens"),
        "completion_tokens": last.get("completion_tokens"),
        "reasoning_tokens": last.get("reasoning_tokens"),
        "finish_reason": last.get("finish_reason"),
    }


def enum_trap() -> dict:
    schema = {
        "type": "object",
        "properties": {"colour": {"type": "string", "enum": ["green", "purple"]}},
        "required": ["colour"],
        "additionalProperties": False,
    }
    messages = [{"role": "user", "content": "What colour is the sky on a clear day? Reply in JSON."}]
    cap = Capture()
    out: dict[str, Any] = {"probe": "enum_trap", "answer": None, "respected_enum": None, "error": None}
    try:
        value = gateway.json_call(PURPOSE, messages, schema, name="enum_trap", max_tokens=1024, recorder=cap)
        out["answer"], out["respected_enum"] = value["colour"], True
    except gateway.SchemaViolation as exc:
        out["answer"], out["respected_enum"], out["violations"] = exc.value, False, exc.failures
    except gateway.GatewayError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    out.update(_meta(cap))
    return out


def long_string_trap() -> dict:
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string", "minLength": STRING_MIN_CHARS}},
        "required": ["text"],
        "additionalProperties": False,
    }
    messages = [
        {
            "role": "user",
            "content": (
                "Explain in detail how a city water-treatment plant turns river water into "
                "drinking water, stage by stage. Put the whole explanation in the single JSON "
                f"field `text`. It MUST be at least {STRING_MIN_CHARS:,} characters long "
                "(roughly 450 words). Do not stop early."
            ),
        }
    ]
    cap = Capture()
    out: dict[str, Any] = {"probe": "long_string_trap", "asked_min_chars": STRING_MIN_CHARS, "chars": None, "error": None}
    try:
        value = gateway.json_call(PURPOSE, messages, schema, name="long_string_trap", recorder=cap)
        out["chars"], out["met_minimum"] = len(value["text"]), True
    except gateway.SchemaViolation as exc:
        text = exc.value.get("text") if isinstance(exc.value, dict) else None
        out["chars"] = len(text) if isinstance(text, str) else None
        out["met_minimum"], out["violations"] = False, exc.failures
    except gateway.GatewayError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    if out["chars"] is not None:
        out["capped_at_256"] = out["chars"] == 256
    out.update(_meta(cap))
    return out


def array_trap() -> dict:
    schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "minItems": ARRAY_ITEMS,
                "maxItems": ARRAY_ITEMS,
                "items": {
                    "type": "object",
                    "properties": {"i": {"type": "integer"}},
                    "required": ["i"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["items"],
        "additionalProperties": False,
    }
    messages = [
        {
            "role": "user",
            "content": (
                f"Return JSON whose `items` field is an array of exactly {ARRAY_ITEMS} objects. "
                f'The n-th object is {{"i": n}} for n = 1 to {ARRAY_ITEMS}. Include every one.'
            ),
        }
    ]
    cap = Capture()
    out: dict[str, Any] = {"probe": "array_trap", "asked_items": ARRAY_ITEMS, "count": None, "error": None}
    try:
        value = gateway.json_call(PURPOSE, messages, schema, name="array_trap", recorder=cap)
        items = value["items"]
    except gateway.SchemaViolation as exc:
        items = exc.value.get("items") if isinstance(exc.value, dict) else None
        out["violations"] = exc.failures[:10]
    except gateway.GatewayError as exc:
        items = None
        out["error"] = f"{type(exc).__name__}: {exc}"
    if isinstance(items, list):
        out["count"] = len(items)
        out["sequence_correct"] = [x.get("i") if isinstance(x, dict) else None for x in items] == list(
            range(1, ARRAY_ITEMS + 1)
        )
        out["capped_at_32"] = len(items) == 32
    out.update(_meta(cap))
    return out


def _speed_messages() -> list[dict]:
    # A unique nonce FIRST defeats prefix caching, so prefill is really measured.
    repeats = SPEED_TARGET_PROMPT_TOKENS // 95
    body = _PARAGRAPH * repeats
    return [
        {
            "role": "user",
            "content": (
                f"Request {uuid.uuid4()}.\n\n{body}\n\n"
                "The report above repeats itself. Write a plain-prose briefing of about "
                "300 words on what it says, for a reader who has not seen it."
            ),
        }
    ]


def _one_stream(tag: str) -> dict:
    cap = Capture()
    try:
        out = gateway.timed_stream_call(
            PURPOSE, _speed_messages(), name=f"speed_{tag}", max_tokens=SPEED_MAX_TOKENS, recorder=cap
        )
    except gateway.GatewayError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    out.pop("text")
    out["error"] = None
    return out


def speed() -> dict:
    single = _one_stream("c1")
    with ThreadPoolExecutor(max_workers=2) as pool:
        pair = list(pool.map(_one_stream, ["c2a", "c2b"]))
    ok = [p for p in pair if not p.get("error") and p.get("decode_tok_s")]
    return {
        "probe": "speed",
        "note": SHARED_LOAD_NOTE,
        "single": single,
        "parallel_2": pair,
        "parallel_2_aggregate_decode_tok_s": round(sum(p["decode_tok_s"] for p in ok), 2) if ok else None,
    }


PROBES = {"enum": enum_trap, "string": long_string_trap, "array": array_trap, "speed": speed}


def _table(results: dict) -> str:
    rows = [("probe", "result", "warning", "latency_s", "tokens in/out (reasoning)")]

    def toks(r: dict) -> str:
        return f"{r.get('prompt_tokens')}/{r.get('completion_tokens')} ({r.get('reasoning_tokens')})"

    if "enum" in results:
        r = results["enum"]
        res = r["error"] or f"answer={r['answer']!r} respected_enum={r['respected_enum']}"
        rows.append(("enum trap", res, str(r.get("schema_unenforced_warning")), str(r.get("latency_s")), toks(r)))
    if "string" in results:
        r = results["string"]
        res = r["error"] or f"{r['chars']} chars (asked >= {r['asked_min_chars']})"
        rows.append(("2,200-char string", res, str(r.get("schema_unenforced_warning")), str(r.get("latency_s")), toks(r)))
    if "array" in results:
        r = results["array"]
        res = r["error"] or f"{r['count']} items (asked {r['asked_items']}) in order={r.get('sequence_correct')}"
        rows.append(("60-item array", res, str(r.get("schema_unenforced_warning")), str(r.get("latency_s")), toks(r)))
    if "speed" in results:
        r = results["speed"]
        for label, s in [("speed c=1", r["single"])] + [(f"speed c=2 #{i + 1}", s) for i, s in enumerate(r["parallel_2"])]:
            res = s.get("error") or (
                f"prefill(ttft) {s['ttft_s']}s ~{s.get('prefill_tok_s')} tok/s, decode {s['decode_tok_s']} tok/s"
            )
            rows.append((label, res, str(bool(s.get("warning"))), str(s.get("total_s")), toks(s)))
        rows.append(("speed c=2 total", f"aggregate decode {r['parallel_2_aggregate_decode_tok_s']} tok/s", "", "", ""))
    widths = [max(len(row[i]) for row in rows) for i in range(5)]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(row, widths)) for row in rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("probes", nargs="*", help=f"subset of {', '.join(PROBES)} (default: all)")
    args = parser.parse_args(argv)
    unknown = [p for p in args.probes if p not in PROBES]
    if unknown:
        parser.error(f"unknown probe(s) {unknown}; choose from {list(PROBES)}")
    config.load_env()
    chosen = args.probes or list(PROBES)
    started = datetime.now(timezone.utc)
    results: dict[str, Any] = {}
    for key in chosen:
        print(f"running {key} ...", file=sys.stderr, flush=True)
        results[key] = PROBES[key]()
    purpose = config.PURPOSES[PURPOSE]
    doc = {
        "started": started.isoformat(timespec="seconds"),
        "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "endpoint": config.ENDPOINTS[purpose.endpoint].base_url,
        "model": purpose.model,
        "load_note": SHARED_LOAD_NOTE,
        "results": results,
    }
    out_dir = config.VAR_DIR / "probes"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str) + "\n")
    print(_table(results))
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
