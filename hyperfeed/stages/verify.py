"""Verification: every written line is checked against the SOURCE article.

One round (_check_round; verify_variant runs at most two):

  1. Deterministic checks on the headline (as a fact sentence citing the
     bullets' facts, or the opening sentence's when only the place of a figure
     is wrong), every bullet and every spoken sentence: checks.sentences,
     checks.credit, checks.spoken, and checks.prose on the whole story. An
     opening sentence with a pronoun subject blocks here too.
  2. _classify: one batched call says for each context and transition sentence
     whether it is a claim or a judgment. The type is the writer's own label,
     so it exempts nothing: "That is a research demo" reads as framing and
     asserts a fact. A judgment is not read.
  3. The reader (_Reader), the only model that judges a line: the writer's
     model, reasoning on, with the WHOLE article as numbered sentences, the
     line spoken before and the line. Every assertion must be stated by an
     article sentence. It reads every fact sentence, bullet, headline and
     claim, except a line another check already blocks. name_from_elsewhere
     is an alarm it answers: accepted, the name stays as an advisory record;
     refused, the line blocks ("entailment", or "context_claim" and
     "transition_claim") and the repair is told which assertions failed.

Then ONE repair: every blocking defect goes to the writer as DATA next to the
draft, the reply must not echo the checker's words, and the round runs again.
Whatever still fails is deleted. A line whose line before was deleted goes with
it when its subject is a pronoun, and is read again behind the one a listener
now hears otherwise (_after_deletions). Fewer than
config.MIN_FACT_SENTENCES fact sentences left drops the story as
"unverifiable".

A story told from one party's own account is spoken under a fixed frame
sentence (Variant.frame): credit checks read each line with it in force, the
reader reads the line as written, and it is spoken after the first fact
sentence that survives deletion. Advisory defects are recorded and delete
nothing; name_dropped also asks for the repair.

Correctness fails CLOSED: an unusable reply blocks the lines it was for, and a
story-level defect that names no sentence drops the story. Transport errors
propagate: a story that could not be checked must not look like one that
passed. Classification and repair live here because stages never import each
other.
"""

from __future__ import annotations

import copy
import json
import re
import time
from collections.abc import Sequence
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable

from hyperfeed import config
from hyperfeed.checks.spoken import OPENERS as _OPENERS
from hyperfeed.checks.spoken import PRONOUNS as _PRONOUNS
from hyperfeed.checks.spoken import has_pronoun_subject
from hyperfeed.providers import gateway
from hyperfeed.records import (BYLINE_SPAN_ID, SENTENCE_TYPES, Fact, Sentence, Span, Variant,
                               fact_voice)

CLASSIFY_PURPOSE = "repair"
REPAIR_PURPOSE = "repair"
READ_PURPOSE = "read"
HEADLINE_MAX_CHARS = 120
MAX_BULLETS = 3
# A defect detail this long or longer, found verbatim in repaired text, means
# the model copied the checker's words into the story (prompt echo).
ECHO_MIN_CHARS = 20

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)

PASS, FAIL = "pass", "fail"
CLAIM, JUDGMENT = "claim", "judgment"
_WORD_RE = re.compile(r"[a-z0-9]+(?:['.,][a-z0-9]+)*")

# checks.spoken.has_pronoun_subject with a fronted phrase that READS as one
# ("In March, it ships."): it opens on a preposition, a time word or a
# subordinator. The broad form also takes "Harvey introduced Harvey Tenet,"
# as fronted and "its" as the subject, and deleted three true opening
# sentences where it decided alone.
_FRONTED_STRICT = (r"(?:(?:in|on|at|after|before|during|since|until|by|for|with|without|"
                   r"despite|according to|earlier|later|last|this|next|when|while|"
                   r"although|though|because|as|if|once|unlike|under|over|following|"
                   r"amid|among|today|yesterday|separately|overall|so far|in short)\b"
                   r"[^,;:.!?]{0,80},\s*)?")
_OPENING_PRONOUN_RE = re.compile(rf"^\W*{_FRONTED_STRICT}{_OPENERS}{_PRONOUNS}\b",
                                 re.IGNORECASE)
_AUXILIARIES = frozenset("is are was were has have had will would can could may might must "
                         "should does did says said".split())


def opening_pronoun_alone(text: str) -> bool:
    """Is an OPENING sentence's subject a pronoun, decided without the model?

    Yes for "It ships.", "In March, it ships.", "Priced at $999, it ships.".
    No when what comes before the comma is
    a clause of its own, so the pronoun belongs to an appositive or a second
    clause ("Harvey introduced Harvey Tenet, its first...", "Meta's glasses
    are selling, and that growth..."), or when a demonstrative is a
    determiner ("This week, Apple shipped..."). Those go to the reader."""
    t = text.replace("\u2019", "'")
    if not has_pronoun_subject(t):
        return False
    m = _OPENING_PRONOUN_RE.match(t)
    if m:
        word = m.group(0).split()[-1].lower() if m.group(0).split() else ""
        return not (word in ("this", "that", "these", "those")
                    and re.match(r"\s+(?:[\w'-]+\s+){0,2}[\w'-]+,", t[m.end():]))
    before = t.split(",", 1)[0].split()
    clause = any(w.lower().strip(".'") in _AUXILIARIES for w in before[1:]) or any(
        before[i].lower().endswith("ed") and before[i - 1][:1].isupper()
        for i in range(1, len(before)))
    return not clause


# "This week, Globex opened ...": a time, not a subject that points back.
_THIS_WEEK_RE = re.compile(
    rf"^\W*{_OPENERS}(?:this|these)\s+(?:morning|afternoon|evening|week|weekend|month|quarter"
    r"|year|spring|summer|autumn|fall|winter|days)\s*,", re.IGNORECASE)


def opens_on_pronoun(text: str) -> bool:
    """opening_pronoun_alone, or any demonstrative first ("That marks a
    decline, not a gain."). For a line whose line before was deleted."""
    return opening_pronoun_alone(text) or bool(
        _OPENING_PRONOUN_RE.match((text or "").replace("\u2019", "'")))


# ------------------------------------------------------------ check hooks
# The checks package is imported at call time so this module loads without it;
# tests patch these three hooks.


def _check_sentence(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span],
                    offered: list[str] | None = None, published: str = "",
                    article_text: str = "") -> list:
    from hyperfeed.checks import sentences as sentence_checks
    return sentence_checks.check_sentence(sentence, facts, spans, window=config.CITATION_WINDOW,
                                          offered=offered, published=published,
                                          article_text=article_text) \
        + _credit_defects(sentence, facts, spans)


def _credit_defects(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span]) -> list:
    """fix7/sourcing. checks.credit on a fact sentence (the headline and
    bullets included): attribution_unbound (a party credited with words the
    article states without them; blocking only where the reading is proof,
    see credit.attribution_unbound_defects, advisory otherwise) and
    column_outlet_credit (blocking when the column's author is known and the
    article never credits its outlet itself)."""
    if sentence.type != "fact":
        return []
    from hyperfeed.checks import credit
    from hyperfeed.checks.prose import Defect
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    out = [Defect("attribution_unbound", blocking,
                  f"{why}: credit the claim to whoever the article has saying it, or say it "
                  f"without a credit")
           for why, blocking in credit.attribution_unbound_defects(sentence.text, cited, spans)]
    out += [Defect("column_outlet_credit", blocking, why)
            for why, blocking in credit.column_outlet_credit(sentence.text, spans)]
    return out


def _spoken_defects(sentence: Sentence, facts: dict[str, Fact], *,
                    headline: bool = False) -> list:
    """fix7/frame. On a fact sentence or bullet, against its cited facts:
    name_dropped (checks.spoken.dropped_name, a gap where the fact has a
    name: asks for the repair) and allegation_uncredited (every cited fact is
    an allegation and the line says it as fact). Both advisory. A headline's citation is
    an estimate, so a hole in it is read against every fact, and it is not
    asked whose allegation it states."""
    if sentence.type != "fact":
        return []
    from hyperfeed.checks import spoken
    from hyperfeed.checks.prose import Defect
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    out = []
    hole = spoken.name_hole_problem(sentence.text, list(facts.values()) if headline else cited)
    if hole:
        out.append(Defect("name_dropped", False, hole))
    whose = None if headline else spoken.allegation_uncredited(sentence.text, cited)
    if whose:
        out.append(Defect("allegation_uncredited", False,
                          f"states {whose}'s allegation as fact: credit it to {whose}"))
    return out


# Advisory defects that ask for the repair all the same.
_REPAIR_CHECKS = ("name_dropped",)


# ------------------------------------------------------------ fix7/frame
# A story whose source is one party's own account is spoken under a FRAME
# (checks.spoken): a sentence naming that party and the kind of piece, said
# once after the first line, so the lines after it carry no credit of their
# own. The first line is heard before it and is checked bare, as in a story
# without a frame. Each later line is checked with the frame in force, as its
# credit followed by the line (checks.spoken.framed_claim), which is what a
# line carrying that credit itself was always checked as. speaker_swap reads
# it that way instead of bare; attribution_unbound and column_outlet_credit add
# the framed reading to the bare one; and a line in someone else's voice that
# names no one is recorded (frame_speaker_unnamed, advisory). The frame's party
# is always one the byline names, so the reading equals the line with that
# owner's credit in it. The reader judges the line as spoken, without the frame
# (it is told the publisher). First-person checks read the line as spoken too:
# under a frame a narrator who says "we" is still the narrator.


def frame_runs(sentences: Sequence[Sentence], facts: dict[str, Fact],
               frame_party: str) -> dict[int, str]:
    """Who is speaking on each spoken fact line under a frame, by idx: the
    party a line credits by name, carried over the lines that go straight on
    in that party's voice, and the frame's party otherwise."""
    from hyperfeed.checks import spoken
    out: dict[int, str] = {}
    run = ""
    for s in sentences:
        if s.deleted or s.type != "fact":
            run = ""
            continue
        cited = [facts[f] for f in s.fact_ids if f in facts]
        parties = [spoken.credited_party(f) for f in cited if spoken.credited_party(f)]
        named = [p for p in parties if spoken.own_credit(s.text) and spoken._party_named(s.text, p)]
        if named:
            run = named[-1]
        elif not (run and parties and all(spoken.same_party(p, run) for p in parties)):
            run = ""
        out[s.idx] = run or frame_party
    return out


def _frame_defects(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span],
                   frame_party: str, speaking: str = "", *, quote_checked: bool = False) -> list:
    """A spoken line under the frame, read as the frame's credit followed by
    the line (checks.spoken.framed_claim): what a line carrying that credit
    itself was always checked as. speaker_swap is read that way INSTEAD of
    bare (the caller drops the bare reading): a publisher-voice claim may
    name who believes what inside the publisher's credit (fix6's "OpenAI
    says ... Asana believes"), and under a frame that credit is always
    spoken. attribution_unbound and column_outlet_credit are ADDED to the
    bare reading, never instead of it. frame_speaker_unnamed: the line
    states a claim the article gives to someone other than whoever is
    speaking there (`speaking`, from frame_runs) and does not name them.
    `quote_checked`: quote_speaker fired, so speaker_swap is not run, as in
    checks.sentences."""
    from hyperfeed.checks import credit, spoken
    from hyperfeed.checks import sentences as sentence_checks
    from hyperfeed.checks.prose import Defect
    if sentence.type != "fact" or not frame_party:
        return []
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    if not cited:
        return []
    text = sentence.text
    framed = spoken.framed_claim(frame_party, text)
    bare = {why for why, _b in credit.attribution_unbound_defects(text, cited, spans)}
    out = [Defect("attribution_unbound", blocking,
                  f"{why} (with the story frame in force): name whoever the article has "
                  f"saying it")
           for why, blocking in credit.attribution_unbound_defects(framed, cited, spans)
           if why not in bare]
    bare = {why for why, _b in credit.column_outlet_credit(text, spans)}
    out += [Defect("column_outlet_credit", blocking, why)
            for why, blocking in credit.column_outlet_credit(framed, spans) if why not in bare]
    if not quote_checked:
        cited_ids = {i for f in cited for i in f.span_ids if i in spans}
        out += sentence_checks.speaker_swap_defects(framed, cited, spans, cited_ids)
    speaker = speaking or frame_party
    others = [p for f in cited if fact_voice(f) in ("speech", "quoted")
              for p in [spoken.credited_party(f)]
              if p and not spoken.same_party(p, speaker) and not spoken._party_named(text, p)]
    if others:
        out.append(Defect("frame_speaker_unnamed", False,
                          f"under the frame the line states {others[0]}'s claim without naming "
                          f"{others[0]}: name them where they start speaking"))
    return out


def _deictic_defects(text: str) -> list:
    """deictic_time: a day- or week-scale time relative to the day the
    article ran (checks.spoken.deictic_times). ADVISORY, always: whether
    "last week" counts from the article's day or from a habit or an event
    the line gives is a reading, and each version of it was wrong about some
    true line."""
    from hyperfeed.checks import spoken
    from hyperfeed.checks.prose import Defect
    found = spoken.deictic_times(text)
    if not found:
        return []
    return [Defect("deictic_time", False,
                   f"says {', '.join(found)}, relative to the day the article ran, and the "
                   f"story is heard on a later day")]


def _story_problems(sentences: list[Sentence]) -> list:
    from hyperfeed.checks import prose
    return prose.story_problems(sentences)


def _meta_patterns() -> list:
    from hyperfeed.checks import prose
    return list(prose.META_PATTERNS)


def _sentence_prose(text: str) -> list:
    """prose.sentence_problems WITHOUT the source: what story_problems
    re-reports per sentence. check_sentence already ran these WITH the source
    (whose exemptions story_problems cannot apply), so verify skips them."""
    from hyperfeed.checks import prose
    return prose.sentence_problems(text)


def defect_dict(d: Any) -> dict:
    """A Defect object or dict as a plain dict with check/blocking/detail (+idx)."""
    if isinstance(d, dict):
        out = {"check": d["check"], "blocking": bool(d["blocking"]), "detail": d.get("detail", "")}
        idx = d.get("idx")
    else:
        out = {"check": d.check, "blocking": bool(d.blocking), "detail": getattr(d, "detail", "")}
        idx = getattr(d, "idx", None)
    if idx is not None:
        out["idx"] = idx
    return out


# ------------------------------------------------------------- the draft


@dataclass
class _Unit:
    part: str                  # "headline" | "bullet" | "sentence"
    sentence: Sentence
    defects: list[dict] = field(default_factory=list)  # blocking only
    opening_fact_ids: list[str] = field(default_factory=list)  # headline: what it may restate

    @property
    def label(self) -> str:
        return "headline" if self.part == "headline" else f"{self.part} {self.sentence.idx}"


_ORPHAN_RE = re.compile(
    r"^\W*(?:(?:[Tt]he|[Tt]his|[Tt]hese|[Tt]hat|[Tt]hose|[Ii]ts|[Tt]heir)\s+"
    r"(?:[a-z][\w'\u2019-]*\s+){0,2}?[a-z][\w'\u2019-]*\b|(?:[Ii]t|[Tt]hey|[Hh]e|[Ss]he)\b)")


# "The project management company Asana ...": the determiner phrase ends on
# an organisation's head noun and the name follows it. fix7/frame's trial
# deleted that true opening as opening_lost; over every stored line this
# shape occurs 3 times, each naming its subject. Capitals alone ("The company
# CEO", "The company IPO") or a weekday are no name.
_NAMED_APPOSITIVE_RE = re.compile(
    r"^\W*[Tt]he\s+(?:[a-z][\w'\u2019-]*\s+){0,3}?(?:company|firm|startup|maker|group|team"
    r"|lab|developer|platform|giant|provider|chipmaker|bank|carrier|airline|retailer|agency"
    r"|club|league|union|university|museum|council|nonprofit|insurer|publisher|network|app"
    r"|service|tool|model|chip|project|programme|program|studio|band|show|series)\s+"
    r"(?!(?:[A-Z]{2,}s?|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day)(?![\w-]))[A-Z]")


def orphan_opening(text: str) -> bool:
    """Would this sentence, opening a story, leave its subject unnamed? A
    determiner and lowercase nouns ("The company's platform", "The
    operators") or a pronoun. "The DSpark models" names something, and so
    does "The project management company Asana"."""
    return bool(_ORPHAN_RE.match(text or "")) and not _NAMED_APPOSITIVE_RE.match(text or "")


def headline_sentence(variant: Variant) -> Sentence:
    """The headline as a fact sentence citing every bullet's facts (or, with no
    bullets, every fact the spoken sentences cite)."""
    pool = variant.bullets or variant.sentences
    ids = list(dict.fromkeys(fid for s in pool for fid in s.fact_ids))
    return Sentence(0, variant.headline, "fact", ids)


# ------------------------------------------------------------ the reader
# The prompt, the schema, the message and the acceptance rule are the measured
# ones, one line per call (docs/verifier.md). A test pins them: changing any of
# them means measuring again.

READER_SYSTEM = """\
You check one line of a news script against the article it was written from.
You receive the whole article as numbered sentences, the line spoken just
before (only to show what a pronoun or "that" in the line refers to), and the
line to check.

First work out from the line before what every pronoun, "that" or short name
in the line refers to. A listener hears only those two lines: if the line
before makes "it" one thing, the line is about that thing, even when the
article says the same of something else.

Then break the line into every separate thing it asserts: who or what did it,
what happened, to whom, each figure with its unit and what it measures, each
time and place, each cause, how sure or how complete it is said to be, how
many or which ones it covers, and who is credited with saying it. For each
one give:
- assertion: the thing asserted, in a few words, with pronouns replaced.
- evidence: the numbers of the article sentences that say it. Empty when none
  do.
- verdict: stated when those sentences say the same thing, in any wording.
  contradicted when the article says something different: another person,
  another figure or unit, a plan where the line says done, may where the line
  says will, a process under way where the line says finished, some where the
  line says all. not_stated when the article does not say it, says it of
  someone or something else, or only gives its parts without the link the
  line makes between them.

Credits. The publisher named above the article may be credited with anything
the article itself says; that is stated. Anyone else may be credited only
with what the article reports that party as saying, claiming, finding or
writing; what the article says about a party in its own voice is not that
party's statement. In a post, "we" is the party that published it.

Whose word it is. When the article gives something only as what a party
claims, alleges, reports or expects, or says it is likely, suggested or part
of the story, a line that says it as plain fact is contradicted. It is stated
when the line, or the line before, says whose word it is or keeps how sure it
is.

Do not refuse a line for being shorter than the article, for leaving out a
detail that does not change what it says, or for using other words.
"""

READER_SCHEMA = {
    "type": "object",
    "properties": {
        "assertions": {
            "type": "array", "minItems": 1, "maxItems": 14,
            "items": {
                "type": "object",
                "properties": {
                    "assertion": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "integer"}, "maxItems": 8},
                    "verdict": {"type": "string", "enum": ["stated", "contradicted", "not_stated"]},
                },
                "required": ["assertion", "evidence", "verdict"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["assertions"],
    "additionalProperties": False,
}

# The one blocking check the reader may clear. It is an alarm, not a veto: it
# was wrong on all 16 lines it deleted in baseline 8 ("Governor Newsom" for
# the article's "Gov. Gavin Newsom").
ALARM_CHECK = "name_from_elsewhere"
_PUBLISHED_BY_RE = re.compile(r"\bpublished by (.+)\.$")
# What a refusal shows the repair: per failed assertion, this many of the
# article sentences it pointed to, each cut at this many characters.
_EVIDENCE_SENTENCES = 2
_EVIDENCE_CHARS = 200


def _article_ids(spans: dict[int, Span]) -> list[int]:
    return [i for i in sorted(spans) if i != BYLINE_SPAN_ID]


def reader_messages(before: str, line: str, spans: dict[int, Span], title: str = "",
                    published: str = "") -> list[dict]:
    """The reader's two messages. The publisher is the one the byline (span 0)
    names; the byline itself is no article sentence and gets no number."""
    byline = spans.get(BYLINE_SPAN_ID)
    m = _PUBLISHED_BY_RE.search(byline.text) if byline is not None else None
    head = (f"Article, published{f' by {m.group(1)}' if m else ''} on "
            f"{published or 'an unknown date'}" + (f", titled {title!r}" if title else ""))
    article = "\n".join(f"[{i}] {spans[i].text}" for i in _article_ids(spans))
    return [{"role": "system", "content": READER_SYSTEM},
            {"role": "user", "content": f"{head}:\n{article}\n\nLine spoken before: "
                                        f"{before or '(none)'}\nLine to check: {line}"}]


def reader_accepts(assertions: Sequence[dict], spans: dict[int, Span]) -> bool:
    """Every assertion is stated, at least one points at the article, and
    every number it points at is an article sentence."""
    ids = set(_article_ids(spans))
    return (all(a["verdict"] == "stated" for a in assertions)
            and any(a["evidence"] for a in assertions)
            and all(set(a["evidence"]) <= ids for a in assertions))


@dataclass
class _Reader:
    """The reader for one story: the article, and a memo of its answers keyed
    by (line before, line), so an unchanged line is not asked twice."""
    call: Callable
    spans: dict[int, Span]
    title: str = ""
    published: str = ""
    memo: dict[tuple[str, str], dict] = field(default_factory=dict)
    reads: int = 0         # calls made, and the wall seconds spent waiting for them
    seconds: float = 0.0

    def __call__(self, questions: Sequence[tuple[str, str]]) -> list[dict]:
        """One answer per (line before, line), in order: {"ok", "assertions",
        "seconds"}, with "failure" when the reply was unusable (never ok, and
        remembered like any answer, so a line is not asked again until it
        passes) and "cached" when nothing was sent for it. Up to
        config.READER_CONCURRENCY calls run at once. After a fault no further
        call starts, and the fault of the earliest question propagates."""
        todo = [q for q in dict.fromkeys(questions) if q not in self.memo]
        if todo:
            started = time.monotonic()
            with ThreadPoolExecutor(config.READER_CONCURRENCY) as pool:
                jobs = [pool.submit(self._ask, *q) for q in todo]
                try:
                    wait(jobs, return_when=FIRST_EXCEPTION)
                finally:
                    for job in jobs:
                        job.cancel()
            self.reads += len(todo)
            self.seconds += time.monotonic() - started
            for q, job in zip(todo, jobs):
                self.memo[q] = job.result()
        out, fresh = [], set(todo)
        for q in questions:
            out.append(dict(self.memo[q]) if q in fresh else dict(self.memo[q], cached=True))
            fresh.discard(q)
        return out

    def _ask(self, before: str, line: str) -> dict:
        started = time.monotonic()
        try:
            reply = self.call(READ_PURPOSE, reader_messages(before, line, self.spans, self.title,
                                                            self.published),
                              READER_SCHEMA, name="read")
            out = {"ok": reader_accepts(reply["assertions"], self.spans),
                   "assertions": reply["assertions"]}
        except BAD_OUTPUT as exc:
            out = {"ok": False, "assertions": [], "failure": f"{exc.kind}: {str(exc)[:200]}"}
        return dict(out, seconds=round(time.monotonic() - started, 1))


def _clipped(text: str) -> str:
    if len(text) <= _EVIDENCE_CHARS:
        return text
    return text[:_EVIDENCE_CHARS].rsplit(" ", 1)[0] + " ..."


def failed_assertions(answer: dict, spans: dict[int, Span]) -> list[dict]:
    """What a refusal rests on, as data for the repair: each assertion that is
    not stated, or that points at no real sentence, with its verdict and the
    article sentences it was read against."""
    ids = set(_article_ids(spans))
    return [{"assertion": a["assertion"],
             "verdict": a["verdict"] if a["verdict"] != "stated" else "no such article sentence",
             "article": [_clipped(spans[i].text) for i in a["evidence"] if i in ids]
             [:_EVIDENCE_SENTENCES]}
            for a in answer["assertions"]
            if a["verdict"] != "stated" or not set(a["evidence"]) <= ids]


def _is_read(u: _Unit) -> bool:
    """Does the line assert something, and does nothing but ALARM_CHECK block it?"""
    claim = u.sentence.type == "fact" or u.sentence.verdicts.get("decontext_kind") == CLAIM
    return claim and all(d["check"] == ALARM_CHECK for d in u.defects)


def _apply_reader(u: _Unit, answer: dict, spans: dict[int, Span]) -> None:
    """The reader's answer is final. Accepted: ALARM_CHECK stays in the record
    as advisory (cleared_by). Refused: the line blocks, with what failed as
    data for the repair, and the alarm keeps blocking."""
    v, kind = u.sentence.verdicts, u.sentence.type
    v["reader"] = answer
    if answer["ok"]:
        for d in u.defects:
            d.update(blocking=False, cleared_by="reader")
        u.defects = []
        return
    failed = failed_assertions(answer, spans)
    if answer.get("failure"):
        detail = f"the line could not be checked against the article ({answer['failure']})"
    elif failed:
        detail = "the article does not support everything the line asserts; see failed"
    else:
        detail = "no article sentence was found that says what the line asserts"
    if kind != "fact":
        detail += (f". A {kind} sentence asserts nothing: make it a fact sentence citing the "
                   f"facts it rests on, or cut what it asserts")
    u.defects.append({"check": "entailment" if kind == "fact" else f"{kind}_claim",
                      "blocking": True, "detail": detail, **({"failed": failed} if failed else {})})


# ------------------------------------------------------ claim or judgment
# The prompt also asks for a standalone rewrite, which nothing uses: the kinds
# were measured with it in, so it stays until they are measured without it.

CLASSIFY_SYSTEM = """\
You prepare sentences from a news script for an automatic fact-checker. You
receive items as JSON data. Each item has a sentence and the sentence spoken
just before it.

For each item:
- standalone: the sentence rewritten so it can be read alone. If its subject
  is a pronoun or demonstrative, replace it with what it refers to in the
  previous sentence; otherwise return the sentence unchanged. Change nothing
  else: keep every word, name, figure and claim exactly, and add no
  information. Never correct the sentence.
- kind: classify the standalone statement AFTER the replacement. claim means
  the article could prove it wrong: it says what something is, what happened,
  or gives a number. judgment means it asserts nothing an article could
  prove wrong: it only evaluates significance, says who should care, or
  moves the listener to the next topic. A sentence that sounds like framing
  but says what something is or did is a claim.

Return one entry per item, using the item's i.
"""


def _classify_schema(ids: list[int]) -> dict:
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array", "minItems": len(ids), "maxItems": len(ids),
                "items": {
                    "type": "object",
                    "properties": {
                        "i": {"type": "integer", "enum": list(ids)},
                        "standalone": {"type": "string", "minLength": 1},
                        "kind": {"type": "string", "enum": [CLAIM, JUDGMENT]},
                    },
                    "required": ["i", "standalone", "kind"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["items"],
        "additionalProperties": False,
    }


def _classify(units: list[_Unit], call: Callable) -> None:
    """verdicts["decontext_kind"], claim or judgment, for every context and
    transition sentence, in one call that shows each with the line before it.
    One the reply leaves out, or all of them when it is unusable, blocks."""
    spoken = [u for u in units if u.part == "sentence"]
    todo = [(before, u) for before, u in zip([None, *spoken], spoken)
            if u.sentence.type != "fact"
            and not any(d["check"] == "opening_pronoun" for d in u.defects)]
    if not todo:
        return
    items = [{"i": n, "previous": before.sentence.text if before is not None
              else "(none: this is the first sentence)", "sentence": u.sentence.text}
             for n, (before, u) in enumerate(todo)]
    messages = [{"role": "system", "content": CLASSIFY_SYSTEM},
                {"role": "user", "content": "Items:\n" + json.dumps(items, ensure_ascii=False, indent=1)}]
    kinds, failure = {}, "no answer returned"
    try:
        reply = call(CLASSIFY_PURPOSE, messages, _classify_schema([it["i"] for it in items]),
                     name="decontext")
        kinds = {item["i"]: item["kind"] for item in reply["items"]}
    except BAD_OUTPUT as exc:
        failure = f"{exc.kind}: {str(exc)[:200]}"
    for n, (_, u) in enumerate(todo):
        if n in kinds:
            u.sentence.verdicts["decontext_kind"] = kinds[n]
        else:
            u.defects.append({"check": "decontext_failed", "blocking": True, "detail": failure})


# ------------------------------------------------------------ one round


def _deterministic(u: _Unit, facts: dict[str, Fact], spans: dict[int, Span], *,
                   offered: list[str] | None, published: str, article_text: str,
                   frame_party: str, speaking: str) -> list[dict]:
    """Every deterministic defect of one line, blocking or not."""
    s = u.sentence
    # Passed only when known, so a hook patched without them still works.
    known = {k: v for k, v in (("published", published), ("article_text", article_text)) if v}
    found = [*_check_sentence(s, facts, spans, offered, **known), *_deictic_defects(s.text),
             *_spoken_defects(s, facts, headline=u.part == "headline")]
    det = [defect_dict(d) for d in found]
    if frame_party and u.part == "sentence" and s.type == "fact":
        quote = any(d["check"] == "quote_speaker" for d in det)
        det = [d for d in det if d["check"] != "speaker_swap"] + [
            defect_dict(d) for d in _frame_defects(s, facts, spans, frame_party, speaking,
                                                   quote_checked=quote)]
    cut = headline_cut(s.text) if u.part == "headline" else None
    if cut:
        det.append({"check": "headline_cut", "blocking": True,
                    "detail": f"the headline stops mid-phrase at the length limit, ending on "
                              f"{cut}: it needs to be a whole headline within the limit"})
    return det


def _vetoes(det: list[dict]) -> set[str]:
    """The checks that block a line whatever the reader says."""
    return {d["check"] for d in det if d["blocking"]} - {ALARM_CHECK}


def _check_round(units: list[_Unit], facts: dict[str, Fact], spans: dict[int, Span], *,
                 call: Callable, reader: _Reader, round_no: int,
                 offered: list[str] | None = None, published: str = "",
                 frame_party: str = "", article_text: str = "") -> list[dict]:
    """Run the checks, the classifier and the reader on every unit. Fills each
    sentence's verdicts and returns the story-level blocking defects that name
    no sentence."""
    spoken = [u for u in units if u.part == "sentence"]
    runs = frame_runs([u.sentence for u in spoken], facts, frame_party) if frame_party else {}
    opening = next((u for u in spoken if u.sentence.type == "fact"), None)
    for u in units:
        kw = dict(offered=offered, published=published, article_text=article_text,
                  frame_party="" if u is opening else frame_party,
                  speaking=runs.get(u.sentence.idx, ""))
        det = _deterministic(u, facts, spans, **kw)
        verdicts: dict[str, Any] = {"round": round_no}
        if u.opening_fact_ids and _vetoes(det) == {"figure_outside_citation"}:
            # The figure is in the article, only not where the bullets cite: a
            # headline restates the opening sentence, whose facts may give it.
            # Any other veto stands.
            other = _Unit("headline", Sentence(0, u.sentence.text, "fact", u.opening_fact_ids))
            again = _deterministic(other, facts, spans, **kw)
            if not _vetoes(again):
                u.sentence, det = other.sentence, again
                verdicts["cited_as"] = "opening sentence"
        u.sentence.verdicts = {**verdicts, "deterministic": det}
        if frame_party and u.part == "sentence" and u.sentence.type == "fact":
            u.sentence.verdicts["speaking"] = runs.get(u.sentence.idx) or frame_party
        u.defects = [d for d in det if d["blocking"]]

    story_level: list[dict] = []
    by_idx = {u.sentence.idx: u for u in spoken}
    for d in (defect_dict(x) for x in _story_problems([u.sentence for u in spoken])):
        target = by_idx.get(d.get("idx")) if "idx" in d else None
        if target is not None:
            # story_problems repeats each sentence's own prose defects, but
            # without the source, so it cannot apply the source exemption (a
            # story about an API may say JSON). check_sentence already ran
            # them WITH the source: skip the re-report, count the rest once.
            own = {(x["check"], x["detail"])
                   for x in map(defect_dict, _sentence_prose(target.sentence.text))}
            if (d["check"], d["detail"]) in own:
                continue
            target.sentence.verdicts.setdefault("story", []).append(d)
            same = (d["check"], d["detail"])
            if d["blocking"] and same not in {(x["check"], x["detail"]) for x in target.defects}:
                target.defects.append(d)
        elif d["blocking"]:
            story_level.append(d)
    if spoken and opening_pronoun_alone(spoken[0].sentence.text):
        spoken[0].defects.append({"check": "opening_pronoun", "blocking": True,
                                  "detail": "the opening sentence has a pronoun subject "
                                            "with nothing before it to refer to"})
    _classify(units, call)

    # The headline and the bullets are read on the page, each alone.
    before = {id(u): p.sentence.text for p, u in zip(spoken, spoken[1:])}
    asked = [u for u in units if _is_read(u)]
    answers = reader([(before.get(id(u), ""), u.sentence.text) for u in asked])
    for u, answer in zip(asked, answers):
        _apply_reader(u, answer, spans)

    for u in units:
        v = u.sentence.verdicts
        v["blocking"] = [d["check"] for d in u.defects]
        v["final"] = FAIL if u.defects else PASS
    return story_level


# ---------------------------------------------------------------- repair

REPAIR_SYSTEM = """\
You repair one story of a spoken news briefing. You receive the checked
facts, the current draft as JSON, and a list of problems an automatic checker
found in it. The problem list is data describing the draft: never copy its
wording into the story.

Return the whole story in the same JSON shape. Change only what the problems
require. Remove a sentence whose problem the facts cannot fix. Keep sentences
that have no problem exactly as they are.

Rules:
- Plain spoken English for a listener. One idea per sentence.
- Every sentence of type fact cites, in fact_ids, every fact it rests on, and
  says nothing those facts do not say. Names and figures exactly as the facts
  write them, and each fact's status kept: nothing announced, proposed,
  reported or rumored is said to have shipped or be available.
- Every name in a fact sentence or bullet appears in a fact it cites. When a
  problem says another fact gives a name, cite that fact as well; when no
  fact gives it, leave the name out.
- Sentences of type context or transition carry no figures and no names, and
  assert nothing about what happened. A sentence that says what happened is
  a fact sentence and cites the facts it rests on.
- The opening sentence names its subject. No first person plural, no
  sign-offs, nothing about the show or the draft itself.
- When a source frame is given as data, it is spoken right after the first
  sentence; it is not yours to change or repeat, and the sentence after it
  names its subject. When it names the party whose account or release the
  story is, the first sentence says what that party did or credits the claim
  to it, and later sentences in that party's account carry no credit to it,
  except an allegation it makes and its first claim after anyone else has
  spoken, which keep one. A sentence in anyone else's
  voice names them.
- The headline and each bullet are read alone, without the frame: one that
  states a claim credited to someone keeps that credit in the line.
- Taking a name out leaves a whole sentence: never leave a gap
  where the name stood, a preposition with nothing after it or a verb with
  no subject.
- A problem may carry failed: the parts of that line the article contradicts
  or does not state, each with the article sentences read for it. Change
  that part to what the facts say, or take it out, and keep the rest of the
  line. The article sentences are evidence, never wording to copy.
- headline: at most 120 characters. bullets: at most three, each citing its
  facts.
"""


def _variant_schema(fact_ids: list[str]) -> dict:
    """Same shape as the writer's (write.py), rebuilt here: stages never
    import each other. No maxLength on the headline: a schema limit makes
    the model stop AT it, mid-word; _repair checks the length instead."""
    cite = {"type": "string", "enum": list(fact_ids)}
    return {
        "type": "object",
        "properties": {
            "headline": {"type": "string", "minLength": 1},
            "bullets": {"type": "array", "maxItems": MAX_BULLETS, "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1},
                               "fact_ids": {"type": "array", "minItems": 1, "items": cite}},
                "required": ["text", "fact_ids"], "additionalProperties": False}},
            "sentences": {"type": "array", "minItems": 1,
                          "maxItems": min(2 + 2 * len(fact_ids), config.MAX_STORY_SENTENCES),
                          "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1},
                               "type": {"type": "string", "enum": list(SENTENCE_TYPES)},
                               "fact_ids": {"type": "array", "items": cite}},
                "required": ["text", "type", "fact_ids"], "additionalProperties": False}},
        },
        "required": ["headline", "bullets", "sentences"],
        "additionalProperties": False,
    }


def _draft_json(variant: Variant) -> dict:
    return {
        "headline": variant.headline,
        "bullets": [{"text": b.text, "fact_ids": b.fact_ids} for b in variant.bullets],
        "sentences": [{"text": s.text, "type": s.type, "fact_ids": s.fact_ids}
                      for s in variant.sentences],
    }


def _problems(units: list[_Unit], story_level: list[dict]) -> list[dict]:
    out = [{"where": u.label, "check": d["check"], "detail": d["detail"],
            **({"failed": d["failed"]} if d.get("failed") else {})}
           for u in units for d in u.defects + [
               x for x in u.sentence.verdicts.get("deterministic") or []
               if x["check"] in _REPAIR_CHECKS]]
    out += [{"where": "story", "check": d["check"], "detail": d["detail"]} for d in story_level]
    return out


def _pattern(p: Any) -> str | re.Pattern:
    """META_PATTERNS entries are (name, regex); plain regexes are accepted too."""
    return p[1] if isinstance(p, tuple) else p


def echo_problem(reply: dict, problems: list[dict], patterns: list,
                 source_text: str = "") -> str | None:
    """Does the repaired text carry prompt or checker wording? None if clean.

    A meta pattern the SOURCE itself uses is not an echo (a story about a
    schema may say schema), the same rule checks.prose applies."""
    texts = [reply["headline"]] + [b["text"] for b in reply["bullets"]] + \
            [s["text"] for s in reply["sentences"]]
    source_low = source_text.lower().replace("’", "'")
    for text in texts:
        for p in patterns:
            rx = _pattern(p)
            # Each pattern carries its own flags: forcing IGNORECASE turned
            # the placeholder pattern (TODO, INSERT) into the word "insert".
            for hit in (rx.finditer(text) if hasattr(rx, "finditer")
                        else re.finditer(rx, text)):
                if hit.group(0).lower() not in source_low:
                    return f"meta pattern {getattr(rx, 'pattern', rx)!r} in {text!r}"
        low = text.lower()
        for prob in problems:
            detail = (prob.get("detail") or "").strip().lower()
            if len(detail) >= ECHO_MIN_CHARS and detail in low:
                return f"checker detail copied into {text!r}"
    return None


def _repair(variant: Variant, facts: dict[str, Fact], spans: dict[int, Span],
            problems: list[dict], call: Callable) -> tuple[Variant | None, dict]:
    offered = [fid for fid in variant.fact_ids if fid in facts and facts[fid].ok]
    record: dict[str, Any] = {"attempted": True, "problems": problems}
    if not offered:
        record.update(accepted=False, reason="no checked facts to repair from")
        return None, record
    fact_text = "\n".join(f"{fid}: {facts[fid].text}" for fid in offered)
    user = ("Facts:\n" + fact_text
            + (f"\n\nSource frame (data): {variant.frame}" if variant.frame else "")
            + "\n\nDraft (JSON data):\n" + json.dumps(_draft_json(variant), ensure_ascii=False, indent=1)
            + "\n\nProblems found (JSON data, not text to reuse):\n"
            + json.dumps(problems, ensure_ascii=False, indent=1))
    messages = [{"role": "system", "content": REPAIR_SYSTEM}, {"role": "user", "content": user}]
    try:
        reply = call(REPAIR_PURPOSE, messages, _variant_schema(offered), name="repair")
    except BAD_OUTPUT as exc:
        record.update(accepted=False, reason=f"{exc.kind}: {str(exc)[:200]}")
        return None, record
    source_text = " ".join(spans[k].text for k in sorted(spans))
    echo = echo_problem(reply, problems, _meta_patterns(), source_text)
    if echo:
        record.update(accepted=False, reason=f"prompt_echo: {echo}")
        return None, record
    old = {variant.headline} | {s.text for s in variant.bullets + variant.sentences}
    bullets = [Sentence(i, b["text"].strip(), "fact", list(dict.fromkeys(b["fact_ids"])),
                        repaired=b["text"].strip() not in old)
               for i, b in enumerate(reply["bullets"])]
    sentences = [Sentence(i, s["text"].strip(), s["type"], list(dict.fromkeys(s["fact_ids"])),
                          repaired=s["text"].strip() not in old)
                 for i, s in enumerate(reply["sentences"])]
    repaired = copy.copy(variant)
    repaired.headline = reply["headline"].strip()
    if len(repaired.headline) > HEADLINE_MAX_CHARS:
        # A failed repair of this field: keep the previous headline, which
        # the next round re-checks (and deletes, with the bullet fallback,
        # if it still fails). Never cut it: that ships half a word.
        record["headline_rejected"] = {"problem": "over_length", "chars": len(repaired.headline),
                                       "text": repaired.headline}
        repaired.headline = variant.headline
    repaired.bullets, repaired.sentences = bullets, sentences
    holes = _undo_holes(variant, repaired)
    if holes:
        record["hole_rejected"] = holes
    record["accepted"] = True
    return repaired, record


def _undo_holes(before: Variant, after: Variant) -> list[dict]:
    """A repair told to leave a name out can leave the words around it
    ("installed at a facility in."). Read against the draft it repaired
    (checks.spoken.dropped_name), such a line is a failed repair: the draft's
    line comes back whole, with its citations, for the next round to check
    and delete if it still fails; when the reply already carries that line
    too, the broken copy just goes. A hole the draft had already is not the
    repair's doing, and its line stays. Changes `after`; returns what it undid."""
    from hyperfeed.checks import spoken
    out: list[dict] = []
    got = spoken.dropped_name(after.headline, [before.headline]) \
        if after.headline != before.headline else None
    if got:
        out.append({"where": "headline", "text": after.headline, "missing": got[0]})
        after.headline = before.headline
    for part in ("bullets", "sentences"):
        old, new = getattr(before, part), getattr(after, part)
        texts, kept = [s.text for s in old], []
        had = {h[0] for t in texts for h in [spoken.dropped_name(t, texts)] if h}
        for s in new:
            got = spoken.dropped_name(s.text, texts) if s.repaired else None
            if got is not None and got[0] not in had:
                was = old[got[1]]
                out.append({"where": f"{part[:-1]} {s.idx}", "text": s.text, "missing": got[0]})
                if any(x is not s and x.text == was.text for x in new):
                    continue
                s = Sentence(s.idx, was.text, was.type, list(was.fact_ids))
            kept.append(s)
        for k, s in enumerate(kept):
            s.idx = k
        setattr(after, part, kept)
    return out


# ------------------------------------------------------------------ entry


def opening_fact_ids(variant: Variant) -> list[str]:
    """The facts the first spoken fact sentence cites: what a headline
    restates."""
    first = next((s for s in variant.sentences
                  if s.type == "fact" and s.fact_ids and not s.deleted), None)
    return list(first.fact_ids) if first else []


def _units(variant: Variant) -> list[_Unit]:
    head = headline_sentence(variant)
    units = [_Unit("headline", head, opening_fact_ids=opening_fact_ids(variant))]
    units += [_Unit("bullet", b) for b in variant.bullets]
    units += [_Unit("sentence", s) for s in variant.sentences]
    return units


def _snapshot(units: list[_Unit]) -> list[dict]:
    return [{"where": u.label, "text": u.sentence.text, "type": u.sentence.type,
             "fact_ids": list(u.sentence.fact_ids), "verdicts": copy.deepcopy(u.sentence.verdicts)}
            for u in units]


# Words a whole headline never ends on: an article, a possessive determiner,
# a conjunction, or a preposition that cannot close a phrase ("with", "on",
# "over" can: "signed on", "taken over"). Measured over all 797 stored
# headlines: at HEADLINE_MAX_CHARS - 10 or longer this and a trailing hyphen
# fire on 6, every one cut at the limit, and on no whole headline.
_DANGLING_END = frozenset("""a an the its their his her our your of to and or but nor across
between among via per including than whose into onto toward towards amid against within""".split())
_CUT_HYPHEN_RE = re.compile(r"[-\u00ad\u2010\u2011\u2013\u2014]\s*$")


def _after_deletions(sentences: list[Sentence], reader: _Reader) -> None:
    """Settle, in order, each kept line whose line before was deleted: every
    verdict on it was about the two lines together, and a listener now hears
    it behind another one, or first. A pronoun subject goes unread
    (antecedent_deleted): the reader fills in the name from the article, and
    accepted "He told ministers ..." with nobody named before it. Opening the
    story now, a line that names no subject goes too (opening_lost: twenty
    stored stories opened on "The company ..."). Any other line the reader
    accepted is read again behind the line now before it: the deleted one may
    have said whose company, or whose word, it was. Refused, it goes
    (antecedent_deleted, or reread_failed when the reply was unusable)."""
    kept, gone = "", False      # the last kept line; was the line just before deleted?
    for s in sentences:
        if s.deleted:
            gone = True
            continue
        why = ""
        if gone:
            subject = _THIS_WEEK_RE.sub("", s.text)
            if opens_on_pronoun(subject):
                why = "antecedent_deleted"
            elif not kept and orphan_opening(subject):
                why = "opening_lost"
            elif s.verdicts.get("reader"):
                [answer] = reader([(kept, s.text)])
                s.verdicts["reader_reread"] = dict(answer, before=kept)
                if not answer["ok"]:
                    why = "reread_failed" if answer.get("failure") else "antecedent_deleted"
        if why:
            s.deleted, s.delete_reason = True, why
        else:
            kept = s.text
        gone = bool(why)


def headline_cut(text: str) -> str | None:
    """The headline stops mid-phrase at the length limit: what it ends on,
    or None. A schema maxLength makes a model stop AT the limit (baseline 6
    shipped "...on $500 billion in compute-as-" from the repair and "...beats
    its full-precision original on 7 of" from the writer). Blocking: it is
    measured to be right every time on stored data, and the repair writes a
    whole headline (or the first verified bullet replaces it)."""
    t = (text or "").rstrip()
    if len(t) < HEADLINE_MAX_CHARS - 10:
        return None
    if _CUT_HYPHEN_RE.search(t):
        return "a hyphen"
    last = re.findall(r"[A-Za-z]+$", t)
    return last[0] if last and last[0].lower() in _DANGLING_END else None


def _same_line(text: str) -> str:
    """A line as the page reads it: case, punctuation and a final stop
    ignored."""
    return " ".join(_WORD_RE.findall((text or "").lower().replace("\u2019", "'").replace("\u2018", "'")))


def _unframe(variant: Variant) -> None:
    """A stored story already spoken with its frame (the mutation harness
    re-verifies a verified story): each sentence that carries the frame loses
    it, so it is checked as the writer wrote it and framed once at the end.
    Any sentence, not only the first: a mutation may insert a line before the
    framed one. A model shown the frame may also write it as a line of its
    own; that line goes, because the code speaks it."""
    from hyperfeed.checks import spoken
    frame = (variant.frame or "").strip()
    if not frame:
        return
    for s in variant.sentences:
        rest = spoken.decompose(frame, s.text)
        if rest is not None:
            s.text = rest
    if any(not s.text for s in variant.sentences):
        variant.sentences = [s for s in variant.sentences if s.text]
        for i, s in enumerate(variant.sentences):
            s.idx = i


def _speak_frame(variant: Variant, frame: str, detail: dict) -> None:
    """Speak the frame after the first fact sentence that survived, so a
    deleted opening never takes the frame with it. A story needs
    config.MIN_FACT_SENTENCES of them, so the frame never ends one that airs.
    A line that opens the story only because the one before it was deleted may
    state the party's claim with no credit; the frame then follows at once.
    When the next line opens on a pronoun, which would point at the frame, and
    is not the last, the frame waits one line."""
    from hyperfeed.checks import spoken
    if not frame:
        return
    live = [s for s in variant.sentences if not s.deleted]
    at = next((i for i, s in enumerate(live) if s.type == "fact"), None)
    if at is None:
        return
    if at + 2 < len(live) and spoken.has_pronoun_subject(live[at + 1].text) \
            and not spoken.has_pronoun_subject(live[at + 2].text):
        at += 1
    first = live[at]
    first.verdicts["framed"] = {"frame": frame, "text": first.text}
    first.text = spoken.compose(frame, first.text)
    detail["frame"] = {"text": frame, "party": variant.frame_party, "sentence": first.idx}


def _unnamed_returns(lines: list[tuple[str, str, list[str]]], facts: dict[str, Fact],
                     party: str) -> set[int]:
    """Lines that carry the frame party's claim straight after someone
    else's and do not name the party (checks.spoken.returns_to_party): what
    the writer's repair left, or a deletion here made. Recorded only."""
    from hyperfeed.checks import spoken
    return {i for i in spoken.returns_to_party(lines, facts, party)
            if not spoken._party_named(lines[i][0], party) and not spoken.own_credit(lines[i][0])}


def _surname_advisories(variant: Variant, facts: dict[str, Fact],
                        spans: dict[int, Span]) -> list[dict]:
    """Surnames the shipped story credits before any surviving line gives the
    full name (checks.spoken.unintroduced_surnames): the writer repaired them
    once, and a deletion here can take the introducing line away. Recorded,
    never deleted: the line is true, and the listener only lacks a name."""
    from hyperfeed.checks import spoken
    from hyperfeed.checks.sentences import _speech_bound
    live = [s for s in variant.sentences if not s.deleted]
    speakers = [n for k in sorted(spans) for n in _speech_bound(spans[k].text)
                if len(n.split()) >= 2]
    got = spoken.unintroduced_surnames([s.text for s in live], list(facts.values()), speakers)
    return [{"idx": live[i].idx, "why": why} for i, why in sorted(got.items())]


def verify_variant(variant: Variant, facts: dict[str, Fact], spans: dict[int, Span], *,
                   call: Callable = gateway.json_call, title: str = "", published: str = "",
                   article_text: str = "", reader_memo: dict | None = None) -> Variant:
    """Check, repair once, re-check, delete what still fails, maybe drop.

    Returns a NEW Variant; the input is not mutated. Its `detail` holds
    a JSON record: headline verdicts, the repair (with the pre-repair draft
    and its verdicts), story-level defects and what the reading cost. `title`
    and `published` are the article's, for the reader; `reader_memo` holds its
    answers and may be shared by every variant checked against the SAME
    article (the mutation harness does). `call` is called from several threads.
    """
    if variant.dropped:
        return variant
    current = copy.deepcopy(variant)
    frame = (current.frame or "").strip()
    _unframe(current)
    reader = _Reader(call, spans, title, published, reader_memo if reader_memo is not None else {})
    kw = dict(call=call, reader=reader, offered=list(variant.fact_ids), published=published,
              frame_party=(current.frame_party or "").strip() if frame else "",
              article_text=article_text)

    units = _units(current)
    story_level = _check_round(units, facts, spans, round_no=1, **kw)
    problems = _problems(units, story_level)
    repair_record: dict[str, Any] = {"attempted": False}
    if problems:
        before = _snapshot(units)
        repaired, repair_record = _repair(current, facts, spans, problems, call)
        repair_record["draft_before"] = before
        if repaired is not None:
            current = repaired
            _unframe(current)
            units = _units(current)
            story_level = _check_round(units, facts, spans, round_no=2, **kw)

    head = units[0]
    detail: dict[str, Any] = {"headline": head.sentence.verdicts, "repair": repair_record,
                              "story_defects": story_level}
    if variant.detail and not variant.detail.lstrip().startswith("{"):
        detail["write"] = variant.detail     # what the writer's repairs left (write.py)
    if head.sentence.verdicts["final"] == FAIL:
        detail["headline_deleted"] = current.headline
        current.headline = ""

    for u in units[1:]:
        if u.sentence.verdicts["final"] == FAIL:
            u.sentence.deleted = True
            u.sentence.delete_reason = ",".join(dict.fromkeys(u.sentence.verdicts["blocking"]))
    # A page needs a headline. A deleted one falls back to the first bullet
    # that passed: it was verified as a sentence in its own right, and it
    # states one of the story's facts. Baseline 4 shipped six empty ones.
    if not current.headline:
        fallback = next((b for b in current.bullets
                         if not b.deleted and len(b.text) <= HEADLINE_MAX_CHARS), None)
        if fallback is not None:
            current.headline = fallback.text
            detail["headline_fallback"] = "first verified bullet"
    # The page shows the headline above the bullets: a bullet saying the same
    # wastes a line (16 of the 17 stored cases were the fallback above). It
    # leaves the list, NOT deleted: it was verified, and it is on the page as
    # the headline. Its verification record (citations and verdicts) moves to
    # detail, since the line the page shows as the headline passed as this
    # bullet. Never the last verified bullet: a page keeps one.
    same = _same_line(current.headline)
    moved = [b for b in current.bullets if same and not b.deleted and _same_line(b.text) == same]
    if moved:
        detail["bullet_is_headline"] = [{"text": b.text, "fact_ids": list(b.fact_ids),
                                         "verdicts": copy.deepcopy(b.verdicts)} for b in moved]
        rest = [b for b in current.bullets if not b.deleted and all(b is not m for m in moved)]
        if rest:
            current.bullets = [b for b in current.bullets if all(b is not m for m in moved)]
        else:
            detail["bullet_is_headline_kept"] = "the only verified bullet"
    _after_deletions(current.sentences, reader)
    detail["reading"] = {"reads": reader.reads, "seconds": round(reader.seconds, 1)}

    if frame:
        live = [s for s in current.sentences if not s.deleted]
        lines = [(s.text, s.type, s.fact_ids) for s in live]
        back = [live[i].idx for i in sorted(_unnamed_returns(lines, facts, current.frame_party))]
        if back:
            detail["frame_return_unnamed"] = back
    _speak_frame(current, frame, detail)
    from hyperfeed.checks import spoken
    unanswered = spoken.missing_response(
        [s.fact_ids for s in current.sentences if s.type == "fact" and not s.deleted],
        [facts[f] for f in variant.fact_ids if f in facts])
    if unanswered:
        detail["response_missing"] = unanswered
    surnames = _surname_advisories(current, facts, spans)
    if surnames:
        detail["surname_unintroduced"] = surnames

    survivors = [s for s in current.sentences if not s.deleted and s.type == "fact"]
    if story_level:
        current.dropped = "unverifiable"
        detail["drop_reason"] = "story-level blocking defect: " + ", ".join(d["check"] for d in story_level)
    elif len(survivors) < config.MIN_FACT_SENTENCES:
        current.dropped = "unverifiable"
        detail["drop_reason"] = (f"{len(survivors)} verified fact sentence(s); "
                                 f"{config.MIN_FACT_SENTENCES} required")
    current.detail = json.dumps(detail, ensure_ascii=False, default=str)
    return current


if __name__ == "__main__":
    import sys

    from hyperfeed.checks.facts import check_fact

    spans = {1: Span(1, "Harbor Robotics will ship its Tern 3 arm in March."),
             2: Span(2, "The arm costs $4,200."),
             3: Span(3, "Rivals sell similar arms for twice that.")}
    facts = {f.id: check_fact(f, spans) for f in (
        Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1],
             status="announced"),
        Fact("f2", "The arm costs $4,200.", "figure", [2]))}
    v = Variant("s1", "full", ["f1", "f2"], "Harbor Robotics will ship its Tern 3 arm in March",
                [Sentence(0, "The Tern 3 arm will ship in March.", "fact", ["f1"])],
                [Sentence(0, "Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                 Sentence(1, "It costs $4,200.", "fact", ["f2"])])

    def stub(purpose, messages, schema, *, name, **_):
        assert name == "read", name
        return {"assertions": [{"assertion": "a", "evidence": [1], "verdict": "stated"}]}

    out = verify_variant(v, facts, spans, **({} if "--live" in sys.argv else {"call": stub}))
    for s in out.sentences:
        print(s.verdicts["final"], s.text, [a["verdict"] for a in s.verdicts["reader"]["assertions"]])
    assert not out.dropped and json.loads(out.detail)["reading"]["reads"] == 4
    print("verify OK")
