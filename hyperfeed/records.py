"""The data that flows between stages. Plain dataclasses, JSON round-trippable.

The contract (design doc, "Quality and fact-checking"): source sentences are
numbered SPANS; FACTS cite span ids; written SENTENCES cite fact ids. Every
check goes back to the source spans, never to the fact sheet.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from typing import Any

STATUS_WORDS = ("announced", "available", "shipped", "proposed", "reported", "rumored", "n/a")
FACT_KINDS = ("event", "figure", "quote", "claim")
# What a fact DOES in the story, which the writer orders and selects by.
# Kind says what a fact is made of; role says why a listener needs it.
FACT_ROLES = ("event", "point", "cause", "consequence", "next", "reaction",
              "caveat", "detail", "background", "allegation", "response", "thesis")
# allegation: a charge against a named party; response: that party's own
# reply to it (baseline 7 aired Kao's pay-to-play allegation and dropped
# Schatz's denial); thesis: the argument the article itself makes in its own
# voice (a column's or an analysis's claim, never a source's).
# WHOSE VOICE a fact is in, which decides how the writer credits it. Baseline
# 6 shipped "Asana says" for OpenAI's narration of its Asana customer story
# and "Apple says" for Ars Technica's own appositive: one attribution string
# could not tell "the article reports X saying it" from "the article says it
# about X". none: a news outlet's own reporting, credited to no one.
# publisher: the article's own narration where the publisher (or a column's
# author) is a party, credited to it. speech: the article reports the party
# saying, claiming, estimating or believing it. quoted: the party's own words
# in quotation marks.
VOICES = ("none", "publisher", "speech", "quoted")
# What the article is, as the extractor reads it. first_party: an
# organisation writing about itself, its products, research, customers or
# partners; its figures and results are its own claims.
ARTICLE_KINDS = ("news", "opinion", "first_party")
# What the article is, read deterministically from the source itself
# (text.genre): its URL, its closing lines, its narration. "" = not read.
GENRES = ("news", "opinion", "interview", "press_release", "vendor_post", "customer_story")
SENTENCE_TYPES = ("fact", "context", "transition")
VARIANT_KINDS = ("full", "update")


@dataclass(frozen=True)
class Span:
    id: int          # 1-based, stable for the life of the source
    text: str


@dataclass
class Source:
    url: str
    title: str
    outlet: str
    published: str           # ISO 8601, or "" when unknown
    text: str                # extracted article text
    spans: list[Span] = field(default_factory=list)
    genre: str = ""          # one of GENRES, "" when not read (text.genre)
    author: str = ""         # the writer the article names (a column's author), or ""
    origin: str = ""         # the organisation that issued a republished release, or ""
    column: str = ""         # "labelled" when the site itself calls the piece an opinion
                             # column (text.genre), "" when that is only inferred
    image: str = ""          # the picture the page offers for links to it, or ""


@dataclass
class Figure:
    value: str               # as written in the source, e.g. "5,000", "$5B", "38.3%"
    unit: str = ""           # "", "%", "USD", "GB", "people", ...
    name: str = ""           # the entity the figure belongs to, as the source names it


@dataclass
class Person:
    """A person a fact names, with the descriptor the article gives them,
    copied from span `span_id` ("The Verge's London-based AI reporter")."""
    name: str
    descriptor: str
    span_id: int


@dataclass
class Fact:
    id: str                  # "f1", "f2", ... unique within an edition
    text: str
    kind: str                # one of FACT_KINDS
    span_ids: list[int]
    status: str = "n/a"      # one of STATUS_WORDS
    names: list[str] = field(default_factory=list)
    figures: list[Figure] = field(default_factory=list)
    quote: str | None = None     # verbatim quoted words, when kind == "quote"
    speaker: str | None = None   # who the source says said them
    role: str = "detail"       # one of FACT_ROLES
    attribution: str = ""      # who the source credits with the claim; "" = stated as fact
    checks: dict[str, Any] = field(default_factory=dict)  # check name -> result
    ok: bool = True          # False once any blocking fact check fails
    voice: str = ""            # one of VOICES; "" on facts extracted before voice existed
    people: list[Person] = field(default_factory=list)  # who the fact names, as the article describes them


def fact_voice(fact: Fact) -> str:
    """The fact's voice, inferred for a fact stored before voice existed: a
    quote is quoted, an attribution is speech, nothing is none. The inference
    cannot see a publisher's narration (it reads as speech), which is the
    error the field was added to make visible."""
    if fact.voice in VOICES:
        return fact.voice
    if fact.quote:
        return "quoted"
    return "speech" if (fact.attribution or "").strip() else "none"


@dataclass
class Sentence:
    idx: int
    text: str
    type: str                # one of SENTENCE_TYPES
    fact_ids: list[str] = field(default_factory=list)
    verdicts: dict[str, Any] = field(default_factory=dict)  # check name -> result
    repaired: bool = False
    deleted: bool = False
    delete_reason: str = ""


@dataclass
class Variant:
    story_id: str
    kind: str                # one of VARIANT_KINDS
    fact_ids: list[str]
    headline: str = ""
    bullets: list[Sentence] = field(default_factory=list)
    sentences: list[Sentence] = field(default_factory=list)
    dropped: str = ""        # "" or a drop kind: thin, undraftable, unverifiable, ...
    detail: str = ""
    # fix7/frame: the fixed sentence spoken once after the first sentence of a
    # story (checks.spoken.story_frame), and the party whose claims it credits
    # ("" for a column whose author the lines name).
    frame: str = ""
    frame_party: str = ""


@dataclass
class Packet:
    """A frozen story for the eval harness."""
    id: str
    tags: list[str]          # e.g. ["v1_failure", "ai"], ["regular", "sports"]
    source: Source
    prior_facts: list[Fact] = field(default_factory=list)  # earlier edition, for update variants
    notes: str = ""          # what this packet is meant to exercise


def to_dict(obj: Any) -> Any:
    return asdict(obj)


def _build(cls, data: dict):
    kwargs = {}
    hints = {f.name: f for f in fields(cls)}
    for key, value in data.items():
        if key not in hints:
            raise KeyError(f"{cls.__name__} has no field {key!r}")
        kwargs[key] = value
    return cls(**kwargs)


def span_from(d: dict) -> Span:
    return _build(Span, d)


def source_from(d: dict) -> Source:
    d = dict(d)
    d["spans"] = [span_from(s) for s in d.get("spans", [])]
    return _build(Source, d)


def fact_from(d: dict) -> Fact:
    d = dict(d)
    d["figures"] = [_build(Figure, f) for f in d.get("figures", [])]
    d["people"] = [_build(Person, p) for p in d.get("people", [])]
    return _build(Fact, d)


def sentence_from(d: dict) -> Sentence:
    return _build(Sentence, d)


def variant_from(d: dict) -> Variant:
    d = dict(d)
    d["bullets"] = [sentence_from(s) for s in d.get("bullets", [])]
    d["sentences"] = [sentence_from(s) for s in d.get("sentences", [])]
    return _build(Variant, d)


def packet_from(d: dict) -> Packet:
    d = dict(d)
    d["source"] = source_from(d["source"])
    d["prior_facts"] = [fact_from(f) for f in d.get("prior_facts", [])]
    return _build(Packet, d)


if __name__ == "__main__":
    p = Packet("p1", ["regular"], Source("https://example.com/a", "T", "example.com", "",
               "One. Two.", [Span(1, "One."), Span(2, "Two.")]),
               [Fact("f1", "One.", "event", [1], figures=[Figure("5", "", "X")])])
    assert packet_from(to_dict(p)) == p
    v = Variant("s1", "full", ["f1"], "H", [Sentence(0, "b", "fact", ["f1"])], [Sentence(0, "s", "fact", ["f1"])])
    assert variant_from(to_dict(v)) == v
    print("types OK")


# The article's publisher is part of the source: "OpenAI says it banned ..."
# is true of a post on openai.com that only ever says "we". Checks read span
# 0, a byline, alongside the article's own sentences (which start at 1); the
# extractor never sees it and so no fact can cite it. Without it, the first
# run that attributed claims deleted 11 of 14 sentences of OpenAI's own report
# as naming someone "not named anywhere in the source".
BYLINE_SPAN_ID = 0


def byline(source: "Source") -> Span | None:
    """Span 0. It always ends "published by <outlet>." (eval.mutations reads
    the publisher there). A column names its author and a republished
    release its issuer, so a claim credited to either is the publisher's own
    and no check reads it as a name from elsewhere."""
    outlet = (source.outlet or "").strip()
    if not outlet:
        return None
    what = {"opinion": "This opinion column", "interview": "This interview",
            "press_release": "This press release"}.get(source.genre, "This article")
    by = ""
    if source.genre == "press_release" and source.origin.strip():
        by = f" was issued by {source.origin.strip()} and"
    elif source.author.strip():
        by = f" was written by {source.author.strip()} and"
    return Span(BYLINE_SPAN_ID, f"{what}{by} was published by {outlet}.".replace(" and was ", " and "))


def byline_genre(span: Span | None) -> str:
    """The genre span 0 states ("" for a plain article)."""
    m = re.match(r"This (opinion column|interview|press release)\b", span.text) if span else None
    return {"opinion column": "opinion", "interview": "interview",
            "press release": "press_release"}.get(m.group(1), "") if m else ""


def check_spans(source: "Source") -> dict[int, Span]:
    """The spans checks read: the article's sentences by id, plus the byline."""
    spans = {s.id: s for s in source.spans}
    if BYLINE_SPAN_ID in spans:
        raise ValueError("span ids start at 1; 0 is the byline")
    b = byline(source)
    return ({BYLINE_SPAN_ID: b} if b else {}) | spans
