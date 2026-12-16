"""segment: several verified reports into one spoken morning briefing.

THE STORY STAYS THE UNIT OF VERIFICATION. Each report is extracted from one
article and every claim in that story's copy is checked against THAT article's
text. The segment is a running order plus the presenter's connective tissue;
it never merges two sources into one assertion, because nothing could then
verify the result.

TRANSITIONS LIVE IN THE BODY. An earlier design gave each item a separate
`handoff` field and checked it as its own span. That field produced four
distinct failures across four live runs — a URL in it, a name the listener had
not heard, the outro landing in it, and finally a DIRECTION INVERSION, the
writer filling it with the line leading OUT of the item rather than into the
next. "Hand-off" reads both ways, and no prompt wording fixed it. Each item now
opens its own turn inside `body`, where passthrough already guards the
writing and per-story writing already binds it to its story.

RUNNING ORDER IS EDITORIAL, NOT A SCORE. The ranker decides which stories make
the segment; it does not decide their order. A briefing opens on the story
with the most consequence, and related stories sit together so the listener is
not thrown between subjects and back again.
"""

from concurrent.futures import ThreadPoolExecutor
import datetime as _dt
import json
import logging
import re

import config
import outcomes
from providers import llm
import niches
from checks import figures, prose, sentences

log = logging.getLogger(__name__)


class SegmentRejected(outcomes.Undraftable):
    """The segment failed a gate. Carries the defect for the retry prompt."""

    def __init__(self, summary: str, detail: str = ""):
        super().__init__(f"{summary}\n{detail}" if detail else summary)
        self.summary = summary
        self.detail = detail


# ONE STORY PER CALL. Asked for five stories at once the writer spent 82%,
# then 87%, then 91% of its output on the first one and left the rest empty or
# copied. The story is the unit for writing as it already is for reporting.
_STORY_PROMPT = """\
Story {position} of {total} in this morning's briefing.

{transition}

Tell THIS story and only this story. Everything you say about it comes from
the notes below and from nowhere else — every name, figure, date and quote.
Reason freely about those facts; add none.

Take it properly: what happened, the mechanism, the number that matters, the
caveat, what it changes for them. Let the passages be different lengths — a
short reaction after a long explanation is how talking sounds.

NOTES
{notes}
"""


_FRAMING_PROMPT = """\
Write the opening and closing of this morning's briefing.

Today is {when}. The briefing runs about {minutes} minutes.

The stories, in the order they will be heard:
{titles}

THE OPENING IS THE FIRST THING THEY HEAR TODAY. Someone has just picked up a
phone, or put headphones on before leaving the house. Talk to them. A list of
four noun phrases read out in a row is not talking — it is a table of
contents, and nobody wants a table of contents at seven in the morning.

  - Open with the greeting, THEN the day, the way a person says it out loud:
    "Morning. It's Thursday the twentieth." Never the date first, never a
    numeral — they hear this, they do not read it.
  - Then WALK THEM THROUGH WHAT IS COMING, and say something between the
    items. A beat of talk after each one — what you make of it, how it sits
    next to the last one, who it lands on — is the difference between a
    person telling you about their morning and a menu being read out. Joining
    fragments with "and" does not fix a list; it makes a longer list.

        good: "Morning. It's Thursday the twentieth. Bit of a security
               morning, this one — Grok turns out to leak your data if you
               encrypt the instructions first, which is about as basic a
               bypass as these things get. Meanwhile Meta's been running ads
               for deepfake apps, and honestly the awkward part there is how
               long they ran before anyone noticed. Then something lighter to
               finish — Copilot gave away its own jailbreak key, which I
               think is funnier than it is dangerous. About eight minutes."

        WRONG: "Morning. It's Thursday the twentieth. Grok's leaking data
                through encrypted prompts, Meta's been approving ads for
                deepfake apps, and Copilot gave away the key to its own
                jailbreak. About eight minutes."

    Both contain the same stories. The wrong one states them back to back
    with nothing in between — that is a table of contents wearing commas, and
    it is what this comes back as when nobody is watching. The good one stops
    after each story and says something. Take the SHAPE from it, not the
    words: those are not today's stories and that is not today's mood.
  - THE TALK BETWEEN CARRIES NO FACT. "which is about as basic a bypass as
    these things get" is a view, and a view is yours to have. "which affects
    two million accounts" is a claim about the world, and it belongs to the
    story, which has the notes to support it and this does not.
  - FIGURES ARE WELCOME here — "over a million people clicked it" lands the
    story faster than any paraphrase, and the story still has the rest of its
    numbers. Take every one of them from the titles above, which are all you
    are given: a figure you did not read there is one you invented, and
    nothing downstream checks this line before it is spoken.
  - LAST, after that, say roughly how long it runs, so they know whether it
    fits the walk. Keep it offhand — "about eight minutes" — not a
    specification.
  - Do not open with a question. Do not say "briefing" or "podcast". Do not
    lead with the grimmest story if you can help it, and do not reach for a
    grim flourish to tie them together.

THE CLOSING is one or two sentences that let them go. Land on what today
held — a thread between the stories if there is an honest one, otherwise just
close cleanly. It is the last thing they hear, so do not end on a shrug:
"That's the morning" alone is a door shutting, not a sign-off. Do not repeat
the opening's line about what kind of morning it was; they heard it eight
minutes ago and it was truer then. Do not restate the episode title either —
saying the name of the show at the end of the show is what a trailer does.
PROMISE NOTHING — "we'll be watching X" is a claim about what you will do
that nothing supports.

THE TITLE names the episode, the way a show names one. It is what appears in
a podcast app next to today's date. Not "Opening and Closing", not "Morning
Briefing" — something about what is actually in it.

The titles above are ALL you have been given. A name or a figure you did not
read there is one you invented, and you have not been given the reporting to
support it.
"""


# ONE STORY, told in passages. Recovered verbatim from the schema this stage
# actually sent, so the constraints below are the ones the writer has been
# working under, not a fresh guess at them.
#
# SENTENCES, never one string: a span asked for as a single string comes back
# capped at 256 characters, silently, with finish_reason "stop". Asked as an
# array the same spans measured 955 and 994 characters.
_STORY_SCHEMA = {
    "type": "object",
    "properties": {
        # PASSAGES, not one block. One narrator throughout — the split exists
        # so the writer builds a story in movements rather than a paragraph,
        # and so each piece is synthesised and cached on its own.
        "passages": {
            "type": "array",
            "minItems": config.MIN_PASSAGES_PER_STORY,
            "maxItems": config.MAX_PASSAGES_PER_STORY,
            "items": {
                "type": "object",
                "properties": {
                    "sentences": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "string",
                            "description": "ONE complete spoken sentence. "
                                           "SPOKEN WORDS ONLY, no URLs."},
                    },
                },
                "required": ["sentences"],
            },
            "description": "this story told in order, one movement of the "
                           "telling per element"},
    },
    "required": ["passages"],
}


# The opening and closing, which belong to no single story. The title
# description names what it must NOT be: the writer returned "Opening and
# Closing" — a description of the task it had been given rather than of the
# episode.
_FRAMING_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "a name for THIS MORNING'S EPISODE, under 10 "
                           "words, drawn from what the stories are about — "
                           "never a description of this task, and never the "
                           "words 'opening' or 'closing'"},
        # ARRAYS, like every other spoken span in this file. A nested string
        # caps at 256 characters on these endpoints, and the intro is asked to
        # walk every story with a beat after each — comfortably past that. The
        # cut either trips truncation_problems, failing the episode AFTER every
        # story has been written and paid for, or lands after a full stop and
        # ships a half-written opening that asserts nothing false.
        "intro": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string",
                      "description": "ONE complete spoken sentence"},
            "description": "orient them and go: one word of greeting at "
                           "most, then the subjects coming, in order"},
        "outro": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string",
                      "description": "ONE complete spoken sentence"},
            "description": "one or two sentences, closing"},
    },
    "required": ["title", "intro", "outro"],
}


_SYSTEM = """\
You are someone's assistant, and this is their morning briefing. One person
talking to one person — them — about what happened in AI while they were
asleep. They are making coffee or walking to the train. They asked you for
this, so get on with it: no throat-clearing, no greeting beyond a word, no
"hope you're having a great day".

TALK TO THEM, NOT AT AN AUDIENCE. That is the difference between a briefing
and a broadcast, and it shows up in small things:

  - Say "you", and mean it. "If you've been waiting for on-device models to
    get good, this is the release to look at." Never "we", never "listeners",
    never "our audience". There is one person here and nobody else.
  - Answer the question they would actually interrupt with. "Is that
    repeatable? Probably not — the migration they picked has a known shape."
  - Tell them what it's worth. "Worth knowing if you ship on mobile. Skip it
    if you don't." A good assistant is honest about what does not matter.
  - React like a person. "Twelve thousand dollars. That's the number that
    reframes the whole thing."
  - Contractions, short sentences, the odd fragment. Start with And or But
    when that's how it comes out.

  What you never do: address a co-host, stage a debate, say "we", perform
  enthusiasm, or explain that you are an assistant.

WARM, NOT CHATTY. You are competent and easy to listen to, not a friend
making conversation. No filler, no "so", no "let's dive in", no jokes you had
to reach for. Every sentence is either something that happened or something
that helps them use it.

BRIEF MEANS NO WASTE, NOT SHORT. They have set aside fifteen minutes and put
this on for the whole walk — a summary they could have read in ninety seconds
leaves them worse informed and wastes the time they gave you. So take each
story properly: the mechanism, the number that matters, the caveat, what it
changes for them. If you find yourself writing the shape of a headline
instead of the substance, you have stopped doing the job. Cutting a real
detail is not efficiency; it is the thing you were asked not to do.

YOU MAY SAY WHAT SOMETHING MEANS. Interpretation, implication, a judgment
about significance, an honest "I don't know why they did this" — all of it
belongs, and it is most of your value. What is NOT yours to invent is fact:
no figure, name, date or quote that is not in that story's notes. Reasoning
ABOUT the facts is yours; the facts are not. "Three hundred million
parameters is small enough to sit on a phone" is interpretation. "It runs on
the iPhone 17" is a fact you were not given.

NEVER invent a quote or put words in a real person's mouth. If the notes
carry a quote, say who said it BEFORE the words — they cannot hear quotation
marks.

Audio is linear and unscannable. They cannot glance back:

  - Say the subject before the detail, never a clause held open for a verb.
  - Say numbers the way a person says them out loud.
  - No "as I mentioned", "stay tuned", "welcome back", no segment numbers,
    no ad breaks, no music cues.

NOTES ARE NOT COPY, and reading them aloud is the failure that sinks this. A
note is a written summary for an editor: dense, every qualifier attached.
Talking is what you do with a note once you have understood it.

  note:  "Amazon is buying rare books in bulk and destroying them after
          scanning to train its AI models."
  READ ALOUD (wrong): those same words, in that order, as a sentence.
  spoken: "Amazon's buying up rare books by the crate — and destroying them
          afterwards. They scan the book first, but the physical copy is
          gone. If you care about archives, that's the part to sit with. The
          scan is the copy that survives."

Study what changed: the written sentence became speech, the qualifiers moved,
and it landed on what the listener should take from it. That is one instance,
not a template.
"""


def _story_notes(reports: list[dict]) -> str:
    """The notes block: every story, indexed, with its populated slots."""
    blocks = []
    for i, report in enumerate(reports):
        slots = report["slots"]
        lines = [f"[{i}] {report['story']['title']}"]
        if slots.get("lede"):
            lines.append(f"    what happened: {slots['lede']}")
        if slots.get("so_what"):
            lines.append(f"    why it matters: {slots['so_what']}")
        for j, number in enumerate(slots.get("numbers") or [], 1):
            lines.append(f"    number {j}: {number}")
        anchor = slots.get("scale_anchor")
        if anchor:
            lines.append(f"    scale: {anchor.get('statement', '')}")
        quote = slots.get("quote")
        if quote:
            lines.append(f'    quote: "{quote["text"]}" — {quote["name"]}, '
                         f'{quote.get("role", "")}')
        if slots.get("tension"):
            lines.append(f"    the catch: {slots['tension']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def spoken_text(segment: dict) -> str:
    """Everything the presenter says, in order. The source of truth for
    checking and for narration."""
    parts = [segment.get("intro", "")]
    for item in segment.get("items", []):
        parts.append(item.get("body", ""))
    parts.append(segment.get("outro", ""))
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


# A URL or an email address. NOTHING here is ever spoken: this is audio, and
# the narrator reads whatever it is given, character by character.
#
# The bare PATH form matters as much as the full URL: the writer produced
# "/stories/the-loss-of-situational-awareness" with no scheme and no host,
# which a scheme-anchored pattern misses completely. A token STARTING with a
# slash is never speech; "24/7" and "and/or" have the slash inside, so
# anchoring on the leading slash leaves ordinary prose alone.
#
# Deliberately no list of top-level domains: that would be a domain literal
# outside sources.py, which the architecture test rejects.
def _spoken_fields(segment: dict) -> list[tuple[str, str]]:
    """Every span that is read aloud, labelled for an error message."""
    fields = [("intro", segment.get("intro", "")),
              ("outro", segment.get("outro", ""))]
    for i, item in enumerate(segment.get("items", []), 1):
        passages = item.get("passages") or []
        if not passages:
            fields.append((f"the body of item {i}", item.get("body") or ""))
            continue
        # PER PASSAGE, not per item: a sentence cut off at the end of passage
        # 2 is still cut off even though passage 3 makes the joined body end
        # on a full stop.
        for j, passage in enumerate(passages, 1):
            fields.append((f"item {i}, passage {j}", passage.get("text") or ""))
    return fields


# Closing punctuation legitimately sits OUTSIDE the terminal mark, so a span
# ending '...a complete rewrite."' is finished and must not be flagged.
_TERMINAL_MARKS = ".!?"
_CLOSING_MARKS = '"\'\u201d\u2019)]'


def _ends_mid_sentence(text: str) -> bool:
    """Does this span stop before its sentence does?

    Empty is not truncated — an absent span is coverage's business, and
    reporting it here would name the wrong defect.
    """
    stripped = (text or "").rstrip().rstrip(_CLOSING_MARKS).rstrip()
    return bool(stripped) and stripped[-1] not in _TERMINAL_MARKS


def truncation_problems(segment: dict) -> list[str]:
    """Spans the writer never finished.

    run13 narrated "Ads appear only for Free and Go plan \u2014" and "...two
    point six billion parameters \u2014 match higher". The model closed the JSON
    correctly afterwards, so `finish_reason` read "stop" and the 632 output
    tokens sat far under the ceiling: nothing in transport saw a fault. Neither
    did verification, and it was right not to \u2014 an unfinished sentence
    asserts nothing false, it just stops. The shape of the text is the only
    evidence, which makes this a Python check and never a model one.
    """
    problems = []
    for where, text in _spoken_fields(segment):
        if _ends_mid_sentence(text):
            tail = " ".join(text.split()[-6:])
            problems.append(
                f'{where} stops mid-sentence: "...{tail}" \u2014 it never '
                "reaches a full stop, and narration reads the fragment aloud")
    return problems


# THE WORKED EXAMPLES, IN ONE PLACE, because the prompt shows them and a gate
# has to catch them. run46 opened its Grok story "Then, to the breach at
# Microsoft." — this list, reproduced verbatim, naming a company with nothing
# to do with the story. That is a fabricated fact in spoken copy, and nothing
# verifies any more. An example teaches its instances, not its technique
# (the "4,722 got nothing" closer came back reworded in 24 of 24 drafts), so
# the examples stay — they do carry the shape — and are checked for instead.
_TRANSITION_EXAMPLES = (
    "Then, to the breach at Microsoft.",
    "Staying with OpenAI for a moment.",
)


# Words only: punctuation is what let one repeated turn wear two faces.
_WORD_RE = re.compile(r"[a-z0-9']+")


_UNSPEAKABLE_RE = re.compile(r"(https?://\S+|www\.\S+|\S+@\S+\.\S+|(?<!\S)/\S+)",
                             re.IGNORECASE)


def unspeakable_problems(segment: dict) -> list[str]:
    """Text that cannot be read aloud.

    The writer put a story's SOURCE URL into the spoken copy. It passed every
    other gate — a URL carries no capitalised name and no figure — and
    narration would have read the scheme and the slashes out loud.
    """
    problems = []
    for where, text in _spoken_fields(segment):
        for match in _UNSPEAKABLE_RE.finditer(text):
            problems.append(
                f'{where} contains "{match.group(0)[:48]}", which cannot be '
                "spoken — this is audio, and every word is read aloud")
    return problems


def repetition_problems(segment: dict) -> list[str]:
    """The same passage told under two different stories.

    run27 died undraftable after five attempts: the writer got stuck and
    opened items 2, 3 and 4 with one identical sentence about Asana. Every
    gate downstream saw it — the misassignment gate (since deleted) reported
    "filed under the wrong story", share reported one story taking over — and
    each retry went off fixing the label rather than the loop. A stuck writer
    is a specific defect and it needs its own name.

    ACROSS stories only. Inside one story a repeated phrase is ordinary
    spoken emphasis ("twelve thousand dollars — twelve thousand"), and
    flagging that would police the voice rather than the fault.
    """
    seen: dict[str, int] = {}
    problems = []
    for position, item in enumerate(segment.get("items", []), 1):
        for passage in item.get("passages") or []:
            text = " ".join((passage.get("text") or "").lower().split())
            if len(text) < config.REPETITION_MIN_CHARS:
                continue  # a short line may legitimately recur
            first = seen.get(text)
            if first is None:
                seen[text] = position
            elif first != position:
                problems.append(
                    f"item {position} repeats a passage already used in item "
                    f'{first} word for word: "{text[:70]}..." — tell each '
                    "story once, in its own words")

    # THE OPENING LINE, AT ANY LENGTH. The floor above exists so ordinary
    # short lines may recur, and a transition is short by design: run45 opened
    # items 2, 3 and 4 with the same 35-character "Unrelated, and worth a few
    # minutes." and nothing saw it, because the floor is 40 and the comparison
    # is per whole passage. A turn into a story is the one short line that may
    # never repeat — it is the seam the listener hears.
    openings: dict[str, int] = {}
    for position, item in enumerate(segment.get("items", []), 1):
        # A PHRASE, not a sentence. Item 4 of run45 ran the same turn into a
        # colon and carried straight on ("Unrelated, and worth a few minutes:
        # two of the biggest..."), so its opening SENTENCE differed from the
        # two that repeated it while the words the listener hears did not.
        words = _WORD_RE.findall((item.get("body") or "").lower())
        if len(words) < config.OPENING_PHRASE_WORDS:
            continue
        opening = " ".join(words[:config.OPENING_PHRASE_WORDS])
        first = openings.get(opening)
        if first is None:
            openings[opening] = position
        else:
            problems.append(
                f"item {position} opens with the same words as item {first}: "
                f'"{opening}..." — each turn names its own story\'s subject, '
                "so no two can be alike")
    return problems


def worked_example_problems(segment: dict) -> list[str]:
    """A worked example from the prompt, reproduced as spoken copy.

    run46 opened its Grok story "Then, to the breach at Microsoft." — the
    example verbatim. It reads as an ordinary transition, so no gate that
    looks at shape would question it, and it names a company with nothing to
    do with the story: a fabricated fact, spoken, in a pipeline where nothing
    verifies any more. The examples earn their place teaching the shape, so
    the check is for the INSTANCE rather than a prompt with no examples left.

    Deterministic, and it has to be: this is a fixed string search, which is
    the only kind of check that cannot be talked out of its verdict.
    """
    problems = []
    for where, text in _spoken_fields(segment):
        haystack = " ".join((text or "").split()).lower()
        for example in _TRANSITION_EXAMPLES:
            needle = " ".join(example.split()).lower().rstrip(".")
            if needle in haystack:
                problems.append(
                    f'{where} reproduces an example from the brief word for '
                    f'word: "{example}" — that turn belongs to another '
                    "story, and its names are not in your notes. Write the "
                    "turn in your own words, naming THIS story's subject")
    return problems


def share_problems(segment: dict, reports: list[dict]) -> list[str]:
    """One story eating the briefing. The format this replaced was a
    monologue; a single item at half the runtime is that again."""
    items = segment.get("items", [])
    lengths = [len((item.get("body") or "").split()) for item in items]
    total = sum(lengths)
    if total == 0:
        return ["the briefing has no spoken body at all"]
    if len(lengths) < 2:
        return []
    # Never demand what an even split cannot give: at two stories each item is
    # 50% by arithmetic, so a flat 40% ceiling rejects a briefing with nothing
    # wrong with it.
    ceiling = max(config.MAX_STORY_SHARE,
                  config.STORY_SHARE_HEADROOM / len(lengths))
    problems = []
    for i, words in enumerate(lengths):
        share = words / total
        if share > ceiling:
            index = items[i].get("story_index", 0)
            title = (reports[index]["story"]["title"]
                     if 0 <= index < len(reports) else f"story {index}")
            problems.append(
                f'item {i + 1} ("{title[:40]}") is {share:.0%} of the '
                f"briefing, over the {ceiling:.0%} ceiling for "
                f"{len(lengths)} stories — cover it once and move on")
    return problems


def coverage_problems(segment: dict, reports: list[dict]) -> list[str]:
    """Every story handed in must be covered exactly once."""
    used = [item.get("story_index") for item in segment.get("items", [])]
    problems = []
    for index in sorted({i for i in used if i is not None}):
        if used.count(index) > 1:
            problems.append(f"story {index} is covered {used.count(index)} times")
        if not 0 <= index < len(reports):
            problems.append(f"story_index {index} is not one of the stories given")
    for index in range(len(reports)):
        if index not in used:
            problems.append(
                f'story {index} ("{reports[index]["story"]["title"][:40]}") '
                "was dropped; cover every story given")
    return problems


def _proper_nouns(slots: dict) -> set[str]:
    """Names from one story's notes, which its retelling cannot avoid."""
    return prose.proper_nouns_in(
        slots.get("lede") or "", slots.get("so_what") or "",
        slots.get("tension") or "", " ".join(slots.get("numbers") or []),
        (slots.get("quote") or {}).get("name", ""))


def passthrough_problems(segment: dict, reports: list[dict]) -> list[str]:
    """A body reading its own story's notes aloud.

    Per story, against THAT story's notes only: the writer is told to take
    names and figures from the notes, so a run shared with another story's
    notes is not evidence of anything.
    """
    problems = []
    for item in segment.get("items", []):
        index = item.get("story_index")
        if not (isinstance(index, int) and 0 <= index < len(reports)):
            continue
        report = reports[index]
        slots = report["slots"]
        notes = "\n".join(filter(None, [
            slots.get("lede"), slots.get("so_what"), slots.get("tension"),
            *(slots.get("numbers") or []),
        ]))
        anchor = slots.get("scale_anchor") or {}
        for run_info in prose.find_passthrough(
                sentences.split(item.get("body") or ""), notes,
                exempt=[(slots.get("quote") or {}).get("text", ""),
                        anchor.get("statement", "")],
                proper_nouns=_proper_nouns(slots)):
            problems.append(
                f'"{report["story"]["title"][:34]}" reads its notes aloud: '
                f'{run_info["run_words"]} words copied — "{run_info["shared"]}"')
    return problems


def evaluate(segment: dict, reports: list[dict]) -> None:
    """Every gate. Raises SegmentRejected naming ONE defect for the retry."""
    problems = coverage_problems(segment, reports)
    if problems:
        raise SegmentRejected("The running order does not cover the stories:",
                              "\n".join(f"  - {p}" for p in problems))

    # BEFORE every semantic gate. A body the writer never finished will also
    # read as thin on share and odd on passthrough, and naming it as either
    # sends the writer off fixing something it did not do wrong.
    problems = truncation_problems(segment)
    if problems:
        raise SegmentRejected(
            "Some of this stops mid-sentence \u2014 finish every sentence:",
            "\n".join(f"  - {p}" for p in problems))

    # Before the hand-off check: a URL in that field is a schema mistake, not
    # a transition that says too much, and naming it as the latter sends the
    # writer off fixing the wrong thing.
    problems = unspeakable_problems(segment)
    if problems:
        raise SegmentRejected(
            "This is spoken aloud, and some of it cannot be:",
            "\n".join(f"  - {p}" for p in problems))

    # BEFORE the turn checks below. A copied example is a WRONG NAME spoken
    # aloud, not a stylistic repeat, and naming it as the latter would send
    # the writer off varying a sentence whose fault is that it is false.
    problems = worked_example_problems(segment)
    if problems:
        raise SegmentRejected(
            "This repeats the brief's own examples instead of writing a turn:",
            "\n".join(f"  - {p}" for p in problems))

    # BEFORE share, which SEES a stuck writer and describes it as something
    # else — a dominant story. The retry is shown one defect, so it has to be
    # the real one.
    problems = repetition_problems(segment)
    if problems:
        raise SegmentRejected(
            "The same passage is told under more than one story:",
            "\n".join(f"  - {p}" for p in problems))

    problems = share_problems(segment, reports)
    if problems:
        raise SegmentRejected("One story is taking over the briefing:",
                              "\n".join(f"  - {p}" for p in problems))

    problems = passthrough_problems(segment, reports)
    if problems:
        raise SegmentRejected(
            "These are the notes read aloud, not copy written from them:",
            "\n".join(f"  - {p}" for p in problems))


def _spoken_span(value) -> str:
    """One spoken string from either shape a span may arrive in.

    Spans are asked for as arrays of sentences everywhere, because a nested
    string caps at 256 characters on these endpoints. A plain string is still
    accepted: an old transcript replayed through `--selftest` carries one.
    """
    if isinstance(value, str):
        return value.strip()
    return _join(value or [])


def _join(sentences: list[str]) -> str:
    """One spoken string from a list of sentences, blanks dropped."""
    return " ".join(x.strip() for x in (sentences or []) if x and x.strip())


def join_sentences(raw: dict) -> dict:
    """Turn each story's `passages` into text the rest of the pipeline reads.

    Two shapes from one:

    - `body`, the whole story as a string. Every gate was written against it
      and still asks the right question — whether the story was covered,
      whether it dominates, whether it is the notes read aloud.
    - `passages`, each with its `text`, because narration synthesises them
      separately: it keeps a long episode inside sane request sizes and lets
      one rewritten story reuse the rest of the episode's audio.

    A NEW dict is returned — the raw response is the evidence.
    """
    items = []
    for item in raw.get("items", []):
        if "passages" not in item:
            items.append(item)
            continue
        passages = [{"text": _join(p.get("sentences"))} for p in item["passages"]]
        passages = [p for p in passages if p["text"]]
        items.append({**{k: v for k, v in item.items() if k != "passages"},
                      "passages": passages,
                      "body": " ".join(p["text"] for p in passages)})
    return {**raw, "items": items}


def running_order(segment: dict) -> list[dict]:
    """Every passage in the order it is spoken, intro and outro included.

    One narrator, so a passage carries no speaker — only its place in the
    telling. narrate walks this list, and nothing else needs it.
    """
    spoken = []
    intro = (segment.get("intro") or "").strip()
    if intro:
        spoken.append({"text": intro})
    for item in segment.get("items", []):
        for passage in item.get("passages") or []:
            if passage.get("text"):
                spoken.append({"text": passage["text"]})
        if not item.get("passages") and item.get("body"):
            spoken.append({"text": item["body"]})
    outro = (segment.get("outro") or "").strip()
    if outro:
        spoken.append({"text": outro})
    return spoken


def build(segment: dict, reports: list[dict]) -> dict:
    """Assemble the artifact. Pure — no IO, no model call — so bench and the
    tests can exercise it directly."""
    # THE RUNNING ORDER IS THE SOURCE OF TRUTH for what is spoken, because it
    # is what narration reads: intro, every turn in order, outro. Deriving
    # script_text from anything else lets the text and the audio drift.
    passages = running_order(segment)
    spoken = " ".join(p["text"] for p in passages)
    items = []
    for item in segment["items"]:
        report = reports[item["story_index"]]
        # EVERY FIGURE SPOKEN, AGAINST THE REPORTING IT CAME FROM. This stands
        # where entailment checking used to: `check` no longer runs over the
        # segment, so a plausible number otherwise reaches the audio
        # unopposed. RECORDED, NOT ENFORCED — the check reads speech, where
        # numbers arrive spelled out, rounded and approximated, so its
        # false-positive rate has to be watched on real scripts before it is
        # allowed a veto. A deterministic gate earns that by being right every
        # time, and this one has not been asked enough times yet.
        unsourced = figures.unsourced(item.get("body") or "",
                                      report["slots"],
                                      report["story"]["title"])
        if unsourced:
            log.warning(
                'story "%s" says %d figure(s) its notes do not carry: %s',
                report["story"]["title"][:40], len(unsourced),
                ", ".join(repr(u["said"]) for u in unsourced[:4]))
        items.append({
            "story_index": item["story_index"],
            "title": report["story"]["title"],
            "url": report["story"]["url"],
            "body": (item.get("body") or "").strip(),
            "words": len((item.get("body") or "").split()),
            "passages": item.get("passages") or [],
            "unsourced_figures": unsourced,
        })
    words = len(spoken.split())
    return {
        "title": segment["title"].strip(),
        "intro": segment["intro"].strip(),
        "items": items,
        "outro": segment["outro"].strip(),
        # WHY THE EPISODE IS THE LENGTH IT IS. Empty on a clean run; on a bad
        # endpoint day it is the difference between a thin news day and a
        # provider outage, which otherwise look identical from the outside.
        "dropped": segment.get("dropped") or [],
        "spoken_text": spoken,
        # TWO TEXT FIELDS, ALWAYS — the same contract the per-story script
        # carries, so narrate.py needs no special case. They are identical
        # here because the briefing uses no audio tags yet: stripping
        # bracketed spans from tts_text must yield script_text EXACTLY, and
        # inserting "[pause]" between items breaks that by collapsing a space
        # when the tag is removed. Add tags only with that round trip tested.
        "script_text": spoken,
        "tts_text": spoken,
        # `passed` means "cleared the gates this stage applies" — coverage,
        # speakability, hand-offs, share, passthrough. It is
        # what narrate.py reads before spending credit, and it is true.
        "passed": True,
        # It is NOT the same as verified, and conflating the two would be the
        # worst kind of quiet lie in this pipeline. `check` does not yet run
        # over the segment, so a briefing's factual grounding is the report
        # extraction plus the deterministic per-story gates — never an
        # entailment check on what the presenter actually says. Recorded on
        # the artifact so an episode carries its own provenance.
        "claims_verified": False,
        "word_count": words,
        # Measured, never a target — WORDS_PER_SECOND is 2.1 for this voice.
        "estimated_seconds": round(words / config.WORDS_PER_SECOND, 1),
        "story_count": len(items),
        # The order the narrator speaks in. narrate synthesises one request
        # per passage and stitches them.
        "passages": passages,
        "passage_count": len(passages),
    }


def _transition_for(position: int) -> str:
    """What the writer is told about moving into this story."""
    if position == 1:
        return ("This is the first story after the opening, so begin it "
                "directly — no transition.")
    # NAMING THE SUBJECT IS WHAT MAKES THE TURNS DIFFER. Each story is written
    # by its own call and cannot see what the others opened with, so a turn
    # that fits any story is the turn every story picks: run45 opened items 2,
    # 3 and 4 with one identical "Unrelated, and worth a few minutes." — the
    # subject-less example from this very list, chosen independently three
    # times. Anchor the turn to something only THIS story has and the
    # variation follows without any call needing to see its neighbours.
    shape = " ".join(f'"{example}"' for example in _TRANSITION_EXAMPLES)
    return ("Open your FIRST passage by turning to this story in a few words, "
            "NAMING ITS SUBJECT — a name from the notes below — and go "
            f"straight on. The SHAPE is {shape}, which are turns into OTHER "
            "stories from another day: the words are not the move and those "
            "names are not in your notes. The turn carries no fact of its "
            "own; a turn that names no subject is filler, and a turn naming "
            "anyone NOT in these notes is a fabrication.")


def passages_per_story(story_count: int) -> int:
    """How many movements each story gets, to land on the target runtime.

    A FIXED floor cannot hold a runtime steady. The writer takes whatever
    floor it is given, and the story count is not known until reporting has
    finished dropping: run51 asked for nine, kept six, and ran 17.2 minutes
    against a 15-minute target — not because the stories were wrong but
    because six of them at eight movements is simply more show than seven at
    seven. Divide the target by what survived instead, so a thin day tells
    each story at more length and a full one tells each at less, and the
    listener gets the same length of briefing either way.

    Solved from the same arithmetic narration uses: words at
    WORDS_PER_SECOND, plus the gap left between every passage, plus the
    framing that is written after this and so can only be allowed for.
    """
    stories = max(story_count, 1)
    target = config.SEGMENT_TARGET_MINUTES * 60
    per_passage = (config.WORDS_PER_PASSAGE / config.WORDS_PER_SECOND
                   + config.PASSAGE_GAP_SECONDS)
    framing = config.FRAMING_WORDS_ALLOWANCE / config.WORDS_PER_SECOND
    total = (target - framing + config.PASSAGE_GAP_SECONDS) / per_passage
    return max(config.MIN_PASSAGES_PER_STORY,
               min(config.MAX_PASSAGES_PER_STORY, round(total / stories)))


def story_schema(passages: int) -> dict:
    """`_STORY_SCHEMA` pinned to a passage count.

    minItems/maxItems, not a sentence in the prompt: the count is then part of
    what constrained decoding enforces, and the common failure cannot be
    expressed at all. Deep-copied because a mutated template would carry one
    run's count into the next.
    """
    schema = json.loads(json.dumps(_STORY_SCHEMA))
    schema["properties"]["passages"]["minItems"] = passages
    schema["properties"]["passages"]["maxItems"] = config.MAX_PASSAGES_PER_STORY
    return schema


def _blank_passage_problems(drafted: list[dict], asked: int) -> list[str]:
    """Passages that came back with nothing in them.

    run55 SHIPPED A TWO-PASSAGE STORY. Its call returned ten passages and
    `minItems` was genuinely enforced — eight of them held an empty string.
    The count was satisfied STRUCTURALLY and not semantically, and the blanks
    were filtered out on the next line without anyone counting them, so a
    third of a story reached the audio.

    Pinning a passage COUNT does not pin a story: a writer that cannot fill
    seven movements from thin notes fills them with blanks, or by saying one
    of them again (`self_repetition_problems` is the other half of this).
    Both are the same fault wearing different clothes, and both have to be a
    retry rather than a quietly shorter briefing.
    """
    blank = sum(1 for p in drafted if not p["text"])
    kept = len(drafted) - blank
    if not blank and kept >= min(asked, config.MIN_PASSAGES_PER_STORY):
        return []
    if blank:
        return [f"{blank} of the {len(drafted)} passages came back empty — "
                f"only {kept} carry any words. Write {asked} passages that "
                "each say something, or say less in fewer of them; an empty "
                "passage is not a shorter story, it is a missing one"]
    return [f"only {kept} passages carry words, under the {asked} asked for"]


def _write_story(report: dict, position: int, total: int, run,
                 *, label: str, passages: int | None = None) -> list[dict]:
    """One story, written against its own notes alone.

    THE WHOLE EPISODE IN ONE CALL DOES NOT WORK. Asked for five stories at
    once the writer spent 82%, then 87%, then 91% of the output on the first
    one and left the rest empty or copied — and a quarter of those oversized
    calls came back with empty bodies. One story at a time keeps every request
    small, and a story that cannot see its neighbours cannot repeat them.
    """
    problems = []
    previous: list[dict] = []
    for attempt in range(1, config.MAX_SEGMENT_ATTEMPTS + 1):
        suffix = "" if attempt == 1 else f"-retry{attempt - 1}"
        prompt = _STORY_PROMPT.format(
            position=position, total=total,
            transition=_transition_for(position),
            notes=_story_notes([report]))
        if problems:
            # THE DRAFT GOES BACK WITH THE COMPLAINT. Asking the writer to
            # "keep everything else you wrote" while showing it nothing is a
            # start-over wearing a retry's words — at temperature 0.9 attempt 2
            # regenerates from scratch and fails a gate attempt 1 passed, which
            # is the failure the informed retry exists to prevent.
            prompt += ("\nYOUR LAST ATTEMPT\n"
                       + "\n\n".join(p["text"] for p in previous)
                       + "\n\nIt was rejected for this, and only this:\n"
                       + "\n".join(f"  - {p}" for p in problems)
                       + "\nFix exactly that and keep every other word as it "
                         "is — the rest passed.")
        # `passages` is the COUNT and stays the count. Writing the drafted
        # passages back over it made attempt 2 call story_schema() with a LIST
        # OF DICTS, which landed in minItems — an invalid schema carrying the
        # whole previous draft, refused by the provider on every remaining
        # attempt. The story then dropped through generate's catch-all, so a
        # story that failed one gate could never be retried and
        # MAX_SEGMENT_ATTEMPTS bought exactly one.
        schema = story_schema(passages or config.MIN_PASSAGES_PER_STORY)
        raw = llm.json_call("segment", prompt, schema, run=run,
                            system=_SYSTEM,
                            temperature=config.DRAFT_TEMPERATURE,
                            label=label + suffix)
        drafted = [{"text": _join(p.get("sentences"))}
                   for p in raw.get("passages", [])]
        # COUNT THE BLANKS BEFORE DISCARDING THEM. Filtering first and asking
        # questions later is how run55 shipped two passages out of ten.
        asked = passages or config.MIN_PASSAGES_PER_STORY
        blanks = _blank_passage_problems(drafted, asked)
        drafted = [p for p in drafted if p["text"]]
        problems = blanks + _story_problems(drafted, report, position)
        if not problems:
            return drafted
        previous = drafted
        log.warning("story %d attempt %d rejected: %s", position, attempt,
                    problems[0][:110])
    raise SegmentRejected(
        f"story {position} was rejected {config.MAX_SEGMENT_ATTEMPTS} times.",
        "\n".join(f"  - {p}" for p in problems))


def self_repetition_problems(passages: list[dict]) -> list[str]:
    """One story saying the same passage twice.

    run55 SHIPPED THIS. Story 2 came back as ten passages holding three
    distinct lines — "Then, to Quantization-Aware Healing." five times and
    "Staying with Quantization-Aware Healing for a moment." four times — and
    the audio played them all, because the audio was faithful to the script.

    `repetition_problems` looked ACROSS stories only, reasoning that a
    repeated phrase inside one story is ordinary spoken emphasis. That is true
    of a PHRASE inside a sentence ("twelve thousand dollars — twelve
    thousand") and false of a whole PASSAGE, which is one movement of the
    telling and is never delivered twice on purpose.

    NO LENGTH FLOOR HERE. `REPETITION_MIN_CHARS` exists so a short line may
    recur across stories; the line that shipped was 36 characters, under it.
    Inside one story there is no length at which repeating a movement is
    intended, so the floor would only reopen the hole.
    """
    seen: dict[str, int] = {}
    problems = []
    for position, passage in enumerate(passages or [], 1):
        text = " ".join((passage.get("text") or "").lower().split())
        if not text:
            continue
        first = seen.setdefault(text, position)
        if first != position:
            problems.append(
                f'passage {position} repeats passage {first} word for word: '
                f'"{text[:70]}" — each passage carries the story somewhere '
                "new, so say this once and go on")
    return problems


def _story_problems(passages: list[dict], report: dict,
                    position: int) -> list[str]:
    """The gates that a single story can fail on its own.

    Coverage and repetition are no longer among them: one call per story
    makes both structural rather than something the writer can get wrong.
    """
    if not passages:
        return [f"story {position} came back with no spoken text at all"]
    item = {"story_index": 0, "passages": passages,
            "body": " ".join(p["text"] for p in passages)}
    one = {"intro": "", "outro": "", "items": [item]}
    problems = (truncation_problems(one) + unspeakable_problems(one)
                + worked_example_problems(one)
                + self_repetition_problems(passages)
                + passthrough_problems(one, [report]))

    # LENGTH IS A PER-STORY DEFECT. Left to `share` it is an EPISODE-level
    # failure: run48 lost three good stories because this one ran away.
    words = len(item["body"].split())
    if words > config.MAX_WORDS_PER_STORY:
        problems.append(
            f"story {position} runs {words} words, far past the "
            f"{config.MAX_WORDS_PER_STORY} a single story may take — the "
            "brief asks for two hundred and fifty to four hundred. Tell it "
            "once, at that length, and stop")
    return problems


_ORDINAL_WORDS = {
    1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth",
    7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth", 11: "eleventh",
    12: "twelfth", 13: "thirteenth", 14: "fourteenth", 15: "fifteenth",
    16: "sixteenth", 17: "seventeenth", 18: "eighteenth", 19: "nineteenth",
    20: "twentieth", 21: "twenty-first", 22: "twenty-second",
    23: "twenty-third", 24: "twenty-fourth", 25: "twenty-fifth",
    26: "twenty-sixth", 27: "twenty-seventh", 28: "twenty-eighth",
    29: "twenty-ninth", 30: "thirtieth", 31: "thirty-first",
}


def _spoken_ordinal(day: int) -> str:
    return _ORDINAL_WORDS.get(day, str(day))


def _write_framing(reports: list[dict], order: list[int], run,
                   *, label: str, minutes: float = 0.0) -> dict:
    """The opening and closing, which belong to no single story.

    Given only the TITLES, plus the day and the runtime. A figure in the
    opening is welcome — it lands a story faster than a paraphrase — but the
    titles are the ONLY source this call has, so a figure it did not read
    there is one it invented, and nothing downstream checks the opening
    before it is spoken. The titles are therefore the ceiling on what the
    framing can assert, not merely its brief.
    """
    titles = "\n".join(f"  - {reports[i]['story']['title']}" for i in order)
    # SPOKEN FORM, not written. "20 August" is read aloud as "twenty August",
    # and an ordinal is what a person actually says.
    today = _dt.datetime.now()
    when = f"{today.strftime('%A')} the {_spoken_ordinal(today.day)}"
    return llm.json_call(
        "segment",
        _FRAMING_PROMPT.format(titles=titles, when=when,
                               minutes=max(1, round(minutes))),
        _FRAMING_SCHEMA, run=run, system=_SYSTEM,
        temperature=config.FRAMING_TEMPERATURE, label=label)


def generate(reports: list[dict], run, *, label: str | None = None) -> dict:
    """Write the briefing one story at a time, then its opening and closing."""
    if len(reports) < config.MIN_STORIES_PER_SEGMENT:
        raise SegmentRejected(
            f"only {len(reports)} story/stories to work from; a briefing needs "
            f"at least {config.MIN_STORIES_PER_SEGMENT}. A thin news day is a "
            "real outcome — fail rather than pad.")

    base = label or "segment"
    order = list(range(len(reports)))
    def attempt(job):
        """One story, written in its own thread. Returns its refusal rather
        than raising it, so one story declining cannot cancel the others."""
        position, index = job
        try:
            passages = _write_story(reports[index], position, len(order), run,
                                    label=f"{base}-story{position}",
                                    passages=per_story)
        except (TypeError, AttributeError, KeyError, NameError):
            # A BUG, not a refusal. Dropping these would turn a typo into a
            # quietly shorter briefing — the same rule the style handler
            # learned when passing run=None was reported as "passed". Raised
            # here, it surfaces when the result is read below, so it still
            # reaches the operator instead of being counted as a drop.
            raise
        except Exception as e:  # noqa: BLE001 - see below
            # ANY refusal, from anywhere. run36 was killed by a provider
            # declining the content; the fix caught SegmentRejected and
            # LLMError, and run40 died anyway because the SDK raises its own
            # BadRequestError — the same failure, one exception type to the
            # left. Naming transport types individually loses that race
            # forever, so the rule is inverted: everything drops except the
            # exceptions above, which mean the code is wrong.
            # A STORY NOBODY WILL WRITE IS A DROPPED STORY, not a dead run —
            # the same rule `report` already applies to one it cannot fetch.
            # A provider refused a story about data exfiltration outright
            # while another model accepted the identical prompt, and three
            # finished stories died with it.
            return index, None, e
        return index, passages, None

    # IN PARALLEL, as reporting already does. Nine stories in series is nine
    # round trips of dead wall-clock, and each call is independent by
    # construction — a story is written against its own notes and never sees
    # its neighbours. `pool.map` yields in INPUT order, so the running order
    # survives the fan-out.
    # HOW LONG EACH STORY RUNS, decided once from how many survived.
    per_story = passages_per_story(len(order))
    log.info("%d stories at %d passages each, for a ~%d minute briefing",
             len(order), per_story, config.SEGMENT_TARGET_MINUTES)

    items, dropped = [], []
    with ThreadPoolExecutor(max_workers=config.SEGMENT_CONCURRENCY) as pool:
        written = list(pool.map(attempt, enumerate(order, 1)))

    for position, (index, passages, refusal) in enumerate(written, 1):
        if refusal is not None:
            story = reports[index]["story"]
            kind = outcomes.drop_kind(refusal)
            # RECORDED, NOT JUST LOGGED. run54 kept six reports and shipped
            # four: two stories vanished, and the only evidence was a log line
            # that scrolls away. A story lost to a dead endpoint and a story
            # nobody would write are the same hole in the running order and
            # want opposite responses, so the artifact has to say which.
            log.warning("dropping story %d (%s) — %s: %s", position,
                        story["title"][:60], kind, str(refusal)[:110])
            dropped.append({"title": story["title"], "url": story.get("url"),
                            "kind": kind, "detail": str(refusal)[:200]})
            continue
        items.append({"story_index": index, "passages": passages,
                      "body": " ".join(p["text"] for p in passages)})

    if len(items) < config.MIN_STORIES_PER_SEGMENT:
        raise SegmentRejected(
            f"only {len(items)} story/stories could be written; a briefing "
            f"needs {config.MIN_STORIES_PER_SEGMENT}.",
            "\n".join(f"  - dropped ({d['kind']}): {d['title'][:60]}"
                      for d in dropped))
    if dropped:
        log.info("wrote %d stories, dropped %d", len(items), len(dropped))

    # A DROPPED STORY LEAVES THE RUNNING ORDER ENTIRELY. Coverage asks whether
    # every story given was covered, so a story nobody would write has to stop
    # being one of the stories given — otherwise the gate fails the briefing
    # for the drop that just saved it.
    kept = [reports[item["story_index"]] for item in items]
    for position, item in enumerate(items):
        item["story_index"] = position
    reports = kept
    order = list(range(len(items)))

    spoken_words = sum(len(item["body"].split()) for item in items)
    # WHAT THE LISTENER WILL ACTUALLY HEAR, not what the stories add up to.
    # The intro and outro come back from the very call being told this number,
    # so they cannot be counted — they are allowed for instead — and narration
    # leaves a gap between every passage that no word count contains.
    passages = sum(len(item["passages"]) for item in items)
    estimated_seconds = (
        (spoken_words + config.FRAMING_WORDS_ALLOWANCE) / config.WORDS_PER_SECOND
        + max(passages - 1, 0) * config.PASSAGE_GAP_SECONDS)
    framing = _write_framing(reports, order, run, label=f"{base}-framing",
                             minutes=estimated_seconds / 60)
    # `_join` because intro and outro now come back as SENTENCE ARRAYS, for
    # the 256-character reason the story schema already carries. A string is
    # still accepted so a transcript recorded before that change replays.
    # The drops travel with the segment so `build` can put them in the
    # artifact; an episode that is short should say why it is short.
    segment = {"dropped": dropped,
               "title": framing.get("title", "Morning Briefing"),
               "intro": _spoken_span(framing.get("intro")),
               "items": items,
               "outro": _spoken_span(framing.get("outro"))}

    # The episode-level gates. Coverage and repetition are structural now, so
    # what is left is whether the framing can be spoken and whether one story
    # ran away with the show.
    evaluate(segment, reports)
    built = build(segment, reports)
    log.info("segment: %d stories, %d words, ~%.1f min (%d passages)",
             built["story_count"], built["word_count"],
             built["estimated_seconds"] / 60, len(built["passages"]))
    return built


_REWRITE_PROMPT = """\
One item of this morning's briefing states something its article does not
support. Rewrite THAT ITEM ONLY.

WHAT IS WRONG
{problems}

Every line above is a claim you made that the article does not carry. Do not
restate it in other words — drop it, or replace it with something the notes
below actually say. A shorter item is the correct outcome; there is no length
to reach.

Keep the item's opening turn if it had one, keep its subject, and change
nothing else about the briefing.

THE ITEM AS IT STANDS
{body}

THE NOTES FOR THIS STORY — the only material it may use
{notes}
"""

_REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"sentences": {
        "type": "array",
        "minItems": 1,
        "items": {"type": "string",
                  "description": "ONE complete spoken sentence, ending in a "
                                 "full stop. SPOKEN WORDS ONLY, no URLs."},
        "description": "the rewritten item, one sentence per element"}},
    "required": ["sentences"],
}


_TRUNCATION_COMPLAINT = ("the previous attempt stopped mid-sentence \u2014 write "
                         "complete sentences and end on a full stop")


def _repaired(attempt, problems: list[str], label: str) -> str:
    """Run a repair call, and ask ONCE more if it comes back mid-sentence.

    Repairs do not go through `evaluate`, so nothing else would catch a
    truncated rewrite and it would ship the audio `truncation_problems`
    exists to prevent. One more attempt rather than a failed run: the defect
    is mechanical and the prompt already takes a list of complaints, so it
    is handed straight back. Twice is a writer that cannot finish a sentence,
    and that is worth failing on.
    """
    text = attempt(problems, label)
    if not _ends_mid_sentence(text):
        return text
    log.info("%s came back mid-sentence; asking once more", label)
    text = attempt(problems + [_TRUNCATION_COMPLAINT], f"{label}-unfinished")
    if _ends_mid_sentence(text):
        raise SegmentRejected(
            "A repaired span stops mid-sentence after two attempts:",
            f"  ...{' '.join(text.split()[-8:])}")
    return text


def rewrite_item(body: str, report: dict, problems: list[str], run, *,
                 label: str) -> str:
    """Rewrite ONE item that said something its article does not support.

    The whole briefing is not rewritten: the other items passed, and
    discarding them to fix one is the mistake CLAUDE.md names — show the
    writer its own work, name the one defect, keep the rest.
    """
    def attempt(complaints: list[str], attempt_label: str) -> str:
        result = llm.json_call(
            "segment",
            _REWRITE_PROMPT.format(
                problems="\n".join(f"  - {p}" for p in complaints),
                body=body, notes=_story_notes([report])),
            _REWRITE_SCHEMA, run=run, system=_SYSTEM,
            temperature=config.DRAFT_TEMPERATURE, label=attempt_label)
        return _join(result["sentences"])

    return _repaired(attempt, problems, label)


_REFRAME_PROMPT = """\
The {span} of this morning's briefing states something the articles do not
support. Rewrite THAT LINE ONLY.

WHAT IS WRONG
{problems}

The {span} is the presenter's own framing. It may name the subjects the
briefing covers and nothing more — no figure, no comparison, no claim about
the world that the stories themselves do not carry. Shorter is better, and
naming the subjects plainly is a complete {span}.

AS IT STANDS
{text}

THE SUBJECTS THIS BRIEFING COVERS
{titles}
"""

_REFRAME_SCHEMA = {
    "type": "object",
    "properties": {"sentences": {
        "type": "array",
        "minItems": 1,
        "items": {"type": "string",
                  "description": "ONE complete spoken sentence, ending in a "
                                 "full stop. SPOKEN WORDS ONLY, no URLs."},
        "description": "the rewritten span, one sentence per element"}},
    "required": ["sentences"],
}


def reframe(span: str, text: str, titles: list[str], problems: list[str], run,
            *, label: str) -> str:
    """Rewrite an intro or outro that asserted more than the articles carry.

    These spans belong to no story, so `rewrite_item` cannot touch them — and
    without this a refuted intro killed a briefing whose every item had
    passed, which is the whole failure the repair loop exists to prevent.
    """
    def attempt(complaints: list[str], attempt_label: str) -> str:
        result = llm.json_call(
            "segment",
            _REFRAME_PROMPT.format(
                span=span, problems="\n".join(f"  - {p}" for p in complaints),
                text=text, titles="\n".join(f"  - {t}" for t in titles)),
            _REFRAME_SCHEMA, run=run, system=_SYSTEM,
            temperature=config.DRAFT_TEMPERATURE, label=attempt_label)
        return _join(result["sentences"])

    return _repaired(attempt, problems, label)


def run(run) -> None:
    reports = run.read("reports")["reports"]
    built = generate(reports, run)
    # Facts about the EPISODE, recorded rather than guessed at read time:
    # feed.py needs the show it belongs to and when it was made, and
    # defaulting either at read time files every episode under one show,
    # undated.
    built["niche"] = niches.for_run(run).slug
    built["built_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(
        timespec="seconds")
    run.write("segment", built)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    REPORTS = [
        {"story": {"title": "Amazon is destroying rare books", "url": "u1"},
         "slots": {"lede": "Amazon buys rare books and destroys them after "
                           "scanning.", "so_what": None, "numbers": [],
                   "scale_anchor": None, "quote": None, "tension": None}},
        {"story": {"title": "OpenAI disbanded its preparedness team",
                   "url": "u2"},
         "slots": {"lede": "OpenAI dissolved the team that judged model risk.",
                   "so_what": None, "numbers": [], "scale_anchor": None,
                   "quote": None, "tension": None}},
    ]

    good = {"title": "t", "intro": "Two stories about Amazon this morning.",
            "items": [{"story_index": 0, "body": "Books first."},
                      {"story_index": 1,
                       "body": "Staying with that. Safety second."}],
            "outro": "Back tomorrow."}
    evaluate(good, REPORTS)
    print("a clean briefing passes")

    dropped = {**good, "items": [good["items"][0]]}
    assert coverage_problems(dropped, REPORTS), "a dropped story must be caught"
    print("dropped story caught")

    built = build(good, REPORTS)
    print(f"\nbuilt: {built['story_count']} stories, {built['word_count']} words, "
          f"~{built['estimated_seconds']}s")
    print("segment OK (no model call made)")
