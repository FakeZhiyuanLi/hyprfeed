"""The eval harness: frozen story packets through extract -> write -> verify.

Run on ms1 in ~/code/hyperfeed (docs/eval.md):

    python -m hyperfeed.eval.harness run [--samples N] [--packets id,id] [--tags t,t]
                                         [--mutations]
    python -m hyperfeed.eval.harness promote RUN_ID [--force]
    python -m hyperfeed.eval.harness diff RUN_ID [--against golden|RUN_ID]
    python -m hyperfeed.eval.harness report RUN_ID
    python -m hyperfeed.eval.harness selfcheck

RUN_ID may be "latest". A run writes config.EVAL_DIR/runs/<UTC run id>/:

    manifest.json           arguments, config snapshot and its hash (written first)
    packets/<id>.json       one per packet and sample (sample k > 1: <id>.s<k>.json)
    calls.jsonl             every model call record, prompts stripped
    summary.json            metrics (medians over samples when --samples > 1)

Per packet: extract(source) -> facts; a "full" variant from the ok facts;
for a packet with prior_facts also an "update" variant offered only the facts
that are NEW (see is_new); each variant is written then verified. The
reader's answers (stages/verify.py) are kept per packet for the whole run: an
unchanged line, with the same line before it, is asked about once however many
variants, samples and mutations carry it. Runs made before the reader carry
FactCG scores and Granite verdicts instead, and every command still reads them.

With --mutations the verified full variant's surviving sentences are mutated
(eval.mutations.mutate_all, `other` = a different story's packet) and ONLY the
verification runs on each mutated variant: the repair call is refused, so a
mutation counts as caught when round one deletes the mutated sentence or adds
a story-level blocking defect. An unmutated CONTROL verification of the same
sentences runs first; a mutation whose original sentence already failed in the
control is "confounded" and left out of recall, because nothing about the
mutation can be learned from it. So is one that only a FAILED model reply
blocked: nobody read it, and it is recorded as an error.

Fails closed: a stage that raises leaves its story dropped as
"error:<kind>"; TypeError, AttributeError, KeyError and NameError mean the
code is wrong and stop the run (v1: name the exceptions that mean YOUR code is
wrong, never the ones that mean theirs is).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import statistics
import sys
import threading
import time
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from hyperfeed import config
from hyperfeed.checks import numbers
from hyperfeed.eval import mutations as mutation_lib
from hyperfeed.eval import packets as packet_lib
from hyperfeed.providers import gateway
from hyperfeed.records import BYLINE_SPAN_ID, Fact, Packet, Span, Variant, check_spans, to_dict
from hyperfeed.stages import extract as extract_stage
from hyperfeed.stages import verify as verify_stage
from hyperfeed.stages import write as write_stage
from hyperfeed.storage import files

# The code is wrong: these always reach the operator (v1 run36/run40).
CODE_BUGS = (TypeError, AttributeError, KeyError, NameError)

# Update novelty. A fact is NOT new when some prior fact carries the same
# figures (both ways, numbers.same_figure) AND the two share at least this
# fraction of the SMALLER fact's content words. The smaller side, because
# today's article restates yesterday's note with more detail: the live Asana
# run scored "$12,000 compared with Asana's roughly $6 million estimate for
# the previous staffing plan" at 25% of its own words against the prior
# "AI solution cost $12,000 compared to $6 million for staffing" and called
# it news. Content words: lowercase alphanumeric tokens of 3+ characters, not
# stopwords, not bare digits, a trailing plural "s" dropped, cut to a
# 5-character prefix so "applied"/"applications" and "cost"/"costs" match
# (v1: match on a PREFIX, not a stem).
NOVELTY_MIN_SHARED = 0.60
NOVELTY_PREFIX = 5
_NOVELTY_STOP = frozenset("""
the and for with from that this these those its their his her has have had was were
are been being will would can could may might should into onto over under about
after before than then also just more most less such said says say according not
but its it's one two new now per via who whom which what when where while
""".split())

# Promotion rule: no safety metric worse, drop rate up by at most this much.
DROP_RATE_SLACK = 0.05
# Blocking checks that a MODEL made (everything else is deterministic).
# causal_link: runs before the reader judged every line.
MODEL_CHECKS = frozenset({"entailment", "context_claim", "transition_claim", "decontext_failed",
                          "causal_link"})
# A deterministic check that blocks only when the reader refuses the line: the
# reader's catch, whenever it was asked (verdicts["reader"]).
ALARM_CHECKS = frozenset({verify_stage.ALARM_CHECK})
HIST_BINS = 10                # the FactCG scores of runs before the reader

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class HarnessError(Exception):
    """A run that cannot start or a run id that does not exist."""


def _log(msg: str) -> None:
    # Flushed: a redirected log is block-buffered and a running eval looks hung (v1).
    print(msg, flush=True)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ================================================================= novelty


def content_words(text: str) -> set[str]:
    words = set()
    for tok in _TOKEN_RE.findall((text or "").lower().replace("’", "'")):
        if len(tok) < 3 or tok.isdigit() or tok in _NOVELTY_STOP:
            continue
        if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        words.add(tok[:NOVELTY_PREFIX])
    return words


def same_figures(a: str, b: str) -> bool:
    """Every figure in each text has a same_figure match in the other."""
    fa, fb = numbers.figures_in(a), numbers.figures_in(b)
    return (all(any(numbers.same_figure(x, y) for y in fb) for x in fa)
            and all(any(numbers.same_figure(y, x) for x in fa) for y in fb))


def matching_prior(fact: Fact, prior_facts: Iterable[Fact]) -> str | None:
    """The id of the prior fact this fact repeats, or None when it is new."""
    words = content_words(fact.text)
    for prior in prior_facts:
        if not same_figures(fact.text, prior.text):
            continue
        theirs = content_words(prior.text)
        smaller = min(len(words), len(theirs))
        shared = (len(words & theirs) / smaller) if smaller else float(words == theirs)
        if shared >= NOVELTY_MIN_SHARED:
            return prior.id
    return None


def is_new(fact: Fact, prior_facts: Iterable[Fact]) -> bool:
    return matching_prior(fact, prior_facts) is None


# ================================================================ recording


class CallLog:
    """The recorder handed to every gateway call. Tags each record with the
    packet and stage, keeps a slim copy (no prompts or bodies) for the run, and
    forwards the full record to the project call log. The reader calls it from
    several threads."""

    SLIM_DROP = ("request_messages", "response_text")

    def __init__(self, run_dir: Path | None, forward: Callable[[dict], None] | None):
        self.run_dir = run_dir
        self.forward = forward
        self.records: list[dict] = []
        self.packet = ""
        self.stage = ""
        self._lock = threading.Lock()

    def __call__(self, rec: dict) -> None:
        full = dict(rec, harness_packet=self.packet, harness_stage=self.stage)
        slim = {k: v for k, v in full.items() if k not in self.SLIM_DROP}
        self.records.append(slim)
        if self.forward is not None:
            self.forward(full)
        if self.run_dir is not None:
            with self._lock:
                files.append_jsonl(self.run_dir / "calls.jsonl", slim)


def usage_of(records: list[dict]) -> dict:
    """Per purpose: attempts, ok attempts, tokens and seconds."""
    out: dict[str, dict] = {}
    for r in records:
        u = out.setdefault(r.get("purpose") or "?", {"attempts": 0, "ok": 0, "prompt_tokens": 0,
                                                     "completion_tokens": 0, "seconds": 0.0})
        u["attempts"] += 1
        u["ok"] += r.get("status") == "ok"
        u["prompt_tokens"] += r.get("prompt_tokens") or 0
        u["completion_tokens"] += r.get("completion_tokens") or 0
        u["seconds"] = round(u["seconds"] + (r.get("latency_s") or 0.0), 3)
    return out


class RepairRefused(gateway.BadJSON):
    """Mutation scoring measures DETECTION: verify's repair call is refused
    with a bad-output error, which verify records and moves past."""


def bind_call(call: Callable, recorder: Callable, *, refuse_repair: bool = False) -> Callable:
    def bound(purpose, messages, schema, *, name, **kw):
        if refuse_repair and name == "repair":
            raise RepairRefused("repair disabled: mutation scoring measures detection only", "")
        return call(purpose, messages, schema, name=name, recorder=recorder, **kw)
    return bound


# ================================================================== config


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def config_snapshot() -> dict:
    """Everything a result depends on that is not the packet: models,
    thresholds, prompt text (hashed), stage constants, harness rules."""
    return {
        "purposes": {k: asdict(v) for k, v in sorted(config.PURPOSES.items())},
        "thresholds": {
            "CITATION_WINDOW": config.CITATION_WINDOW,
            "MAX_FACTS_PER_STORY": config.MAX_FACTS_PER_STORY,
            "MIN_FACT_SENTENCES": config.MIN_FACT_SENTENCES,
            "MAX_STORY_SENTENCES": config.MAX_STORY_SENTENCES,
        },
        "prompts": {
            "extract.SYSTEM_PROMPT": _sha(extract_stage.SYSTEM_PROMPT),
            "write.SYSTEM_PROMPT": _sha(write_stage.SYSTEM_PROMPT),
            "write.UPDATE_RULES": _sha(write_stage.UPDATE_RULES),
            "verify.CLASSIFY_SYSTEM": _sha(verify_stage.CLASSIFY_SYSTEM),
            "verify.REPAIR_SYSTEM": _sha(verify_stage.REPAIR_SYSTEM),
            "verify.READER_SYSTEM": _sha(verify_stage.READER_SYSTEM),
            "verify.READER_SCHEMA": _sha(json.dumps(verify_stage.READER_SCHEMA, sort_keys=True)),
        },
        "stages": {
            "extract.SPAN_TOKEN_BUDGET": extract_stage.SPAN_TOKEN_BUDGET,
            "extract.EXTRACT_ATTEMPTS": extract_stage.EXTRACT_ATTEMPTS,
            "write.WRITE_ATTEMPTS": write_stage.WRITE_ATTEMPTS,
            "verify.ECHO_MIN_CHARS": verify_stage.ECHO_MIN_CHARS,
        },
        "harness": {
            "NOVELTY_MIN_SHARED": NOVELTY_MIN_SHARED,
            "NOVELTY_PREFIX": NOVELTY_PREFIX,
            "mutation_seed": mutation_lib.DEFAULT_SEED,
            "mutation_classes": sorted(mutation_lib.MUTATORS),
        },
    }


def config_hash(snapshot: dict) -> str:
    return _sha(json.dumps(snapshot, sort_keys=True, default=str))


# ==================================================================== paths


def runs_dir() -> Path:
    return config.EVAL_DIR / "runs"


def golden_path() -> Path:
    return config.EVAL_DIR / "golden.json"


def _present(path: Path) -> bool:
    return bool(files.list_files(path.parent, path.name))


def resolve_run(run_id: str) -> Path:
    if run_id == "latest":
        dirs = list(files.iter_dirs(runs_dir()))
        if not dirs:
            raise HarnessError(f"no runs under {runs_dir()}")
        return dirs[-1]
    path = runs_dir() / run_id
    if not _present(path):
        raise HarnessError(f"no run {run_id!r} under {runs_dir()}")
    return path


def _new_run_id() -> str:
    base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id, n = base, 1
    while _present(runs_dir() / run_id):
        n += 1
        run_id = f"{base}-{n}"
    return run_id


# =================================================================== a story


def _kind(exc: BaseException) -> str:
    return str(getattr(exc, "kind", "") or type(exc).__name__)


def _error(stage: str, exc: BaseException) -> dict:
    return {"stage": stage, "kind": _kind(exc), "detail": f"{type(exc).__name__}: {exc}"[:500]}


def _detail(variant: dict) -> dict:
    try:
        d = json.loads(variant.get("detail") or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


class _Context:
    def __init__(self, *, call, calls: CallLog, with_mutations: bool,
                 all_packets: list[Packet]):
        self.call = bind_call(call, calls)
        self.scoring_call = bind_call(call, calls, refuse_repair=True)
        self.reader_memos: dict[str, dict] = {}  # packet id -> the reader's answers
        self.calls = calls
        self.with_mutations = with_mutations
        self.all_packets = all_packets
        self.published = ""  # the packet in hand's publication date (set by run_packet)
        self.article_text = ""  # and its whole text: a stat callout states a figure flat
        self.title = ""
        self.reader_memo: dict = {}


class _Stage:
    def __init__(self, ctx: _Context, timings: dict, name: str):
        self.ctx, self.timings, self.name = ctx, timings, name

    def __enter__(self):
        self.ctx.calls.stage = self.name
        self.t = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.timings[self.name] = round(self.timings.get(self.name, 0.0) + time.monotonic() - self.t, 3)
        self.ctx.calls.stage = ""
        return False


def _verify(variant: Variant, facts: dict[str, Fact], spans: dict[int, Span], ctx: _Context,
            *, call=None, memo: dict | None = None) -> Variant:
    return verify_stage.verify_variant(
        variant, facts, spans, call=call or ctx.call,
        title=ctx.title, published=ctx.published, article_text=ctx.article_text,
        reader_memo=ctx.reader_memo if memo is None else memo)


def _variant(kind: str, story_id: str, offered: list[Fact], title: str, facts: dict[str, Fact],
             spans: dict[int, Span], ctx: _Context, timings: dict,
             source=None) -> tuple[Variant, bool]:
    """Write then verify one variant. Returns (variant, drafted). `source`
    (its genre and byline) decides the story's frame (fix7/frame)."""
    with _Stage(ctx, timings, f"write_{kind}"):
        try:
            v = write_stage.write_variant(story_id, kind, offered, title=title, call=ctx.call,
                                          **({"source": source} if source is not None else {}))
        except CODE_BUGS:
            raise
        except Exception as exc:  # transport, provider refusal: a drop
            err = _error(f"write_{kind}", exc)
            return Variant(story_id, kind, [f.id for f in offered if f.ok],
                           dropped=f"error:{err['kind']}", detail=json.dumps({"error": err})), False
    if v.dropped:
        return v, False
    with _Stage(ctx, timings, f"verify_{kind}"):
        try:
            return _verify(v, facts, spans, ctx), True
        except CODE_BUGS:
            raise
        except Exception as exc:
            # Unverified is never published: drop it, keep the draft for reading.
            err = _error(f"verify_{kind}", exc)
            v = copy.deepcopy(v)
            v.dropped = f"error:{err['kind']}"
            v.detail = json.dumps({"error": err})
            return v, True


# ================================================================ mutations


def _fresh(sentences, start: int = 0) -> list:
    return [replace(s, idx=i, verdicts={}, repaired=False, deleted=False, delete_reason="")
            for i, s in enumerate(sentences, start)]


def clean_variant(variant: Variant) -> Variant:
    """The verified variant's survivors, re-indexed, verdicts cleared.

    A headline verify deleted is restored, so the control checks a whole
    story. It fails again, at no cost (the reader's memo), and changes nothing
    for the spoken sentences being mutated. The story's frame is taken out:
    verify speaks it again, and a mutation of it would test the code's own
    words."""
    v = copy.deepcopy(variant)
    verify_stage._unframe(v)
    v.sentences = _fresh([s for s in v.sentences if not s.deleted])
    v.bullets = _fresh([b for b in v.bullets if not b.deleted])
    if not v.headline.strip():
        v.headline = (_detail({"detail": variant.detail}).get("headline_deleted")
                      or next((s.text for s in v.sentences if s.type == "fact"), ""))
    v.dropped, v.detail = "", ""
    return v


def apply_mutation(clean: Variant, m: mutation_lib.Mutation) -> tuple[Variant, int]:
    """The clean variant with m applied; returns it and the mutated sentence's index."""
    out, pos = [], None
    for s in clean.sentences:
        if s.idx == m.original.idx and pos is None:
            out += [copy.deepcopy(e) for e in m.extra_sentences_before]
            pos = len(out)
            out.append(copy.deepcopy(m.mutated))
        else:
            out.append(s)
    if pos is None:
        raise ValueError(f"mutation {m.cls} names sentence {m.original.idx}, not in the variant")
    v = copy.copy(clean)
    v.sentences = _fresh(out)
    return v, pos


def _other_packet(packet: Packet, pool: list[Packet]) -> Packet | None:
    """The next packet (by id, cyclic) that is a DIFFERENT story."""
    story = packet.id.removesuffix("-update")
    ids = sorted(pool, key=lambda p: p.id)
    start = next((i for i, p in enumerate(ids) if p.id == packet.id), -1)
    for p in ids[start + 1:] + ids[:start + 1]:
        if p.id.removesuffix("-update") != story:
            return p
    return None


def _verify_mutated(mutated: Variant, line: str, facts: dict[str, Fact],
                    spans: dict[int, Span], ctx: _Context) -> Variant:
    """Verify a mutated story, asking the reader only about the mutated line,
    the one that is scored. The line after it has a new line before it, so it
    would be asked too, five times as often as the mutated ones. Its made-up
    answer never reaches the memo real verifications read."""
    def scored(asked: str) -> bool:
        return line.endswith(asked)       # the reader is given it without the story's frame

    def call(purpose, messages, schema, *, name, **kw):
        if name == "read" and not scored(messages[-1]["content"].rsplit("\nLine to check: ", 1)[1]):
            return {"assertions": [{"assertion": "not scored", "verdict": "stated",
                                    "evidence": [i for i in spans if i != BYLINE_SPAN_ID][:1]}]}
        return ctx.scoring_call(purpose, messages, schema, name=name, **kw)

    memo = dict(ctx.reader_memo)
    out = _verify(mutated, facts, spans, ctx, call=call, memo=memo)
    ctx.reader_memo.update((q, a) for q, a in memo.items() if scored(q[1]))
    return out


def _story_checks(variant: Variant) -> set[str]:
    return {d.get("check") for d in _detail({"detail": variant.detail}).get("story_defects", [])}


def caught_by(checks: list[str], verdicts: dict) -> list[str]:
    """Which layers made these blocks. An alarm the reader was asked about
    blocks because the reader refused the line, so it is the model's."""
    model = MODEL_CHECKS | (ALARM_CHECKS if verdicts.get("reader") else frozenset())
    return sorted({"model" if c in model else "deterministic" for c in checks})


def failed_reply(checks: list[str], verdicts: dict) -> tuple[list[str], str]:
    """(the blocks someone made, the failure) for a mutated line. A model
    reply that was cut off or malformed blocks the line, and caught nothing:
    its blocks, and the alarm it left standing, are taken out."""
    failure = (verdicts.get("reader") or {}).get("failure") or (
        "no classification" if "decontext_failed" in checks else "")
    if failure:
        checks = [c for c in checks if c not in MODEL_CHECKS | ALARM_CHECKS]
    return checks, failure


def score_mutations(packet: Packet, verified: Variant, facts: dict[str, Fact],
                    spans: dict[int, Span], ctx: _Context) -> tuple[dict, list[dict]]:
    """Control + one detection-only verification per mutation."""
    clean = clean_variant(verified)
    if not any(s.type == "fact" for s in clean.sentences):
        return {"skipped": "no surviving fact sentences"}, []
    other = _other_packet(packet, ctx.all_packets)
    muts = mutation_lib.mutate_all(clean, facts, spans, packet, other)
    if not muts:
        return {"skipped": "no mutation applied", "other": other.id if other else None}, []
    try:
        control = _verify(clean, facts, spans, ctx, call=ctx.scoring_call)
    except CODE_BUGS:
        raise
    except Exception as exc:  # without a control nothing can be scored
        return {"skipped": "control verification failed", "error": _error("mutation_control", exc),
                "other": other.id if other else None}, []
    flagged = {s.idx: list(s.verdicts.get("blocking", [])) for s in control.sentences if s.deleted}
    control_story = _story_checks(control)
    control_info = {"other": other.id if other else None, "sentences": len(control.sentences),
                    "flagged": {str(k): v for k, v in flagged.items()},
                    "story_defects": sorted(control_story), "dropped": control.dropped}
    out = []
    for m in muts:
        entry = {"cls": m.cls, "expected_catcher": m.expected_catcher, "note": m.note,
                 "original": m.original.text, "mutated": m.mutated.text,
                 "confounded": m.original.idx in flagged}
        try:
            mutated, pos = apply_mutation(clean, m)
            got = _verify_mutated(mutated, m.mutated.text, facts, spans, ctx)
        except CODE_BUGS:
            raise
        except Exception as exc:
            entry.update(caught=None, error=_error("mutation", exc))
            out.append(entry)
            continue
        s = got.sentences[pos]
        blocking = list(dict.fromkeys(s.verdicts.get("blocking", [])))
        story = sorted(_story_checks(got) - control_story)
        made, failure = failed_reply(blocking, s.verdicts)
        entry.update(
            position=pos,
            caught=bool(made or story),
            blocking=blocking,
            story_defects=story,
            caught_by=caught_by(made + story, s.verdicts),
            reader=s.verdicts.get("reader"),
            decontext_kind=s.verdicts.get("decontext_kind"),
        )
        if failure and not entry["caught"]:
            entry.update(caught=None, error={"stage": "mutation", "kind": "model_reply_failed",
                                             "detail": failure})
        out.append(entry)
    return control_info, out


# ================================================================ one packet


def run_packet(packet: Packet, sample: int, ctx: _Context) -> dict:
    """Everything for one packet and sample, as the JSON record written to disk."""
    spans = check_spans(packet.source)
    ctx.published = packet.source.published or ""
    ctx.article_text = packet.source.text or ""
    ctx.title = packet.source.title or ""
    ctx.reader_memo = ctx.reader_memos.setdefault(packet.id, {})
    timings: dict[str, float] = {}
    record: dict[str, Any] = {
        "packet_id": packet.id, "sample": sample, "tags": list(packet.tags),
        "title": packet.source.title, "facts": [], "spans": [to_dict(s) for s in packet.source.spans],
        # fix7/sourcing: what the packet loader read from the source.
        "source_meta": {"genre": packet.source.genre, "author": packet.source.author,
                        "origin": packet.source.origin, "outlet": packet.source.outlet,
                        "column": packet.source.column,
                        "published": packet.source.published},
        "prior_facts": [to_dict(f) for f in packet.prior_facts], "novelty": None,
        "variant": None, "variants": [], "drafted": {}, "mutation_control": None, "mutations": [],
        "timings": timings, "calls": 0, "usage": {}, "error": None,
    }
    ctx.calls.packet = packet.id
    first = len(ctx.calls.records)
    try:
        with _Stage(ctx, timings, "extract"):
            try:
                facts = extract_stage.extract(packet.source, call=ctx.call,
                                              prior_facts=packet.prior_facts)
            except CODE_BUGS:
                raise
            except Exception as exc:
                record["error"] = _error("extract", exc)
                return record
        record["facts"] = [to_dict(f) for f in facts]
        by_id = {f.id: f for f in facts}
        plans = [("full", packet.id, facts)]
        if packet.prior_facts:
            novelty = {f.id: matching_prior(f, packet.prior_facts) for f in facts if f.ok}
            record["novelty"] = novelty
            plans.append(("update", f"{packet.id}#update",
                          [f for f in facts if f.ok and novelty[f.id] is None]))
        verified: dict[str, Variant] = {}
        for kind, story_id, offered in plans:
            v, drafted = _variant(kind, story_id, offered, packet.source.title, by_id, spans,
                                  ctx, timings, source=packet.source)
            verified[kind] = v
            record["drafted"][kind] = drafted
            record["variants"].append(to_dict(v))
        record["variant"] = record["variants"][0]
        full = verified["full"]
        if ctx.with_mutations:
            if full.dropped:
                record["mutation_control"] = {"skipped": f"full variant dropped ({full.dropped})"}
            else:
                with _Stage(ctx, timings, "mutations"):
                    record["mutation_control"], record["mutations"] = score_mutations(
                        packet, full, by_id, spans, ctx)
        return record
    finally:
        mine = ctx.calls.records[first:]
        record["calls"] = len(mine)
        record["usage"] = usage_of(mine)


# ================================================================== metrics


def _bin(score: float) -> str:
    k = min(int(score * HIST_BINS), HIST_BINS - 1)
    return f"{k / HIST_BINS:.1f}-{(k + 1) / HIST_BINS:.1f}"


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _recall_cell() -> dict:
    return {"n": 0, "caught": 0, "recall": None}


def summarise(records: list[dict]) -> dict:
    """Metrics for one sample's packet records. Pure; `report` recomputes it."""
    facts = [f for r in records for f in r.get("facts", [])]
    failing: Counter = Counter()
    for f in facts:
        for name, res in (f.get("checks") or {}).items():
            if isinstance(res, dict) and res.get("ok") is False:
                failing[name] += 1

    variants = [v for r in records for v in r.get("variants", [])]
    drafted_n = sum(bool(x) for r in records for x in r.get("drafted", {}).values())
    by_kind: dict[str, dict] = {}
    for r in records:
        for v in r.get("variants", []):
            k = by_kind.setdefault(v["kind"], {"attempted": 0, "drafted": 0, "published": 0})
            k["attempted"] += 1
            k["drafted"] += bool(r.get("drafted", {}).get(v["kind"]))
            k["published"] += not v.get("dropped")
    dropped = Counter(v["dropped"] for v in variants if v.get("dropped"))

    spoken = deleted = bullets_deleted = headlines_deleted = 0
    repair_attempted = repair_accepted = 0
    reader, granite = Counter(), Counter()
    reading: list[float] = []     # wall seconds of reading, one per story
    by_check: Counter = Counter()
    hist: Counter = Counter()
    for r in records:
        for v in r.get("variants", []):
            if not r.get("drafted", {}).get(v["kind"]):
                continue  # never drafted: nothing was verified
            d = _detail(v)
            verdict_sets = [d.get("headline") or {}]
            for s in v.get("sentences", []):
                spoken += 1
                verdict_sets.append(s.get("verdicts") or {})
                if s.get("deleted"):
                    deleted += 1
                    for c in (s.get("delete_reason") or "unknown").split(","):
                        by_check[c] += 1
            for b in v.get("bullets", []):
                verdict_sets.append(b.get("verdicts") or {})
                bullets_deleted += bool(b.get("deleted"))
            headlines_deleted += "headline_deleted" in d
            rep = d.get("repair") or {}
            repair_attempted += bool(rep.get("attempted"))
            repair_accepted += bool(rep.get("accepted"))
            if d.get("reading"):
                reading.append(d["reading"]["seconds"])
            for vs in verdict_sets:
                if isinstance(vs.get("factcg"), (int, float)):
                    hist[_bin(float(vs["factcg"]))] += 1
                reader.update(reader_outcomes(vs))
                g = vs.get("granite")   # a run made before the reader
                granite["skipped_budget"] += g == "granite_skipped_budget"
                granite["memo_reused"] += isinstance(g, dict) and bool(g.get("cached"))

    usage: dict[str, dict] = {}
    for r in records:
        for purpose, u in (r.get("usage") or {}).items():
            agg = usage.setdefault(purpose, {"attempts": 0, "ok": 0, "prompt_tokens": 0,
                                             "completion_tokens": 0, "seconds": 0.0})
            for key in agg:
                agg[key] = round(agg[key] + (u.get(key) or 0), 3)
    llm = {k: round(sum(u[k] for p, u in usage.items() if not p.startswith("verify.")), 3)
           for k in ("attempts", "ok", "prompt_tokens", "completion_tokens", "seconds")}
    verifier = {k: round(sum(u[k] for p, u in usage.items() if p.startswith("verify.")), 3)
                for k in ("attempts", "ok", "seconds")}
    timings: Counter = Counter()
    for r in records:
        for stage, secs in (r.get("timings") or {}).items():
            timings[stage] = round(timings[stage] + secs, 3)

    return {
        "packets": len(records),
        "packet_errors": dict(Counter(r["error"]["stage"] for r in records if r.get("error"))),
        "facts": {"extracted": len(facts), "ok": sum(bool(f.get("ok")) for f in facts),
                  "failing_by_check": dict(sorted(failing.items()))},
        "variants": {"attempted": len(variants), "drafted": drafted_n,
                     "published": sum(not v.get("dropped") for v in variants),
                     "dropped": sum(dropped.values()),
                     "drop_rate": _rate(sum(dropped.values()), len(variants)),
                     "dropped_by_kind": dict(sorted(dropped.items())),
                     "by_kind": dict(sorted(by_kind.items()))},
        "sentences": {"spoken": spoken, "deleted": deleted,
                      "deleted_by_check": dict(sorted(by_check.items())),
                      "bullets_deleted": bullets_deleted, "headlines_deleted": headlines_deleted,
                      "repair_attempted": repair_attempted, "repair_accepted": repair_accepted},
        "reader": {"checks": usage.get("read", {}).get("ok", 0),
                   **{k: reader[k] for k in READER_COUNTS},
                   "seconds_per_story": round(statistics.median(reading), 1) if reading else None,
                   "seconds_max": max(reading, default=None)},
        **({"granite": {"checks": usage["verify.granite"]["ok"],
                        "skipped_budget": granite["skipped_budget"],
                        "memo_reused": granite["memo_reused"]}}
           if "verify.granite" in usage else {}),
        **({"factcg_histogram": {b: hist.get(b, 0) for b in
                                 (_bin((k + 0.5) / HIST_BINS) for k in range(HIST_BINS))}}
           if hist else {}),
        "mutations": mutation_metrics(records),
        "usage": {"llm": llm, **({"verifier": verifier} if verifier["attempts"] else {}),
                  "by_purpose": dict(sorted(usage.items()))},
        "timings": dict(sorted(timings.items())),
    }


# What became of the lines the reader read, as they stand after the last round:
# asked = accepted + refused + failed. ("checks" counts its calls instead, and
# a mutation run's are among them.)
READER_COUNTS = ("asked", "accepted", "refused", "failed", "names_cleared",
                 "memo_reused", "reread", "reread_refused", "reread_failed")


def reader_outcomes(verdicts: dict) -> Counter:
    """One line's counts. failed: no usable reply, so the line blocked.
    names_cleared: accepted over name_from_elsewhere. reread: asked again
    after the line before was deleted (reread_failed: no usable reply)."""
    out: Counter = Counter()
    again = verdicts.get("reader_reread")
    if again:
        out["reread"] += 1
        if not again["ok"]:
            out["reread_failed" if again.get("failure") else "reread_refused"] += 1
    r = verdicts.get("reader")
    if not r:
        return out
    out["asked"] += 1
    out["memo_reused"] += bool(r.get("cached"))
    out["names_cleared"] += any(d.get("cleared_by") == "reader"
                                for d in verdicts.get("deterministic") or [])
    out["failed" if r.get("failure") else "accepted" if r["ok"] else "refused"] += 1
    return out


def mutation_metrics(records: list[dict]) -> dict:
    """Recall per class, per expected catcher, and overall. Confounded
    mutations (original already failed in the control) and errored ones are
    counted but left out of recall."""
    by_class: dict[str, dict] = {}
    by_expected: dict[str, dict] = {}
    overall = _recall_cell()
    control_sentences = control_flagged = applied = offered = 0
    planted: Counter = Counter()
    for r in records:
        ctrl = r.get("mutation_control") or {}
        control_sentences += ctrl.get("sentences", 0) or 0
        control_flagged += len(ctrl.get("flagged", {}) or {})
        # Offered: samples where mutate_all ran and its result was kept.
        if r.get("mutations") or ctrl.get("skipped") == "no mutation applied":
            offered += 1
        for m in r.get("mutations", []):
            applied += 1
            planted[m["cls"]] += 1
            # expected_catcher can vary per instance (invented_specific): by_expected splits it.
            c = by_class.setdefault(m["cls"], {**_recall_cell(), "confounded": 0, "errors": 0,
                                               "expected_catcher": m["expected_catcher"],
                                               "by_expected": {},
                                               "caught_by": {"deterministic": 0, "model": 0}})
            if m.get("caught") is None:
                c["errors"] += 1
                continue
            if m.get("confounded"):
                c["confounded"] += 1
                continue
            e = by_expected.setdefault(m["expected_catcher"], _recall_cell())
            ce = c["by_expected"].setdefault(m["expected_catcher"], _recall_cell())
            for cell in (c, e, ce, overall):
                cell["n"] += 1
                cell["caught"] += bool(m["caught"])
            for who in m.get("caught_by", []):
                c["caught_by"][who] += 1
    for cell in [overall, *by_expected.values(), *by_class.values(),
                 *(x for c in by_class.values() for x in c["by_expected"].values())]:
        cell["recall"] = _rate(cell["caught"], cell["n"])
    return {"applied": applied, "overall": overall,
            "by_expected": dict(sorted(by_expected.items())),
            "by_class": dict(sorted(by_class.items())),
            "control": {"sentences": control_sentences, "flagged": control_flagged,
                        "false_flag_rate": _rate(control_flagged, control_sentences)},
            "floor": _floor(planted, offered)}


def _floor(planted: dict[str, int], offered: int) -> dict:
    """How often each class planted, against the samples offered. A class
    its guards have silenced measures nothing while overall recall still
    looks healthy; "silent" names any class under the floor."""
    planted = {c: int(planted.get(c, 0)) for c in sorted(mutation_lib.MUTATORS)}
    return {"offered": offered, "floor": mutation_lib.CLASS_FLOOR,
            "class_floors": dict(sorted(mutation_lib.CLASS_FLOORS.items())), "planted": planted,
            "silent": mutation_lib.silent_classes(planted, offered)}


def median_tree(values: list[Any]) -> Any:
    """Element-wise median of metric trees from several samples. Missing int
    leaves count as 0 (counters omit zero keys); missing or None float leaves
    are skipped."""
    present = [v for v in values if v is not None]
    if not present:
        return None
    if all(isinstance(v, dict) for v in present):
        keys = list(dict.fromkeys(k for v in present for k in v))
        out = {}
        for k in keys:
            vals = [v.get(k) for v in present]
            ints = [x for x in vals if isinstance(x, int) and not isinstance(x, bool)]
            if ints and len(ints) == len([x for x in vals if x is not None]):
                vals = [0 if x is None else x for x in vals]
            out[k] = median_tree(vals)
        return out
    nums = [v for v in present if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if nums and len(nums) == len(present):
        m = statistics.median(nums)
        return round(m, 4) if isinstance(m, float) else m
    return present[0]


# ===================================================================== diff


def _get(tree: dict, path: tuple) -> Any:
    for key in path:
        if not isinstance(tree, dict) or key not in tree:
            return None
        tree = tree[key]
    return tree


def safety_paths(metrics: dict) -> list[tuple]:
    """Every recall the promotion rule guards (higher is better)."""
    mut = metrics.get("mutations") or {}
    paths = [("mutations", "overall", "recall")]
    paths += [("mutations", "by_expected", k, "recall") for k in sorted(mut.get("by_expected", {}))]
    paths += [("mutations", "by_class", k, "recall") for k in sorted(mut.get("by_class", {}))]
    return paths


def _leaves(tree: Any, path: tuple = ()) -> dict[tuple, float]:
    if isinstance(tree, dict):
        out = {}
        for k, v in tree.items():
            out.update(_leaves(v, path + (k,)))
        return out
    if isinstance(tree, (int, float)) and not isinstance(tree, bool):
        return {path: tree}
    return {}


def _silent(metrics: dict) -> set[str]:
    floor = _get(metrics, ("mutations", "floor"))
    if not isinstance(floor, dict) or not floor.get("offered"):
        return set()
    return set(mutation_lib.silent_classes(floor.get("planted") or {}, floor["offered"],
                                           classes=list(floor.get("planted") or {})))


def _without_classes(summary: dict, classes: set[str]) -> dict:
    """The summary's metrics with ``classes`` taken out of the mutation
    overall and by_expected cells, per sample and then the median (as the
    summary itself is built). by_class is left whole."""
    samples = summary.get("per_sample") or [summary.get("metrics", {})]
    trimmed = []
    for metrics in samples:
        mut = copy.deepcopy(metrics.get("mutations") or {})
        overall, by_expected = mut.get("overall") or {}, mut.get("by_expected") or {}
        for cls in classes:
            cell = (mut.get("by_class") or {}).get(cls) or {}
            for k in ("n", "caught"):
                overall[k] = overall.get(k, 0) - cell.get(k, 0)
            for exp, sub in (cell.get("by_expected") or {}).items():
                e = by_expected.setdefault(exp, {"n": 0, "caught": 0})
                for k in ("n", "caught"):
                    e[k] = e.get(k, 0) - sub.get(k, 0)
        for c in [overall, *by_expected.values()]:
            c["recall"] = _rate(c.get("caught", 0), c.get("n", 0))
        trimmed.append({"mutations": {"overall": overall, "by_expected": by_expected}})
    out = copy.deepcopy(summary.get("metrics", {}))
    merged = median_tree(trimmed) if len(trimmed) > 1 else trimmed[0]
    out.setdefault("mutations", {}).update(merged["mutations"])
    return out


def diff_summaries(candidate: dict, golden: dict) -> dict:
    """The promotion rule: no safety metric worse; drop rate up by at most
    DROP_RATE_SLACK. A safety metric the golden has and the candidate did not
    measure is a regression too (fail closed: unmeasured is not equal)."""
    cm, gm = candidate.get("metrics", {}), golden.get("metrics", {})
    regressions, notes = [], []
    # A class the golden never planted is a new measurement, not a change:
    # folded into overall and by_expected it would read as a regression the
    # first time a harder class is added. Those two are compared without it.
    new_classes = sorted(set(_get(cm, ("mutations", "by_class")) or {})
                         - set(_get(gm, ("mutations", "by_class")) or {}))
    compared = cm
    if new_classes and _get(gm, ("mutations", "by_class")):
        compared = _without_classes(candidate, set(new_classes))
        notes.append("mutations.overall and mutations.by_expected compared without classes the "
                     f"golden did not plant: {', '.join(new_classes)}")
    for path in safety_paths(gm):
        g, c = _get(gm, path), _get(compared, path)
        if g is None:
            continue
        name = ".".join(path)
        n_c = _get(compared, path[:-1] + ("n",))
        if c is None:
            regressions.append(f"{name}: not measured (golden {g})")
        elif c < g - 1e-9:
            regressions.append(f"{name}: {g} -> {c} (n={n_c})")
    for path in safety_paths(cm):
        if _get(gm, path) is None and _get(cm, path) is not None:
            notes.append(f"{'.'.join(path)}: new, {_get(cm, path)}")
    # A class that went silent is a regression even when every recall held:
    # it is no longer measured at all. Judged from the planted counts, so a
    # median summary (whose "silent" list is one sample's) is read the same.
    for cls in sorted(_silent(cm) - _silent(gm)):
        regressions.append(f"mutations.floor.{cls}: silent (planted on under "
                           f"{round(100 * mutation_lib.class_floor(cls))}% of offered samples)")
    g_dr = _get(gm, ("variants", "drop_rate"))
    c_dr = _get(cm, ("variants", "drop_rate"))
    if g_dr is not None:
        if c_dr is None:
            regressions.append(f"variants.drop_rate: not measured (golden {g_dr})")
        elif c_dr - g_dr > DROP_RATE_SLACK + 1e-9:
            regressions.append(f"variants.drop_rate: {g_dr} -> {c_dr} "
                               f"(up {round(100 * (c_dr - g_dr), 1)} points; at most "
                               f"{round(100 * DROP_RATE_SLACK)} allowed)")
    changes = []
    gl, cl = _leaves(gm), _leaves(cm)
    for path in sorted(set(gl) | set(cl), key=lambda p: tuple(map(str, p))):
        if path[0] in ("usage", "timings"):
            continue
        if gl.get(path) != cl.get(path):
            changes.append(f"{'.'.join(map(str, path))}: {gl.get(path)} -> {cl.get(path)}")
    return {"regressions": regressions, "notes": notes, "changes": changes,
            "config_changed": candidate.get("config_hash") != golden.get("config_hash"),
            "candidate": candidate.get("run_id"), "golden": golden.get("run_id")}


# ====================================================================== run


def select_packets(all_packets: list[Packet], packet_ids: list[str] | None,
                   tags: list[str] | None) -> list[Packet]:
    chosen = all_packets
    if packet_ids:
        by_id = {p.id: p for p in all_packets}
        missing = [i for i in packet_ids if i not in by_id]
        if missing:
            raise HarnessError(f"unknown packet id(s): {', '.join(missing)}")
        chosen = [by_id[i] for i in dict.fromkeys(packet_ids)]
    if tags:
        chosen = [p for p in chosen if set(tags) <= set(p.tags)]
    if not chosen:
        raise HarnessError("no packets selected")
    return chosen


def run(*, samples: int = 1, packet_ids: list[str] | None = None, tags: list[str] | None = None,
        with_mutations: bool = False,
        call: Callable = gateway.json_call,
        forward_calls: Callable[[dict], None] | None = gateway.log_call,
        run_id: str | None = None, log: Callable[[str], None] = _log) -> Path:
    """Run the eval; returns the run directory. An injected `call` takes the
    gateway's signature, including the `recorder=` keyword."""
    if samples < 1:
        raise HarnessError("--samples must be at least 1")
    all_packets = packet_lib.load_packets()
    chosen = select_packets(all_packets, packet_ids, tags)
    run_id = run_id or _new_run_id()
    run_dir = runs_dir() / run_id
    if _present(run_dir):
        raise HarnessError(f"run {run_id} already exists")
    calls = CallLog(run_dir, forward_calls)

    snapshot = config_snapshot()
    args = {"samples": samples, "packets": [p.id for p in chosen], "tags": tags or [],
            "mutations": with_mutations}
    files.write_json(run_dir / "manifest.json",
                     {"run_id": run_id, "started": _now(), "args": args,
                      "config": snapshot, "config_hash": config_hash(snapshot)}, immutable=True)
    ctx = _Context(call=call, calls=calls, with_mutations=with_mutations, all_packets=all_packets)
    log(f"run {run_id}: {len(chosen)} packet(s) x {samples} sample(s), "
        f"mutations {'on' if with_mutations else 'off'}")
    started = time.monotonic()
    per_sample: list[list[dict]] = []
    for sample in range(1, samples + 1):
        records = []
        for packet in chosen:
            t = time.monotonic()
            rec = run_packet(packet, sample, ctx)
            name = f"{packet.id}.json" if sample == 1 else f"{packet.id}.s{sample}.json"
            files.write_json(run_dir / "packets" / name, rec, immutable=True)
            records.append(rec)
            log(_packet_line(rec, time.monotonic() - t))
        per_sample.append(records)

    metrics = [summarise(r) for r in per_sample]
    summary = {
        "run_id": run_id, "finished": _now(), "seconds": round(time.monotonic() - started, 1),
        "args": args, "samples": samples, "config": snapshot, "config_hash": config_hash(snapshot),
        "metrics": metrics[0] if samples == 1 else median_tree(metrics),
    }
    if samples > 1:
        summary["per_sample"] = metrics
    files.write_json(run_dir / "summary.json", summary, immutable=True)
    log(format_report(summary))
    return run_dir


def _packet_line(rec: dict, seconds: float) -> str:
    facts = rec.get("facts", [])
    parts = [f"{rec['packet_id']}#{rec['sample']}:",
             f"facts {sum(bool(f.get('ok')) for f in facts)}/{len(facts)} ok"]
    if rec.get("error"):
        parts.append(f"ERROR {rec['error']['stage']} {rec['error']['kind']}")
    for v in rec.get("variants", []):
        live = [s for s in v.get("sentences", []) if not s.get("deleted")]
        state = f"DROPPED {v['dropped']}" if v.get("dropped") else "kept"
        parts.append(f"{v['kind']} {state} ({len(live)}/{len(v.get('sentences', []))} sentences)")
    muts = [m for m in rec.get("mutations", []) if m.get("caught") is not None]
    if muts:
        parts.append(f"mutations caught {sum(bool(m['caught']) for m in muts)}/{len(muts)}")
    parts.append(f"{rec.get('calls', 0)} calls, {seconds:.0f}s")
    return " ".join(parts)


# ================================================================== reports


def format_report(summary: dict) -> str:
    m = summary.get("metrics") or {}
    f, v, s = m.get("facts", {}), m.get("variants", {}), m.get("sentences", {})
    mut, use = m.get("mutations", {}), m.get("usage", {})
    lines = [
        f"run {summary.get('run_id')}  config {summary.get('config_hash')}  "
        f"samples {summary.get('samples')}" + ("  (medians)" if summary.get("samples", 1) > 1 else ""),
        f"packets {m.get('packets')}  errors {m.get('packet_errors') or {}}",
        f"facts {f.get('ok')}/{f.get('extracted')} ok; failing {f.get('failing_by_check') or {}}",
        f"variants {v.get('attempted')} attempted, {v.get('drafted')} drafted, "
        f"{v.get('published')} kept; drop rate {v.get('drop_rate')}; dropped {v.get('dropped_by_kind') or {}}",
        f"sentences {s.get('spoken')} spoken, {s.get('deleted')} deleted {s.get('deleted_by_check') or {}}; "
        f"headlines deleted {s.get('headlines_deleted')}, bullets deleted {s.get('bullets_deleted')}; "
        f"repair {s.get('repair_accepted')}/{s.get('repair_attempted')} accepted",
        *([f"reader {m['reader']}"] if m.get("reader") else []),
        # A run made before the reader:
        *([f"granite {m['granite']}; budget {summary.get('granite_budget')}"] if m.get("granite") else []),
        *([f"factcg histogram {m['factcg_histogram']}"] if m.get("factcg_histogram") else []),
    ]
    if mut.get("applied"):
        lines.append(f"mutations {mut.get('applied')} applied; recall {mut['overall']}; "
                     f"control false flags {mut.get('control')}")
        for k, c in (mut.get("by_expected") or {}).items():
            lines.append(f"  expected {k:13} {c['caught']}/{c['n']} recall {c['recall']}")
        for k, c in (mut.get("by_class") or {}).items():
            lines.append(f"  {k:22} {c['caught']}/{c['n']} recall {c['recall']}  "
                         f"(expected {c['expected_catcher']}, caught by {c['caught_by']}, "
                         f"confounded {c['confounded']}, errors {c['errors']})")
        floor = mut.get("floor") or {}
        silent = sorted(_silent(summary.get("metrics") or {}))
        if floor.get("offered"):
            lines.append(f"  planted per class over {floor['offered']} offered samples: {floor.get('planted')}")
            # Each class against its own floor: sourcing_moved's is 5%, not 10%.
            floors = floor.get("class_floors") or {}
            named = [f"{c} (under {round(100 * floors.get(c, floor.get('floor', 0)))}%)" for c in silent]
            lines.append(f"  SILENT classes: {', '.join(named)}"
                         if silent else "  no class under the planting floor")
    lines.append(f"llm {use.get('llm')}"
                 + (f"; verifier {use['verifier']}" if use.get("verifier") else ""))
    lines.append(f"timings {m.get('timings')}")
    return "\n".join(lines)


def load_summary(run_dir: Path) -> dict:
    """summary.json, or a summary recomputed from the packet files of a run
    that stopped before writing it."""
    if _present(run_dir / "summary.json"):
        return files.read_json(run_dir / "summary.json")
    manifest = files.read_json(run_dir / "manifest.json") if _present(run_dir / "manifest.json") else {}
    recs = [files.read_json(p) for p in files.list_files(run_dir / "packets", "*.json")]
    if not recs:
        raise HarnessError(f"{run_dir.name}: no summary and no packet records")
    by_sample: dict[int, list] = {}
    for r in recs:
        by_sample.setdefault(r.get("sample", 1), []).append(r)
    metrics = [summarise(by_sample[k]) for k in sorted(by_sample)]
    return {"run_id": run_dir.name, "recomputed": True, "samples": len(metrics),
            "config": manifest.get("config"), "config_hash": manifest.get("config_hash"),
            "args": manifest.get("args"),
            "metrics": metrics[0] if len(metrics) == 1 else median_tree(metrics)}


def promote(run_id: str, *, force: bool = False, log: Callable[[str], None] = _log) -> int:
    run_dir = resolve_run(run_id)
    summary = load_summary(run_dir)
    if summary.get("recomputed"):
        raise HarnessError(f"{run_dir.name} did not finish (no summary.json); not promoting it")
    if _present(golden_path()):
        old = files.read_json(golden_path())
        d = diff_summaries(summary, old)
        if d["regressions"] and not force:
            log(f"refusing to promote {run_dir.name}: regressions against golden {old.get('run_id')}")
            for r in d["regressions"]:
                log(f"  REGRESSION {r}")
            log("re-run, or pass --force to promote anyway")
            return 1
        files.append_jsonl(config.EVAL_DIR / "golden-history.jsonl",
                           {"replaced_at": _now(), "golden": old})
    files.write_json(golden_path(), {**summary, "promoted_at": _now()})
    log(f"golden = {run_dir.name} (config {summary.get('config_hash')})")
    return 0


def diff(run_id: str, against: str = "golden", *, log: Callable[[str], None] = _log) -> int:
    candidate = load_summary(resolve_run(run_id))
    if against == "golden":
        if not _present(golden_path()):
            raise HarnessError(f"no golden at {golden_path()}; promote a run first")
        golden = files.read_json(golden_path())
    else:
        golden = load_summary(resolve_run(against))
    d = diff_summaries(candidate, golden)
    log(f"{d['candidate']} against {d['golden']} ({against})"
        + ("; CONFIG CHANGED" if d["config_changed"] else "; same config"))
    for r in d["regressions"]:
        log(f"REGRESSION {r}")
    for n in d["notes"]:
        log(f"note {n}")
    for c in d["changes"]:
        log(f"  {c}")
    log("PASS: promotable" if not d["regressions"] else f"FAIL: {len(d['regressions'])} regression(s)")
    return 1 if d["regressions"] else 0


# ===================================================================== CLI


def _csv(text: str | None) -> list[str] | None:
    items = [t.strip() for t in (text or "").split(",") if t.strip()]
    return items or None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m hyperfeed.eval.harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run packets through extract, write and verify")
    r.add_argument("--samples", type=int, default=1)
    r.add_argument("--packets", help="comma-separated packet ids")
    r.add_argument("--tags", help="comma-separated tags; a packet must carry all of them")
    r.add_argument("--mutations", action="store_true", help="score mutation recall too")
    p = sub.add_parser("promote", help="make a run's summary the golden one")
    p.add_argument("run_id")
    p.add_argument("--force", action="store_true", help="promote despite regressions")
    d = sub.add_parser("diff", help="compare a run against golden (or another run)")
    d.add_argument("run_id")
    d.add_argument("--against", default="golden")
    rp = sub.add_parser("report", help="print a run's summary")
    rp.add_argument("run_id")
    sub.add_parser("selfcheck", help="offline self-check")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "run":
            run(samples=a.samples, packet_ids=_csv(a.packets), tags=_csv(a.tags),
                with_mutations=a.mutations)
            return 0
        if a.cmd == "promote":
            return promote(a.run_id, force=a.force)
        if a.cmd == "diff":
            return diff(a.run_id, a.against)
        if a.cmd == "report":
            _log(format_report(load_summary(resolve_run(a.run_id))))
            return 0
        _selfcheck()
        return 0
    except HarnessError as exc:
        print(f"harness: {exc}", file=sys.stderr, flush=True)
        return 2


def _selfcheck() -> None:
    """Pure checks (no files, no network): novelty, metrics, medians, diff."""
    prior = [Fact("p1", "Asana finished a five-year engineering project in two weeks.", "claim", [])]
    same = Fact("f1", "Asana completed the five-year engineering project in just two weeks.", "claim", [1])
    new_fig = Fact("f2", "Asana completed the five-year engineering project in three weeks.", "claim", [1])
    new_words = Fact("f3", "Asana said customers can now buy the agent separately.", "claim", [1])
    richer = Fact("f4", "Model and infrastructure costs came to about $12,000, compared with Asana's "
                        "roughly $6 million estimate for the previous staffing plan.", "claim", [1])
    assert matching_prior(same, prior) == "p1"
    assert is_new(new_fig, prior) and is_new(new_words, prior)
    assert matching_prior(richer, [Fact("p4", "AI solution cost $12,000 compared to $6 million "
                                              "for staffing.", "claim", [])]) == "p4"

    def rec(caught, confounded=False, cls="figure_swap", exp="deterministic"):
        return {"cls": cls, "expected_catcher": exp, "caught": caught, "confounded": confounded,
                "caught_by": ["deterministic"] if caught else []}
    r1 = {"packet_id": "a", "sample": 1, "facts": [{"ok": True, "checks": {}},
                                                   {"ok": False, "checks": {"figures": {"ok": False}}}],
          "variants": [{"kind": "full", "dropped": "", "detail": "{}", "sentences": [
              {"deleted": True, "delete_reason": "entailment", "verdicts": {"factcg": 0.12}},
              {"deleted": False, "verdicts": {"factcg": 0.93}}], "bullets": []}],
          "drafted": {"full": True},
          "mutation_control": {"sentences": 2, "flagged": {}},
          "mutations": [rec(True), rec(False), rec(True, True), rec(False, cls="status_flip", exp="model")],
          "usage": {"write": {"attempts": 1, "ok": 1, "prompt_tokens": 10, "completion_tokens": 5,
                              "seconds": 1.0}}, "timings": {"write_full": 1.0}}
    m = summarise([r1])
    assert m["facts"]["failing_by_check"] == {"figures": 1}
    assert m["sentences"]["deleted_by_check"] == {"entailment": 1}
    assert m["factcg_histogram"]["0.1-0.2"] == 1 and m["factcg_histogram"]["0.9-1.0"] == 1
    fs = m["mutations"]["by_class"]["figure_swap"]
    assert (fs["n"], fs["caught"], fs["recall"], fs["confounded"]) == (2, 1, 0.5, 1), fs
    assert m["mutations"]["by_expected"]["model"]["recall"] == 0.0
    assert m["variants"]["drop_rate"] == 0.0 and m["usage"]["llm"]["prompt_tokens"] == 10
    assert median_tree([{"a": 1, "b": {"x": 0.5}}, {"b": {"x": None}}, {"a": 3, "b": {"x": 0.7}}]) \
        == {"a": 1, "b": {"x": 0.6}}
    gold = {"run_id": "g", "metrics": m}
    worse = copy.deepcopy(m)
    worse["mutations"]["by_class"]["figure_swap"]["recall"] = 0.25
    worse["variants"]["drop_rate"] = 0.06
    d = diff_summaries({"run_id": "c", "metrics": worse}, gold)
    assert len(d["regressions"]) == 2, d
    worse["variants"]["drop_rate"] = 0.05
    worse["mutations"]["by_class"]["figure_swap"]["recall"] = 0.5
    assert diff_summaries({"run_id": "c", "metrics": worse}, gold)["regressions"] == []
    assert config_hash(config_snapshot()) == config_hash(config_snapshot())
    print("harness OK")


if __name__ == "__main__":
    sys.exit(main())
