"""Verification: every written line is checked against the SOURCE article.

One round (_check_round; verify_variant runs at most two):

  1. Deterministic checks on the headline (as a fact sentence citing the
     bullets' facts, or the opening sentence's when only the place of a figure
     is wrong), every bullet and every spoken sentence: checks.sentences,
     checks.credit, checks.spoken, and checks.prose on the whole story. An
     opening sentence with a pronoun subject blocks here too.
  2. The reader (_Reader), the only model that can block a line: the writer's
     model, reasoning on, with the WHOLE article as numbered sentences, the
     line and the line spoken before. It judges the line word for word: every
     assertion must be stated by an article sentence. It reads every line another check does not block, also
     context and transition lines: the type is the writer's own label, and "That
     is a research demo" reads as framing and asserts a fact. ALARM_CHECKS
     are alarms it answers: accepted, the alarm stays as an advisory record;
     refused, the line blocks ("entailment", or "context_claim" and
     "transition_claim") and the repair is told which assertions failed.
  3. The listener (_Reader._follow), beside the reader: one call for the spoken
     lines and one for the page, given those lines and NOTHING else, says what
     each reference in a line ("the incident", "that figure") means to someone
     who has heard only the story so far. A second call, with the article, says
     whether the article means that. A reference to another thing, or to nothing
     the listener has heard, asks for the repair and never deletes a line.

Then ONE repair: every defect goes to the writer as DATA next to the draft, the
reply must not echo the checker's words, a line that had no problem stays as it
was written (_put_back), and the round runs again. A repair that only a
reference or a dropped name asked for must leave the story better (_better), or
the draft stands. Whatever still fails is deleted. A line whose line before was deleted goes with
it when its subject is a pronoun, and is read again behind the one a listener
now hears otherwise (_after_deletions). Fewer than
config.MIN_FACT_SENTENCES fact sentences left drops the story as
"unverifiable".

A story told from one party's own account is spoken under a fixed frame
sentence (Variant.frame): credit checks read each line with it in force, the
reader reads the line as written, and both the listener and the episode hear
the frame after the first fact sentence that survives deletion. Advisory
defects are recorded and delete nothing; name_dropped and a lost reference
also ask for the repair.

Correctness fails CLOSED: an unusable reply blocks the lines it was for, and a
story-level defect that names no sentence drops the story. Transport errors
propagate: a story that could not be checked must not look like one that
passed. Repair lives here because stages never import each other.
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import time
from collections.abc import Sequence
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable

from hyperfeed import config
from hyperfeed.checks.spoken import OPENERS as _OPENERS
from hyperfeed.checks.spoken import PRONOUNS as _PRONOUNS
from hyperfeed.checks.spoken import has_pronoun_subject
from hyperfeed.providers import gateway
from hyperfeed.records import (BYLINE_SPAN_ID, SENTENCE_TYPES, Fact, Sentence, Span, Variant,
                               fact_voice)

REPAIR_PURPOSE = "repair"
READ_PURPOSE = "read"
LISTEN_PURPOSE = "listen"
FOLLOW_PURPOSES = ("follow", "confirm")
HEADLINE_MAX_CHARS = 120
MAX_BULLETS = 3
# A defect detail this long or longer, found verbatim in repaired text, means
# the model copied the checker's words into the story (prompt echo).
ECHO_MIN_CHARS = 20

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)

PASS, FAIL = "pass", "fail"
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


# ------------------------------------------------------------ the listener
# The reader has the article, so asked what "the incident" refers to it answers
# from there: shown the story and told not to, it still did (baseline 9's
# wrong references: 2 of 11 flagged). So another call works that out first, and
# is given the story and nothing else.

LISTENER_SYSTEM = """\
You hear a short news story, one numbered line at a time. You know nothing
about the news except the lines you have heard so far. Work out what each line
means to someone who hears it once.

Find every expression that sends the listener back to something said before:
a pronoun, any of the words this, that, these, those, such and the same, a
noun with the definite article that takes for granted that the listener knows
which one, and a word that sets something beside another thing the line does
not name. A full name
is not one, even of somebody new. Neither is an expression that the rest of
its own line explains, or that means the same to everybody.

For each one give, in the order of the lines:
- line: the number of the line.
- words: the expression, as it stands in the line.
- heard: what the listener takes it to mean, in the words of the story: the
  last thing said that the words fit. Write "nothing" when nothing said so far
  fits them.
- verdict: clear when the listener knows what is meant. wrong_fit when the last
  thing that fits the words does not fit what the line says of it, or two
  things fit equally well. missing when nothing said so far fits, and the line
  cannot be understood without it.
"""

# Only "clear" is read here (references_by_line). The other two stay in the
# schema because the prompt was measured with all three.
HEARD_CLEAR = "clear"
_NOTHING = "nothing"


def listener_schema(n: int) -> dict:
    return {
        "type": "object",
        "properties": {
            "references": {
                "type": "array", "maxItems": 40,
                "items": {
                    "type": "object",
                    "properties": {
                        "line": {"type": "integer", "enum": list(range(1, n + 1))},
                        "words": {"type": "string"},
                        "heard": {"type": "string"},
                        "verdict": {"type": "string", "enum": [HEARD_CLEAR, "wrong_fit", "missing"]},
                    },
                    "required": ["line", "words", "heard", "verdict"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["references"],
        "additionalProperties": False,
    }


def frame_place(lines: Sequence[str]) -> int:
    """The line the frame is spoken behind: the first, or the second when that
    one opens on a pronoun, which would point at the frame, and is not the last."""
    from hyperfeed.checks import spoken
    return int(len(lines) > 2 and spoken.has_pronoun_subject(lines[1])
               and not spoken.has_pronoun_subject(lines[2]))


def listener_messages(lines: Sequence[str], frame: str = "") -> list[dict]:
    """The numbered lines, the story's frame after the one it is spoken behind."""
    lines = list(lines)
    if frame:
        at = frame_place(lines)
        lines[at] = f"{lines[at]} {frame}"
    return [{"role": "system", "content": LISTENER_SYSTEM},
            {"role": "user", "content": "Story:\n" + "\n".join(
                f"{n}. {text}" for n, text in enumerate(lines, 1))}]


# A reference has one of these near its start. Without one it is a name or a
# plain noun ("inflation", "Lower international oil prices") the model listed all
# the same, a third of what it lists. Asked about those, the reader found fault
# with true lines.
_POINTS_BACK_RE = re.compile(
    r"(?:\S+\s+){0,2}(?:the|this|that|these|those|such|same|similar|others?|another|separate|it|its|he|him|his"
    r"|she|her|they|them|their|we|us|our|here|there|then|ones?|both|each)\b", re.IGNORECASE)


def _bare(text: str) -> str:
    """Without possessives, and without the listener's "(line 3)"."""
    return _same_line(re.sub(r"['\u2019]s\b|\([^)]*\)", "", text))


def references_by_line(found: Sequence[dict], lines: Sequence[str], frame: str = "") -> list[tuple]:
    """Per line, its references as (words, what a listener takes them to
    mean). A reference goes to the line that has its words, the nearest one to
    the number given (the numbers slip by one now and then), and nowhere when
    no line has them. Left out are words that point at nothing, a "nothing" the
    line does not need, a word of the frame ("That" is the account it names), a
    word inside a quotation (the speaker's, which no repair may change),
    and a meaning the line itself gives: with "it" given
    as "Verge", the name planted in that same line, the reader called the
    pronoun lost and read OpenAI for both."""
    from hyperfeed.checks import sentences as sentence_checks
    out: list[list] = [[] for _ in lines]
    bare = [f" {_bare(text)} " for text in lines]
    framed = frame_place(lines) if frame else -1
    for ref in found:
        words = _bare(ref["words"])
        if ref["line"] - 1 == framed and f" {words} " in f" {_bare(frame)} " \
                and f" {words} " not in bare[framed]:
            continue
        at = [n for n, text in enumerate(bare) if words and f" {words} " in text]
        heard = ref["heard"].strip()
        if heard.lower().startswith(_NOTHING):
            heard = _NOTHING
        if not at or not _POINTS_BACK_RE.match(ref["words"]) \
                or heard == _NOTHING and ref["verdict"] == HEARD_CLEAR:
            continue
        n = min(at, key=lambda n: abs(n + 1 - ref["line"]))
        if any(f" {words} " in f" {_bare(q)} " for q in sentence_checks.quoted_in(lines[n])):
            continue
        if f" {_bare(heard)} " not in bare[n]:
            out[n].append((ref["words"], heard))
    return [tuple(dict.fromkeys(refs)) for refs in out]


# Then a call that has the article says whether what the listener hears is what
# the article means. It is not asked of the reader, which judges what the line
# asserts: asked both, the reader put the article's word in place of a wrong one
# ("the Mac version" for the Windows version), called that a lost reference, and
# then found the line stated.

FOLLOW_SYSTEM = """\
You check whether a listener can follow a news script. You receive the article
it was written from as numbered sentences, and a list of expressions from the
script that point back to something said earlier. Each comes with the line it
stands in and with what a listener takes it to mean. The listener has heard
the script up to that line and has not read the article.

Answer each expression, in the order given:
- meant: the thing itself, named in a few words that can be put in place of the
  expression and said aloud. Never mention the article or the script.
- verdict: same when that is what the listener takes it to mean, in any
  wording. plain when its own words say what it means, so that nobody needs
  to go back for it, whatever the listener makes of it, or when it means no
  particular thing, or the article leaves open which. different when it sends the listener to another thing than
  the article means. missing when the listener has nothing for it, and the
  article means one particular thing by it that the line does not say.
"""

DIFFERENT, MISSING = "different", "missing"


def follow_schema(references: int) -> dict:
    """One answer per reference, in the order given."""
    return {
        "type": "object",
        "properties": {
            "references": {
                "type": "array", "minItems": references, "maxItems": references,
                "items": {
                    "type": "object",
                    "properties": {
                        "meant": {"type": "string"},
                        "verdict": {"type": "string", "enum": ["same", "plain", DIFFERENT, MISSING]},
                    },
                    "required": ["meant", "verdict"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["references"],
        "additionalProperties": False,
    }


def follow_messages(references: Sequence[tuple[str, str, str]], article: str) -> list[dict]:
    """`references`: (line, words, what the listener takes them to mean)."""
    return [{"role": "system", "content": FOLLOW_SYSTEM},
            {"role": "user", "content": article + "\n\n" + "\n".join(
                f"{n}. Line: {line}\n   Words: {words!r}\n   A listener takes them to mean: {heard}"
                for n, (line, words, heard) in enumerate(references, 1))}]


# ------------------------------------------------------------ the reader
# The prompts, the schemas, the messages and the acceptance rule are the
# measured ones, one line per call (docs/verifier.md). A test pins them:
# changing any of them means measuring again.

READER_SYSTEM = """\
You check one line of a news script against the article it was written from.
You receive the whole article as numbered sentences, the line spoken just
before and the line to check.

An expression in the line that points back, like a pronoun or a short name,
is read as the article means it: whether a listener can follow it is checked
elsewhere. What its own words say is not: a name, a place, a role, a number, a
date or a kind of thing in it is asserted like everything else in the line.

Break the line into every separate thing it asserts: who or what did it,
what happened, to whom, each figure with its unit and what it measures, each
time and place, each cause, how sure or how complete it is said to be, how
many or which ones it covers, what it calls each person and thing, and who is
credited with saying it. Judge the line word for word. Keep its names,
figures, limits and hedges: do not correct a word, do not explain it, and do
not add a limit or a hedge that the line leaves out. For each one give:
- assertion: the thing asserted, in the words of the line.
- evidence: the numbers of the article sentences that say it. Empty when none
  do.
- verdict: stated when those sentences say the same thing, in any wording.
  contradicted when the article says something different: another person,
  another figure or unit, a plan where the line says done, may where the line
  says will, a process under way where the line says finished, some where the
  line says all. not_stated when the article does not say it, says it of
  someone or something else, or only gives its parts without the link the
  line makes between them.
A line that asserts nothing an article could show to be wrong, and only moves
the listener on or weighs what was said, gets an empty list.

Credits. The publisher named above the article, or the article itself by any
description of it, may be credited with anything the article says; that is
stated. Anyone else may be credited only with what the article gives as that
party's words, claims, findings or argument. A party's account goes on through
the sentences that continue it, also where its name is not repeated. What the
article says about a party in its own voice is not that party's statement. In
a post, "we" is the party that published it.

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
            "type": "array", "maxItems": 14,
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

# The blocking checks the reader may clear. Each is an alarm, not a veto: it
# asks whether a name or a speaker is the article's, and the reader has the
# article. Baseline 8 lost 16 true lines to the first ("Governor Newsom"),
# baseline 9 one to the second ("Top", from a book title); of the 33 planted
# errors only these two had caught, the reader refuses 32.
ALARM_CHECKS = frozenset({"name_from_elsewhere", "speaker_swap"})
_PUBLISHED_BY_RE = re.compile(r"\bpublished by (.+)\.$")
# What a refusal shows the repair: per failed assertion, this many of the
# article sentences it pointed to, each cut at this many characters.
_EVIDENCE_SENTENCES = 2
_EVIDENCE_CHARS = 200


def _article_ids(spans: dict[int, Span]) -> list[int]:
    return [i for i in sorted(spans) if i != BYLINE_SPAN_ID]


def numbered_article(spans: dict[int, Span], title: str = "", published: str = "") -> str:
    """The article as both prompts give it. The publisher is the one the byline
    (span 0) names; the byline itself is no article sentence and gets no number."""
    byline = spans.get(BYLINE_SPAN_ID)
    m = _PUBLISHED_BY_RE.search(byline.text) if byline is not None else None
    head = (f"Article, published{f' by {m.group(1)}' if m else ''} on "
            f"{published or 'an unknown date'}" + (f", titled {title!r}" if title else ""))
    return f"{head}:\n" + "\n".join(f"[{i}] {spans[i].text}" for i in _article_ids(spans))


def reader_messages(before: str, line: str, article: str) -> list[dict]:
    return [{"role": "system", "content": READER_SYSTEM},
            {"role": "user", "content": f"{article}\n\nLine spoken before: {before or '(none)'}\n"
                                        f"Line to check: {line}"}]


def reader_accepts(assertions: Sequence[dict], spans: dict[int, Span], framing: bool = False) -> bool:
    """Every assertion is stated, at least one points at an article sentence,
    and no number is made up. 0 is the byline, which it gives now and then for a
    credit to the publisher. A context or transition line (framing) may also
    assert nothing."""
    if framing and not assertions:
        return True
    ids = set(_article_ids(spans))
    return (all(a["verdict"] == "stated" for a in assertions)
            and any(ids & set(a["evidence"]) for a in assertions)
            and all(set(a["evidence"]) <= set(spans) for a in assertions))


# Line before, line, and may it assert nothing (not a fact line)?
Question = tuple[str, str, bool]


@dataclass
class _Reader:
    """The model calls for one story, with a memo of their answers: a line is
    read once behind the same line, whatever else a repair changed, and a
    reference is compared once. What a listener makes of a line is kept by the
    lines up to and including it."""
    call: Callable
    spans: dict[int, Span]
    title: str = ""
    published: str = ""
    memo: dict[tuple, Any] = field(default_factory=dict)
    frame: str = ""        # spoken behind an early line (frame_place)
    reads: int = 0         # lines read, listener and comparison calls, and the
    listens: int = 0       # wall seconds spent waiting for them all
    seconds: float = 0.0
    failures: list[str] = field(default_factory=list)   # unusable replies about references

    def __call__(self, questions: Sequence[Question], parts: Sequence[Sequence[str]] = ()) -> list[dict]:
        """One answer per question, in order: {"ok", "assertions", "seconds"},
        with "failure" when the reply was unusable (never ok, and remembered
        like any answer, so a line is not asked again until it passes) and
        "cached" when nothing was sent for it. Each of `parts`, lines heard one
        after another, is listened to at the same time (`followed`)."""
        fresh = {q for q in questions if q not in self.memo}
        self.reads += len(fresh)
        self._at_once([partial(self._follow, lines) for lines in parts
                       if any(self._heard(lines, n) not in self.memo for n in range(len(lines)))]
                      + [partial(self._ask, q) for q in dict.fromkeys(questions) if q in fresh])
        out = []
        for q in questions:
            out.append(dict(self.memo[q]) if q in fresh else dict(self.memo[q], cached=True))
            fresh.discard(q)
        return out

    def followed(self, lines: Sequence[str]) -> list[list[dict]]:
        """Per line of a part already asked about, its references:
        {"words", "heard", "meant", "verdict"}."""
        return [self.memo[self._heard(lines, n)] for n in range(len(lines))]

    def _heard(self, lines: Sequence[str], n: int) -> tuple:
        return ("heard", self.frame, *lines[:n + 1])

    def _at_once(self, jobs: Sequence[Callable]) -> None:
        """Run them, up to config.READER_CONCURRENCY at a time. After a fault
        no further one starts, and the earliest one's propagates."""
        if not jobs:
            return
        started = time.monotonic()
        with ThreadPoolExecutor(config.READER_CONCURRENCY) as pool:
            running = [pool.submit(job) for job in jobs]
            try:
                wait(running, return_when=FIRST_EXCEPTION)
            finally:
                for job in running:
                    job.cancel()
        self.seconds += time.monotonic() - started
        for job in running:
            job.result()

    def _follow(self, lines: Sequence[str]) -> None:
        """What a listener takes each reference to mean, and whether the
        article means that. Asked without reasoning, that call finds the
        references that really are lost, and as many that are not; so what it
        finds is asked once more with reasoning, which together writes fewer
        tokens than reasoning about all.
        An unusable reply leaves the lines without references, or with the first
        answer, and is recorded: every line is still read."""
        found: list = [()] * len(lines)
        try:
            self.listens += 1
            reply = self.call(LISTEN_PURPOSE, listener_messages(lines, self.frame),
                              listener_schema(len(lines)), name="listen")
            found = references_by_line(reply["references"], lines, self.frame)
            asked = list(dict.fromkeys(
                (lines[n], *ref) for n, refs in enumerate(found) for ref in refs
                if self._heard(lines, n) not in self.memo and (lines[n], *ref) not in self.memo))
            for purpose in FOLLOW_PURPOSES:
                if asked:
                    self.listens += 1
                    reply = self.call(purpose, follow_messages(asked, self._article()),
                                      follow_schema(len(asked)), name="follow")
                    self.memo.update((ref, {"words": ref[1], "heard": ref[2], **answer})
                                     for ref, answer in zip(asked, reply["references"]))
                    asked = [ref for ref in asked if _is_lost(self.memo[ref])]
        except BAD_OUTPUT as exc:
            self.failures.append(f"{exc.kind}: {str(exc)[:200]}")
        for n, refs in enumerate(found):
            self.memo.setdefault(self._heard(lines, n), [
                self.memo[ref] for ref in ((lines[n], *r) for r in refs) if ref in self.memo])

    def _article(self) -> str:
        return numbered_article(self.spans, self.title, self.published)

    def _ask(self, question: Question) -> None:
        before, line, framing = question
        started = time.monotonic()
        try:
            reply = self.call(READ_PURPOSE, reader_messages(before, line, self._article()),
                              READER_SCHEMA, name="read")
            out = {"ok": reader_accepts(reply["assertions"], self.spans, framing),
                   "assertions": reply["assertions"]}
        except BAD_OUTPUT as exc:
            out = {"ok": False, "assertions": [], "failure": f"{exc.kind}: {str(exc)[:200]}"}
        self.memo[question] = dict(out, seconds=round(time.monotonic() - started, 1))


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
            if a["verdict"] != "stated" or not set(a["evidence"]) <= set(spans)]


def _is_lost(reference: dict) -> bool:
    """One called missing that the listener had is no fault."""
    return reference["verdict"] == DIFFERENT \
        or reference["verdict"] == MISSING and reference["heard"] == _NOTHING


def _note_references(verdicts: dict, references: list[dict]) -> None:
    """The line's references, and those a listener cannot follow as data for
    the repair."""
    for key in ("references", "reference"):
        verdicts.pop(key, None)
    if references:
        verdicts["references"] = references
    lost = [{"words": r["words"], "a listener hears": r["heard"], "the article means": r["meant"]}
            for r in references if _is_lost(r)]
    if lost:
        verdicts["reference"] = {
            "check": "reference", "blocking": False, "references": lost,
            "detail": "a listener cannot tell what these words mean; see references"}


def _is_read(u: _Unit) -> bool:
    """Does nothing but ALARM_CHECKS block it?"""
    return all(d["check"] in ALARM_CHECKS for d in u.defects)


def _apply_reader(u: _Unit, answer: dict, spans: dict[int, Span]) -> None:
    """The reader's answer is final. Accepted: an alarm stays in the record as
    advisory (cleared_by). Refused: the line blocks, with what failed as data
    for the repair, and the alarm keeps blocking."""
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
    return {d["check"] for d in det if d["blocking"]} - ALARM_CHECKS


def _check_round(units: list[_Unit], facts: dict[str, Fact], spans: dict[int, Span], *,
                 call: Callable, reader: _Reader, round_no: int,
                 offered: list[str] | None = None, published: str = "",
                 frame_party: str = "", article_text: str = "",
                 only: int | None = None) -> list[dict]:
    """Run the checks and the reader on every unit (the reader on spoken line
    `only` alone when given). Fills each sentence's verdicts and returns the
    story-level blocking defects that name no sentence."""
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
    # The headline and the bullets are read on the page: what they refer to is
    # sought there, and each still says whose claim it is.
    page = [u for u in units if u.part != "sentence"]
    questions = [("" if u.part != "sentence" or not n else part[n - 1].sentence.text,
                  u.sentence.text, u.sentence.type != "fact")
                 for part in (page, spoken) for n, u in enumerate(part)]
    asked = [(u, q) for u, q in zip(page + spoken, questions) if _is_read(u)
             and (only is None or u.part == "sentence" and spoken[only] is u)]
    # One line alone is scored on what blocks it, and a reference does not.
    parts = [part for part in (page, spoken) if part and only is None]
    lines = [[u.sentence.text for u in part] for part in parts]
    for (u, _), answer in zip(asked, reader([q for _, q in asked], lines)):
        _apply_reader(u, answer, spans)
    for part, texts in zip(parts, lines):
        for u, references in zip(part, reader.followed(texts)):
            _note_references(u.sentence.verdicts, references)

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
- A problem may carry references: expressions in that line that a listener
  takes to mean another thing than the article means, or cannot place. Put what
  the article means in place of each, short and plain enough for a listener who
  has not read the article, also when no fact gives it. Change nothing else in
  the line, and never drop the line for this.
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
            **{k: d[k] for k in ("failed", "references") if d.get(k)}}
           for u in units for d in u.defects + [
               x for x in u.sentence.verdicts.get("deterministic") or []
               if x["check"] in _REPAIR_CHECKS]
           + [x for x in [u.sentence.verdicts.get("reference")] if x]]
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
    cut = _undo_cuts(variant, repaired)
    if cut:
        record["cut_rejected"] = cut
    holes = _undo_holes(variant, repaired)
    if holes:
        record["hole_rejected"] = holes
    record["accepted"] = True
    return repaired, record


def _undo_cuts(before: Variant, after: Variant) -> list[dict]:
    """A repaired line that stops mid-sentence (checks.spoken.ends_as_sentence)
    is a failed repair: the reply's string ended at a quotation mark. The
    draft's line it stands for, the one that starts most like it, comes back
    with its citations for the next round to check, unless the reply carries
    that line too. Whole lines are not compared: "Gough said:" is more like any
    short line than like the long quotation it was cut from. A bullet whose own draft had no full stop is not cut. The reader
    cannot be left to see this: it read "will now focus on the implications of"
    as the whole sentence and passed it. Changes `after`; returns what it undid."""
    from hyperfeed.checks import spoken
    out: list[dict] = []
    for part in ("bullets", "sentences"):
        old, kept = getattr(before, part), []
        new = getattr(after, part)
        for s in new:
            if s.repaired and old and not spoken.ends_as_sentence(s.text):
                was = max(old, key=lambda o: (difflib.SequenceMatcher(
                    None, o.text[:len(s.text)], s.text).ratio(), -abs(o.idx - s.idx)))
                if spoken.ends_as_sentence(was.text):
                    out.append({"where": f"{part[:-1]} {s.idx}", "text": s.text})
                    if any(x is not s and x.text == was.text for x in new + kept):
                        continue
                    s = Sentence(s.idx, was.text, was.type, list(was.fact_ids))
            kept.append(s)
        for k, s in enumerate(kept):
            s.idx = k
        setattr(after, part, kept)
    return out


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


def _put_back(drafted: list[_Unit], units: list[_Unit], variant: Variant,
              wanted: Callable[[_Unit, _Unit], bool]) -> list[dict]:
    """The draft's own line, with its citations, for each repaired one where
    wanted(draft line, repaired line). Lines are paired by place, where the
    repair kept their number and the two share a fact, so a line that moved is
    not said twice. Changes `variant`; returns what it undid."""
    out: list[dict] = []
    for part in ("headline", "bullet", "sentence"):
        old, new = ([u for u in us if u.part == part] for us in (drafted, units))
        texts = {u.sentence.text for u in new}
        for was, now in zip(old, new) if len(old) == len(new) else ():
            a, b = was.sentence, now.sentence
            paired = part == "headline" or set(a.fact_ids) & set(b.fact_ids) \
                or not (a.fact_ids or b.fact_ids)
            if a.text in texts or not paired or not wanted(was, now):
                continue
            out.append({"where": now.label, "text": b.text, "blocking": b.verdicts.get("blocking", [])})
            if part == "headline":
                variant.headline = a.text
            else:
                getattr(variant, part + "s")[b.idx] = Sentence(b.idx, a.text, a.type, list(a.fact_ids))
    return out


def _better(drafted: list[_Unit], units: list[_Unit], story_level: list[dict]) -> bool:
    """Is a repair worth having that no blocking defect asked for? Only when
    nothing blocks now, no line is gone and fewer things are left to mend."""
    def left(us: list[_Unit]) -> int:
        return sum(len(p.get("references") or [p]) for p in _problems(us, []))
    def count(us: list[_Unit], part: str) -> int:
        return sum(u.part == part for u in us)
    return not (story_level or any(u.defects for u in units)) \
        and all(count(units, part) >= count(drafted, part) for part in ("bullet", "sentence")) \
        and left(units) < left(drafted)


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
    before: list[str] = []      # the kept lines
    kept, gone = "", False      # the last one; was the line just before deleted?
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
                [answer] = reader([(kept, s.text, s.type != "fact")], [before + [s.text]])
                s.verdicts["reader_reread"] = dict(answer, before=kept)
                _note_references(s.verdicts, reader.followed(before + [s.text])[-1])
                if not answer["ok"]:
                    why = "reread_failed" if answer.get("failure") else "antecedent_deleted"
        if why:
            s.deleted, s.delete_reason = True, why
        else:
            kept = s.text
            before.append(kept)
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
    first = live[at + frame_place([s.text for s in live[at:]])]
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
                   article_text: str = "", reader_memo: dict | None = None,
                   only: int | None = None) -> Variant:
    """Check, repair once, re-check, delete what still fails, maybe drop.

    Returns a NEW Variant; the input is not mutated. Its `detail` holds
    a JSON record: headline verdicts, the repair (with the pre-repair draft
    and its verdicts), story-level defects and what the reading cost. `title`
    and `published` are the article's, for the reader; `reader_memo` holds its
    answers and may be shared by every variant checked against the SAME
    article (the mutation harness does). With `only`, the reader is asked
    about that spoken line and no other, and the line after a deleted one is
    not read again: the mutation harness scores one line of a story.
    `call` is called from several threads.
    """
    if variant.dropped:
        return variant
    current = copy.deepcopy(variant)
    frame = (current.frame or "").strip()
    _unframe(current)
    reader = _Reader(call, spans, title, published, reader_memo if reader_memo is not None else {}, frame)
    kw = dict(call=call, reader=reader, offered=list(variant.fact_ids), published=published,
              frame_party=(current.frame_party or "").strip() if frame else "",
              article_text=article_text, only=only)

    units = _units(current)
    story_level = _check_round(units, facts, spans, round_no=1, **kw)
    problems = _problems(units, story_level)
    repair_record: dict[str, Any] = {"attempted": False}
    if problems:
        before = _snapshot(units)
        repaired, repair_record = _repair(current, facts, spans, problems, call)
        repair_record["draft_before"] = before
        if repaired is not None:
            draft, drafted, must = current, units, bool(story_level or any(u.defects for u in units))
            current, asked = repaired, {p["where"] for p in problems}
            _unframe(current)
            # A line without a problem stays as it was written: in baseline 9
            # repairs took "The Oakland Roots said" off such lines.
            kept = [] if "story" in asked else _put_back(
                drafted, _units(current), current, lambda was, now: was.label not in asked)
            units = _units(current)
            story_level = _check_round(units, facts, spans, round_no=2, **kw)
            # And one that passed but for a reference, and fails as repaired,
            # is true and only harder to follow.
            undone = _put_back(drafted, units, current,
                               lambda was, now: bool(now.defects) and not was.defects)
            if undone:
                units = _units(current)
                story_level = _check_round(units, facts, spans, round_no=2, **kw)
            if kept + undone:
                repair_record["taken_back"] = kept + undone
            if not must and not _better(drafted, units, story_level):
                current, units, story_level = draft, drafted, []
                repair_record.update(accepted=False, reason="no better than the draft")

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
    detail["reading"] = {"listens": reader.listens, "reads": reader.reads,
                         "seconds": round(reader.seconds, 1),
                         **({"listen_failed": reader.failures} if reader.failures else {})}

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
        if name == "listen":
            return {"references": [{"line": 2, "words": "It", "heard": "the Tern 3 arm",
                                    "verdict": "clear"}]}
        if name == "follow":
            return {"references": [{"meant": "the arm", "verdict": "same"}]}
        assert name == "read", name
        return {"assertions": [{"assertion": "a", "evidence": [1], "verdict": "stated"}]}

    out = verify_variant(v, facts, spans, **({} if "--live" in sys.argv else {"call": stub}))
    for s in out.sentences:
        print(s.verdicts["final"], s.text, [a["verdict"] for a in s.verdicts["reader"]["assertions"]])
    assert not out.dropped and json.loads(out.detail)["reading"]["reads"] == 4
    print("verify OK")
