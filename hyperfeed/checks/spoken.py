"""How a spoken story credits its sources, and what in a line only makes
sense on the day the article was written. Pure. Nothing here rewrites a line:
four reviews of code that did (credits taken out, times taken out or dated)
each found it turning true lines into false ones.

The story frame. Baseline 7 regressed on one dimension only: listenability
fell from 2.67 to 2.42, with 56 overcredited findings in 29 of 55 stories
(asana-update s2: all ten spoken lines open with OpenAI says). The gates
pushed for a credit on every line, because nothing said once that the whole
story was one party's account. Now such a story has a FRAME, one fixed sentence
spoken right after its first line (story_frame), and the writer is told that
the lines after it in that party's voice need no credit of their own, except an
allegation, and the party's first claim after anyone else has spoken
(returns_to_party). A line that changes speaker names the new one. A credit the
writer repeats all the same stays. Baseline 9 spoke the frame BEFORE the first
line, and blind editors failed 31 of 40 such openings as a disclaimer in front
of the news. The first line is now heard without it, so it says what the party
did or carries its own credit (stages.write.spoken_credit_problems).

The frame says only what the packet makes sure of, and no model writes it. A
source it is not sure about takes none.
The party is always an OWNER of the article's voice (the byline names it), so
checking a later line with the frame in force cannot clear a credit check the line
would fail on its own: the owner's credit is accepted by every credit check,
and a line with a credit of its own is checked as written.

Deictic time: "tomorrow", "this week", "the week before last" are true on the
day the article ran and wrong on the day the episode plays (baseline 7: BBC
business "a hike tomorrow", Oakland "the week before last" in every sample).
The writer is told to use the facts' dates; what is left is recorded.

Unintroduced surnames: a credit by surname alone ("Hart thinks", ", Zhao
said") with no earlier line giving the full name leaves the listener asking
who that is (baseline 6 counted about 18 orphaned references; baseline 7's
pair notes name Hart, Brunk, Masad, Zhao, Barden-Hair, Szydlowski).

A dropped name: a line that keeps the words around a name and loses the name
("installed and in use at a facility in."), read against the cited fact or
the line before a repair (dropped_name).

Missing response: a story that airs an allegation while the facts carry the
accused party's response, and speaks no response (baseline 7: ProPublica s2
aired Kao's pay-to-play allegation with no denial, and lost its pair on it).
A slot-use check, like a beat claiming a slot the report filled: it asks
whether a fact the extractor marked was used, never whether the story is
good.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from hyperfeed.checks import names as names_mod
from hyperfeed.records import Fact, Source, fact_voice

# ------------------------------------------------------------------ frame

FRAMED_GENRES = ("vendor_post", "customer_story", "press_release", "opinion")

_CREDIT_VERBS = (r"(?:says|said|say|told|tells|reports|reported|writes|wrote|argues|argued"
                 r"|notes|noted|adds|added|explains|explained|claims|claimed|states|stated"
                 r"|believes|believed|thinks|thought|estimates|estimated|expects|expected"
                 r"|warns|warned|predicts|predicted|hopes|hoped|insists|insisted|admits"
                 r"|admitted|recalls|recalled|describes|described|announced|announces"
                 r"|acknowledged|acknowledges|countered|counters|replied|replies|responded"
                 r"|responds|suggested|suggests|recounted|recounts|reckons|reckoned|projects"
                 r"|projected|accused|accuses|urged|urges|cautioned|cautions|pointed\s+(?:to|out)"
                 r"|points\s+(?:to|out)|alleged|alleges|denied|denies|confirmed|confirms"
                 r"|testified|testifies)")
_CREDIT_RE = re.compile(rf"\b{_CREDIT_VERBS}\b|\baccording\s+to\b|\bper\s+[A-Z]", re.I)
_REFERRING_RE = re.compile(
    rf"\b(?:the\s+(?:company|firm|startup|lab|team|researchers|authors|paper|post|maker"
    rf"|publisher|column|columnist|author|release)|it|they|he|she)\s+(?:also\s+)?{_CREDIT_VERBS}\b",
    re.I)


_SENTENCE_END_RE = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]]*$")


def ends_as_sentence(text: str) -> bool:
    """Does the line end on a terminal mark, closing quotes aside? A model that
    writes a straight quotation mark inside a JSON string closes the string,
    and the line ends there: "will now focus on the implications of"."""
    return bool(_SENTENCE_END_RE.search((text or "").strip()))


def column_outlet_party(outlet: str) -> str:
    """Who an unsigned column's claims are credited to, written as the
    extractor writes it (stages.extract)."""
    bare = re.sub(r"^the\s+", "", (outlet or "").strip(), flags=re.I)
    return f"the {bare} opinion column" if bare else ""


def _stop(sentence: str) -> str:
    return sentence.rstrip(".") + "."     # "Acme Inc." brings its own


# Sites that carry other people's posts. When the packet names no publisher but
# the site, whose account the post is cannot be known, so nothing is said.
_POST_HOSTS = frozenset("""hugging face|huggingface|huggingface.co|medium|substack|github|gitlab
|linkedin|youtube|reddit|arxiv|arxiv.org|wordpress|blogger|tumblr|dev.to|hacker news|x|twitter
|facebook|google groups""".replace("\n", "").split("|"))


def story_frame(source: Source | None) -> tuple[str, str]:
    """(frame, party): the fixed sentence spoken right after a story's first
    line, worded to follow it, and the party whose claims it credits.
    ("", "") for a source that takes none.

    Each sentence says only what the packet makes sure of:
    - a vendor's post and a customer story get the same words, because the
      customer is read from a title and can be the vendor's own product, and
      none when the publisher named is only a site that hosts posts;
    - a release gets one only when a line of the page is its notice
      (Source.origin, text.genre), never the site that carries it;
    - a column gets one only when its URL labels it (Source.column),
      and the sentence names the outlet and never an author. When the page
      names an author the claims are theirs, so the frame credits no one and
      the lines name them; otherwise they are the column's."""
    if source is None or source.genre not in FRAMED_GENRES:
        return "", ""
    outlet, origin = (source.outlet or "").strip(), (source.origin or "").strip()
    if source.genre == "press_release":
        return (_stop(f"That is from a press release issued by {origin}"), origin) if origin else ("", "")
    if not outlet:
        return "", ""
    if source.genre == "opinion":
        if not source.column:
            return "", ""
        return (_stop(f"That is from an opinion column published by {outlet}"),
                "" if (source.author or "").strip() else column_outlet_party(outlet))
    if outlet.lower() in _POST_HOSTS:
        return "", ""
    return f"That is {outlet}'s own account, from a post it published.", outlet


def frame_note(party: str) -> str:
    return f"It credits {party}." if party else "It credits no one with the claims."


def source_line(source: Source | None) -> str:
    """The writer's Source line: who published the piece, and the sentence
    the listener hears after the first line, if any."""
    if source is None:
        return ""
    line = f"Source: published by {(source.outlet or '').strip() or 'an unnamed publisher'}."
    frame, party = story_frame(source)
    if not frame:
        return line + " No source sentence is spoken."
    line += f" This source sentence is spoken right after your first sentence: {frame} "
    return line + frame_note(party)


def _party_named(text: str, party: str) -> bool:
    """Does `text` write the party (a name in it, its surname, an acronym the
    party carries), not inside a longer name?"""
    from hyperfeed.checks import facts as fact_checks   # at call time, as write does
    folded = names_mod.fold(text or "")
    bare = re.sub(r"^the\s+", "", party or "", flags=re.I)
    if bare != party and bare and re.search(rf"(?<![\w-]){re.escape(names_mod.fold(bare))}"
                                            rf"(?![\w-])", folded, re.I):
        return True
    return any(not re.match(r"\s+[A-Z][\w.-]*", folded[end:])
               for _, end in fact_checks._party_mentions(party, folded))


_TITLE_RE = re.compile(r"^(?:(?:mr|mrs|ms|dr|sen|rep|gov|prof|sir|dame|lord|lady|judge|justice"
                       r"|president|senator|governor|mayor|professor|minister|representative)"
                       r"\.?\s+)+", re.I)


def _other_person(a: str, b: str) -> bool:
    """Two full names with one surname and first names that cannot be the same
    person's ("John Smith" and "Jane Smith", "Melania Trump" and "Donald
    Trump"). An initial or a short form ("B. Schatz", "Dan" for Daniel) can."""
    def toks(x: str) -> list[str]:
        x = re.sub(r"\s*\([^)]*\)", "", names_mod.fold(x or "")).strip()
        return _TITLE_RE.sub("", x).split()
    x, y = toks(a), toks(b)
    if len(x) < 2 or len(y) < 2 or not (x[0][:1].isupper() and y[0][:1].isupper()):
        return False
    if x[-1].lower() != y[-1].lower():
        return False
    joined = (" ".join(x).lower(), " ".join(y).lower())
    if joined[0].endswith(" " + joined[1]) or joined[1].endswith(" " + joined[0]):
        return False
    f, g = x[0].rstrip(".").lower(), y[0].rstrip(".").lower()
    return not (f.startswith(g) or g.startswith(f))


def same_party(a: str, b: str) -> bool:
    """The same credited party, written another way ("Liquid AI" and "Liquid
    AI's team" no; "OpenAI" and "OpenAI"; "Leander Schaerlaeckens" and
    "Schaerlaeckens"). A shared surname is not enough between two full
    names: "John Smith", quoted in Jane Smith's column, is not her."""
    if not (a or "").strip() or not (b or "").strip() or _other_person(a, b):
        return False
    return _party_named(a, b) or _party_named(b, a)


def compose(frame: str, line: str) -> str:
    """The first line as spoken: the line, then the frame."""
    return f"{(line or '').strip()} {(frame or '').strip()}".strip()


def decompose(frame: str, text: str) -> str | None:
    """compose undone: the line without the frame ("" when it is the frame
    alone), or None when `text` does not carry it. verify re-checks a stored,
    composed story, runs up to baseline 9 stored the frame in front of the
    line, and a model shown the frame may write it out, with a curly
    apostrophe or without."""
    frame, text = (frame or "").strip(), (text or "").strip()
    if not frame:
        return None
    m = re.search("^" + _loose(frame) + r"(?:\s+|$)|\s" + _loose(frame) + "$", text, re.I)
    return (text[:m.start()] + text[m.end():]).strip() if m else None


def _loose(frame: str) -> str:
    return re.sub("['\u2019]", "['\u2019]", re.escape(frame))


_WEEKDAYS = r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
_AUX_RE = re.compile(r"\b(?:is|are|was|were|has|have|had|will|would|could|can|cannot|may|might"
                     r"|should|must|did|does|do|isn't|aren't|wasn't|weren't|hasn't|haven't"
                     r"|won't|can't|doesn't|don't|didn't)\b")
_PAST_RE = re.compile(r"\b(?:[a-z]{2,}ed|ran|made|took|gave|got|built|found|grew|fell|rose|went"
                      r"|came|saw|led|held|kept|won|lost|wrote|began|became|brought|bought|sold"
                      r"|left|met|paid|sent|spent|told|used|beat|broke|chose|drew|drove|showed"
                      r"|shrank|spoke|stood|thought|cut|cost|hit|put|set)\b")

# ------------------------------------------------------- a pronoun subject

# Discourse openers skipped before looking for the subject.
OPENERS = r"(?:(?:but|and|so|yet|still|now|then|also|however|meanwhile|instead|even so|for now)\s*,?\s+)*"
PRONOUNS = (r"(?:it|it's|its|this|that|that's|these|those|they|they're|their|"
            r"he|he's|his|she|she's|her|them|such|the latter|the former|both|neither)")
# An optional fronted phrase ending in a comma ("In March, it ships."): the
# subject comes after it.
_FRONTED = r"(?:[^,;:.!?]{1,80},\s*)?"
_PRONOUN_SUBJECT_RE = re.compile(rf"^\W*{_FRONTED}{OPENERS}{PRONOUNS}\b", re.IGNORECASE)


def has_pronoun_subject(text: str) -> bool:
    """Does the sentence's subject (after a discourse marker or a fronted
    phrase) open on a pronoun or demonstrative? Deliberately broad: a false
    positive puts an added response one line later (stages.write).
    stages.verify narrows it before it deletes anything."""
    return bool(_PRONOUN_SUBJECT_RE.match(text.replace("\u2019", "'")))


# ------------------------------------------------------------ who is speaking

# Verbs that put a claim in someone's mouth. Narrower than _CREDIT_VERBS:
# "Replit added a mode" and "Apple confirmed the date" are things done.
_VOICE_VERBS = (r"(?:says?|said|told|tells|writes|wrote|argues|argued|claims|claimed|believes"
                r"|believed|thinks|thought|notes|noted|explains|explained|insists|insisted"
                r"|warns|warned|estimates|estimated|expects|expected|predicts|predicted|hopes"
                r"|hoped|alleges|alleged|recalls|recalled|describes|described|calls|called)")
_VOICE_NAME = r"[A-Z][\w&.'\u2019-]*(?:\s+[A-Z][\w&.'\u2019-]*){0,3}"
_NAMED_VOICE_RE = re.compile(
    rf"(?P<a>{_VOICE_NAME})(?:,[^,.;]{{1,80}},)?\s+(?:also\s+|now\s+|later\s+)?{_VOICE_VERBS}\b"
    rf"|[,\"\u201d]\s*(?:says|said)\s+(?P<b>{_VOICE_NAME})"
    rf"|\b[Aa]ccording\s+to\s+(?P<c>{_VOICE_NAME})")


_NO_NAME = frozenset("he she it they we i you who this that these those one".split())
# Someone speaks without a name: "Some teachers say ...", "Critics of the app
# say ...", "..., one parent said", "according to former staff". The subject
# is whatever stands before the verb at the start of the line, after a fronted
# phrase, or after the clause it closes.
_UNNAMED_VOICE_RE = re.compile(
    r"(?:^|,\s+|[\"\u201d]\s*)(?P<who>(?:[A-Za-z][\w'\u2019-]*\s+){1,8}?)(?:(?:also|now|later|still)\s+)?"
    r"(?P<verb>says?|said|argues?|argued|claim(?:ed)?|warns?|warned|believes?|believed|thinks?(?!\s+tank)"
    r"|fear(?:ed)?|contends?|contended|complains?|complained|alleges?|alleged|insists?|insisted"
    r"|object(?:ed)?|counter(?:ed)?|disagrees?|disagreed|worry)\b"
    r"|(?:\b[Aa]ccording\s+to|[,\"\u201d]\s*(?:says|said))\s+(?P<whom>[a-z][\w'\u2019-]*(?:\s+[a-z][\w'\u2019-]*){0,4})")
# Verbs that are nouns as often ("the claim", "a fear"): only after people.
_ALSO_NOUNS = frozenset("claim fear object counter worry".split())
_PLURAL_RE = re.compile(r"(?:[a-z]{2,}(?<!['\u2019])s|people|staff|police|men|women|children)$", re.I)
# Not a subject: it holds a verb or opens a clause, or it is only a determiner.
_NOT_SUBJECT_RE = re.compile(r"\b(?:that|which|what|how|why|when|where|whether|if|because|to|not)\b"
                             r"|\b(?:the|an?|this|its|their|our|no|any|every|and|but|or|then|so)$", re.I)
# The party, or its own people or document, spoken of without its name: the
# whole subject ("The company says"), or the end of one ("a move the company
# says is final"), but not "critics of the company".
_PARTY_NOUN = (
    r"(?:(?:the|this|its|their|our)\s+(?:(?!other|rival|second|same)[\w-]+\s+)?(?:company|firm|startup"
    r"|lab|maker|publisher|museum|university|institute|organi[sz]ation|team|researchers|authors"
    r"|engineers|spokes\w+|post|blog|release|statement|announcement|report|paper|study|account"
    r"|article|page|column|spec|guide|policy|website)(?=$|\s+(?:in|on|at|for|from|and)\b)"
    r"|(?:it|they|we|i|you|these|those|who)\b)")
_PARTY_NOUN_RE = re.compile(
    rf"^{_PARTY_NOUN}|(?:^|\s)(?!(?:of|at|for|from|in|to|with|by|against|about)\b)[\w'\u2019-]+\s+{_PARTY_NOUN}$",
    re.I)


def _voices(text: str) -> list[str]:
    """The names `text` credits with what the line says: at its start, after
    one fronted phrase, or at its end. A view inside the line ("which
    projects Asana believes are practical") changes no speaker."""
    found = [next(g for g in m.groups() if g) for m in _NAMED_VOICE_RE.finditer(text or "")
             if not m.group("a") or re.match(r"(?:[^,]{0,90},\s+)?$", text[:m.start()])]
    return [n for n in found if n.split()[-1].lower() not in _NO_NAME]


def _unnamed_voice(text: str, party: str) -> bool:
    """Does `text` have someone speak who is given no name and is not the
    party? It only ever asks for the party's name in a later line, so a
    doubtful case costs one credit too many."""
    for m in _UNNAMED_VOICE_RE.finditer(text or ""):
        who = (m.group("who") or m.group("whom")).strip()
        if _AUX_RE.search(who) or m.group("who") and (
                _NOT_SUBJECT_RE.search(who)
                or m.group("verb") in _ALSO_NOUNS and not _PLURAL_RE.search(who)):
            continue
        if not _PARTY_NOUN_RE.search(who) and not _party_named(who, party):
            return True
    return False


def returns_to_party(sentences: Sequence[tuple[str, str, Sequence[str]]],
                     facts: dict[str, Fact], party: str) -> set[int]:
    """Spoken lines (text, type, fact ids) that carry a claim of the frame's
    party while the last voice the listener heard was someone else's, named
    or not ("Some teachers say", "Critics say"): the source speaks again, so
    the line names it. Only ever a request to the writer or an advisory. "Huang said the
    chips are productive" then "The arrangement is not a done deal" gives the
    columnist's criticism to Huang (baseline 7, nvidias-goldman). Plain facts
    in between, which credit no one, do not hand the voice back; a line of
    the party's own does, credited or not, so one return is asked for once."""
    out: set[int] = set()
    if not party:
        return out
    other = False
    for i, (text, kind, ids) in enumerate(sentences):
        if kind != "fact":
            continue
        cited = [facts[x] for x in ids if x in facts]
        credited = [credited_party(f) for f in cited if credited_party(f)]
        ours = [p for p in credited if same_party(p, party)]
        theirs = [p for p in credited if not same_party(p, party)]
        spoke = any(not same_party(n, party) for n in _voices(text)) or _unnamed_voice(text, party)
        if other and ours and not theirs and not spoke:
            out.add(i)
        if spoke or (theirs and (own_credit(text) or any(_party_named(text, p) for p in theirs))):
            other = True
        elif ours:
            other = False
    return out


# A line that says so reports the charge as a charge.
_REPORTS_CHARGE_RE = re.compile(
    r"\b(?:alleg|accus|purported|charge[sd]\b|indict|su(?:e|es|ed|ing)\b|lawsuit|plea\b|plead|pled\b"
    r"|convict|arraign|prosecut|acquit|sentenced\b|arrest)", re.I)
_COMMON_WORDS = frozenset("about after also been being could from have into more most only over said "
                          "says some such than that their them then there they this told were what when "
                          "where which while will with would".split())


def _content_stems(text: str) -> set[str]:
    """The first five letters of each lower-case word: what a text says,
    beside whom it names."""
    return {w[:5] for w in re.findall(r"(?<![\w-])[a-z]{4,}", text or "") if w not in _COMMON_WORDS}


def allegation_uncredited(text: str, facts: Sequence[Fact]) -> str | None:
    """Whose allegation `text` states as fact: every cited fact is an
    allegation someone makes, the line says some of it, and it names none of
    them, credits no one and does not report it as a charge (alleged,
    charged, sued). None otherwise. A line that shares no word with the
    allegation beside its names ("Schatz is now a Hawaii senator.") makes no
    charge."""
    if not facts or any(f.role != "allegation" or not credited_party(f) for f in facts):
        return None
    if own_credit(text) or _voices(text) or _REPORTS_CHARGE_RE.search(text or "") \
            or any(_party_named(text, credited_party(f)) for f in facts) \
            or not _content_stems(text) & _content_stems(" ".join(f.text for f in facts)):
        return None
    return credited_party(facts[0])


def own_credit(text: str) -> bool:
    """Does the line credit someone itself (a crediting verb, "according to",
    a referring credit)?"""
    return bool(_CREDIT_RE.search(text or "") or _REFERRING_RE.search(text or ""))


def framed_claim(party: str, text: str) -> str:
    """The line as the credit checks read it under the frame: the frame's
    credit as a sentence of its own, then the line untouched ("OpenAI says
    so. <line>"). Prepended in one sentence ("OpenAI says <line>") the
    checks would read a name right after says as the reported clause's
    subject, not its speaker, and a swapped speaker could pass."""
    p = party[:1].upper() + party[1:]
    return f"{p} says so. {(text or '').strip()}"


# ----------------------------------------------------------- deictic time

# Day- and week-scale times relative to the day the article ran. Year- and
# month-scale ones ("last year") stay true for weeks and are left alone, and
# so is a time relative to another event ("days earlier").
_DEICTIC_RE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|this\s+(?:morning|afternoon|evening|weekend)"
    r"|the\s+(?:week|day)\s+(?:before|after)\s+(?:last|next)|the\s+day\s+after\s+tomorrow"
    r"|(?:earlier|later)\s+this\s+week|(?:this|last|next|past)\s+week(?:end)?|last\s+night"
    r")(?:['\u2019]s)?\b", re.I)


def deictic_times(text: str) -> list[str]:
    """The times relative to the article's day that a spoken line says,
    quotations included (the listener hears them all the same). Not a day
    word in a name ("USA Today", "This Week in Startups", the song
    "Yesterday"), nor a period the line itself places ("the last week of
    August", "the next week"). Recorded, and nothing else: whether "last
    week" counts from the article's day or from a habit or an event the line
    gives is a reading, and a line without its time can be false ("The museum
    offers free entry this weekend")."""
    t = text or ""
    out: list[str] = []
    for m in _DEICTIC_RE.finditer(t):
        said, before, after = m.group(0), t[:m.start()], t[m.end():]
        low = said.lower().replace("\u2019", "'")
        opens = bool(re.search(r"(?:^|[.!?:;\u2014\u2013]\s*|[\"\u201c\u2018(]\s*)$", before))
        if said[:1].isupper() and (not opens or any(w[:1].isupper() for w in said.split()[1:])):
            continue        # inside a name, or a title in title case
        if said[:1].isupper() and re.search(r"[\"\u201c\u2018(]\s*$", before) \
                and re.match(r"[\"\u201d\u2019)]", after):
            continue        # a quoted title: the song "Yesterday"
        if re.match(r"(?:last|next|past)\s+(?:week|night)", low) and (
                re.match(r"\s+of\b", after) or not low.startswith("past") and re.search(
                    r"\bthe\s+$|['\u2019]s\s+$", before, re.I)):
            continue        # "the last week of August", "the tour's last night"
        out.append(low)
    return list(dict.fromkeys(out))


# ------------------------------------------------------ unintroduced surname

_SURNAME_CREDIT_RE = re.compile(
    rf"(?<![\w’'-])(?P<a>[A-Z][a-z’'-]+(?:-[A-Z][a-z’'-]+)?)(?:,[^,.;]{{1,60}},)?\s+(?:also\s+|later\s+"
    rf"|then\s+|now\s+|previously\s+)?{_CREDIT_VERBS}\b"
    rf"|[,“\"]\s*{_CREDIT_VERBS}\s+(?P<b>[A-Z][a-z’'-]+(?:-[A-Z][a-z’'-]+)?)(?![\w’'-]|\s+[A-Z])"
    rf"|\baccording\s+to\s+(?P<c>[A-Z][a-z’'-]+(?:-[A-Z][a-z’'-]+)?)(?![\w’'-]|\s+[A-Z])")


def _people(facts: Sequence[Fact]) -> list[str]:
    """Full names of people the facts credit or describe: two or three
    capitalised tokens."""
    out = []
    for f in facts:
        for n in [f.speaker or "", f.attribution or "", *(p.name for p in f.people)]:
            n = re.sub(r"\s*\([^)]*\)", "", n).strip()
            toks = n.split()
            if 2 <= len(toks) <= 3 and all(re.match(r"[A-Z][\w’'.-]*$", t) for t in toks):
                out.append(n)
    return list(dict.fromkeys(out))


def unintroduced_surnames(lines: Sequence[str], facts: Sequence[Fact],
                          extra_names: Sequence[str] = ()) -> dict[int, str]:
    """Line index -> why, for a credit by a surname alone ("Hart thinks", ",
    Zhao said", "according to Kao") where no earlier line, and nothing
    earlier in the same line, gives that person's full name. Only surnames of
    people the facts credit or describe (or `extra_names`, full names the
    source binds to speech) are read: a one-word organisation is not a
    surname."""
    full = list(dict.fromkeys(_people(facts) + [n for n in extra_names
                                               if 2 <= len(n.split()) <= 3]))
    by_surname: dict[str, list[str]] = {}
    for n in full:
        by_surname.setdefault(n.split()[-1], []).append(n)
    out: dict[int, str] = {}
    for i, line in enumerate(lines):
        for m in _SURNAME_CREDIT_RE.finditer(line or ""):
            key = "a" if m.group("a") else "b" if m.group("b") else "c"
            sur, at = m.group(key), m.start(key)
            whole = by_surname.get(sur)
            if not whole:
                continue
            before = line[:at]
            if re.search(r"[A-Z][\w’'.-]*\s+$", before):
                continue    # a first name or a title before it: not a surname alone
            said = " ".join([*lines[:i], before])
            if any(names_mod.mentions(said, n) or re.search(rf"\b{re.escape(n.split()[0])}\s+"
                                                             rf"(?:[A-Z][\w.]*\s+)?{re.escape(sur)}\b",
                                                             said) for n in whole):
                continue
            out[i] = (f"credits {sur} by surname alone, and no earlier sentence gives the full "
                      f"name ({whole[0]}): give the full name and role the facts give the "
                      f"first time")
            break
    return out


# -------------------------------------------------------- missing response

def _people_named(text: str) -> set[str]:
    """Last words of the names a text writes: who it is about."""
    return {n.split()[-1].lower() for n in names_mod.names_in(names_mod.fold(text or ""))}


def missing_response(spoken_fact_ids: Sequence[Sequence[str]], facts: Sequence[Fact]) -> list[str]:
    """The response facts a story leaves out while it airs an allegation:
    the offered facts carry an allegation and a response, a spoken line
    cites an allegation, and no spoken line cites a response. A denial from
    someone else does not stand for the accused's own: when no response the
    story speaks names anyone an aired allegation names, and an offered one
    does, that one is missing (ProPublica: Winer's denial spoken, Schatz's
    left out). [] otherwise."""
    ok = [f for f in facts if f.ok]
    cited = {fid for ids in spoken_fact_ids for fid in ids}
    aired = [f for f in ok if f.role == "allegation" and f.id in cited]
    responses = [f for f in ok if f.role == "response"]
    if not responses or not aired:
        return []
    spoken_ = [f for f in responses if f.id in cited]
    if not spoken_:
        return [f.id for f in responses]
    accused = set()
    for f in aired:
        accused |= _people_named(f.text) - _people_named(credited_party(f))
    if any(accused & _people_named(f.text) for f in spoken_):
        return []
    return [f.id for f in responses if f.id not in cited and accused & _people_named(f.text)]


# ------------------------------------------------------------ a dropped name

_STRANDED = r"(?:in|at|of|from|by|with|for|to|into|between|near|outside|across|inside)"
# A day, a month or a holiday is no name here: "agreed to Monday" without its
# Monday is whole ("The deal the two sides agreed to would raise pay").
_DATE_NAME = (rf"(?:(?:{_WEEKDAYS}|January|February|March|April|May|June|July|August|September"
              r"|October|November|December|Christmas|Thanksgiving|Easter|Halloween|Hanukkah"
              r"|Passover|Ramadan|Eid|Diwali|Juneteenth|Kwanzaa|Lent|New\s+Year|Yom\s+Kippur"
              r"|Rosh\s+Hashanah|Fourth\s+of\s+July|(?:Good|Black)\s+Friday|Cyber\s+Monday"
              r"|Ash\s+Wednesday|(?:[A-Z][\w.']*\s+){0,4}(?:Day|Eve))(?![\w-])"
              r"|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.)")
_HOLE_NAME = (rf"(?!(?:the\s+)?{_DATE_NAME})(?:the\s+)?[A-Z][\w.&'-]*"
              r"(?:\s+(?:of\s+|the\s+)?[A-Z][\w.&'-]*){0,4}")
_HOLE_END = r"\s*(?:[.,;:!?]|$)"
# A noun phrase inside a prepositional phrase, then a preposition with nothing
# after it ("at a facility in."). English strands a preposition after a verb or
# its object ("the town she grew up in", "the company he sold a stake in"),
# and hardly ever out of a phrase like this one.
_NESTED_HOLE_RE = re.compile(
    rf"\b(?P<ctx>{_STRANDED[:-1]}|on|under)\s+(?:a|an|the|its|their|his|her|one|two|three)\s+"
    rf"(?:[\w-]+\s+){{1,3}}?{_STRANDED})(?={_HOLE_END})")
_GAP_WORD_RE = re.compile(r"\b(?:who|whom|which|that|what|where|he|she|it|they|we|you|i)\b", re.I)
_FRONTED_THEN_VERB_RE = re.compile(
    r"^(?:After|Before|When|While|Since|Following|During|In|On|At|By|Once|As|Then|Later)\b"
    r"[^,]{0,80},\s+(?P<verb>[a-z]+)\s+(?P<next>(?:a|an|the|its|their|that|to|no)\s+[a-z][\w-]*)")


# "bound for were seized", "Officials in said the", "After that arrest,
# launched separate": a preposition or a fronted phrase, then a finite verb.
_GAP_RE = re.compile(
    rf"(?P<prep>\b{_STRANDED})\s+(?P<next>(?:is|are|was|were|has|have|had|will|would|said|says)"
    r"\s+[\w-]+)"
    r"|^(?P<front>(?:After|Before|Since|Following|During|In)\b[^,]{3,80},)\s+"
    r"(?P<verb>(?:launched|opened|arrested|seized|charged|banned|announced|approved|rejected"
    r"|agreed|began|said|sued|signed|voted|filed|sent|won|lost|took|gave)\s+[\w-]+)")
# A verb that can end a sentence on its particle ("the club stepped in").
_PARTICLE_RE = re.compile(
    r"\b(?:step|kick|phas|call|mov|vot|flow|fly|flew|bring|brought|send|sent|come|came|go|went|turn"
    r"|hand|lock|log|check|plug|broke|dig|dug|give|gave|weigh|chim|settl|pitch|sign|tak|took|carr"
    r"|let|join|tun|drop|pull|cav|set|trad|clos|lean|sworn|usher|factor|opt|barg|cash|fill|mail"
    r"|phon|writ|wrote|stay|stood|stand|liv|built)[a-z]*\s+(?:[a-z]+\s+)?"
    r"(?:in|by|across|near|inside|outside)$", re.I)


def _spaced(text: str) -> str:
    return r"\s+".join(map(re.escape, text.split()))


def dropped_name(text: str, references: Sequence[str]) -> tuple[str, int] | None:
    """A hole where a name was: (what is missing, which reference shows it).

    The sourcing trial's Supermicro story said "installed and in use at a
    facility in." over a fact reading "at a facility in Taiwan", and "After
    that arrest, launched a separate probe" over "Taiwan launched a separate
    probe": the model left the name out and kept the words around it. Each
    shape is read only against a `reference` (a cited fact, or the line as it
    was before a repair) that writes the same words WITH the name:
    - a preposition with nothing after it, where the reference goes on with a
      name: inside a nested phrase (_NESTED_HOLE_RE), or when everything the
      line says up to there is the reference's own opening, word for word;
    - a fronted phrase and then a verb with no subject, where the reference
      has a name as the subject of the same words;
    - words the reference has with a name between them and the line has side
      by side, where no sentence puts them so: a preposition (or a fronted
      phrase's comma) and then a finite verb ("Servers bound for were
      seized", "Officials in said");
    - the whole line, up to its final preposition, inside the reference,
      which goes on with a name ("The servers were later seized in." of
      "Investigators say the servers were later seized in Taiwan"), unless
      the verb may end on that word alone ("the club stepped in").
    A day, a month or a holiday is never the missing name (_DATE_NAME).
    A preposition English may leave at the end ("the town she grew up in") and
    a line that is only odd match no reference, and are not holes."""
    t = names_mod.fold(text or "").strip()
    refs = [names_mod.fold(r or "").strip() for r in references]
    for m in _NESTED_HOLE_RE.finditer(t):
        clause = re.split(r"[,;:]\s", t[:m.start()])[-1]
        if _GAP_WORD_RE.search(" ".join(clause.split()[1:][-5:])):
            continue
        ctx = r"\s+".join(map(re.escape, m.group("ctx").split()))
        for k, r in enumerate(refs):
            got = re.search(rf"\b{ctx}\s+({_HOLE_NAME})", r)
            if got and not re.search(rf"\b{ctx}{_HOLE_END}", r):
                return f"{got.group(1).rstrip('.')} after {m.group('ctx')!r}", k
    for m in re.finditer(rf"\b{_STRANDED}(?={_HOLE_END})", t):
        head = t[:m.end()]
        for k, r in enumerate(refs):
            if len(head.split()) >= 3 and r[:len(head)].lower() == head.lower() \
                    and not _PARTICLE_RE.search(head):
                got = re.match(rf"\s+({_HOLE_NAME})", r[len(head):])
                if got:
                    return f"{got.group(1).rstrip('.')} after {m.group(0)!r}", k
            if len(head.split()) >= 4 and len(head) == len(t.rstrip(" .!?")) \
                    and not _PARTICLE_RE.search(head):
                got = re.search(rf"(?<![\w-])(?i:{_spaced(head)})\s+({_HOLE_NAME})", r)
                if got:
                    return f"{got.group(1).rstrip('.')} after {m.group(0)!r}", k
    for m in _GAP_RE.finditer(t):
        front = m.group("front")
        # Everything the line says up to the gap, not its last words alone:
        # "The man the money was sent to was charged" is whole, whatever fact
        # says "was sent to Kao was charged".
        left = front or t[:m.end("prep")]
        nxt = m.group("verb") if front else m.group("next")
        if len(left.split()) < 2 or (front and re.search(r",\s", t[m.end():])) \
                or (not front and _GAP_WORD_RE.search(" ".join(t[:m.start()].split()[-6:]))):
            continue
        for k, r in enumerate(refs):
            got = re.search(rf"(?<![\w-])(?i:{_spaced(left)})\s+({_HOLE_NAME})\s+"
                            rf"{_spaced(nxt)}(?![\w-])", r)
            if got:
                where = f"before {nxt.split()[0]!r}" if front else f"after {m.group('prep')!r}"
                return f"{got.group(1)} {where}", k
    m = _FRONTED_THEN_VERB_RE.match(t)
    # "After the match, made the captain by the club, she scored": the
    # subject comes later, so nothing is missing.
    late = m and re.search(r",\s+(?:[A-Z]|(?:he|she|it|they|the|a|an)\b)", t[m.end():])
    verb = m.group("verb") if m and not late else ""
    if verb and (_PAST_RE.fullmatch(verb) or _AUX_RE.fullmatch(verb)):
        for k, r in enumerate(refs):
            got = re.search(rf"({_HOLE_NAME})\s+{verb}\s+{re.escape(m.group('next'))}\b", r)
            if got:
                return f"{got.group(1)} before {verb!r}", k
    return None


def name_hole_problem(text: str, facts: Sequence[Fact]) -> str | None:
    """dropped_name against the facts the line cites, as a reason to repair."""
    got = dropped_name(text, [f.text for f in facts])
    if not got:
        return None
    return (f"leaves a hole where a name was ({got[0]}, as the cited fact writes it): write the "
            f"name, or word the sentence so that it is whole without it")


def credited_party(f: Fact) -> str:
    """Whose claim a fact is, for crediting ("" when the article states it
    itself)."""
    if fact_voice(f) == "none":
        return ""
    return (f.attribution or f.speaker or "").strip()


if __name__ == "__main__":
    asana = Source("https://openai.com/index/asana", "Asana cleared 5 years of work with Codex",
                   "OpenAI", "", "", genre="customer_story")
    frame, party = story_frame(asana)
    assert (frame, party) == ("That is OpenAI's own account, from a post it published.", "OpenAI")
    assert story_frame(Source("u", "t", "BBC", "", "", genre="opinion", author="Jane Doe")) == ("", "")
    assert story_frame(Source("u", "t", "BBC", "", "", genre="opinion", author="Jane Doe",
                              column="labelled")) \
        == ("That is from an opinion column published by BBC.", "")
    assert story_frame(Source("u", "t", "BBC", "", "", genre="news")) == ("", "")
    said = compose(frame, "The team removed Enzyme in two weeks.")
    assert decompose(frame, said) == "The team removed Enzyme in two weeks."
    assert decompose(frame, "Asana removed Enzyme.") is None
    assert not same_party("John Smith", "Jane Smith") and same_party("Smith", "Jane Smith")
    for line in ("Some teachers say the app leaks.", "Critics say it leaks.",
                 "The app leaks, one parent said.", "It leaks, according to former staff."):
        assert _unnamed_voice(line, "OpenAI"), line
    for line in ("The company says the app is safe.", "OpenAI says the app is safe.",
                 "The app is free, according to the company.", "The claim is false."):
        assert not _unnamed_voice(line, "OpenAI"), line
    assert deictic_times("Rates rise tomorrow, she said.") == ["tomorrow"]
    assert deictic_times("He told USA Today about it.") == []
    assert deictic_times("The deal closed in the last week of August.") == []
    assert deictic_times("The club folded the week before last.") == ["the week before last"]
    assert dropped_name("It was installed at a facility in.", ["It was in use at a facility in Taiwan."])
    assert dropped_name("This is the town she grew up in.", ["She grew up in Ohio."]) is None
    assert dropped_name("Donations poured in.", ["Donations poured in Monday."]) is None
    f = Fact("f1", "Robert Hart thinks the paperwork runs to pages.", "claim", [1],
             voice="speech", attribution="Robert Hart")
    assert list(unintroduced_surnames(["Hart thinks the paperwork runs to pages."], [f])) == [0]
    assert unintroduced_surnames(["Robert Hart, an AI reporter, says it is big.",
                                  "Hart thinks the paperwork runs to pages."], [f]) == {}
    a = Fact("f1", "Kao alleged it.", "claim", [1], role="allegation")
    r = Fact("f2", "Winer denied it.", "claim", [2], role="response")
    assert missing_response([["f1"]], [a, r]) == ["f2"]
    assert missing_response([["f1"], ["f2"]], [a, r]) == []
    print("spoken OK")
