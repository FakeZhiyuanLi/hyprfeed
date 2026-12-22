"""Mechanical prose defects: things a sentence must never say, whatever the
facts. Pure. Taste is not judged here; these are fixed-string and shape
checks that cannot be talked out of a verdict.

Every pattern is a v1 failure that shipped (HYPERFEED-AUDIT.md, run56):
  * nine sign-offs in a row in the MIDDLE of an episode ("Thanks for
    listening." "Goodbye." "See you next time." "Take care." ... "Signing
    off."), because a fixed passage count made the writer fill slots;
  * a passage that was just ".";
  * a retry that copied its own instructions into the script ("It was
    rejected for this, and only this...");
  * an intro using "we" and "the audience", both banned by the prompt with
    no gate to stop it;
  * a worked example from the prompt reproduced verbatim ("Then, to the
    breach at Microsoft." in a story about Grok) - a fabricated fact;
  * a story saying one passage five times, and eight blank passages that
    were filtered out without being counted.

A pattern is only applied to the writer's own words: quoted speech is
removed first (a CEO may say "we"), and a meta pattern is exempt when the
same phrase is in the source (a story about JSON may say "JSON").

Quoted speech, for the first-person checks, includes a quote in STRAIGHT
single marks. Baseline 6 deleted twelve true lines of one story for "we",
"us", "our" and "I" inside 'raping our country', 'to protect us from them,
basically' and the like: Kimmel's and Trump's words, credited to them, which
the double-quote pattern never saw. A straight single mark is also an
apostrophe, so it counts as a quotation mark only at a word's edge, and a
quote in it (or one whose closing mark is missing) exempts its first person
only when the quoted words are in the source verbatim. A line that drops the
marks is the narrator speaking, unless the first person sits inside what a
speech verb reports someone else said ("claiming that China was ... ripping
us off so badly") and the words around it are the source's own, verbatim
(_reported_verbatim, baseline 7). v1 told listeners "some members told us
this post seems like AI": there "us" is the verb's object, and still fires.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass

from hyperfeed.checks import quotes
from hyperfeed.records import Sentence


@dataclass(frozen=True)
class Defect:
    check: str
    blocking: bool
    detail: str
    idx: int | None = None   # the sentence's idx, when a story check found it

    def to_dict(self) -> dict:
        return asdict(self)


# (name, pattern, blocking). The narrator is not a person and has no audience.
BANNED_FORMS: tuple[tuple[str, str, bool], ...] = (
    ("first_person_plural",
     r"\b(?i:we|we're|we've|we'll|we'd|our|ours|ourselves|let's)\b|\bus\b", True),
    # The narrator is not a person either. "I" only where it cannot be a
    # numeral: sentence-initial or after a clause break ("World War I was",
    # "Phase I trial" and "I/O" are not the narrator), or unambiguous forms.
    ("first_person_singular",
     r"\b(?:I'm|I've|I'd|I'll|myself)\b|\b[Mm]y\b(?!\s+[A-Z])|\bme\b(?!-)|"
     r"(?:^|[.!?:;,]\s+|\b(?:and|but|so|because|as|if|when|that)\s+)I(?![/\w.'-])", True),
    ("listeners", r"\b(?i:listeners?)\b", False),
    ("audience", r"\b(?i:audiences?)\b", False),
    ("direct_address_audience",
     r"(?i:\b(?:dear|fellow) (?:listeners?|audience|viewers?|readers?)\b)", True),
    ("this_draft",
     r"(?i:\b(?:this|the previous|my|your|the original|the) draft\b"
     r"(?!\s+(?:bill|law|legislation|rules?|regulations?|proposal|resolution|"
     r"treaty|agreement|guidance|report|order|executive|text of|standard)))", True),
    ("the_notes",
     r"(?i:\b(?:in|from|according to|per|based on|as in) (?:the|my|these|your) "
     r"(?:provided )?notes\b|\bthe notes (?:say|said|mention|list|provide|"
     r"don't|do not|indicate|show)\b|\bthe fact ?sheet (?:says|said|lists|"
     r"mentions)\b|\bprovided "
     r"(?:notes|facts|article|text|sources?)\b|"
     # The writer's input is not a source a listener can see.
     r"\b(?:according to|per|based on|from) (?:the|this) (?:article|source|"
     r"source text|input|excerpt|passage|text|story text)\b"
     r"(?![\s-]+(?:code|of|files?|tree|repo|repository|data|material))|"
     r"\b(?:the|this) (?:article|source|source text|input|excerpt|passage) "
     r"(?:says|said|states|stated|notes|noted|mentions|mentioned|reports|"
     r"doesn't|does not|did not|didn't|gives|lists|claims)\b|"
     # The fact sheet and the spans are the pipeline's, never the listener's.
     r"\b(?:according to|per|based on|from|in) (?:the|this|these) "
     r"(?:fact ?sheets?|source spans?)\b|\bsource spans?\b|"
     # Only where it closes the clause: "input text provided by users" is copy.
     r"\b(?:article|source|input|story) text (?:provided|given|supplied)"
     r"(?=\s*(?:[.,;:)!?]|$))|"
     # Not "the source code", "the text of the bill" or "the notes to its
     # financial statements": named inputs only, closing the clause.
     r"\bas (?:stated|noted|described|mentioned|given|listed|written|"
     r"reported|shown) (?:in|by) the (?:article|facts|notes|fact ?sheets?)"
     r"(?=\s*(?:[.,;:)!?]|$))|"
     # The writer's own prompt calls its input "the checked facts" and "the
     # source article".
     r"\b(?:according to|per|based on|from) the (?:checked |given |supplied "
     r"|provided )?facts(?=\s*(?:[.,;:)!?]|$)|\s+(?:provided|given|supplied|"
     r"listed)\b)|\bthe checked facts\b|\bthe source article\b)", True),
    ("as_an_ai",
     r"(?i:\bas an ai\b(?=\s*[,.]|\s+(?:language\s+)?(?:model|assistant)\b))", True),
)

# Whole-sentence sign-off phrases. A sentence is a sign-off when nothing but
# these phrases and filler remains once they are removed.
SIGNOFF_PATTERNS: tuple[str, ...] = (
    # Longer forms first: each pattern is removed in turn, and a bare
    # "stay tuned" taken first would leave "for more on this story" behind.
    r"stay tuned(?: for (?:more|updates|further updates|details|what comes next))?"
    r"(?: on (?:this|that|the) (?:story|one|developing story|front))?",
    r"watch this space",
    r"(?:we'?ll|we will|i'?ll|i will) keep you (?:posted|updated|informed)"
    r"(?: (?:as|while) (?:this|it|the story|things) (?:develops?|unfolds?|progress(?:es)?))?",
    r"stay with us",
    r"more (?:on (?:that|this|the story|this story) )?"
    r"(?:tomorrow|later|soon|next time|to come|after the break)",
    r"keep an eye (?:on|out for) (?:this space|this story|this|updates)",
    r"(?:thanks|thank you)(?: so much| all| everyone| again)? for "
    r"(?:listening|tuning in|joining(?: us)?|your time)",
    r"(?:thanks|thank you)(?: so much| all| everyone| again)?",
    r"good ?bye", r"bye(?: for now)?", r"farewell",
    r"see you(?: all)?(?: next time| tomorrow| soon| then| later| next week)?",
    r"take care", r"signing off", r"over and out",
    r"(?:that'?s|that is) (?:the story|all|it|a wrap|the news|the briefing|"
    r"your briefing)(?: for (?:(?:today|this morning|tonight|this week)'?s? "
    r"(?:briefing|episode|edition|show|news)|today|now|this morning|"
    r"this episode|this week|the (?:day|morning|week)))?"
    r"(?: from (?:me|us|hyperfeed))?",
    r"stay (?:curious|informed|tuned|well|safe)",
    r"until (?:next time|tomorrow|then)", r"stay tuned",
    r"have a (?:great|good|nice|wonderful|lovely) (?:day|morning|evening|"
    r"week|weekend|one)",
    r"(?:and )?that'?s a wrap", r"catch you (?:next time|tomorrow|later)",
    r"talk (?:to you )?(?:soon|tomorrow)", r"enjoy your (?:day|morning)",
    r"cheers",
)
_SIGNOFF_FILLER = frozenset("and so well everyone all folks friends again for "
                            "now today you".split())

# Where a sentence that says something can have a sign-off glued on: after a
# comma, semicolon or colon, or a spaced dash.
_CLAUSE_SPLIT_RE = re.compile(r"\s*[,;:]\s*|\s+[-\u2013\u2014]\s+|\u2014")
SIGNOFF_CLAUSE_MAX = 3   # trailing clauses tried together

# Repair or prompt language echoed into copy.
META_PATTERNS: tuple[tuple[str, str], ...] = (
    ("rejected", r"(?i:\b(?:it|this|the (?:draft|sentence|passage|story)) "
                 r"was rejected\b)"),
    ("fix_exactly", r"(?i:\bfix exactly\b)"),
    ("keep_every_other_word", r"(?i:\bkeep every other (?:word|sentence)\b)"),
    ("rest_passed", r"(?i:\bthe rest passed\b)"),
    ("schema", r"(?i:\bschema\b)"),
    ("json", r"(?i:\bjson\b)"),
    ("fact_ids", r"(?i:\b(?:fact|span)[_ ]?ids?\b)"),
    ("fact_ref", r"\b[fs]\d{1,3}\b"),
    ("span_ref", r"(?i:\bspan \d+\b)"),
    ("as_instructed", r"(?i:\bas (?:instructed|requested|asked)\b)"),
    ("this_sentence", r"(?i:\b(?:this|the (?:above|following|previous|"
                      r"original|rewritten|revised)) (?:sentence|passage)\b)"),
    ("here_is", r"(?i:\bhere(?: is|'s) (?:the|a|my) (?:revised|rewritten|"
                r"corrected|fixed|updated|new) (?:sentence|version|text|"
                r"script|passage)\b)"),
    ("placeholder_word", r"\b(?:TODO|TBD|FIXME|XXX+|PLACEHOLDER|INSERT)\b"),
)

_URL_RE = re.compile(
    r"https?://\S+|\bwww\.\S+|\b[\w.+-]+@[\w-]+\.[\w.]+\b|"
    r"(?<![\w/>])(?:~|\.{1,2})?/[\w.\-]+/[\w.\-/]*|\b[A-Za-z]:\\\S+")
_MARKUP_RE = re.compile(r"\*\*|__|`|^\s*#{1,6}\s|^\s*[-*•]\s|</?[a-z]+[^>]*>|"
                        r"\{[a-z_]+\}|\[[^\]]*\]", re.M)
_QUOTED_RE = re.compile(r"[“\"][^”\"]*[”\"]|‘[^’]*’(?![A-Za-z])")


def _unquoted(text: str) -> str:
    return _QUOTED_RE.sub(" ", text or "")


# A straight single mark opens a quote only at the start of a word and closes
# one only at the end of a word: "don't" and "companies' lobbying" are
# apostrophes. Non-greedy, so 'raping our country' and 'ripping us off' are
# two quotes, not one.
_STRAIGHT_SINGLE_RE = re.compile(r"(?<![\w'’])'(?=[^\s'])(.*?[^\s'])'(?!\w)")
# An opening mark with no closing mark after it: the quote runs to the end.
_UNCLOSED_RE = re.compile(r"(?<![\w'’])['‘“\"](?=\w)(?!.*['’”\"](?!\w))(.+)$")


def _misquoted(text: str, source_text: str) -> list[str]:
    """Passages in straight single marks that are not in the source
    verbatim."""
    return [m.group(1) for m in _STRAIGHT_SINGLE_RE.finditer(text or "")
            if not quotes.quote_in_text(m.group(1), source_text)]


def _speech_unquoted(text: str, source_text: str) -> str:
    """`text` with quoted speech blanked out (offsets kept), for the first
    person checks. A double-quoted or curly single-quoted passage is speech,
    as it always was (a misquote there is quote_unsourced's to block). A
    passage in straight single marks, or one whose closing mark is missing,
    is speech only when its words are in the source verbatim, and only when
    EVERY passage in straight single marks in the line is: those marks are
    also apostrophes, and the narrator's own "we" must not hide behind
    one."""
    out = list(text or "")

    def blank(a: int, b: int) -> None:
        out[a:b] = " " * (b - a)

    for m in _QUOTED_RE.finditer(text or ""):
        blank(m.start(), m.end())
    rest = "".join(out)
    if not source_text or _misquoted(rest, source_text):
        # One quote in these marks that the source never says makes every
        # such quote in the line suspect: a run line credited Trump with
        # 'taking advantage of the country' (the source: 'raping our
        # country') beside a verbatim 'ripping us off so badly', and only
        # the first person caught it.
        return rest
    for m in _STRAIGHT_SINGLE_RE.finditer(rest):
        blank(m.start(), m.end())
    rest = "".join(out)
    m = _UNCLOSED_RE.search(rest)
    if m and source_text and quotes.quote_in_text(m.group(1), source_text):
        blank(m.start(), m.end())
    return "".join(out)


# Reported speech without quote marks. Baseline 7 deleted "... footage of
# Trump on the campaign trail claiming that China was raping the country and
# ripping us off so badly" (the source: claiming that China was "raping our
# country" and "ripping us off so badly"), and a Schmitt quote whose nested
# 'mowed down' broke the straight-mark pairing. A first person is the
# speaker's, not the narrator's, when it sits inside the complement of a
# speech verb whose subject is someone else, and the words around it are the
# source's own, verbatim and in quotation marks there. "Some members told us this post seems like AI"
# stays the narrator: there "us" is the verb's object, not inside what was
# said.
_REPORTING_VERB_RE = re.compile(
    r"\b(?:said|says|say|saying|told|tells|telling|claimed|claims|claim|claiming|argued"
    r"|argues|arguing|warned|warns|warning|wrote|writes|writing|added|adds|insisted|insists"
    r"|insisting|declared|declares|stated|states|asked|asks|joked|jokes|joking|quipped"
    r"|explained|explains|noted|notes|recalled|recalls|calling|called|describing"
    r"|described|complained|complaining|boasted|boasting|vowed|vowing|promised|promising)\b",
    re.I)
REPORTED_MIN_WORDS = 4
_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)*")


def _wordlist(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower().replace("’", "'").replace("‘", "'"))


def _reported_verbatim(text: str, at: int, source_text: str) -> bool:
    """Is the first person at offset `at` inside what someone else is
    reported to have said, in the source's own words?"""
    if not source_text or _misquoted(text, source_text):
        # One quote the source never says makes the line's reporting suspect
        # (test_one_misquote_in_straight_marks_exempts_none_of_them).
        return False
    head = text[:at]
    verbs = [v for v in _REPORTING_VERB_RE.finditer(head)
             if not re.search(r"[.!?;]\s", head[v.end():])]
    if not verbs:
        return False
    v = verbs[-1]
    if (_wordlist(head[:v.start()])[-1:] or [""])[0] in ("i", "we", "us", "me"):
        return False
    gap = head[v.end():]
    opened = re.match(r"\s*(?:that\b|[:,]|['\"“‘])", gap)
    between = _wordlist(gap)
    if not opened and len(between) < 2:
        return False        # "told us": the narrator is the object
    if between[:1] == ["that"]:
        between = between[1:]
    lead, tail = between[-2:], _wordlist(text[at:])[:4]
    window = lead + tail
    if len(window) < REPORTED_MIN_WORDS:
        return False
    # The source must QUOTE those words: a first-party post's own "we
    # trained the model" is the publisher narrating, and "OpenAI says that
    # we trained" is the narrator taking its voice.
    low = (source_text or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    words = list(_WORD_RE.finditer(low))
    quoted = [(m.start(), m.end()) for m in _QUOTED_RE.finditer(source_text or "")]
    n, k = len(window), len(lead)
    for i in range(len(words) - n + 1):
        if [w.group(0) for w in words[i:i + n]] == window:
            pos = words[i + k].start()
            if any(a < pos < b for a, b in quoted):
                return True
    return False


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", (text or "").lower().replace("’", "'"))


def is_signoff(text: str) -> bool:
    """Is this sentence nothing but a sign-off?"""
    t = (text or "").lower().replace("’", "'")
    if not re.search(r"[a-z]", t):
        return False
    stripped = t
    hit = False
    for p in SIGNOFF_PATTERNS:
        stripped, n = re.subn(rf"\b{p}\b", " ", stripped)
        hit |= n > 0
    if not hit:
        return False
    rest = [w for w in _words(stripped) if w not in _SIGNOFF_FILLER]
    return not rest


def signoff_clause(text: str) -> str | None:
    """The sign-off glued onto the END of a sentence that says something
    else ("..., so watch this space."), or None.

    Only trailing clauses are tried, and only outside quotes. A one-word
    tail ("is called, simply, Goodbye") and a Title Case tail (a work's
    name) are names, not a narrator signing off.
    """
    own = _unquoted(text or "").replace("\u2019", "'").strip().rstrip(".!?\u2026 ")
    parts = _CLAUSE_SPLIT_RE.split(own)
    for k in range(1, min(SIGNOFF_CLAUSE_MAX, len(parts) - 1) + 1):
        head = " ".join(parts[:-k])
        if not re.search(r"[A-Za-z0-9]", head):
            break
        tail = ", ".join(parts[-k:]).strip()
        words = re.findall(r"[A-Za-z']+", tail)
        if len(words) < 2:
            continue
        content = [w for w in words if w.lower() not in _SIGNOFF_FILLER]
        if content and all(w[0].isupper() for w in content):
            continue
        if is_signoff(tail):
            return tail
    return None


_LEAD_RE = re.compile(r"^(?:(?:as \w+ (?:in|by)|according to|per|based on|from|in) )?"
                      r"(?:the|this|these) ")
_TAIL_RE = re.compile(r" (?:says|said|lists|listed|mentions|mentioned)$")


def _sheet(text: str) -> str:
    return re.sub(r"\bfact[\s\-\u2010\u2011\u2013]?sheets?\b", "fact sheet", text)


def _in_source(match: str, source_low: str) -> bool:
    """Does the source itself say this? Also true when it names the thing a
    lead-in points at ("per the fact sheet" in a story about a White House
    fact sheet), if that thing is more than one word."""
    low, source_low = _sheet(match.lower()), _sheet(source_low)
    if low in source_low:
        return True
    core = _TAIL_RE.sub("", _LEAD_RE.sub("", low))
    return core != low and len(core.split()) >= 2 and core in source_low


def _example_hit(text: str, examples: Iterable[str]) -> str | None:
    hay = " ".join(_words(text))
    for ex in examples:
        needle = " ".join(_words(ex))
        if needle and re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", hay):
            return ex
    return None


def sentence_problems(text: str, *, source_text: str = "",
                      examples: Sequence[str] = ()) -> list[Defect]:
    """Defects one sentence carries on its own. Sign-offs are judged by
    story_problems, which knows where the sentence sits."""
    out: list[Defect] = []
    raw = text or ""
    if not raw.strip():
        return [Defect("blank", True, "the sentence is empty")]
    if not re.search(r"[A-Za-z0-9]", raw):
        return [Defect("punctuation_only", True,
                       f"the sentence is only punctuation: {raw.strip()!r}")]
    own = _unquoted(raw).replace("’", "'")
    spoken = _speech_unquoted(raw, source_text).replace("’", "'")
    source_low = (source_text or "").lower().replace("’", "'")
    for name, pattern, blocking in BANNED_FORMS:
        # The narrator never says "we"; anything else the source itself says
        # (a story about a draft bill, about release notes) is not an echo.
        # Every match is judged: an exempt "Per the fact sheet" must not hide
        # a real echo later in the same sentence.
        first_person = name in ("first_person_plural", "first_person_singular")
        for m in re.finditer(pattern, spoken if first_person else own):
            if first_person and _reported_verbatim(raw, m.start(), source_text):
                continue
            if first_person or not _in_source(m.group(0), source_low):
                out.append(Defect(name, blocking,
                                  f"the narrator says {m.group(0)!r}"))
                break
    for name, pattern in META_PATTERNS:
        for m in re.finditer(pattern, own):
            if m.group(0).lower() in source_low:
                continue
            out.append(Defect("prompt_echo", True,
                              f"instruction or pipeline language in copy: "
                              f"{m.group(0)!r} ({name})"))
            break
    m = _URL_RE.search(raw)
    if m:
        out.append(Defect("unspeakable", True,
                          f"a URL, address or path cannot be read aloud: "
                          f"{m.group(0)!r}"))
    m = _MARKUP_RE.search(own)
    if m:
        out.append(Defect("markup", True,
                          f"markup or a placeholder in copy: {m.group(0)!r}"))
    ex = _example_hit(raw, examples)
    if ex:
        out.append(Defect("worked_example", True,
                          f"reproduces a worked example from the prompt: {ex!r}"))
    return out


# ------------------------------------------------------------------ story

NEAR_DUPLICATE_RATIO = 0.9
NEAR_DUPLICATE_MIN_WORDS = 5
OPENING_WORDS = 5

_CASED_RE = re.compile(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?")


def _cased(text: str) -> list[str]:
    """_words with the case kept, token for token."""
    return _CASED_RE.findall((text or "").replace("\u2019", "'"))


def _shared_prefix(a: list[str], b: list[str]) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


# Words that open a sentence without naming anything. A capitalised first
# word outside this set is read as a name: the first word is capitalised
# either way, so its case alone says nothing, and "OpenAI says it will"
# shares a subject, not a turn. Missing a word here only makes a repeat
# advisory, never blocking.
_PLAIN_OPENERS = frozenset("""
a an the this that these those it its they their there here
now then next so and but or yet also still even only just
meanwhile staying turning moving back over elsewhere separately unrelated
finally first second third last another one some several many more most other
in on at for with to from of by as after before while when where
which what why how across beyond into onto toward towards about against
""".split())

TURN_TYPES = ("transition", "context")


def _names_or_figures(text: str, upto: int) -> bool:
    """Do the first `upto` words carry a name or a figure? A word with a
    capital or a digit counts, except that the sentence's FIRST word counts
    only when it has a digit, a capital past its first letter, or is not a
    plain opener (_PLAIN_OPENERS)."""
    words = _cased(text)[:upto]
    if not words:
        return False
    head = words[0]
    if (any(c.isdigit() for c in head) or any(c.isupper() for c in head[1:])
            or head.lower() not in _PLAIN_OPENERS):
        return True
    return any(any(c.isupper() or c.isdigit() for c in w) for w in words[1:])


def opening_defect(a: Sentence, wa: list[str], b: Sentence, wb: list[str]) -> Defect | None:
    """Judge sentence `b` opening like the earlier sentence `a` (word lists
    from _words). None when they share fewer than OPENING_WORDS words.

    The check exists for a STUCK writer (v1 run45, run55), and blocks only
    the two shapes one takes:
      * a TURN said twice: both are transitions, or one is a transition or
        a context line and the opening they share has no name or figure in
        it. The defect goes on the TURN, never on a fact sentence, so a
        fact that reuses a turn as its lead-in loses the turn, not itself;
      * a sentence RESTARTED: past the shared opening, `b` says no word that
        `a` did not already say.
    Sharing a subject and its verb ("The M6 has a 12-core CPU" / "The M6 has
    a 12-core GPU"), an attribution ("404 Media reported that") or a list's
    frame is how true sentences about one subject read. Baseline 5 deleted
    seven true sentences for it when repair kept the opening, so that case is
    advisory (`shared_opening`): style, never a reason to delete a fact.
    Whole sentences said again are duplicate and near_duplicate's job.
    """
    shared = _shared_prefix(wa, wb)
    if shared < OPENING_WORDS:
        return None
    opening = " ".join(wb[:shared])
    where = f"opens with the same {shared} words as sentence"
    named = _names_or_figures(a.text, shared) or _names_or_figures(b.text, shared)
    if a.type == b.type == "transition":
        return Defect("repeated_opening", True,
                      f"{where} {a.idx}, a transition said twice: {opening!r}", b.idx)
    if b.type in TURN_TYPES and not named:
        return Defect("repeated_opening", True,
                      f"{where} {a.idx}, a turn said twice: {opening!r}", b.idx)
    if a.type in TURN_TYPES and not named:
        return Defect("repeated_opening", True,
                      f"{where} {b.idx}, a turn said twice: {opening!r}", a.idx)
    if set(wb[shared:]) <= set(wa):
        return Defect("repeated_opening", True,
                      f"{where} {a.idx}, the same sentence restarted, adding no "
                      f"word of its own: {opening!r}", b.idx)
    return Defect("shared_opening", False,
                  f"{where} {a.idx}: {opening!r}; a shared subject or attribution "
                  f"(style only)", b.idx)


def story_problems(sentences: list[Sentence], *,
                   episode_end: bool = False) -> list[Defect]:
    """Defects across one story's sentences (deleted ones excluded).

    Blank sentences are COUNTED before anything filters them out. Each
    sentence's own prose defects are included, tagged with its idx. A
    sign-off is allowed only as the very last sentence, and only when
    `episode_end` says this story closes the episode.
    """
    live = [s for s in sentences if not s.deleted]
    out: list[Defect] = []
    blanks = [s.idx for s in live if not (s.text or "").strip()]
    if blanks:
        out.append(Defect("blank_sentences", True,
                          f"{len(blanks)} of {len(live)} sentences are blank "
                          f"(idx {blanks}); an empty sentence is a missing one"))
    texts = [s for s in live if (s.text or "").strip()]
    for s in texts:
        for d in sentence_problems(s.text):
            out.append(Defect(d.check, d.blocking, d.detail, s.idx))

    seen: dict[str, int] = {}
    keyed = []
    for s in texts:
        words = _words(s.text)
        key = " ".join(words)
        if not key:
            continue
        keyed.append((s, words))
        if key in seen:
            out.append(Defect("duplicate", True,
                              f"repeats sentence {seen[key]} word for word: "
                              f"{s.text.strip()[:80]!r}", s.idx))
        else:
            seen[key] = s.idx
    for i, (a, wa) in enumerate(keyed):
        for b, wb in keyed[i + 1:]:
            if wa == wb or min(len(wa), len(wb)) < NEAR_DUPLICATE_MIN_WORDS:
                continue
            ratio = difflib.SequenceMatcher(None, wa, wb).ratio()
            if ratio >= NEAR_DUPLICATE_RATIO:
                out.append(Defect("near_duplicate", True,
                                  f"nearly repeats sentence {a.idx} "
                                  f"({ratio:.0%} the same words)", b.idx))
    # Each sentence is judged against EVERY earlier one with its opening, not
    # only the first: two turns repeating each other must not escape because
    # a fact held the opening before them. Blocking results all count (one
    # per sentence); an advisory is kept only when nothing blocked.
    openings: dict[str, list[tuple[Sentence, list[str]]]] = {}
    flagged: set[tuple[str, int | None]] = set()
    for s, words in keyed:
        if len(words) < OPENING_WORDS:
            continue
        earlier = openings.setdefault(" ".join(words[:OPENING_WORDS]), [])
        found = [d for a, wa in earlier if wa != words  # exact repeats reported above
                 for d in [opening_defect(a, wa, s, words)] if d is not None]
        earlier.append((s, words))
        found = [d for d in found if d.blocking] or found[:1]
        for d in found:
            if (d.check, d.idx) not in flagged:
                flagged.add((d.check, d.idx))
                out.append(d)
    allowed = texts[-1].idx if (episode_end and texts) else None
    where = "before the end of the episode" if episode_end else "inside a story"
    for s in texts:
        if s.idx == allowed:
            continue
        if is_signoff(s.text):
            out.append(Defect("signoff", True,
                              f"a sign-off {where}: {s.text.strip()!r}", s.idx))
            continue
        clause = signoff_clause(s.text)
        if clause:
            out.append(Defect("signoff", True,
                              f"a sign-off clause {where}: {clause!r}; end the "
                              f"sentence where its fact ends", s.idx))
    return out


if __name__ == "__main__":
    assert [d.check for d in sentence_problems(".")] == ["punctuation_only"]
    assert any(d.check == "first_person_plural" for d in
               sentence_problems("Today we look at three chips."))
    assert not sentence_problems('Huang said "we will ship it" in March.')
    kimmel = "Kimmel said the lobbying is 'to protect us from them, basically.'"
    said = 'Or, in other words, “to protect us from them, basically”, said Kimmel.'
    assert not sentence_problems(kimmel, source_text=said)
    assert any(d.check == "first_person_plural" for d in sentence_problems(kimmel))
    assert any(d.check == "first_person_plural" for d in sentence_problems(
        "The companies' plan, as we know, is 'ambitious'.", source_text="an ambitious plan"))
    trump = "He said 'ripping us off so badly' and 'raping our country.'"
    assert not sentence_problems(trump, source_text="They're ripping us off so badly. "
                                 "They're raping our country.")
    assert any(d.check == "first_person_plural" for d in sentence_problems(
        "He said 'ripping us off so badly' and 'taking advantage of the country.'",
        source_text="They're ripping us off so badly. They're raping our country."))
    assert not sentence_problems("Prices in the US fell 5%.")
    assert any(d.check == "first_person_singular" for d in
               sentence_problems("I think this matters."))
    assert not sentence_problems("World War I reshaped the map.")
    assert any(d.check == "prompt_echo" for d in
               sentence_problems("It was rejected for this, and only this."))
    assert not sentence_problems("The API returns JSON.",
                                 source_text="The new API returns JSON objects.")
    assert is_signoff("Thanks for listening, and see you tomorrow.")
    assert not is_signoff("Take care to update your router today.")
    run56 = [Sentence(0, "Apple shipped the M5 in October.", "fact", ["f1"])] + [
        Sentence(i, t, "transition") for i, t in enumerate(
            ["Thanks for listening.", "Goodbye.", "See you next time.",
             "Take care.", "Signing off."], start=1)]
    assert sum(d.check == "signoff" for d in story_problems(run56)) == 5
    assert sum(d.check == "signoff" for d in story_problems(run56, episode_end=True)) == 4
    specs = [Sentence(0, "The M6 has a 12-core CPU.", "fact", ["f1"]),
             Sentence(1, "The M6 has a 12-core GPU.", "fact", ["f2"])]
    assert [(d.check, d.blocking) for d in story_problems(specs)] == [("shared_opening", False)]
    turns = [Sentence(0, "Unrelated, and worth a few minutes.", "transition"),
             Sentence(1, "Unrelated, and worth a few minutes: a cheaper chip.", "transition")]
    assert [(d.check, d.blocking) for d in story_problems(turns)] == [("repeated_opening", True)]
    lead_in = [Sentence(0, "Then, to the other half of the deal.", "transition"),
               Sentence(1, "Then, to the other half of the deal, Apple sold 4 million units.",
                        "fact", ["f1"])]
    assert [(d.check, d.idx) for d in story_problems(lead_in)] == [("repeated_opening", 0)]
    print("prose OK")
