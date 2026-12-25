"""Fact extraction: numbered source spans in, atomic cited facts out.

The model sees the article as numbered sentences ("[3] ...") and must cite
them through an enum of the REAL span ids, so a fact cannot point at a
sentence that does not exist. Every returned fact then goes through
checks.facts.check_fact, which judges it against the source spans (never
against the model's own wording). Failed facts are RETURNED with ok=False and
their checks, so a night's record shows what was refused; write_variant offers
only ok facts to the writer.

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

- whose VOICE a fact is in, not just who is named in it: baseline 6 still
  shipped "Asana says" for OpenAI's narration and "Apple says" for Ars
  Technica's appositive. The reply says what the article is (news, opinion,
  first_party) and each fact's voice (quoted, speech, publisher, none). In
  a first_party article a figure or claim left in no voice defaults to the
  publisher's, deterministically, because the prompt alone left ~72 vendor
  claims uncredited.
- one redraft for the facts whose voice or references checks failed
  (checks.facts), each defect named, sent in the same conversation; a
  correction replaces its fact only when it clears what it was sent back
  for, and keeps the fact's id.

- fix7/sourcing, from baseline 7's attribution audit (70 wrong credits):
  the article's genre and author are read from the source deterministically
  (text.genre) and given to the model on the Genre and Author lines, so a
  signed column's argument is credited to its author, never the outlet
  ("The Guardian says" shipped 16 times for one column). One clause is one
  fact: a speech verb credits only the clause it governs, and about 13 of
  35 extractor attribution errors were two clauses filed under the party
  speaking in one (checks.credit.fact_attribution_unbound sends them back).
  A time relative to the article's date is left out, because "tomorrow"
  is wrong on the day the briefing plays (checks.facts relative_time sends
  it back). Not converted to a date: the trial converted "the week before
  last" to "in early December" and "on Tuesday" to "15 December 2026", and
  verification then deleted both lines, one of them a story's opening (its
  judge was not given the publication date; the reader is, and conversion
  has not been tried again). A people list gives each person the
  descriptor the article gives them, copied verbatim and checked as a
  substring of the span it cites (an invented "a mathematician" for The
  Verge's reporter shipped). Roles allegation, response and thesis mark
  the charge, the accused party's reply and the article's own argument.

prior_facts (an earlier edition of the same story) is used only to number the
new facts after the old ones, so a recap fact and a new fact never share an
id inside one edition. Prior facts are not shown to the model: the article is
the only source this stage may extract from.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Callable, Iterable

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import (ARTICLE_KINDS, FACT_KINDS, FACT_ROLES, GENRES, STATUS_WORDS, VOICES,
                               Fact, Figure, Person, Source, Span, check_spans)

PURPOSE = "extract"
# Spans shown to the model, by estimated tokens (chars / CHARS_PER_TOKEN).
# A long article is cut at a span boundary and the cut is recorded on every
# fact, so an eval can tell "not extracted" from "never shown".
SPAN_TOKEN_BUDGET = 8000
CHARS_PER_TOKEN = 4
# Bad output (schema violation, invalid JSON, truncation) earns one redraft.
EXTRACT_ATTEMPTS = 2
# The people list: a nested array, kept well under the 32-item cap some free
# models apply to one.
MAX_PEOPLE = 16
# What one fact's sentence leaves to the rest of the article. A fact rests on
# ONE sentence, plus those its meanings point at. Allowed three of its own, it
# said all three: 42 of 202 facts held two or more statements (5 of 205 in
# baseline 9), stories filled up on early detail, and one aired an allegation
# against a senator while both denials were lost.
MAX_MEANS = 3
MAX_LIMITS = 4
GENRE_NOTES = {
    "news": "news (a news outlet reporting on others)",
    "opinion": "opinion (a column, commentary or first-person analysis)",
    "interview": "interview (a conversation; its claims are its speakers')",
    "press_release": "press_release (an organisation's release, republished)",
    "vendor_post": "vendor_post (an organisation writing about its own products or research)",
    "customer_story": "customer_story (an organisation writing about a customer's use of "
                      "its product)",
}

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)

SYSTEM_PROMPT = f"""\
You extract facts from one news article for a briefing in which every
sentence is checked against the article. The article is given as numbered
sentences.

Rules:
- Each fact is atomic: one checkable statement of what the article reports,
  from one of its sentences. Split a sentence that carries several statements
  into several facts.
- One clause is one fact, with one voice. A verb of saying, believing or
  estimating credits only the clause it governs, never a clause before it
  and never one the article joins to it with and, but, while or though.
  Where a sentence joins the article's own statement to what someone says,
  make each its own fact, each with its own voice and attribution.
- span_id is the numbered sentence that states the fact.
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
- For a quote, copy into quote the quoted words of one sentence, exactly,
  and the person the article credits into speaker. Otherwise quote and
  speaker are null, and kind is not quote.
- names lists the people, organisations, products and places the fact
  mentions, as written in the article.
- text states the one fact as one plain sentence and adds nothing the cited
  sentences do not say.
- limits lists, in the article's own few words, every hedge and limit on the
  claim: may, could, might, apparently, reportedly, allegedly, expected, plans
  to, up to, some, about, if; and the test, version, setting, helper, case,
  group, place or period it holds for. Read the sentences before and after,
  and the heading: a figure is often qualified in the next sentence. A limit
  another sentence gives goes into means as well, with that sentence as its
  span_id. All of them go into the text. Another statement is no limit: it is a fact of
  its own. A fact is never more certain or more general than the article, and
  a count or a result belongs only to the one event, test or thing the
  article gives it for.
- Keep who did what to whom as the sentence has it. One thing that the
  article describes in two ways is still one thing.
- article says what the article is: news (a news outlet reporting on
  others), opinion (a column, analysis, review or commentary arguing a
  view), or first_party (an organisation writing about itself, its
  products, its research, its customers or its partners). The Outlet line
  names the article's publisher, which is not always the site the article
  sits on. Where the article speaks in its own voice, its we, us and our
  are that publisher.
- voice says whose claim the fact is, as the article carries it:
  quoted: the words are in quotation marks and the article gives who said
  them. speech: the article reports a named party saying, claiming,
  estimating, finding or believing it, and names that party as the one
  speaking in the cited sentences. publisher: the article says it in its
  own voice and its publisher, or an opinion piece's author, is the one
  making the claim. none: a news outlet states it in its own voice.
- attribution is the party the voice credits, written as the article names
  them: the speaker for quoted and speech, the publisher or the author for
  publisher, and empty for none. For quoted and speech the fact's text says
  who says it, with the verb the article uses. For publisher the text
  states the claim itself and does not name the publisher as its speaker:
  the voice carries the credit.
- Credit a claim only to the one the article credits it to. Never add a
  speaker, a source, a report, a statement or a channel the article does
  not give, and never credit the article's own narration to a company or
  person it writes about, even one named in the same sentence.
- In a first_party article the publisher's own claims are publisher voice,
  credited to the publisher: its figures, benchmark results, comparisons,
  evaluations and descriptions of its own products, and what it says a
  customer or partner achieved, found or believes. What it plainly reports
  doing, releasing or making available is an event in voice none. Speech is
  only for words the article puts in a named person's mouth.
- The Genre line, when given, says what the article is, read from the
  article itself; it decides over your own reading. opinion is a column,
  commentary or first-person analysis: every fact that states its argument
  has voice publisher, attributed to the author on the Author line, and to
  the outlet only when there is no Author line; the outlet never reports
  or notes what a column argues. interview is a conversation: its claims
  belong to the person saying them, credited by name. press_release is an
  organisation's release republished by the outlet: what the release says
  its findings show or mean is the issuer's claim, credited to the issuer
  on the Issued by line. vendor_post and customer_story are first_party.
- A fact's text never names the article or the post as a speaker.
- The briefing is heard on a later day than the article was published, so
  a time the article gives relative to its own date (today, tonight,
  tomorrow, yesterday, this week, last week, next week, the week before
  last, earlier or later this week) is left out of the fact; never work out
  a date the article does not write. A weekday or a date the article writes
  stays as written. Events the article narrates as past in a future tense
  (will go on to) are past: write them in the past tense.
- people lists each person the facts name whom the article describes with
  a role, a job, a title or an affiliation: name as the article writes it,
  descriptor copied verbatim from one numbered sentence, and span_id that
  sentence. Never compose a descriptor the article does not write, and
  leave out anyone it does not describe.
- Never fold the article's own judgment into a fact credited to someone
  else: make the judgment a fact of its own.
- Every fact stands on its own: read it alone, as someone who has seen
  neither the article nor your other facts, and it must be clear and true.
  means lists the words in the cited sentences that such a reader could not
  place: a pronoun, a word that compares or sets apart, a general noun for
  something the article names or describes elsewhere, or for one of several
  it tells of. For each, is says what it stands for: the nearest thing before
  it that the article calls so, as the article names or describes it there,
  and as only reported or alleged where the article only reports or alleges
  it. span_id is the sentence that does. The text says that in place of the
  word, and takes no other statement from that sentence. When the article does
  not say what is meant, leave the fact out.
- role says why a listener needs the fact: {", ".join(FACT_ROLES)}.
  event: what happened, the news itself and not that it was published.
  point: what the article itself says is at stake: why it matters, what it
  changes, what it concludes, or why it is news now; only when the article
  says so, never your own reading, and always extracted when it does. cause
  and consequence: only when the article itself links the two. next: what is
  scheduled or expected to happen. reaction: someone's response, objection or opposing view. caveat:
  a limit the article puts on another claim. detail: supporting specifics.
  background: biography, history, method, setup, availability, or how to get
  a product. allegation: a charge of wrongdoing the article reports against
  a named party. response: the accused or criticised party's own reply,
  a denial included; extract it whenever the article gives one. thesis:
  the argument the article itself makes in its own voice, in an opinion or
  analysis piece.
- Read the whole article before choosing. Choose by importance to a
  listener, never by position in the article, and list the facts in order
  of importance: the event first, then the point if the article makes one.
  Never fill the list in reading order. Prefer the point, causes,
  consequences, what happens next and reactions over background.
- At most {config.MAX_FACTS_PER_STORY} facts.
"""


def facts_schema(span_ids: list[int]) -> dict:
    """The reply shape. A span_id is one of the ids actually shown."""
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
    meaning = {
        "type": "object",
        "properties": {
            "word": {"type": "string", "minLength": 1},
            "is": {"type": "string", "minLength": 1},
            "span_id": {"type": "integer", "enum": list(span_ids)},
        },
        "required": ["word", "is", "span_id"],
        "additionalProperties": False,
    }
    fact = {
        "type": "object",
        "properties": {
            "span_id": {"type": "integer", "enum": list(span_ids)},
            # Worked out before the text, so the text can carry them: told
            # the same as a rule alone, the extractor went on copying "the
            # incident" and dropping "apparently".
            "means": {"type": "array", "maxItems": MAX_MEANS, "items": meaning},
            "limits": {"type": "array", "maxItems": MAX_LIMITS, "items": {"type": "string"}},
            "text": {"type": "string", "minLength": 1},
            "kind": {"type": "string", "enum": list(FACT_KINDS)},
            "status": {"type": "string", "enum": list(STATUS_WORDS)},
            "names": {"type": "array", "items": {"type": "string"}},
            "figures": {"type": "array", "items": figure},
            "quote": {"type": ["string", "null"]},
            "speaker": {"type": ["string", "null"]},
            "role": {"type": "string", "enum": list(FACT_ROLES)},
            "voice": {"type": "string", "enum": list(VOICES)},
            "attribution": {"type": "string"},
        },
        "required": ["span_id", "means", "limits", "text", "kind", "status", "names", "figures",
                     "quote", "speaker", "role", "voice", "attribution"],
        "additionalProperties": False,
    }
    person = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "descriptor": {"type": "string", "minLength": 1},
            "span_id": {"type": "integer", "enum": list(span_ids)},
        },
        "required": ["name", "descriptor", "span_id"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            # First, so every voice is chosen knowing what the article is.
            "article": {"type": "string", "enum": list(ARTICLE_KINDS)},
            "facts": {"type": "array", "maxItems": config.MAX_FACTS_PER_STORY,
                      "items": fact},
            "people": {"type": "array", "maxItems": MAX_PEOPLE, "items": person},
        },
        "required": ["article", "facts", "people"],
        "additionalProperties": False,
    }


def redraft_schema(span_ids: list[int], numbers: list[int]) -> dict:
    """The redraft shape: corrected facts, each naming the one it replaces."""
    item = dict(facts_schema(span_ids)["properties"]["facts"]["items"])
    item["properties"] = dict(item["properties"],
                              replaces={"type": "integer", "enum": list(numbers)})
    item["required"] = ["replaces"] + list(item["required"])
    return {"type": "object",
            "properties": {"facts": {"type": "array", "maxItems": len(numbers), "items": item}},
            "required": ["facts"], "additionalProperties": False}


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
    if source.genre in GENRE_NOTES:
        head.append(f"Genre: {GENRE_NOTES[source.genre]}")
    if source.author:
        head.append(f"Author: {source.author}")
    if source.genre == "press_release" and source.origin:
        head.append(f"Issued by: {source.origin}")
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


def _check_fact(fact: Fact, spans: dict[int, Span], first_party: bool = False) -> Fact:
    """checks.facts.check_fact, imported at call time (tests patch this hook)."""
    from hyperfeed.checks import facts as fact_checks
    return fact_checks.check_fact(fact, spans, first_party=first_party)


def _credit_dropped(old: Fact, new: Fact, spans: dict[int, Span]) -> str | None:
    from hyperfeed.checks import facts as fact_checks   # at call time, as _check_fact
    return fact_checks.credit_dropped(old, new, spans)


# Defects a redraft of the one fact can fix, and that send it back once.
REDRAFT_CHECKS = ("voice", "references", "attribution_unbound", "relative_time", "quote",
                  "figures")


def _redraft_reasons(fact: Fact) -> list[str]:
    return [f"{name}: {fact.checks[name]['detail']}" for name in REDRAFT_CHECKS
            if name in fact.checks and not fact.checks[name]["ok"]]


def _opens_on(text: str, name: str) -> bool:
    """Does `text` open on `name` (its subject is the named party)?"""
    words = [w for w in re.split(r"[\s\-]+", name.strip()) if w]
    pattern = r"^\W*(?:the\s+)?" + r"[\s\-]+".join(map(re.escape, words)) + r"(?![\w-])"
    return bool(words) and re.match(pattern, text or "", re.I) is not None


def _fact_from_reply(item: dict, fact_id: str, *, outlet: str = "",
                     first_party: bool = False) -> Fact:
    means = item.get("means") or []
    span_ids = list(dict.fromkeys([item["span_id"]] + [m["span_id"] for m in means]))
    quote = item.get("quote") or None
    speaker = item.get("speaker") or None
    figures = [Figure(f["value"], f["unit"], f["name"]) for f in item["figures"]]
    voice = item.get("voice") if item.get("voice") in VOICES else ""
    attribution = (item.get("attribution") or "").strip()
    kind = item["kind"]
    if voice == "quoted" and not attribution and speaker:
        attribution = speaker.strip()
    # A first-party post's own figures and claims are its own claims. The
    # extractor is told so and baseline 6's still shipped ~72 of them
    # uncredited ("Testing found ... roughly 82% cost reduction" on
    # OpenAI's post): default them to the publisher deterministically. So is
    # what it says SOMEONE ELSE did: the trial's extractor left "Asana
    # completed in about two weeks work it had expected to take five years"
    # in no voice, and it led the story uncredited. Only the publisher's
    # report of its own doing, a fact that opens on its name, stays plain.
    if first_party and outlet and voice in ("none", "") and not attribution \
            and (figures or kind in ("figure", "claim")
                 or not _opens_on(item["text"], outlet)):
        voice, attribution = "publisher", outlet
    return Fact(
        id=fact_id,
        text=item["text"].strip(),
        kind=kind,
        span_ids=span_ids,
        status=item["status"],
        names=[n for n in item["names"] if n.strip()],
        figures=figures,
        quote=quote,
        speaker=speaker,
        role=item.get("role") if item.get("role") in FACT_ROLES else "detail",
        attribution=attribution,
        voice=voice,
        # What the text was written from, so a wrong meaning can be traced.
        checks={"read": {"ok": True, "means": means, "limits": item.get("limits") or []}},
    )


def with_genre(source: Source) -> Source:
    """`source` with its genre, author and issuer read from the article
    (text.genre) when the caller has not set them; the eval packets are
    read at load (eval.packets.with_metadata)."""
    if source.genre:
        return source
    from hyperfeed.text import genre as genre_lib
    meta = genre_lib.describe(source)
    # Only what the text itself shows: with no list of news outlets here,
    # "news" is a default, and the model's own reading of a first-party post
    # must not be overruled by it.
    genre = meta.genre if meta.genre in ("opinion", "interview", "press_release") else ""
    return replace(source, genre=genre, author=meta.author, origin=meta.origin,
                   column=meta.column)


FIRST_PARTY_GENRES = ("vendor_post", "customer_story")


def _first_party(source: Source, reply: dict) -> bool:
    """The genre read from the source decides; the model's own reading only
    when there is none."""
    if source.genre in GENRES:
        return source.genre in FIRST_PARTY_GENRES
    return reply.get("article") == "first_party"


def _plain(text: str) -> str:
    """Curly quotes straightened, one char for one, so positions still line up."""
    return text.translate(str.maketrans("‘’“”", "''\"\""))


# Between a name and the descriptor after it: a comma, an age, a bracket or
# dash, and a relative or copula ("Javed Shafi, 71, who co-owns ...",
# "Schaerlaeckens is the author of ..."). Before the name: nothing but a
# space or comma ("Shadow chancellor Andrew Griffith").
_DESC_AFTER_GAP_RE = re.compile(r"\s*(?:[,(\u2014\u2013-]\s*)?(?:\d{1,3}\s*,\s*)?"
                                r"(?:(?:who|which)\s+(?:is|was|has\s+been|had\s+been)?\s*"
                                r"|(?:is|was)\s+)?")
_DESC_BEFORE_GAP_RE = re.compile(r"[\s,]*")
# A title's abbreviation keeps its point: "Gov." and "Sen." are words, not
# a sentence's end.
_TITLE_ABBREV_RE = re.compile(r"(?:^|\s)(?:Gov|Sen|Rep|Gen|Lt|Col|Sgt|Capt|Cmdr|Adm|Dr|Prof|Mr|Mrs"
                              r"|Ms|Jr|Sr|St|Supt|Insp|Det|Atty|Sec|Rev|Hon)\.?$")


def _name_at(name: str, text: str) -> list[tuple[int, int]]:
    """Where `name` is written in `text`, whole or by its last name."""
    forms = [name] + [t for t in name.split()[1:] if len(t) > 2 and t[:1].isupper()]
    out = []
    for form in dict.fromkeys(forms):
        out += [(m.start(), m.end()) for m in
                re.finditer(rf"(?<![\w-]){re.escape(form)}(?![\w-])", text)]
    return out


def _described(name: str, desc: str, text: str) -> bool:
    """`desc` is written in `text` right next to `name`, so it is that
    person's and not a neighbour's: "Robert Hart spoke with Jane Doe, a
    mathematician at Oxford" describes Jane Doe."""
    t, d = _plain(text), _plain(desc)
    for m in re.finditer(re.escape(d), t, re.I):
        ds, de = m.start(), m.end()
        for ns, ne in _name_at(_plain(name), t):
            if ds <= ns and ne <= de:            # the descriptor names them
                return True
            if ds >= ne and _DESC_AFTER_GAP_RE.fullmatch(t[ne:ds]):
                return True
            if de <= ns and _DESC_BEFORE_GAP_RE.fullmatch(t[de:ns]):
                return True
    return False


def valid_people(items: Iterable[dict], spans: dict[int, Span]) -> dict[str, Person]:
    """The people whose descriptor is written, verbatim, in the sentence they
    cite, right next to the person's name there. A descriptor the article
    does not write, or writes for someone else in the same sentence, is
    dropped: deletion 21 of baseline 7 invented "a mathematician" for The
    Verge's AI reporter."""
    out: dict[str, Person] = {}
    for it in items:
        name = (it.get("name") or "").strip()
        desc = (it.get("descriptor") or "").strip().rstrip(",;:")
        if desc.endswith(".") and not _TITLE_ABBREV_RE.search(desc):
            desc = desc.rstrip(".")
        sid = it.get("span_id")
        span = spans.get(sid)
        if not name or not desc or span is None or sid == 0:
            continue
        if not _described(name, desc, span.text):
            continue
        out.setdefault(name, Person(name, desc, sid))
    return out


def _finish(fact: Fact, source: Source, people: dict[str, Person]) -> Fact:
    """Deterministic touches after the model: a signed column's argument is
    credited to its author, never to the outlet (baseline 7 shipped "The
    Guardian says" 16 times for Leander Schaerlaeckens's column); and the
    fact carries the people it names, with the descriptors checked above."""
    from hyperfeed.checks import names as names_mod
    outlet, author = (source.outlet or "").strip(), (source.author or "").strip()
    if source.genre == "opinion" and outlet and fact.voice in ("publisher", "speech") \
            and (not fact.attribution and fact.voice == "publisher"
                 or fact.attribution and (names_mod.speaker_named(fact.attribution, outlet)
                                          or names_mod.speaker_named(outlet, fact.attribution))):
        # Unsigned, the argument is still the column's, not the outlet's
        # reporting: baseline 7 shipped "CalMatters reports that ..." for a
        # CalMatters commentary's analysis.
        bare = re.sub(r"^the\s+", "", outlet, flags=re.I)
        fact.voice, fact.attribution = "publisher", author or f"the {bare} opinion column"
    named = " ".join([fact.text, fact.attribution or "", fact.speaker or ""] + list(fact.names))
    fact.people = [p for n, p in people.items() if names_mod.speaker_named(n, named)]
    return fact


def extract(source: Source, *, call: Callable = gateway.json_call,
            prior_facts: Iterable[Fact] = ()) -> list[Fact]:
    """Facts the article states, each run through checks.facts.check_fact.

    Returns every fact, failed ones included (ok=False). Raises the gateway's
    error when the model's output is still unusable after EXTRACT_ATTEMPTS,
    and any transport error unchanged: the caller records the drop.
    """
    if not source.spans:
        return []
    source = with_genre(source)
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
    first_party = _first_party(source, reply)
    outlet = (source.outlet or "").strip()
    first = _next_number(prior_facts)
    people = valid_people(reply.get("people") or [], spans_by_id)
    out: list[Fact] = []
    for n, item in enumerate(reply["facts"]):
        out.append(_check_fact(_finish(_fact_from_reply(item, f"f{first + n}", outlet=outlet,
                                                        first_party=first_party), source, people),
                               spans_by_id, first_party=first_party))
    out = _redraft(out, reply, messages, shown, spans_by_id, call,
                   outlet=outlet, first_party=first_party, source=source, people=people)
    # The same fact word for word, listed twice (8 of baseline 9's 55 packets)
    # or made so by a redraft, is one fact: offered twice, it is said twice.
    # A copy that passed the checks is the one kept.
    kept: dict[str, Fact] = {}
    for fact in out:
        if fact.text not in kept or fact.ok and not kept[fact.text].ok:
            kept[fact.text] = fact
    out = [f for f in out if kept[f.text] is f]
    for fact in out:
        if budget_note is not None:
            fact.checks["span_budget"] = dict(budget_note)
    return out


def _redraft(facts: list[Fact], reply: dict, messages: list[dict], shown: list[Span],
             spans: dict[int, Span], call: Callable, *, outlet: str,
             first_party: bool, source: Source | None = None,
             people: dict[str, Person] | None = None) -> list[Fact]:
    """Send the facts whose voice or references failed back ONCE, each with
    its defect named, and keep a correction only when it clears what it was
    sent back for. A correction keeps its fact's id. What the extractor
    cannot correct stays as it was, with its checks: a blocking defect
    withholds it from the writer, an advisory one is the record. Bad output
    on the redraft keeps the originals, and so does a transport or provider
    fault: the first reply is already in hand and the redraft is optional.
    A correction that drops a credit the source still shows is refused
    (checks.facts.credit_dropped)."""
    numbered = {n + 1: f for n, f in enumerate(facts) if _redraft_reasons(f)}
    if not numbered:
        return facts
    lines = [f"{n}: {', '.join(_redraft_reasons(f))}" for n, f in numbered.items()]
    ask = ("Some facts in your list were rejected, each given as data after its "
           "number in your list: [" + " | ".join(lines) + "]. Reply with a corrected "
           "version of each one you can correct, with replaces set to its number: "
           "credit it to whoever the cited sentences show speaking, or give it the "
           "voice the article itself speaks in, and make it stand on its own. A figure "
           "that another sentence gives needs that sentence in means. Leave out any you "
           "cannot correct.")
    convo = messages + [{"role": "assistant", "content": json.dumps(reply)},
                        {"role": "user", "content": ask}]
    try:
        fixed = call(PURPOSE, convo, redraft_schema([s.id for s in shown], list(numbered)),
                     name="extract_redraft")
    except BAD_OUTPUT:
        return facts
    except gateway.ConfigError:
        raise
    except gateway.GatewayError as exc:
        for f in numbered.values():
            f.checks["redraft"] = {"ok": False, "detail": f"redraft not run "
                                   f"({getattr(exc, 'kind', 'error')}: {type(exc).__name__})"}
        return facts
    out = list(facts)
    for item in fixed["facts"]:
        n = item.get("replaces")
        if n not in numbered:
            continue
        old = numbered[n]
        new = _fact_from_reply(item, old.id, outlet=outlet, first_party=first_party)
        if source is not None:
            new = _finish(new, source, people or {})
        new = _check_fact(new, spans, first_party=first_party)
        sent_for = [name for name in REDRAFT_CHECKS
                    if name in old.checks and not old.checks[name]["ok"]]
        cleared = all(new.checks.get(name, {"ok": True})["ok"] for name in sent_for)
        if cleared and (new.ok or not old.ok) and not _credit_dropped(old, new, spans):
            new.checks["redraft"] = {"ok": True, "detail": "replaced after: "
                                     + "; ".join(_redraft_reasons(old))}
            out[n - 1] = new
    for n, f in numbered.items():
        if out[n - 1] is f:
            f.checks["redraft"] = {"ok": False, "detail": "kept after a failed redraft"}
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
        ids = schema["properties"]["facts"]["items"]["properties"]["span_id"]["enum"]
        assert ids == [1, 2, 3], ids
        return {"facts": [{"text": "Harbor Robotics will ship the Tern 3 arm in March.",
                           "kind": "event", "span_id": 1, "status": "announced",
                           "names": ["Harbor Robotics", "Tern 3"], "figures": [],
                           "quote": None, "speaker": None}]}

    _check_fact = lambda fact, spans, first_party=False: fact  # noqa: E731  (offline)
    got = extract(src, call=stub, prior_facts=[Fact("f4", "x", "event", [1])])
    assert [f.id for f in got] == ["f5"] and got[0].span_ids == [1], got
    assert len(budget_spans([Span(i, "word " * 400) for i in range(1, 200)])) < 199
    print("extract OK")
