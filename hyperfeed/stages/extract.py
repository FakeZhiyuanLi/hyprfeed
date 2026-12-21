"""Fact extraction: numbered source spans in, atomic cited facts out.

The model sees the article as numbered sentences ("[3] ...") and must cite
them through an enum of the REAL span ids, so a fact cannot point at a
sentence that does not exist. Every returned fact then goes through
checks.facts.check_fact, which judges it against the source spans (never
against the model's own wording). Failed facts are RETURNED with ok=False and
their checks, so the eval harness can mine them; write_variant offers only ok
facts to the writer.

v1 lessons applied here:
- names and figures verbatim, bound to the entity the source credits them to
  (the "Gemini Robotics 2" / "ER 2" near miss is a binding failure);
- vendor marketing adjectives are not facts ("extreme-codesigned" was once
  promoted to a verified fact);
- a status word on every fact, reflecting what the source says HAPPENED;
- no worked example sentences in the prompt: v1's examples came back
  verbatim in 24 of 24 drafts.
- attribution follows the article, never the subject: baseline 5 shipped
  "Asana says" for OpenAI's own narration of its Asana customer story and
  "The Guardian argues" for a signed column. The publisher owns its own
  voice (a news outlet's own voice is no attribution at all), a customer
  gets only what the article gives it, and a column belongs to its author.

prior_facts (an earlier edition of the same story) is used only to number the
new facts after the old ones, so a recap fact and a new fact never share an
id inside one edition. Prior facts are not shown to the model: the article is
the only source this stage may extract from.
"""

from __future__ import annotations

import re
from typing import Callable, Iterable

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import (FACT_KINDS, FACT_ROLES, STATUS_WORDS, Fact, Figure, Source, Span,
                               check_spans)

PURPOSE = "extract"
# Spans shown to the model, by estimated tokens (chars / CHARS_PER_TOKEN).
# A long article is cut at a span boundary and the cut is recorded on every
# fact, so an eval can tell "not extracted" from "never shown".
SPAN_TOKEN_BUDGET = 8000
CHARS_PER_TOKEN = 4
# Bad output (schema violation, invalid JSON, truncation) earns one redraft.
EXTRACT_ATTEMPTS = 2

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)

SYSTEM_PROMPT = f"""\
You extract facts from one news article for a briefing in which every
sentence is checked against the article. The article is given as numbered
sentences.

Rules:
- Each fact is atomic: one checkable statement of what the article reports.
  Split a sentence that carries several statements into several facts.
- span_ids lists the numbered sentences that state the fact. Cite only
  sentences that actually state it.
- Take every name and every figure verbatim from the cited sentences,
  including units, currency signs and version numbers. Record each figure
  with the name of the thing it measures, exactly as the article names that
  thing in the sentence carrying the figure.
- A company's marketing adjectives and slogans are not facts. Leave out any
  statement that is only praise, with no event or number behind it.
- status is the word for what the article says happened: one of
  {", ".join(STATUS_WORDS)}. Use n/a when none applies. Never upgrade a plan
  or a report into a release or a confirmation.
- kind is one of {", ".join(FACT_KINDS)}.
- For a quote, copy the quoted words exactly into quote, and the person the
  article credits into speaker. Otherwise quote and speaker are null.
- names lists the people, organisations, products and places the fact
  mentions, as written in the article.
- text states the fact as one plain sentence and adds nothing the cited
  sentences do not say.
- Copy every hedge and limit the article puts on a claim into the fact:
  may, could, might, reportedly, allegedly, expected, plans to, up to, some,
  about, if. A fact is never more certain or more general than its sentence.
- Name the subject in full in every fact: no pronoun, and no generic noun
  standing in for a name the article gives.
- attribution is the person or organisation the article credits with the
  claim (a forecast, judgment, accusation, estimate, or a company's claim
  about its own product), written as the article names them; the fact's text
  then says who says it, with the verb the article uses.
- Credit a claim only to the one the article credits it to: someone it
  quotes, or reports as saying, claiming, estimating or believing it. Never
  add a speaker, a source, a report, a statement or a channel the article
  does not give, and never credit the article's own narration to a company
  or person it writes about.
- The Outlet line names the article's publisher, which is not always the
  site the article sits on. Where the article speaks in its own voice, its
  we, us and our are that publisher.
- What the article says in its own voice belongs to its publisher. When the
  publisher is a news outlet, leave attribution empty: the article states
  the fact itself. When the publisher is an organisation writing about
  itself, its products, its research, its customers or its partners,
  attribute the fact to the publisher, a customer's results as the
  publisher tells them included.
- A fact's text never names the article or the post as a speaker.
- Never fold the article's own judgment into a fact credited to someone
  else: make the judgment a fact of its own.
- When the article argues a view rather than reporting news (a column, an
  analysis, a review, a commentary), every fact that states its argument is
  attributed to the author the article names, written with the outlet that
  published it; to the outlet alone only when the article names no author.
- role says why a listener needs the fact: {", ".join(FACT_ROLES)}.
  event: what happened, the news itself. point: the article's own statement
  of why it matters, what it changes, or what it concludes; only when the
  article says so, never your own reading. cause and consequence: only when
  the article itself links the two. next: what is scheduled or expected to
  happen. reaction: someone's response, objection or opposing view. caveat:
  a limit the article puts on another claim. detail: supporting specifics.
  background: biography, history, method, setup, availability, or how to get
  a product.
- Read the whole article before choosing. Choose by importance to a
  listener, never by position in the article, and list the facts in order
  of importance: the event first, then the point if the article makes one.
  Never fill the list in reading order. Prefer the point, causes,
  consequences, what happens next and reactions over background.
- At most {config.MAX_FACTS_PER_STORY} facts.
"""


def facts_schema(span_ids: list[int]) -> dict:
    """The reply shape. span_ids is an enum of the ids actually shown."""
    figure = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "unit": {"type": "string"},
            "name": {"type": "string"},
        },
        "required": ["value", "unit", "name"],
        "additionalProperties": False,
    }
    fact = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "minLength": 1},
            "kind": {"type": "string", "enum": list(FACT_KINDS)},
            "span_ids": {"type": "array", "minItems": 1,
                         "items": {"type": "integer", "enum": list(span_ids)}},
            "status": {"type": "string", "enum": list(STATUS_WORDS)},
            "names": {"type": "array", "items": {"type": "string"}},
            "figures": {"type": "array", "items": figure},
            "quote": {"type": ["string", "null"]},
            "speaker": {"type": ["string", "null"]},
            "role": {"type": "string", "enum": list(FACT_ROLES)},
            "attribution": {"type": "string"},
        },
        "required": ["text", "kind", "span_ids", "status", "names", "figures",
                     "quote", "speaker", "role", "attribution"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "facts": {"type": "array", "maxItems": config.MAX_FACTS_PER_STORY,
                      "items": fact},
        },
        "required": ["facts"],
        "additionalProperties": False,
    }


def budget_spans(spans: list[Span], budget_tokens: int | None = None) -> list[Span]:
    """The leading spans that fit the token budget (always at least one)."""
    if budget_tokens is None:
        budget_tokens = SPAN_TOKEN_BUDGET
    shown: list[Span] = []
    used = 0
    for span in spans:
        cost = (len(span.text) + 8) // CHARS_PER_TOKEN + 1
        if shown and used + cost > budget_tokens:
            break
        shown.append(span)
        used += cost
    return shown


def user_prompt(source: Source, shown: list[Span], total: int) -> str:
    head = [f"Title: {source.title}"]
    if source.outlet:
        head.append(f"Outlet: {source.outlet}")
    if source.published:
        head.append(f"Published: {source.published}")
    body = "\n".join(f"[{s.id}] {s.text}" for s in shown)
    note = ""
    if len(shown) < total:
        note = (f"\n\nOnly sentences 1 to {shown[-1].id} of {total} are shown; "
                "extract from these only.")
    return "\n".join(head) + "\n\nArticle sentences:\n" + body + note


def _next_number(prior_facts: Iterable[Fact]) -> int:
    highest = 0
    for fact in prior_facts:
        m = re.fullmatch(r"f(\d+)", fact.id)
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def _check_fact(fact: Fact, spans: dict[int, Span]) -> Fact:
    """checks.facts.check_fact, imported at call time (tests patch this hook)."""
    from hyperfeed.checks import facts as fact_checks
    return fact_checks.check_fact(fact, spans)


def _fact_from_reply(item: dict, fact_id: str) -> Fact:
    span_ids: list[int] = []
    for sid in item["span_ids"]:
        if sid not in span_ids:
            span_ids.append(sid)
    quote = item.get("quote") or None
    speaker = item.get("speaker") or None
    return Fact(
        id=fact_id,
        text=item["text"].strip(),
        kind=item["kind"],
        span_ids=span_ids,
        status=item["status"],
        names=[n for n in item["names"] if n.strip()],
        figures=[Figure(f["value"], f["unit"], f["name"]) for f in item["figures"]],
        quote=quote,
        speaker=speaker,
        role=item.get("role") if item.get("role") in FACT_ROLES else "detail",
        attribution=(item.get("attribution") or "").strip(),
    )


def extract(source: Source, *, call: Callable = gateway.json_call,
            prior_facts: Iterable[Fact] = ()) -> list[Fact]:
    """Facts the article states, each run through checks.facts.check_fact.

    Returns every fact, failed ones included (ok=False). Raises the gateway's
    error when the model's output is still unusable after EXTRACT_ATTEMPTS,
    and any transport error unchanged: the caller records the drop.
    """
    if not source.spans:
        return []
    shown = budget_spans(source.spans)
    schema = facts_schema([s.id for s in shown])
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt(source, shown, len(source.spans))}]
    reply = None
    for attempt in range(1, EXTRACT_ATTEMPTS + 1):
        try:
            reply = call(PURPOSE, messages, schema, name="extract_facts")
            break
        except BAD_OUTPUT as exc:
            if attempt == EXTRACT_ATTEMPTS:
                raise
            messages = messages + [{"role": "user", "content": (
                f"Your previous reply was rejected ({exc.kind}). Reply again with "
                "JSON that matches the schema.")}]
    spans_by_id = check_spans(source)
    budget_note = None
    if len(shown) < len(source.spans):
        budget_note = {"blocking": False, "shown_through": shown[-1].id,
                       "total_spans": len(source.spans),
                       "detail": "article cut at the span token budget"}
    first = _next_number(prior_facts)
    out: list[Fact] = []
    for n, item in enumerate(reply["facts"]):
        fact = _check_fact(_fact_from_reply(item, f"f{first + n}"), spans_by_id)
        if budget_note is not None:
            fact.checks["span_budget"] = dict(budget_note)
        out.append(fact)
    return out


if __name__ == "__main__":
    import sys

    from hyperfeed.text import spans as spanizer

    text = ("Harbor Robotics said on Monday it will ship its Tern 3 arm in March. "
            "The arm costs $4,200, the company said. "
            "Chief executive Ada Moss called it \"the arm small shops asked for\".")
    src = Source("https://example.test/tern", "Harbor ships Tern 3", "example.test",
                 "2026-12-01", text, spanizer.spans(text))

    if "--live" in sys.argv:
        for fact in extract(src):
            print(fact.id, fact.ok, fact.kind, fact.status, fact.span_ids, fact.text,
                  [(f.value, f.unit, f.name) for f in fact.figures], fact.quote, fact.speaker)
        sys.exit(0)

    def stub(purpose, messages, schema, *, name, **_):
        ids = schema["properties"]["facts"]["items"]["properties"]["span_ids"]["items"]["enum"]
        assert ids == [1, 2, 3], ids
        return {"facts": [{"text": "Harbor Robotics will ship the Tern 3 arm in March.",
                           "kind": "event", "span_ids": [1, 1], "status": "announced",
                           "names": ["Harbor Robotics", "Tern 3"], "figures": [],
                           "quote": None, "speaker": None}]}

    _check_fact = lambda fact, spans: fact  # noqa: E731  (offline: no checks module needed)
    got = extract(src, call=stub, prior_facts=[Fact("f4", "x", "event", [1])])
    assert [f.id for f in got] == ["f5"] and got[0].span_ids == [1], got
    assert len(budget_spans([Span(i, "word " * 400) for i in range(1, 200)])) < 199
    print("extract OK")
