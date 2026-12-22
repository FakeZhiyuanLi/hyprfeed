"""Checks on how a spoken story credits its sources, and on lines that only
make sense on the day the article was written. Pure.

The story frame. Baseline 7 regressed on one dimension only: listenability
fell from 2.67 to 2.42, with 56 overcredited findings in 29 of 55 stories
(asana-update s2: all ten spoken lines open with OpenAI says; chatgpt-work
s1: ten of twelve end with according to OpenAI). The gates pushed for a
credit on every line, because nothing said once that the whole story was one
party's account. Now a story whose source is one party's own account (a
vendor's post, a customer story, a press release, an opinion column) opens
with a SOURCE FRAME: a lead-in naming that party and the kind of piece,
spoken once, before the first sentence ("source_frame" in the writer's
reply). Lines under the frame carry no credit of their own; a line that
changes speaker names the new one.

The frame is checked against the packet, never taken on trust:
- the party comes from the source's genre and byline (frame_party): the
  publisher of a vendor post or customer story, the issuer of a release, a
  column's author. A news story or an interview has no frame.
- the frame names that party, says what kind of piece it is (a word of the
  genre's own), carries no figure, names no one the story's facts or title do
  not, and ends where the first sentence can follow it (a crediting verb or a
  comma).
The party is always an OWNER of the article's voice (the byline names it), so
checking a line with the frame prepended cannot clear a credit check the line
would fail on its own: the owner's credit is accepted by every credit check,
and a line with a credit of its own is checked as written.

Deictic time: "tomorrow", "this week", "the week before last" are true on the
day the article ran and wrong on the day the episode plays (baseline 7: BBC
business "a hike tomorrow", Oakland "the week before last" in every sample).

Unintroduced surnames: a credit by surname alone ("Hart thinks", ", Zhao
said") with no earlier line giving the full name leaves the listener asking
who that is (baseline 6 counted about 18 orphaned references; baseline 7's
pair notes name Hart, Brunk, Masad, Zhao, Barden-Hair, Szydlowski).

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
from hyperfeed.checks import numbers
from hyperfeed.records import Fact, Source, fact_voice

# ------------------------------------------------------------------ frame

FRAMED_GENRES = ("vendor_post", "customer_story", "press_release", "opinion")

# What the frame must say the piece is: a word of the genre's own.
_KIND_RE = {
    "vendor_post": re.compile(r"\b(?:own|post|posts|blog|announcement|announced|write-?up"
                              r"|update|report|paper|account|research)\b", re.I),
    "customer_story": re.compile(r"\b(?:own|customer|customers|case\s+study|story|post|blog"
                                 r"|write-?up|account|showcase)\b", re.I),
    "press_release": re.compile(r"\b(?:press\s+release|news\s+release|release|announcement"
                                r"|statement)\b", re.I),
    "opinion": re.compile(r"\b(?:column|columnist|opinion|op-?ed|commentary|essay|argues"
                          r"|argued)\b", re.I),
}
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


def frame_party(source: Source | None) -> str:
    """Who a story frame credits, read from the packet; "" for a source that
    takes no frame (news reporting on others, an interview)."""
    if source is None or source.genre not in FRAMED_GENRES:
        return ""
    outlet = (source.outlet or "").strip()
    if source.genre == "press_release":
        return (source.origin or "").strip() or outlet
    if source.genre == "opinion":
        if (source.author or "").strip():
            return source.author.strip()
        bare = re.sub(r"^the\s+", "", outlet, flags=re.I)
        return f"the {bare} opinion column" if bare else ""
    return outlet


def source_line(source: Source | None) -> str:
    """The writer's Source line: who published the piece, what kind it is, and
    whether the story takes a frame. No worked example: a description."""
    if source is None:
        return ""
    outlet = (source.outlet or "").strip() or "an unnamed publisher"
    party = frame_party(source)
    kind = {
        "vendor_post": f"a post by {outlet} about its own work",
        "customer_story": f"a story {outlet} published about a customer using its product",
        "press_release": f"a press release issued by {party}",
        "opinion": (f"an opinion column by {source.author.strip()}"
                    if (source.author or "").strip() else "an unsigned opinion column"),
        "interview": "an interview",
    }.get(source.genre, "news reporting")
    line = f"Source: published by {outlet}; it is {kind}."
    if party:
        line += (f" The whole article is {party}'s own account: give the story a source_frame "
                 f"crediting {party}.")
    else:
        line += " The story takes no source_frame: leave it empty."
    return line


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


def same_party(a: str, b: str) -> bool:
    """The same credited party, written another way ("Liquid AI" and "Liquid
    AI's team" no; "OpenAI" and "OpenAI"; "Leander Schaerlaeckens" and
    "Schaerlaeckens")."""
    if not (a or "").strip() or not (b or "").strip():
        return False
    return _party_named(a, b) or _party_named(b, a)


def frame_problems(frame: str, party: str, genre: str, allowed: Sequence[str] = ()) -> list[str]:
    """Why `frame` cannot be spoken before the story; [] when it can. It is
    ONE sentence that names the party, says what kind of piece the article
    is (a word of the genre's own), carries no figure, and names no one the
    story's facts or title (`allowed`) do not: a frame naming the customer
    of a customer story is fine, one naming anyone else is not. The first
    trial asked for a lead-in clause the first sentence would read on from;
    the writer returned a whole sentence three times in three, so the frame
    is a sentence of its own."""
    f = (frame or "").strip()
    if not party:
        return []
    if not f:
        return [f"the source is {party}'s own account and the story has no source_frame"]
    out = []
    if not _party_named(f, party):
        out.append(f"the source_frame does not name {party}, whose account the article is")
    kind = _KIND_RE.get(genre)
    if kind is not None and not kind.search(f):
        out.append("the source_frame does not say what kind of piece the article is")
    if numbers.figures_in(f):
        out.append("the source_frame carries a figure; it only says whose account follows")
    body = re.sub(r"\b(?:[A-Z]\.){2,}|\b(?:Inc|Ltd|Co|Corp|Sen|Gov|Rep|Dr|Mr|Mrs|Ms|St)\.", "", f)
    if re.search(r"[.!?:;](?:[\"\u201d\u2019)]*)\s+\S", body):
        out.append("the source_frame is more than one sentence")
    elif not re.search(r"[.!?][\"\u201d\u2019)]*$", f):
        out.append("the source_frame is not a whole sentence")
    context = " ".join([party, *allowed])
    named = []
    for n in names_mod.names_in(f):
        if same_party(n, party) or names_mod.mentions(context, n) or all(
                names_mod.mentions(context, t) for t in n.split() if t[:1].isupper()):
            named.append(n)
            continue
        out.append(f"the source_frame names {n!r}, which no fact of the story names")
    # Nothing checks the frame against the article but this: it may say
    # whose account follows and what kind of piece it is, and nothing else.
    # The first trial's frame for the Oakland column added who the columnist
    # is ("who wrote a book about US men's soccer"): true, and unchecked.
    rest = f
    for n in sorted(named + [party], key=len, reverse=True):
        rest = re.sub(re.escape(n), " ", rest, flags=re.I)
    extra = [w for w in re.findall(r"[A-Za-z][A-Za-z'\u2019-]*", rest)
             if w.lower().replace("\u2019", "'") not in _FRAME_VOCAB
             and not re.fullmatch(r"(?i)'s|s", w)]
    if extra:
        out.append(f"the source_frame says more than whose account follows and what kind of "
                   f"piece it is ({', '.join(extra[:4])})")
    return out


# The words a frame may use besides names: whose account, what kind of piece.
_FRAME_VOCAB = frozenset("""a an the this that these is it it's its their his her our own
of from by about for on in with and as to what which follows following comes come here
account accounts story stories piece article post posts blog announcement announcements
update report reports reported research paper write-up writeup customer customers case study
studies product products work company organisation organization using uses use used
tells told telling says said say writes wrote written published publishes issued issues
press release releases statement opinion column columns columnist op-ed oped commentary
essay argues argued argue reporting describes described describe sets out lays unsigned
signed showcase s how one ones some any that where when who whom whose at into over
under behind inside across through more than all both each every other another such
very just only also then there which while not no can could will would has have had was
were be been being are am team teams staff people describing describes telling shows""".split())


def fallback_frame(party: str, genre: str) -> str:
    """The frame when the writer's could not be used after its repair: built
    from the packet alone, so it says only what the genre and byline say."""
    if genre == "customer_story":
        return f"This is {party}'s own account, from a customer story it published."
    if genre == "vendor_post":
        return f"This is {party}'s own account, from a post it published."
    if genre == "press_release":
        return f"This is from a press release issued by {party}."
    if genre == "opinion":
        m = re.match(r"(?i)the (.+) opinion column$", party)
        if m:
            return f"This is an unsigned opinion column published by {m.group(1)}."
        return f"This is an opinion column by {party}."
    return ""


def compose(frame: str, line: str) -> str:
    """The first sentence as spoken: the frame, then the sentence."""
    frame, line = (frame or "").strip(), (line or "").strip()
    return f"{frame} {line}" if frame else line


def decompose(frame: str, text: str) -> str | None:
    """compose undone: the sentence without the frame, or None when `text`
    does not open with it (verify re-checks a stored, composed story)."""
    frame = (frame or "").strip()
    if not frame or not (text or "").startswith(frame + " "):
        return None
    return text[len(frame) + 1:]


# The party as a credit writes it: a name of up to four capitalised words,
# nothing else (no parenthesis, no clause).
_PARTY_WORDS = r"(?:[Tt]he\s+)?[A-Z][\w.&'\u2019-]*(?:\s+[A-Z][\w.&'\u2019-]*){0,3}"
# What follows a credit and so must keep it: a subject only the credit
# resolves (a pronoun, "the company"), or a predicate whose subject the
# credit's "that" was ("says that was done").
_KEEP_AFTER_RE = re.compile(
    r"(?i:it|its|it's|they|their|them|he|she|his|her|this|that|these|those"
    r"|the\s+(?:company|firm|startup|lab))\b"
    r"|(?:is|are|was|were|has|have|had|will|would|could|can|may|might|should|did|does"
    r"|[a-z]+ed)\b")


def strip_frame_credit(line: str, party: str) -> str:
    """A line under the frame without its own credit to the frame's party
    ("OpenAI says (that) X", "According to OpenAI, X", "<fronted>, OpenAI
    says X", "X, OpenAI says."): the frame says it once for the whole story.
    Left alone when the credit is anyone else's, when the credit is more
    than the party's name, and when what follows needs it (_KEEP_AFTER_RE).
    Replayed over the 2,568 stored mutations of framed-genre stories, with
    this applied to the original and the mutated line, no planted error lost
    its catch to the strip itself (see fix7/frame's write-up)."""
    t = (line or "").strip()
    for m in (re.match(rf"^(?P<p>{_PARTY_WORDS})\s+(?:also\s+)?{_CREDIT_VERBS}\s+(?:that\s+)?"
                       rf"(?P<rest>.+)$", t),
              re.match(rf"^According\s+to\s+(?P<p>{_PARTY_WORDS}),\s*(?P<rest>.+)$", t)):
        if m and same_party(m.group("p"), party):
            rest = m.group("rest").strip()
            if not rest or _KEEP_AFTER_RE.match(rest) or not rest[:1].isalnum():
                return t
            return rest[:1].upper() + rest[1:]
    m = re.match(rf"^(?P<front>[^,\"\u201c]{{3,90}}),\s+(?P<p>{_PARTY_WORDS})\s+(?:also\s+)?"
                 rf"{_CREDIT_VERBS}\s+(?:that\s+)?(?P<rest>[^,].+)$", t)
    if m and same_party(m.group("p"), party) and not _KEEP_AFTER_RE.match(m.group("rest")):
        return f"{m.group('front')}, {m.group('rest')}"
    m = re.match(rf"^(?P<body>.+?),\s+(?:(?P<p>{_PARTY_WORDS})\s+(?:says|said|reports|notes|adds"
                 rf"|writes|states|explains)|according\s+to\s+(?P<q>{_PARTY_WORDS}))(?P<end>[.!?])$", t)
    if m and same_party(m.group("p") or m.group("q") or "", party) \
            and not re.search(r"[\"\u201c\u201d]", m.group("body")):
        return m.group("body").rstrip() + m.group("end")
    return t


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
    r"|(?:this|last|next|past)\s+week(?:end)?|the\s+(?:week|day)\s+(?:before|after)\s+(?:last|next)"
    r"|(?:earlier|later)\s+this\s+week|the\s+day\s+after\s+tomorrow|last\s+night)(?:['’]s)?\b",
    re.I)


def deictic_times(text: str) -> list[str]:
    """The deictic day or week words a spoken line says, quotations included
    (the listener hears them all the same). A capitalised day word inside a
    name (USA Today, The Tonight Show, the Today programme) is not one."""
    t = text or ""
    out = []
    for m in _DEICTIC_RE.finditer(t):
        if m.group(0)[:1].isupper() and not re.search(r"(?:^|[.!?:;—–\"“‘(]\s*)$", t[:m.start()]):
            continue
        out.append(m.group(0).lower())
    return list(dict.fromkeys(out))


def deictic_problem(text: str) -> str | None:
    found = deictic_times(text)
    if not found:
        return None
    return (f"says {', '.join(found)}, which is relative to the day the article ran; the story "
            f"is heard on a later day: give the date the facts give, or leave the time out")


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
            said = " ".join(list(lines[:i]) + [before])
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

def missing_response(spoken_fact_ids: Sequence[Sequence[str]], facts: Sequence[Fact]) -> list[str]:
    """The response facts a story leaves out while it airs an allegation:
    the offered facts carry an allegation and a response, a spoken line
    cites an allegation, and no spoken line cites a response. [] otherwise."""
    ok = [f for f in facts if f.ok]
    allegations = {f.id for f in ok if f.role == "allegation"}
    responses = [f.id for f in ok if f.role == "response"]
    cited = {fid for ids in spoken_fact_ids for fid in ids}
    if not responses or not (cited & allegations) or cited & set(responses):
        return []
    return responses


def credited_party(f: Fact) -> str:
    """Whose claim a fact is, for crediting ("" when the article states it
    itself)."""
    if fact_voice(f) == "none":
        return ""
    return (f.attribution or f.speaker or "").strip()


if __name__ == "__main__":
    asana = Source("https://openai.com/index/asana", "Asana cleared 5 years of work with Codex",
                   "OpenAI", "", "", genre="customer_story")
    assert frame_party(asana) == "OpenAI"
    col = Source("u", "t", "The Guardian", "", "", genre="opinion", author="Leander Schaerlaeckens")
    assert frame_party(col) == "Leander Schaerlaeckens"
    assert frame_party(Source("u", "t", "CalMatters", "", "", genre="opinion")) \
        == "the CalMatters opinion column"
    assert frame_party(Source("u", "t", "BBC", "", "", genre="news")) == ""
    ok = "This is OpenAI's own account, from a customer story about Asana."
    assert frame_problems(ok, "OpenAI", "customer_story", ["Asana used Codex."]) == []
    assert frame_problems("OpenAI says so.", "OpenAI", "customer_story", [])
    assert frame_problems("This is Asana's own customer story.", "OpenAI", "customer_story", ["Asana"])
    assert frame_problems("This is OpenAI's post about 40 projects.", "OpenAI", "vendor_post", [])
    assert frame_problems("This is OpenAI's own post. It says this.", "OpenAI", "vendor_post", [])
    assert frame_problems("This is an opinion column by Leander Schaerlaeckens, who wrote a book "
                          "about US men's soccer.", "Leander Schaerlaeckens", "opinion", [])
    for ok_frame in ("This is OpenAI's own account of how one customer uses its product.",
                     "This story is OpenAI's own account, published by OpenAI.",
                     "OpenAI tells this story about a customer using its products.",
                     "This account comes from Liquid AI, reporting on its own work.",
                     "What follows is OpenAI's own account, published by OpenAI."):
        party = "Liquid AI" if "Liquid" in ok_frame else "OpenAI"
        assert frame_problems(ok_frame, party, "customer_story" if party == "OpenAI"
                              else "vendor_post", []) == [], ok_frame
    assert frame_problems(fallback_frame("OpenAI", "customer_story"), "OpenAI",
                          "customer_story", []) == []
    said = compose(ok, "The team removed Enzyme in two weeks.")
    assert decompose(ok, said) == "The team removed Enzyme in two weeks."
    assert decompose(ok, "Asana removed Enzyme.") is None
    assert strip_frame_credit("OpenAI says Asana removed Enzyme.", "OpenAI") == "Asana removed Enzyme."
    assert strip_frame_credit("Asana removed Enzyme, OpenAI says.", "OpenAI") == "Asana removed Enzyme."
    assert strip_frame_credit("OpenAI says it removed Enzyme.", "OpenAI") == "OpenAI says it removed Enzyme."
    assert strip_frame_credit("Asana says it removed Enzyme.", "OpenAI") == "Asana says it removed Enzyme."
    assert strip_frame_credit("When a task is hard, OpenAI says Replit routes it to Sol.", "OpenAI") \
        == "When a task is hard, Replit routes it to Sol."
    assert strip_frame_credit("Stampli says that was done in a week.", "Stampli") \
        == "Stampli says that was done in a week."
    assert strip_frame_credit("It ran, according to OpenAI (see the notes).", "OpenAI") \
        == "It ran, according to OpenAI (see the notes)."
    assert deictic_times("Rates rise tomorrow, she said.") == ["tomorrow"]
    assert deictic_times("He told USA Today about it.") == []
    assert deictic_times("Today, Apple announced a chip.") == ["today"]
    assert deictic_times("The club folded the week before last.") == ["the week before last"]
    f = Fact("f1", "Robert Hart thinks the paperwork runs to pages.", "claim", [1],
             voice="speech", attribution="Robert Hart")
    assert unintroduced_surnames(["Hart thinks the paperwork runs to pages."], [f]) == {
        0: unintroduced_surnames(["Hart thinks the paperwork runs to pages."], [f])[0]}
    assert unintroduced_surnames(["Robert Hart, an AI reporter, says it is big.",
                                  "Hart thinks the paperwork runs to pages."], [f]) == {}
    a = Fact("f1", "Kao alleged it.", "claim", [1], role="allegation")
    r = Fact("f2", "Winer denied it.", "claim", [2], role="response")
    assert missing_response([["f1"]], [a, r]) == ["f2"]
    assert missing_response([["f1"], ["f2"]], [a, r]) == []
    print("spoken OK")
