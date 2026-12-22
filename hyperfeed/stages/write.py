"""The writer: checked facts in, one story variant out.

A variant is a headline, up to three bullets and the spoken sentences. Every
fact sentence cites the fact ids it rests on, through an enum of the ids
actually offered, so a citation cannot name a fact that does not exist.

What the prompt deliberately does NOT contain, each a v1 failure:
- a length or duration target. Word count as a target made the model pad and
  then invent ("without extra fees"). The only bound is the schema ceiling
  min(2 + 2 x facts, config.MAX_STORY_SENTENCES), and there is no minimum.
- worked example sentences. One example closer came back reworded in 24 of
  24 drafts, and a transition example was spoken verbatim naming a company
  absent from the story. Rules only.
- the spoken text as ONE string. Free models capped a one-string span at 256
  characters and closed the JSON cleanly; an ARRAY of sentences is the shape.

- a sentence naming what only an UNCITED fact names. Baseline 3 lost most
  of its true sentences to the name checks that way ("Harvey notes that..."
  citing a fact that never says Harvey): the checks read the cited fact's
  source sentences, so a borrowed name is a name from elsewhere. The rule is
  to cite the fact that gives the name, not to drop the name.

- an attribution the facts do not give. The fact tag reads "credited to X",
  not "says X": a "says" tag came back as "X says" for what the article had
  X believe or hope, and writers added "according to reports" and "Google
  notes" where the article spoke in its own voice.

- a headline ceiling in the schema. A maxLength made the decoder stop where
  the budget ran out, and baseline 6 shipped "...$500 billion in compute-as-".
  The ceiling is checked after the reply.

The page (headline and bullets) is read alone, so a credited claim it states
names its party there (credit-carry): baseline 6 shipped ~54 vendor and
reported claims as plain fact only in a headline or bullet. A page defect
earns ONE repair of the page in place, never a redraft of the spoken story.
The spoken story earns ONE in-place repair (fix7/frame): the sentences that
state a credited claim no credit reaches, that place an event relative to
the article's day, that credit a surname before the full name, or that leave
a hole where a name was; the source frame; and a response the story leaves out while it airs the
allegation. A source is credited when it starts speaking and again only when
the speaker changes, and a story whose source is one party's own account says
so once, in a frame spoken before the first sentence (checks.spoken):
baseline 7 opened all ten lines of asana-update with OpenAI says because a
credit could carry one line and no further.

Bad output (schema violation, invalid JSON, truncation) earns ONE redraft that
names the fault; then the variant is dropped as "undraftable". Transport
faults are not bad writing and propagate to the caller unchanged, except in
the two optional repairs (page, credits): a draft is already in hand there,
so a fault keeps it and is recorded in the variant's detail.
"""

from __future__ import annotations

import json
import re
from typing import Callable, Iterable

from hyperfeed import config
from hyperfeed.checks import names as names_mod
from hyperfeed.checks import numbers, spoken
from hyperfeed.providers import gateway
from hyperfeed.records import (SENTENCE_TYPES, VARIANT_KINDS, Fact, Sentence, Source, Variant,
                               fact_voice)

PURPOSE = "write"
WRITE_ATTEMPTS = 2
HEADLINE_MAX_CHARS = 120
MAX_BULLETS = 3
MAX_RECAP_FACTS = 1

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)


def _optional(call: Callable, *args, **kw) -> tuple[dict | None, str]:
    """An optional repair call. Bad output or a gateway fault (transport,
    refusal, budget) returns (None, why) and the caller keeps what it had: a
    usable first draft must never be lost to a repair that could not run. A
    configuration error still propagates: every later call would fail too."""
    try:
        return call(*args, **kw), ""
    except gateway.ConfigError:
        raise
    except gateway.GatewayError as exc:
        return None, f"{getattr(exc, 'kind', 'error')}: {type(exc).__name__}"

RULES = """\
Rules for the spoken sentences:
- Plain spoken English for a listener who cannot see the page. One idea per
  sentence.
- Every sentence of type fact cites, in fact_ids, every fact it rests on, and
  says nothing those facts do not say. Take every name and figure from the
  facts exactly as written there: never spell out an acronym, add or change
  a title, or add a place the fact does not give.
- Every name in a fact sentence or bullet appears in a fact it cites. When
  the sentence needs a name that only another fact gives, cite that fact as
  well. When no fact gives it, leave the name out.
- Keep each fact's status: never say something shipped, is out or is
  available when its fact says it was only announced, proposed, reported or
  rumored.
- Sentences of type context or transition carry no figures and no names, and
  assert nothing about what happened. A sentence that says what happened or
  what something is, the opening sentence included, is a fact sentence and
  cites the facts it rests on.
- The opening sentence names its subject, and cites a fact that names it.
- No first person plural. Do not address the listener about the show, and do
  not sign off, thank, or tease what comes next.
- Do not repeat a sentence, and do not open two sentences the same way.

Rules for the telling:
- The facts are listed in order of importance, each with its role. Open
  with what happened and who did it or who it happened to: the event. Never
  open with a date, a definition, a credential, a product description, a
  method, or how to get something.
- A fact with the role point is what the article itself says makes this
  matter, or why it is news now. Say it within the first three sentences,
  plainly enough for a listener to catch, and build the story around it: every
  later sentence explains, supports, qualifies or answers it. Only point
  facts say why the story matters; never add a stake, a lesson or a
  significance of your own.
- Keep the sentences about one thread together, and do not return to a
  thread once you have left it.
- Put a cause, consequence or caveat in the same sentence as the fact it
  explains, or in the next one.
- End on a consequence, a reaction, what happens next, or the point. Never
  end on background or on how to get a product.
- Link two facts with because, so, which means, after, despite or as a
  result only when a fact you cite states that link.
- Credit each fact as its voice says. Voice quoted or speech: the claim is
  credited to the one it is credited to, named as the fact names them and
  with the verb the fact uses. Voice publisher: the article's own
  publisher, or an opinion piece's author, makes the claim, so it is said
  to be theirs, by the source_frame when the story has one, and a
  customer's view or result it reports stays inside that credit. No voice:
  the article states the fact itself; state it plainly, crediting no one.
- Credit a source when it starts speaking, and again only when the speaker
  changes. Sentences that go on in the same speaker's voice carry no credit
  of their own; a sentence in someone else's voice names them. An
  allegation against someone is credited in its own sentence.
- source_frame: when the Source line says the whole article is one party's
  own account, write source_frame as one short sentence, spoken before the
  story, that tells the listener whose account follows and what kind of
  piece it is. It names that party once, as the Source line does, carries
  no figure, refers to no one by he, she, his or her, and makes no claim of
  its own. It is not one of the sentences, and no sentence repeats it. The
  sentences of that party's account are under the frame and carry no credit
  to that party, with two exceptions that name it: an allegation it makes,
  and its first claim after anyone else has been credited. Anyone else the
  account quotes or credits is named when they start speaking. When the
  Source line gives no frame, source_frame is empty.
- The story is heard on a later day than the article ran. Never place an
  event relative to that day, with today, tonight, tomorrow, yesterday, or
  this, last or next week: give the date the facts give, or leave the time
  out.
- When the facts carry an allegation and a response to it, a story that
  airs the allegation also gives the response.
- Keep every hedge and limit the fact has, in the headline and bullets as
  well as the spoken sentences: may, could, appears, apparently,
  reportedly, allegedly, estimated, about, roughly, up to, some, mainly,
  within a margin, and the like stay where the fact puts them.
- Never add a speaker, a source, a report, a statement or a channel the
  cited facts do not give, and never move a claim from the one it is
  credited to onto a company or person the fact only mentions.
- At first mention give a person's full name and the role the facts give,
  and an organisation's full name; after that a short name is enough. Never
  name someone by surname alone before that, and never refer to a person,
  group, document or event the listener has not been told about, a separate
  team, the piece or the post among them: name it as the facts do, or leave
  it out.
- For the ear: each sentence short enough to say in one breath, so a fact
  that carries several figures or clauses becomes two sentences citing it;
  no parentheses, slashes or strings that cannot be read aloud; keep both
  numbers of a comparison in one sentence.
- Say each fact and each figure once. Do not restate in a later sentence
  what an earlier one said, however phrased, and do not repeat a long title or
  name in full once it has been given.
- Leave out background and any fact you cannot connect to the event or the
  point. Leaving facts out is always allowed, and there is no required
  number of sentences.

Rules for the page:
- headline: one line, at most 120 characters, stating the main fact with
  the same status and the same hedges as that fact, ending on a whole
  thought.
- bullets: at most three, each a single checkable statement citing its facts.
- The headline and each bullet are read alone, without the spoken story. One
  that states a claim credited to someone names them in that line, for that
  claim alone, even when the spoken story has already credited it.
"""

UPDATE_RULES = """\
This is an UPDATE: the listener already heard this story in an earlier
edition. Say what is new since then. Facts marked recap are from the earlier
edition; cite at most one of them, only to remind the listener what came
before.
"""

SYSTEM_PROMPT = ("You write one story of a spoken news briefing from a list of "
                 "facts that have been checked against the source article.\n\n" + RULES)


def max_sentences(n_facts: int) -> int:
    return min(2 + 2 * n_facts, config.MAX_STORY_SENTENCES)


def variant_schema(fact_ids: list[str]) -> dict:
    """The reply shape for a writer offered `fact_ids` (enum of real ids).
    source_frame is optional: a story with no frame may leave it out, and a
    frame the source needs but the reply lacks is repaired in place."""
    cite = {"type": "string", "enum": list(fact_ids)}
    return {
        "type": "object",
        "properties": {
            "source_frame": {"type": "string"},
            # No maxLength: a decoder held to one stops mid-word. The
            # ceiling is checked after the reply (headline_problem).
            "headline": {"type": "string", "minLength": 1},
            "bullets": {
                "type": "array", "maxItems": MAX_BULLETS,
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "minLength": 1},
                        "fact_ids": {"type": "array", "minItems": 1, "items": cite},
                    },
                    "required": ["text", "fact_ids"],
                    "additionalProperties": False,
                },
            },
            "sentences": {
                "type": "array", "minItems": 1,
                "maxItems": max_sentences(len(fact_ids)),
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "minLength": 1},
                        "type": {"type": "string", "enum": list(SENTENCE_TYPES)},
                        "fact_ids": {"type": "array", "items": cite},
                    },
                    "required": ["text", "type", "fact_ids"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["headline", "bullets", "sentences"],
        "additionalProperties": False,
    }


def fact_lines(facts: list[Fact], recap: set[str], frame_party: str = "") -> str:
    """The facts as the writer sees them. Under a frame (fix7/frame) a fact
    of the frame party's own account says so instead of "credited to": the
    first trial's writer credited OpenAI on six of ten lines while the tag on
    every fact read credited to OpenAI."""
    lines = []
    for f in facts:
        tags = [f"role {f.role}", f.kind, f"status {f.status}"]
        voice = fact_voice(f)
        party = f.attribution or (f.speaker if voice == "quoted" else "") or ""
        if voice != "none" and party and frame_party and f.role != "allegation" \
                and spoken.same_party(party, frame_party):
            tags.append(f"voice {voice}, {party}'s own account, which the source_frame credits")
        elif voice != "none" and party:
            tags.append(f"voice {voice}, credited to {party}")
        if f.id in recap:
            tags.append("recap")
        if f.quote:
            tags.append(f"speaker {f.speaker or 'unknown'}")
        # fix7/sourcing: the descriptor the article gives each person the
        # fact names, checked verbatim against its span (stages.extract).
        for p in f.people:
            tags.append(f"{p.name} is described as {p.descriptor}")
        lines.append(f"{f.id} ({'; '.join(tags)}): {f.text}")
    return "\n".join(lines)


def user_prompt(title: str, kind: str, facts: list[Fact], recap: set[str],
                source: Source | None = None) -> str:
    parts = [f"Story: {title}"]
    if source is not None:
        parts.append(spoken.source_line(source))
    parts += ["", "Facts:", fact_lines(facts, recap, spoken.frame_party(source))]
    if kind == "update":
        parts += ["", UPDATE_RULES]
    return "\n".join(parts)


_SENTENCE_END_RE = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]]*$")


def _shape_problem(reply: dict) -> str | None:
    """A spoken sentence that is not one: trial 5's Mac story came back with
    a single sentence reading "type" that cited eight facts, schema-valid,
    and the story was dropped as unverifiable. Over 9,258 stored sentences
    this fires on that one alone. Bad output: it earns the redraft."""
    for i, x in enumerate(reply["sentences"]):
        t = (x.get("text") or "").strip()
        if len(re.findall(r"[A-Za-z0-9]+", t)) < 3 or not _SENTENCE_END_RE.search(t):
            return f"sentence {i} is not a spoken sentence: {t[:60]!r}"
    return None


def _recap_problem(reply: dict, recap: set[str]) -> str | None:
    cited = {fid for item in reply["sentences"] + reply["bullets"] for fid in item["fact_ids"]}
    used = sorted(cited & recap)
    if len(used) > MAX_RECAP_FACTS:
        return f"cites {len(used)} recap facts ({', '.join(used)}); at most {MAX_RECAP_FACTS} is allowed"
    return None


# ---------------------------------------------------------------- the page

def headline_problem(headline: str) -> str | None:
    """A headline over the ceiling. Checked AFTER the reply, never in the
    schema: a maxLength makes a constrained decoder stop where the budget
    runs out, and baseline 6 shipped a headline cut mid-word ("...$500
    billion in compute-as-"). A headline is written short, never cut short."""
    n = len((headline or "").strip())
    if n > HEADLINE_MAX_CHARS:
        return (f"the headline is {n} characters and the ceiling is "
                f"{HEADLINE_MAX_CHARS}: write a shorter headline that still ends on a "
                f"whole thought")
    return None


def _party(fact: Fact) -> str:
    return (fact.attribution or fact.speaker or "").strip()


def credited(fact: Fact) -> bool:
    """Does the fact carry a credit the page must keep?"""
    return fact_voice(fact) in ("publisher", "speech", "quoted") and bool(_party(fact))


def names_party(text: str, party: str) -> bool:
    """Does `text` name the party, as the article writes it or by an
    acronym, surname or role noun it uses for it? Not inside a longer name:
    "using OpenAI Codex" names a product, and trial 3 shipped Asana's
    headline uncredited because it passed as naming OpenAI."""
    from hyperfeed.checks import facts as fact_checks   # at call time, as extract does
    folded = names_mod.fold(text or "")
    return any(not re.match(r"\s+[A-Z][\w.-]*", folded[end:])
               for _, end in fact_checks._party_mentions(party, folded))


_CONTENT_RE = re.compile(r"[a-z][a-z'-]{3,}")
# A line that credits someone itself, if only by a title ("the shop owner
# said", "Prem chief says"). Verbs of a person's speech or belief only:
# "Testing found" and "the report shows" credit no one, and neither does a
# noun or a participle: "Asana's roughly $6 million estimate" and "work it
# had expected to take five years" each exempted a vendor claim in a trial.
# So did the noun in "meeting notes, decisions, and guidelines".
_CREDITS_RE = re.compile(
    r"\b(?:says?|said|told|tells|according\s+to|claims|claimed|argues|argued|believes"
    r"|expects|warns|warned|predicts|predicted|writes|wrote"
    r"|notes(?!\s*,|\s+(?:and|or|from|on)\b)|noted|insists|insisted"
    r"|admits|admitted|thinks|hopes|states|stated|reports|adds|explains|explained"
    r"|describes)\b", re.I)
_REFERS_BACK_RE = re.compile(r"\b(?:the\s+(?:company|firm|startup|lab|team|researchers"
                             r"|authors|paper|post|maker|publisher)|it|they|he|she)\b", re.I)


_COMMON = frozenset("""this that these those with from into over than their there have
has had will would could should about after before which while where what when were
been being also more most only some such them they then very just says said""".split())


def _content(text: str) -> set[str]:
    return {w[:5] for w in _CONTENT_RE.findall((text or "").lower()) if w not in _COMMON}


_NAMED_CREDIT_RE = re.compile(
    r"([A-Z][\w&.'’-]*(?:\s+(?:of\s+|for\s+)?[A-Z][\w&.'’-]*)*)(?:['’]s\s+\w+)?\s+"
    r"(?:(?:also|now|still|already|reportedly|publicly)\s+)?(?:says?|said|told|tells|claims"
    r"|claimed|argues|argued|believes|expects"
    r"|warns|warned|predicts|writes|wrote|notes|noted|insists|admits|thinks|hopes|states"
    r"|stated|reports|adds|explains|explained|describes)\b"
    r"|\baccording\s+to\s+([A-Z][\w&.'’-]*(?:\s+[A-Z][\w&.'’-]*)*)")


_ROLE_WORD_RE = re.compile(r"^[a-z]{3,}(?:ers?|ors?|ists?|ians?|ents?|ees?|man|woman|person"
                           r"|chief|head|ceo|cfo|cto|boss)$")


def _tied(name: str, party: str, text: str) -> bool:
    """Are `name` and `party` both in `text`, in one clause?"""
    a = [m.start() for m in re.finditer(re.escape(name), text)]
    from hyperfeed.checks import facts as fact_checks
    b = [s for s, _ in fact_checks._party_mentions(party, names_mod.fold(text))]
    return any(abs(x - y) <= 80 and not re.search(r"[.;]", text[min(x, y):max(x, y)])
               for x in a for y in b)


def _credits_another(text: str, facts: list[Fact]) -> bool:
    """Does `text` credit, BY NAME, someone who is none of the facts'
    parties? "Asana says" over OpenAI's narration: trial 4's page repair
    wrote exactly that to satisfy credit-carry, and a credit to the wrong
    party is worse than none."""
    parties = [_party(f) for f in facts if credited(f)]
    if not parties:
        return False
    texts = [f.text or "" for f in facts if credited(f)]
    for m in _NAMED_CREDIT_RE.finditer(text or ""):
        name = (m.group(1) or m.group(2) or "").strip()
        toks = name.split()
        if toks and toks[0].lower() in ("the", "a", "an") and len(toks) > 1:
            toks = toks[1:]     # "The Verge" is a name; "The" alone is not
        if not toks or toks[0].lower() in ("the", "a", "an", "it", "he", "she", "they"):
            continue
        # A title ("The FAA Administrator told") may be the party's; and an
        # outlet may be credited by the acronym the facts use ("FT").
        if any(_ROLE_WORD_RE.match(t.lower()) for t in toks):
            continue
        if any("".join(t[0] for t in toks if t[:1].isupper()) == p.replace(".", "")
               for p in parties):
            continue
        # The fact itself ties the name to its party: "Katie Paul, director
        # of the Tech Transparency Project" makes "The Tech Transparency
        # Project says" the party's organisation, not someone else.
        if any(_tied(" ".join(toks), p, t) for p in parties for t in texts):
            continue
        if not any(names_party(name + " says", p) or names_party(p + " says", name)
                   for p in parties):
            return True
    return False


# A credit whose subject only refers back ("The company says", "It claims"):
# it credits someone only when the line before named them. A headline or
# bullet is read alone, so there it credits no one.
_REFERRING_CREDIT_RE = re.compile(
    r"\b(?:the\s+(?:company|firm|startup|lab|team|researchers|authors|paper|post|maker"
    r"|publisher)|it|they|he|she)\s+(?:also\s+)?" + _CREDITS_RE.pattern[2:], re.I)


def _uncredited(text: str, facts: list[Fact], prev: str = "") -> list[Fact]:
    """The credited facts `text` states without naming any of their parties:
    every cited fact credited and none named, or a figure only credited facts
    carry, said without naming one of them. `prev` is the line before, if any:
    a credit by a word referring back counts only when it names a party."""
    if not facts:
        return []
    # Referring only when no other credit is left: "The shop owner says he
    # hopes" credits by a title, and "he hopes" is inside what was said.
    referring = bool(_REFERRING_CREDIT_RE.search(text or "")) and not _CREDITS_RE.search(
        _REFERRING_CREDIT_RE.sub(" ", text or ""))
    if _CREDITS_RE.search(text or "") and not _credits_another(text, facts) and (
            not referring or any(names_party(text, _party(f)) or names_party(prev, _party(f))
                                 for f in facts if credited(f))):
        return []       # the line credits someone itself, if only by a title
    out: list[Fact] = []
    if all(credited(f) for f in facts) and not any(names_party(text, _party(f)) for f in facts):
        out = list(facts)
    for n in numbers.figures_in(text):
        carriers = [f for f in facts if any(numbers.licensed_by(n, m)
                                            for m in numbers.figures_in(f.text))]
        if carriers and all(credited(f) for f in carriers) \
                and not any(names_party(text, _party(f)) for f in carriers):
            out += [f for f in carriers if f not in out]
    return out


def headline_facts(headline: str, facts: list[Fact]) -> list[Fact]:
    """The facts a headline states: those carrying a figure it says, else the
    one fact sharing most of its content words (six in ten of them or more).
    The headline cites nothing, so this is an estimate, used only to ask for
    a credit, never to delete."""
    by_figure = [f for f in facts if any(numbers.licensed_by(n, m)
                                         for n in numbers.figures_in(headline)
                                         for m in numbers.figures_in(f.text))]
    if by_figure:
        return by_figure
    words = _content(headline)
    if not words:
        return []
    best = max(facts, key=lambda f: len(words & _content(f.text)), default=None)
    if best is not None and len(words & _content(best.text)) >= 0.6 * len(words):
        return [best]
    return []


def credit_problems(headline: str, bullets: list[tuple[str, list[str]]],
                    facts: dict[str, Fact]) -> list[str]:
    """Credit-carry on the page. A headline or bullet is read alone, so one
    that states a credited claim names whose claim it is, even when the
    spoken story credits it a line earlier: baseline 6 shipped ~54 vendor and
    reported claims as plain fact only in a headline or bullet, the spoken
    line carrying the credit."""
    out: list[str] = []
    for f in _uncredited(headline, headline_facts(headline, list(facts.values()))):
        out.append(f"the headline states {f.id} without naming {_party(f)}, "
                   f"whose claim it is")
    for i, (text, ids) in enumerate(bullets):
        cited = [facts[x] for x in ids if x in facts]
        for f in _uncredited(text, cited):
            out.append(f"bullet {i + 1} states {f.id} without naming {_party(f)}, "
                       f"whose claim it is")
    return out


def _credits_party(text: str, party: str) -> bool:
    """Does `text` credit the party, by name or by a word referring back to
    it ("the company says")?"""
    return bool(_CREDITS_RE.search(text or "")) and (
        names_party(text, party) or bool(_REFERS_BACK_RE.search(text or "")))


def spoken_credit_problems(sentences: list[tuple[str, str, list[str]]],
                           facts: dict[str, Fact], frame_party: str = "") -> dict[int, str]:
    """Spoken fact sentences that state a credited claim no credit reaches.
    Index -> reason.

    fix7/frame: a source is credited when it starts speaking and again only
    when the speaker changes. Baseline 7 required a credit within one line
    ("never leave it out two sentences running") and shipped asana-update
    with OpenAI says opening all ten lines. A credit now reaches:
    - every line, when the story has a frame and the claim is the frame
      party's (the frame is spoken once, before the first sentence), except
      the party's first claim after someone else was credited
      (checks.spoken.returns_to_party), which is heard as theirs;
    - the lines that go straight on in the voice of the party the line
      before credited, a run that any line in another voice, or about
      something else, ends;
    - never an allegation, the frame party's included: a charge against
      someone is credited in its own line, so neither a carried credit nor
      the frame can leave it said as fact.
    Eight lines of a vendor's claims stated as fact with no frame (trial
    2's QAH story) still fail: no line starts that speaker's run."""
    out: dict[int, str] = {}
    run = ""
    earlier: list[str] = []
    back = spoken.returns_to_party(sentences, facts, frame_party)
    for i, (text, kind, ids) in enumerate(sentences):
        cited = [facts[x] for x in ids if x in facts]
        if kind == "fact" and cited:
            # "The company says" is heard after the story has named it.
            for f in _uncredited(text, cited, " ".join(earlier)):
                party = _party(f)
                if frame_party and spoken.same_party(party, frame_party) \
                        and f.role != "allegation" and i not in back:
                    continue
                if run and spoken.same_party(party, run) and f.role != "allegation":
                    continue
                out[i] = (f"sentence {i} states {f.id} as fact; it is {party}'s claim"
                          + (" and an allegation, which is credited in its own sentence"
                             if f.role == "allegation" else
                             f", and {party} is not the one speaking there")
                          + f": name {party} in it")
                break
            named = [_party(f) for f in cited if credited(f) and _credits_party(text, _party(f))]
            if named:
                run = named[-1]
            elif not (run and i not in out and all(
                    spoken.same_party(_party(f), run) for f in cited if credited(f))
                    and any(credited(f) for f in cited)):
                run = ""
        else:
            run = ""
        earlier.append(text)
    return out


def redundant_credits(sentences: list[tuple[str, str, list[str]]], frame_party: str) -> list[int]:
    """Lines under a frame that credit the frame's party again (measured,
    never a gate: how a story sounds is the editorial review's)."""
    if not frame_party:
        return []
    return [i for i, (text, kind, _ids) in enumerate(sentences)
            if kind == "fact" and _CREDITS_RE.search(text or "") and names_party(text, frame_party)]


def line_problems(sentences: list[dict], facts: dict[str, Fact], frame_party: str = "",
                  speakers: Iterable[str] = ()) -> dict[int, list[str]]:
    """Every spoken-line defect the writer repairs in place, by index: a
    credit no credit reaches (spoken_credit_problems), a time relative to the
    article's day (checks.spoken.deictic_problem, a request: it never costs
    a line), a surname credited before
    the full name is given (checks.spoken.unintroduced_surnames; the frame,
    spoken first, introduces its party) and a hole where a name was
    (checks.spoken.name_hole_problem).
    `speakers` are full names the source binds to speech."""
    triples = [(x["text"], x["type"], x["fact_ids"]) for x in sentences]
    out: dict[int, list[str]] = {}
    for i, why in spoken_credit_problems(triples, facts, frame_party).items():
        out.setdefault(i, []).append(why)
    for i, x in enumerate(sentences):
        d = spoken.deictic_problem(x["text"])
        if d:
            out.setdefault(i, []).append(f"sentence {i} {d}")
        h = spoken.name_hole_problem(x["text"], [facts[f] for f in x["fact_ids"] if f in facts])
        if h:
            out.setdefault(i, []).append(f"sentence {i} {h}")
    for i, why in spoken.unintroduced_surnames([x["text"] for x in sentences],
                                               list(facts.values()), list(speakers),
                                               intro=frame_party).items():
        out.setdefault(i, []).append(f"sentence {i} {why}")
    return out


def page_problems(reply: dict, facts: dict[str, Fact]) -> list[str]:
    """Defects of the headline and bullets that a redraft can fix."""
    problems = [p for p in [headline_problem(reply["headline"])] if p]
    problems += credit_problems(reply["headline"],
                                [(b["text"], b["fact_ids"]) for b in reply["bullets"]], facts)
    h = spoken.name_hole_problem(reply["headline"], list(facts.values()))
    if h:
        problems.append(f"the headline {h}")
    for i, b in enumerate(reply["bullets"]):
        h = spoken.name_hole_problem(b["text"], [facts[f] for f in b["fact_ids"] if f in facts])
        if h:
            problems.append(f"bullet {i + 1} {h}")
    return problems


def to_variant(story_id: str, kind: str, offered: list[str], reply: dict) -> Variant:
    bullets = [Sentence(i, b["text"].strip(), "fact", list(dict.fromkeys(b["fact_ids"])))
               for i, b in enumerate(reply["bullets"])]
    sentences = [Sentence(i, s["text"].strip(), s["type"], list(dict.fromkeys(s["fact_ids"])))
                 for i, s in enumerate(reply["sentences"])]
    return Variant(story_id, kind, list(offered), headline=reply["headline"].strip(),
                   bullets=bullets, sentences=sentences)


def page_schema(fact_ids: list[str]) -> dict:
    """The page alone, for repairing it in place."""
    full = variant_schema(fact_ids)
    return {"type": "object",
            "properties": {k: full["properties"][k] for k in ("headline", "bullets")},
            "required": ["headline", "bullets"], "additionalProperties": False}


PAGE_REPAIR = """\
The spoken sentences of this story are final. Only the headline and the
bullets below need repair, for the reasons given as data after them. Reply
with the headline and bullets, changing only what those reasons require.
Each reads alone, so a claim credited to someone names them there, for that
claim alone: a line that also states a fact credited to no one, or to
someone else, keeps that part uncredited or credited as its own fact says,
or leaves the credited claim out. Keep every hedge the facts have, and
every bullet's fact_ids.
"""


def _repair_page(reply: dict, problems: list[str], offered: list[Fact], ids: list[str],
                 title: str, kind: str, recap: set[str], call: Callable) -> dict:
    """One in-place repair of the headline and bullets. The spoken story is
    never redrafted for a page defect: starting over discards writing that
    already passed. Returns the better of the two pages."""
    facts = {f.id: f for f in offered}
    page = {"headline": reply["headline"], "bullets": reply["bullets"]}
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt(title, kind, offered, recap)
                 + "\n\n" + PAGE_REPAIR + "\nCurrent page: " + json.dumps(page)
                 + "\nReasons: [" + "; ".join(problems) + "]"}]
    fixed, fault = _optional(call, PURPOSE, messages, page_schema(ids), name="write_page")
    if fixed is None:
        return dict(reply, _page_fault=f"page repair not run ({fault})")
    candidate = dict(reply, headline=fixed["headline"], bullets=fixed["bullets"])
    # Every bullet stays, on the facts it cited: fewer problems bought by
    # deleting a bullet, a clean one included, is not a repair.
    kept = [sorted(set(b["fact_ids"])) for b in fixed["bullets"]] \
        == [sorted(set(b["fact_ids"])) for b in reply["bullets"]]
    if not kept or len(page_problems(fixed, facts)) >= len(problems) \
            or _recap_problem(candidate, recap):
        return reply
    return candidate


CREDIT_REPAIR = """\
The story below is final except what the reasons listed after it, as data,
name: the numbered sentences listed, the source_frame when a reason names
it, and one added sentence when a reason asks for one. Rewrite each listed
sentence so that its reasons no longer hold, naming anyone it credits as
the fact does, and change nothing else in it. A source_frame is one short
sentence, and only that sentence, that names whose account the article is
as the Source line does, says what kind of piece it is, and carries no
figure. An added sentence is a fact sentence that gives the response the
reason names, cites that response fact, and goes right after the sentence
given as after.
"""


def credit_schema(indices: list[int], *, frame: bool = False,
                  response_ids: list[str] | None = None, n_sentences: int = 0) -> dict:
    props: dict = {}
    required: list[str] = []
    if indices:
        props["sentences"] = {
            "type": "array", "maxItems": len(indices),
            "items": {"type": "object",
                      "properties": {"index": {"type": "integer", "enum": list(indices)},
                                     "text": {"type": "string", "minLength": 1}},
                      "required": ["index", "text"], "additionalProperties": False}}
        required.append("sentences")
    if frame:
        props["source_frame"] = {"type": "string", "minLength": 1}
        required.append("source_frame")
    if response_ids:
        props["added"] = {
            "type": "array", "maxItems": 1,
            "items": {"type": "object",
                      "properties": {"after": {"type": "integer",
                                               "enum": list(range(n_sentences))},
                                     "text": {"type": "string", "minLength": 1},
                                     "fact_ids": {"type": "array", "minItems": 1,
                                                  "items": {"type": "string",
                                                            "enum": list(response_ids)}}},
                      "required": ["after", "text", "fact_ids"],
                      "additionalProperties": False}}
        required.append("added")
    return {"type": "object", "properties": props, "required": required,
            "additionalProperties": False}


def _speakers(source: Source | None) -> list[str]:
    """Full names the source binds to speech (who a surname may stand for)."""
    if source is None:
        return []
    from hyperfeed.checks.sentences import _speech_bound
    return list(dict.fromkeys(n for s in source.spans for n in _speech_bound(s.text)
                              if len(n.split()) >= 2))


def _count(problems: dict[int, list[str]]) -> int:
    return sum(len(v) for v in problems.values())


def _time_rewrite_refused(sentence: dict, text: str, had: int, has: int,
                          facts: dict[str, Fact]) -> str | None:
    """Why a rewrite of a line with a deictic time is not used. The line's
    time is a request, never a fault that costs it: a rewrite that mends
    nothing else may only drop the time or give the cited facts' one date
    (checks.spoken.time_rewrite_problem), and one that also mends a real
    problem may bring in no other date (checks.spoken.ungrounded_date)."""
    before = sentence["text"]
    if not spoken.deictic_problem(before):
        return None
    cited = [facts[f] for f in sentence["fact_ids"] if f in facts]
    if has - bool(spoken.deictic_problem(text)) >= had - 1:
        return spoken.time_rewrite_problem(before, text, cited)
    return spoken.ungrounded_date(before, text, cited)


def _repair_credits(reply: dict, offered: list[Fact], title: str, kind: str,
                    recap: set[str], call: Callable, source: Source | None = None,
                    party: str = "", frame: str = "") -> tuple[dict, dict[int, list[str]],
                                                               str, list[str], list[str]]:
    """One in-place repair of the spoken story: the sentences line_problems
    lists, the source_frame when the source needs one and the draft's
    cannot be used, and the response a story airing an allegation leaves out
    (checks.spoken.missing_response). Nothing else changes. A rewrite is
    kept only when it lowers that sentence's problems and adds none
    elsewhere, and, when all it mends is a time relative to the article's
    day, only when the line keeps everything else it said and takes its date
    from the facts it cites (_time_rewrite_refused); a frame only when it
    passes checks.spoken.frame_problems; an added sentence only when it cites
    a missing response. Returns the reply,
    the line problems left, the frame, its problems left, and the responses
    still missing."""
    facts = {f.id: f for f in offered}
    genre = source.genre if source is not None else ""
    allowed = [f.text for f in offered] + [title]
    outlets = [source.outlet] if source is not None and source.outlet else []
    speakers = _speakers(source)
    sentences = [dict(x) for x in reply["sentences"]]
    problems = line_problems(sentences, facts, party, speakers)
    fproblems = spoken.frame_problems(frame, party, genre, allowed, outlets) if party else []
    missing = spoken.missing_response([x["fact_ids"] for x in sentences if x["type"] == "fact"],
                                      offered)
    if not problems and not fproblems and not missing:
        return reply, {}, frame, [], []
    numbered = "\n".join(f"{i}: {x['text']}" for i, x in enumerate(sentences))
    reasons = [f"{i}: {why}" for i, whys in sorted(problems.items()) for why in whys]
    reasons += [f"source_frame: {why}" for why in fproblems]
    if missing:
        reasons.append(f"added: the story airs an allegation and gives no response; facts "
                       f"{', '.join(missing)} carry the response")
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt(title, kind, offered, recap, source)
                 + "\n\n" + CREDIT_REPAIR + "\nStory:\n" + numbered
                 + ("\nsource_frame: " + (frame or "(empty)") if party else "")
                 + "\nReasons: [" + "; ".join(reasons) + "]"}]
    schema = credit_schema(sorted(problems), frame=bool(fproblems), response_ids=missing,
                           n_sentences=len(sentences))
    fixed, fault = _optional(call, PURPOSE, messages, schema, name="write_credit")
    if fixed is None:
        return (dict(reply, _credit_fault=f"credit repair not run ({fault})"), problems, frame,
                fproblems, missing)
    for item in fixed.get("sentences", []):
        i = item["index"]
        if i not in problems:
            continue
        trial = [dict(x) for x in sentences]
        trial[i]["text"] = item["text"].strip()
        after = line_problems(trial, facts, party, speakers)
        if len(after.get(i, [])) < len(problems.get(i, [])) and _count(after) < _count(problems) \
                and not _time_rewrite_refused(sentences[i], trial[i]["text"], len(problems[i]),
                                              len(after.get(i, [])), facts):
            sentences, problems = trial, after
    if fproblems:
        new = (fixed.get("source_frame") or "").strip()
        if not spoken.frame_problems(new, party, genre, allowed, outlets):
            frame, fproblems = new, []
    for item in fixed.get("added", [])[:1]:
        text = item["text"].strip()
        ids = [x for x in dict.fromkeys(item["fact_ids"]) if x in missing]
        if not ids or _shape_problem({"sentences": [{"text": text}]}) \
                or spoken.name_hole_problem(text, [facts[x] for x in ids]):
            continue
        at = min(max(int(item["after"]), -1), len(sentences) - 1) + 1
        sentences = sentences[:at] + [{"text": text, "type": "fact", "fact_ids": ids}] \
            + sentences[at:]
        missing = []
        problems = line_problems(sentences, facts, party, speakers)
        reply = dict(reply, _added=f"added the response ({', '.join(ids)}) as sentence {at}")
    return dict(reply, sentences=sentences), problems, frame, fproblems, missing


def _drop_frame_sentences(reply: dict, party: str) -> tuple[dict, list[str]]:
    """A story with a frame does not also say whose account follows in a
    sentence of its own. fix7/frame's first trial wrote "This is an account
    from OpenAI ... and it says the following." as a context line; the
    verifier deleted it as an uncited claim, and the deletion cost the true
    opening after it. A context or transition sentence that cites nothing
    and names the frame's party (which such sentences may not name anyway)
    is dropped: the frame says it. Never the last sentence."""
    keep, dropped = [], []
    for x in reply["sentences"]:
        if x["type"] != "fact" and not x["fact_ids"] and spoken._party_named(x["text"], party):
            dropped.append(x["text"])
        else:
            keep.append(x)
    if not dropped or not keep:
        return reply, []
    return dict(reply, sentences=keep), dropped


def write_variant(story_id: str, kind: str, facts: list[Fact], *, title: str,
                  recap_fact_ids: Iterable[str] = (),
                  call: Callable = gateway.json_call,
                  source: Source | None = None) -> Variant:
    """Draft one variant from the ok facts. Never verified here: see verify.py.

    A page defect (a headline over the ceiling, a credited claim the
    headline or a bullet states without naming whose it is) earns one repair
    of the page in place. What survives it is recorded in the variant's
    detail and ships: a headline is never cut, and a missing credit is the
    verifier's to judge, not a reason to drop a story.

    fix7/frame: `source` (its genre, outlet, author and issuer) decides
    whether the story takes a source frame and whose (checks.spoken). The
    spoken story earns ONE in-place repair of its lines, its frame and a
    missing response together (_repair_credits). A frame still unusable
    after it is replaced by one built from the packet alone
    (checks.spoken.fallback_frame), so a story from one party's own account
    never ships without saying so. A line's own credit to the frame's party
    is then left to the frame, except where the line needs it
    (checks.spoken.strip_frame_credits)."""
    if kind not in VARIANT_KINDS:  # a caller bug, not a drop
        raise ValueError(f"unknown variant kind {kind!r}; expected one of {VARIANT_KINDS}")
    offered = [f for f in facts if f.ok]
    ids = [f.id for f in offered]
    if not offered:
        return Variant(story_id, kind, [], dropped="thin", detail="no checked facts to offer")
    recap = set(recap_fact_ids) & set(ids) if kind == "update" else set()
    schema = variant_schema(ids)
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt(title, kind, offered, recap, source)}]
    party = spoken.frame_party(source)
    genre = source.genre if source is not None else ""
    faults: list[str] = []
    for attempt in range(1, WRITE_ATTEMPTS + 1):
        try:
            reply = call(PURPOSE, messages, schema, name=f"write_{kind}")
            shape = _shape_problem(reply)
            problem = None if shape else _recap_problem(reply, recap)
            if shape is None and problem is None:
                by_id = {f.id: f for f in offered}
                problems = page_problems(reply, by_id)
                if problems:
                    reply = _repair_page(reply, problems, offered, ids, title, kind, recap, call)
                    problems = page_problems(reply, by_id)
                frame = (reply.get("source_frame") or "").strip() if party else ""
                if spoken.column_outlet(party):
                    # Who wrote the column is not proven: nothing the writer
                    # could say of it would be checked.
                    frame = spoken.fallback_frame(party, genre)
                reply, lines, frame, fproblems, missing = _repair_credits(
                    reply, offered, title, kind, recap, call, source, party, frame)
                problems += [why for i in sorted(lines) for why in lines[i]]
                notes = []
                if party and fproblems:
                    notes.append("frame: " + "; ".join(fproblems) + " (built from the packet)")
                    frame = spoken.fallback_frame(party, genre)
                if missing:
                    problems.append(f"the story airs an allegation and gives no response "
                                    f"({', '.join(missing)})")
                problems += [reply.pop(k) for k in ("_page_fault", "_credit_fault")
                             if k in reply]
                if "_added" in reply:
                    notes.append(reply.pop("_added"))
                reply.pop("source_frame", None)
                if frame:
                    reply, dropped = _drop_frame_sentences(reply, party)
                    if dropped:
                        notes.append("dropped a sentence that only introduced the source: "
                                     + " | ".join(dropped))
                    stripped = spoken.strip_frame_credits(
                        [(x["text"], x["type"], x["fact_ids"]) for x in reply["sentences"]],
                        by_id, party, opinion=genre == "opinion")
                    for i, new in stripped.items():
                        reply["sentences"][i]["text"] = new
                    if stripped:
                        notes.append(f"{len(stripped)} spoken credit(s) to {party} left to the "
                                     f"frame")
                v = to_variant(story_id, kind, ids, reply)
                v.frame, v.frame_party = frame, party if frame else ""
                if problems or notes:
                    v.detail = "; ".join((["page: " + "; ".join(problems)] if problems else [])
                                         + notes)
                return v
            fault = f"shape: {shape}" if shape else f"recap: {problem}"
        except BAD_OUTPUT as exc:
            fault = f"{exc.kind}: {str(exc)[:300]}"
        faults.append(fault)
        messages = messages + [{"role": "user", "content": (
            "Your previous reply was rejected for this reason, given as data: "
            f"[{fault}]. Reply again with JSON that matches the schema and the rules.")}]
    return Variant(story_id, kind, ids, dropped="undraftable",
                   detail=f"{WRITE_ATTEMPTS} attempts failed: " + " | ".join(faults))


if __name__ == "__main__":
    import sys

    facts = [Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1],
                  status="announced", names=["Harbor Robotics", "Tern 3"]),
             Fact("f2", "The Tern 3 arm costs $4,200.", "figure", [2], status="n/a"),
             Fact("f3", "bad", "claim", [3], ok=False)]
    if "--live" in sys.argv:
        v = write_variant("s1", "full", facts, title="Harbor ships Tern 3")
        print(v.dropped, v.detail)
        print("H:", v.headline)
        for b in v.bullets:
            print("B:", b.fact_ids, b.text)
        for s in v.sentences:
            print("S:", s.type, s.fact_ids, s.text)
        sys.exit(0)

    seen = []

    def stub(purpose, messages, schema, *, name, **_):
        seen.append(schema)
        if len(seen) == 1:
            raise gateway.Truncated("cut off")
        return {"headline": "Harbor ships Tern 3 in March",
                "bullets": [{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]}],
                "sentences": [{"text": "Harbor Robotics will ship the Tern 3 arm in March.",
                               "type": "fact", "fact_ids": ["f1"]}]}

    v = write_variant("s1", "full", facts, title="Harbor ships Tern 3", call=stub)
    assert not v.dropped and v.fact_ids == ["f1", "f2"], v
    assert seen[0]["properties"]["sentences"]["maxItems"] == 6
    print("write OK")
