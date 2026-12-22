"""Checks on how a spoken story credits its sources, and on lines that only
make sense on the day the article was written. Pure.

The story frame. Baseline 7 regressed on one dimension only: listenability
fell from 2.67 to 2.42, with 56 overcredited findings in 29 of 55 stories
(asana-update s2: all ten spoken lines open with OpenAI says; chatgpt-work
s1: ten of twelve end with according to OpenAI). The gates pushed for a
credit on every line, because nothing said once that the whole story was one
party's account. Now a story whose source is one party's own account (a
vendor's post, a customer story, a press release, an opinion column) opens
with a SOURCE FRAME: one sentence naming that party and the kind of piece,
spoken once, before the first sentence ("source_frame" in the writer's
reply). Lines under the frame carry no credit of their own, except where the
line needs one: an allegation, and the party's first claim after someone else
has been credited (strip_frame_credits, returns_to_party). A line that
changes speaker names the new one.

The frame is checked against the packet, never taken on trust:
- the party comes from the source's genre and byline (frame_party): the
  publisher of a vendor post or customer story, the issuer of a release
  (never the wire that carries it), a column's author. A news story, an
  interview or a release with no known issuer has no frame.
- the frame names that party in full, gives the piece to no one else, says
  what kind of piece it is (a word of the genre's own, and of no other's),
  carries no figure, names no one the story's facts or title do not, and
  says nothing else.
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
from hyperfeed.checks import numbers
from hyperfeed.records import Fact, Source, fact_voice

# ------------------------------------------------------------------ frame

FRAMED_GENRES = ("vendor_post", "customer_story", "press_release", "opinion")

# What the frame must say the piece is: a word of the genre's own.
_KIND_RE = {
    "vendor_post": re.compile(r"\b(?:own|post|posts|blog|announcement|announced|write-?up"
                              r"|update|report|account)\b", re.I),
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
        # The issuer, never the site: a release on a wire or an aggregator is
        # published by one party and issued by another, and "issued by PR
        # Newswire" is false. With no issuer known the story takes no frame
        # and its claims are credited line by line.
        return (source.origin or "").strip()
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
        "press_release": (f"a press release issued by {party}" if party
                          else "a press release from an issuer the page does not name"),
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


def frame_problems(frame: str, party: str, genre: str, allowed: Sequence[str] = (),
                   outlets: Sequence[str] = ()) -> list[str]:
    """Why `frame` cannot be spoken before the story; [] when it can. It is
    ONE sentence that names the party, says what kind of piece the article
    is (a word of the genre's own), carries no figure, and names no one the
    story's facts or title (`allowed`) do not: a frame naming the customer
    of a customer story is fine, one naming anyone else is not. The piece may
    be given to no one but the party ("Asana's own account" of OpenAI's
    customer story is false), except that a column may name where it ran
    (`outlets`). The first
    trial asked for a lead-in clause the first sentence would read on from;
    the writer returned a whole sentence three times in three, so the frame
    is a sentence of its own."""
    f = (frame or "").strip()
    if not party:
        return []
    if not f:
        return [f"the source is {party}'s own account and the story has no source_frame"]
    out = []
    column = re.match(r"(?i)the (.+) opinion column$", party)
    # In full: the frame is where the listener first hears the party, and a
    # surname in it could be someone else's.
    if not names_mod.mentions(f, column.group(1) if column else party):
        out.append(f"the source_frame does not name {party}, whose account the article is")
    kind = _KIND_RE.get(genre)
    if kind is not None and not kind.search(f):
        out.append("the source_frame does not say what kind of piece the article is")
    for g, words in _KIND_OF_ANOTHER.items():
        m = words.search(f)
        if m and g != genre:
            out.append(f"the source_frame says {m.group(0).lower()}, which the article is not")
    for m in _OWNER_RE.finditer(f):
        who = next(x for x in m.groups() if x).rstrip(".")
        if not _is_party(who, party) and not _is_party(who, party + "'s") \
                and not any(names_mod.mentions(o, who) for o in outlets):
            out.append(f"the source_frame gives the piece to {who}, and it is {party}'s")
    if numbers.figures_in(f):
        out.append("the source_frame carries a figure; it only says whose account follows")
    body = re.sub(r"\b(?:[A-Z]\.){2,}|\b(?:Inc|Ltd|Co|Corp|Sen|Gov|Rep|Dr|Mr|Mrs|Ms|St)\.", "", f)
    if re.search(r"[.!?:;](?:[\"\u201d\u2019)]*)\s+\S", body):
        out.append("the source_frame is more than one sentence")
    elif not re.search(r"[.!?][\"\u201d\u2019)]*$", f):
        out.append("the source_frame is not a whole sentence")
    if not _FRAME_VERB_RE.search(f) and not re.match(
            rf"(?:the\s+)?{re.escape(party)}\s+(?:published|wrote|issued)\b", f, re.I):
        out.append("the source_frame has no main verb: it is not a sentence")
    context = " ".join([party, *allowed, *outlets])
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


# The frame's main verb. The trial's "OpenAI's own account of a customer using
# its product, from a story OpenAI published about that use." has none.
_FRAME_VERB_RE = re.compile(r"\b(?:is|are|was|comes?|follows|tells|says|said|writes|describes"
                            r"|argues|argued|reports|sets\s+out|lays\s+out)\b", re.I)
# A kind of piece only one genre is: said of another, the frame is false.
_KIND_OF_ANOTHER = {
    "customer_story": re.compile(r"\b(?:customers?|case\s+study|showcase)\b", re.I),
    "press_release": re.compile(r"\b(?:press|news)\s+release\b", re.I),
    "opinion": re.compile(r"\b(?:columns?|columnist|opinion|op-?ed|commentary|essay)\b", re.I),
}
_OWNER_NAME = r"[A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*){0,3}"
# Who the frame gives the piece to: "X's own account", "a column by X".
_OWNER_RE = re.compile(
    rf"({_OWNER_NAME})['\u2019]s?\s+(?:own|account|accounts|story|post|blog|article|piece|release"
    rf"|announcement|column|opinion|essay|report|statement|write-?up|update)\b"
    rf"|\b(?:by|from)\s+(?:[Tt]he\s+)?({_OWNER_NAME})(?!['\u2019\w])")


# The words a frame may use besides names: whose account, what kind of piece.
# No negation ("This is not OpenAI's own account"), no gendered pronoun (the
# byline gives no gender), and no kind the packet cannot know (a paper).
_FRAME_VOCAB = frozenset("""a an the this that these is it it's its their our own
of from by about for on in with and as to what which follows following comes come here
account accounts story stories piece article post posts blog announcement announcements
update report reports reported write-up writeup customer customers case study
products product work company organisation organization using uses use used
tells told telling says said say writes wrote written published publishes issued issues
press news release releases statement opinion column columns columnist op-ed oped commentary
essay argues argued argue reporting describes described describe sets out lays unsigned
signed showcase s how one ones some that where when who whose at into
every each all are am be been being was were has have had
team teams staff people telling shows""".split())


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
# Verbs that only report: taking one away leaves the reported clause saying
# what it said. Never a verb that carries the claim itself or the speaker's
# stand on it (denied, announced, added, expects, believes, hopes, urged): the
# first version took those too, and "Northwind Cloud denied that customer data
# was taken" came out as "Customer data was taken", "OpenAI announced a price
# cut" as "A price cut".
_SAYS = r"(?:says|said)"
_SAYS_THAT = r"(?:says|said|reports|reported|states|stated|writes|wrote|notes|noted)\s+that"
# In a column under its own frame, an argument is what the frame says follows.
# Anywhere else "argues" is the party's stand on something disputed, and stays.
_ARGUES_THAT = r"(?:argues|argued)\s+that"
# After an explicit "that": what shows it introduces a clause and is not the
# clause's own subject or determiner ("says that leaves open a window", "says
# that process took a week").
_AFTER_THAT = (r"(?=[A-Z0-9$\u00a3\u20ac]|(?:the|a|an|all|each|every|most|many|some|no|not|only"
               r"|both|when|if|once)\b)")
# What a reported clause never opens with here: a word whose referent only the
# credit gives, a predicate with no subject, or something other than a clause
# ("said in March that", "says to", "says otherwise", "said up to").
_KEEP_AFTER_RE = re.compile(
    r"(?:it|its|it's|they|their|them|he|she|his|her|this|that|these|those|we|our|i|my|you|your"
    r"|the\s+(?:company|firm|startup|lab|team|post|maker|publisher)"
    r"|is|are|was|were|has|have|had|will|would|could|can|may|might|should|must|did|does|do"
    r"|in|on|at|to|for|from|by|with|of|as|about|after|before|during|since|until|over|under"
    r"|up|more|less|fewer|nearly|almost|roughly|around|so|yes|no\s*[.,]|otherwise|goodbye"
    r"|last|next|earlier|later|also|recently|publicly|only|[a-z]+ed|[a-z]+ing|[a-z]+ly)\b", re.I)
_AUX_RE = re.compile(r"\b(?:is|are|was|were|has|have|had|will|would|could|can|cannot|may|might"
                     r"|should|must|did|does|do|isn't|aren't|wasn't|weren't|hasn't|haven't"
                     r"|won't|can't|doesn't|don't|didn't)\b")
_PAST_RE = re.compile(r"\b(?:[a-z]{2,}ed|ran|made|took|gave|got|built|found|grew|fell|rose|went"
                      r"|came|saw|led|held|kept|won|lost|wrote|began|became|brought|bought|sold"
                      r"|left|met|paid|sent|spent|told|used|beat|broke|chose|drew|drove|showed"
                      r"|shrank|spoke|stood|thought|cut|cost|hit|put|set)\b")
_THIRD_RE = re.compile(r"\b[a-z]{2,}(?<!s)(?<!u)(?<!i)s\b")
# A second predicate or clause that leans on the credit's subject: "... and
# that", "... and says", "... and expects".
_LEANS_RE = re.compile(
    rf"\b(?:and|but|or|yet|while|though|although|which|because|so)\s+(?:also\s+|now\s+|still\s+|then\s+)?"
    rf"(?:that\b|{_CREDIT_VERBS}\b|(?:plans|planned|intends|wants|wanted|aims|aimed|needs"
    rf"|recommends|recommended|promises|promised|offers|calls|called|considers|sees|is|was|has"
    rf"|had|will)\b)", re.I)
_BACKREF_RE = re.compile(r"\b(?:it|its|it's|itself|they|their|theirs|them|themselves|he|him|his"
                         r"|himself|she|her|hers|herself|we|our|us|ours|i|my|me"
                         r"|the\s+(?:company|firm|startup|lab|publisher|maker|columnist|author))\b"
                         r"|,\s+an?\s+(?:\w+\s+)?(?:claim|statement|assertion|argument|view"
                         r"|position|charge|estimate)\b",
                         re.I)
_QUOTE_RE = re.compile(r"[\"\u201c\u201d]|(?<!\w)['\u2018]")
# A fronted phrase that belongs to the reported clause, not to the saying:
# "In a post, OpenAI says" and "In March, OpenAI said" place the saying.
_FRONT_RE = re.compile(r"^(?:When|If|Once|Where|For|On|Under|With|Without|In)\b")
_FRONT_OF_SAYING_RE = re.compile(
    r"\b(?:post|posts|blog|paper|report|statement|interview|announcement|filing|article|column"
    r"|letter|email|e-mail|release|memo|study|note|page|update|account|story|response|reply"
    r"|speech|video|talk|testimony|january|february|march|april|may|june|july|august"
    r"|september|october|november|december|monday|tuesday|wednesday|thursday|friday|saturday"
    r"|sunday|today|yesterday|tomorrow|week|month|year|then|turn|addition|contrast"
    r"|comparison|particular|fact|short|all|rivals?|critics?)\b|\b(?:19|20)\d\d\b", re.I)


# What a clause may open on once a credit with no "that" is gone: a determiner
# or a possessive, or a proper name (_opens_on_name). Everything else a "said"
# can be followed by ("said Tuesday that", "said little about", "says why",
# "said again that", "said via email that") is left with its credit, because
# without "that" nothing marks where the reported clause begins. A list of the
# openings NOT to take, tried first, missed one after another.
_OPENER_RE = re.compile(
    r"(?:the|an?|each|every|another|some|no|most|both|all)\s+"
    r"(?!(?:of|to|about|along|at|in|on|by|for|from|with|and|or|but|so|as|too|then|how|what|why|that|thing"
    r"|[\w-]+ly)\b)[\w$\u00a3\u20ac\"-]", re.I)
_MONTHS = (r"January|February|March|April|May|June|July|August|September|October|November"
           r"|December")
_WEEKDAYS = r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
_DAY_NAME_RE = re.compile(rf"(?:{_MONTHS}|{_WEEKDAYS}|Christmas|Easter|Thanksgiving|Halloween"
                          r"|Ramadan|Today|Tonight|Tomorrow|Yesterday)s?\b", re.I)
# Before a clause's verb: a time ("said the next day the tool was
# back") or a thing said ("said a few words", "says the opposite"), either of
# which can belong to the saying.
_SAYING_NOUN_RE = re.compile(
    r"\b(?:seconds?|minutes?|hours?|days?|nights?|mornings?|afternoons?|evenings?|weeks?"
    r"|weekends?|months?|quarters?|years?|decades?|times?|moments?|summer|winter|spring|autumn"
    r"|words?|names?|insults?|vows?|things?|lot|deal|bit|same|opposite|contrary|following|prayers?|phrases?|lines?"
    r"|truth|least|more|less|much|little|few|way|goodbye|farewell|hello|thanks|sorry"
    rf"|{_MONTHS}|{_WEEKDAYS})\b", re.I)
# Where the main clause's own words end and a subordinate or relative clause
# may begin: only a verb before it can be the main one.
_SUBORDINATE_RE = re.compile(
    r"\b(?:that|which|who|whom|whose|what|how|why|when|where|while|as|if|because|since|although"
    r"|though|whether|until|till|unless|once|before|after|than)\b|[:;(\u2014\u2013]")
_STRONG_PAST_RE = re.compile(
    r"\b(?:ran|took|gave|grew|fell|rose|went|came|saw|began|became|wrote|broke|chose|drew|drove"
    r"|showed|shrank|spoke)\b")
# A past form that is also a participle ("the tool used in Europe") is taken
# for the verb only where an object or adverb follows it.
_OBJECT_NEXT_RE = re.compile(
    r"\s+(?!(?:by|in|on|at|for|with|from|to|of|under|over|during|and|or|but|that|when|while|as|if)\b)"
    r"[\w$\u00a3\u20ac]")
_NOT_A_SUBJECT = frozenset("""a an the of for to by in on at with from and or but as than two three
other most many some all both its their his her more""".split())
_PLURAL_VERBS = frozenset("""include match add recover provide need use support reduce generalize
remain outperform""".split())
# What takes a "that" clause of its own inside the reported clause, and a
# relative clause on a noun: the only later "that" which does not hang on the
# credit ("said costs fell and, in Europe, that hiring stopped").
_TAKES_THAT_RE = re.compile(
    r"\b(?:shows?|showed|shown|means?|meant|finds?|found|suggests?|suggested|ensures?|ensured"
    r"|proves?|proved|argues?|is|so|such|fact|evidence|signs?|idea)\s+$", re.I)
_RELATIVE_THAT_RE = re.compile(
    r"\b(?:an?|the|any|every|each|no|some|another|one)\s+(?:[\w.'\u2019-]+\s+){1,5}$", re.I)
_VERB_NEXT_RE = re.compile(
    rf"\s+(?:[a-z]+ly\s+)?(?:(?:is|are|was|were|has|have|had|will|would|can|could|may|might|must"
    r"|did|does|do)\b|[a-z]{2,}(?<!s)(?<!u)(?<!i)s\s|[a-z]{2,}ed\s)")


def _whole_clause(clause: str) -> bool:
    """Does `clause` stand alone as a sentence once its credit is gone: a
    subject, then a finite verb, and nothing that leans on the credit? Read
    narrowly, because a wrong yes ships a fragment and a wrong no only leaves
    a credit in place."""
    c = clause.strip()
    if not c or not c[:1].isalnum() or _KEEP_AFTER_RE.match(c) or _DAY_NAME_RE.match(c):
        return False
    if _LEANS_RE.search(c) or _BACKREF_RE.search(c) or _QUOTE_RE.search(c) or _that_hangs(c):
        return False
    after = re.sub(r"^\S+", "", c, count=1)
    if _AUX_RE.search(after) or _PAST_RE.search(after):
        return True
    # "Replit routes it to Sol": a plural noun looks the same, so a clause
    # opening on a figure ("16 hours a week") is not taken for one.
    return bool(_THIRD_RE.search(after)) and not re.match(r"[\d$\u00a3\u20ac]", c)


def _that_hangs(clause: str) -> bool:
    """A later "that" which may introduce a second reported clause, or the
    first one ("said Tuesday that", "said the same day that")."""
    named = not _OPENER_RE.match(clause)
    for m in re.finditer(r"\bthat\b", clause):
        before = clause[:m.start()]
        if _TAKES_THAT_RE.search(before):
            continue
        noun = _RELATIVE_THAT_RE.search(before)
        if noun and _VERB_NEXT_RE.match(clause[m.end():]) \
                and _main_verb(before[:noun.start()], named=named) is not None:
            continue
        return True
    return False


def _main_verb(text: str, *, named: bool = False) -> int | None:
    """Where the first finite verb after the subject starts, before any
    subordinate clause; None without one. The subject takes a determiner and
    a noun, or a proper name (`named`), after which a verb form cannot be a
    plural noun's or a participle's."""
    end = _SUBORDINATE_RE.search(text)
    head = text[:end.start()] if end else text
    skip = re.match(r"\S+" if named else r"\S+\s+\S+", head)
    if not skip:
        return None
    at = skip.end()
    found = [m.start() for rx in (_AUX_RE, _STRONG_PAST_RE)
             for m in rx.finditer(head, at)]
    found += [m.start() for m in _PAST_RE.finditer(head, at)
              if named or _OBJECT_NEXT_RE.match(text[m.end():])]
    found += [k for k in _agreeing(head, text) if k >= at]
    if named:
        found += [m.start() for m in _THIRD_RE.finditer(head, at)]
    return min(found, default=None)


def _agreeing(head: str, text: str) -> list[int]:
    """Where a present-tense verb agrees with the noun before it and has an
    object after it: "the loop answers more questions", "the checkpoints
    match Q5 quality". Not "for teams in Europe"."""
    words = [w for w in re.finditer(r"\S+", head) if w.group(0).lower() != "also"]
    out = []
    for noun, verb in zip(words, words[1:]):
        n, v = noun.group(0), verb.group(0)
        if not n[-1:].isalnum() or n.lower() in _NOT_A_SUBJECT \
                or not _OBJECT_NEXT_RE.match(text[verb.end():]):
            continue
        if v in _PLURAL_VERBS if n.endswith("s") else _THIRD_RE.fullmatch(v):
            out.append(verb.start())
    return out


def _opens_on_name(clause: str, names: Sequence[str] | None) -> bool:
    """Does the clause open on a proper name? Mid-sentence (names None) a
    capital says so. At the start of a line every word has one: there the
    word must open one of the story's names."""
    m = re.match(r"([A-Z][\w.&-]*?)(?:['\u2019]s?)?(?=[\s,])", clause)
    if not m or _DAY_NAME_RE.match(clause) or m.group(1) == "I":
        return False
    if names is None:
        return True
    first = names_mod.fold(m.group(1))
    return bool(re.search(r"[A-Z\d]", first[1:])) \
        or any(re.sub(r"'s?$", "", names_mod.fold(n)).split()[:1] == [first] for n in names)


def _bare_clause(clause: str, names: Sequence[str] | None = None) -> bool:
    """_whole_clause for a clause no "that" introduces: it also has to open
    on a determiner, a possessive or a name, carry its own main verb, and
    have nothing before that verb which can belong to the saying. A clause
    opening on a pronoun keeps its credit: who it means is read from what
    stands before it."""
    c = clause.strip()
    named = _opens_on_name(c, names)
    if not (named or _OPENER_RE.match(c)) or not _whole_clause(c):
        return False
    verb = _main_verb(c, named=named)
    if verb is None:
        return False
    return not _SAYING_NOUN_RE.search(c[:verb] + re.match(r"\S*", c[verb:]).group(0))


def _is_party(name: str, party: str) -> bool:
    """`name`, as a credit writes it, is the party's own name: written the
    same, or a person's surname alone, or a column's outlet."""
    def key(x: str) -> str:
        return re.sub(r"^the\s+", "", names_mod.fold(x or "").strip(), flags=re.I).lower()
    m = re.match(r"(?i)the (.+) opinion column$", party or "")
    a, b = key(name), key(m.group(1) if m else party)
    if not a or not b:
        return False
    return a == b or (not m and " " not in a and len(b.split()) >= 2 and _looks_personal(party)
                      and b.split()[-1] == a)


def _looks_personal(party: str) -> bool:
    toks = (party or "").split()
    return 2 <= len(toks) <= 4 and all(re.match(r"[A-Z][a-z'\u2019.-]*[A-Za-z.'\u2019-]*$", t)
                                       for t in (toks[0], toks[-1]))


def strip_frame_credit(line: str, party: str, *, opinion: bool = False,
                       names: Sequence[str] = ()) -> str:
    """A line under the frame without its own credit to the frame's party
    ("OpenAI says (that) X", "According to OpenAI, X", "<fronted>, OpenAI
    says X", "X, OpenAI says."): the frame says it once for the whole story.

    An ALLOWLIST. Only a verb that merely reports is taken. After an explicit
    "that", what follows must be a whole clause with no later "that" hanging
    on the credit (_whole_clause). Without one, it must also open on a
    determiner, a possessive or a name and carry its own main verb
    (_bare_clause). In doubt the credit stays, which costs the listener a
    repeat and never a fact. This reads one line alone: whether the line
    NEEDS its credit (an allegation, or the party speaking again after
    someone else) is strip_frame_credits' to decide, and callers use that.
    `opinion`: the source is a column, whose frame says an argument follows.
    `names`: the story's names, which tell a name from any other capitalised
    first word when the credit comes last."""
    t = (line or "").strip()
    that = rf"(?:{_SAYS_THAT}|{_ARGUES_THAT})" if opinion else _SAYS_THAT
    ends = r"(?:says|said|writes|wrote|argues|argued)" if opinion else _SAYS
    for m in (re.match(rf"^(?P<p>{_PARTY_WORDS})\s+(?:also\s+)?(?:(?P<that>{that})\s+{_AFTER_THAT}"
                       rf"|{_SAYS}\s+(?!that\b))(?P<rest>.+)$", t),
              re.match(rf"^According\s+to\s+(?P<p>{_PARTY_WORDS}),(?P<that>(?!))?\s*(?P<rest>.+)$", t)):
        if m and _is_party(m.group("p"), party):
            rest = m.group("rest").strip()
            whole = _whole_clause(rest) if m.group("that") else _bare_clause(rest)
            return rest[:1].upper() + rest[1:] if whole else t
    m = re.match(rf"^(?P<front>[^,\"\u201c]{{3,90}}),\s+(?P<p>{_PARTY_WORDS})\s+says\s+"
                 rf"(?:(?P<that>that)\s+{_AFTER_THAT}|(?!that\b))(?P<rest>[^,].+)$", t)
    if m and _is_party(m.group("p"), party):
        front, rest = m.group("front"), m.group("rest")
        if _FRONT_RE.match(front) and not _FRONT_OF_SAYING_RE.search(front) \
                and not _CREDIT_RE.search(front) and not _BACKREF_RE.search(front) \
                and (_whole_clause(rest) if m.group("that") else _bare_clause(rest)):
            return f"{front}, {rest}"
        return t
    m = re.match(rf"^(?P<body>.+?),\s+(?:(?P<p>{_PARTY_WORDS})\s+{ends}"
                 rf"|according\s+to\s+(?P<q>{_PARTY_WORDS}))(?P<end>[.!?])$", t)
    if m and _is_party(m.group("p") or m.group("q") or "", party):
        body = m.group("body").rstrip()
        if _bare_clause(body, names) and not _CREDIT_RE.search(body):
            return body + m.group("end")
    return t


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


def _voices(text: str) -> list[str]:
    """The names `text` credits with what the line says: at its start, after
    one fronted phrase, or at its end. A view inside the line ("which
    projects Asana believes are practical") changes no speaker."""
    found = [next(g for g in m.groups() if g) for m in _NAMED_VOICE_RE.finditer(text or "")
             if not m.group("a") or re.match(r"(?:[^,]{0,90},\s+)?$", text[:m.start()])]
    return [n for n in found if n.split()[-1].lower() not in _NO_NAME]


def returns_to_party(sentences: Sequence[tuple[str, str, Sequence[str]]],
                     facts: dict[str, Fact], party: str) -> set[int]:
    """Spoken lines (text, type, fact ids) that carry a claim of the frame's
    party while the last voice the listener heard credited was someone
    else's: the source speaks again, so the line names it. "Huang said the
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
        if other and ours and not theirs:
            out.add(i)
        named = [n for n in _voices(text) if not same_party(n, party) and not _is_party(n, party)]
        if named or (theirs and (own_credit(text) or any(_party_named(text, p) for p in theirs))):
            other = True
        elif ours:
            other = False
    return out


def strip_frame_credits(sentences: Sequence[tuple[str, str, Sequence[str]]],
                        facts: dict[str, Fact], party: str, *,
                        opinion: bool = False) -> dict[int, str]:
    """Index -> new text for the lines whose credit the frame already gives
    (strip_frame_credit). A line keeps its credit when it needs one of its
    own: it airs an allegation, it is not wholly the party's account (a
    cited fact is someone else's claim: "John Smith says" under Jane
    Smith's column), or the party is speaking again after someone else
    (returns_to_party, read before anything is taken away)."""
    back = returns_to_party(sentences, facts, party)
    # A fact's first word has a capital whether or not it is a name.
    names = [n for f in facts.values()
             for n in (*f.names, *names_mod.names_in(re.sub(r"^\S+\s*", "", f.text)))]
    out: dict[int, str] = {}
    for i, (text, kind, ids) in enumerate(sentences):
        cited = [facts[x] for x in ids if x in facts]
        if kind != "fact" or i in back or any(f.role == "allegation" for f in cited) \
                or any(credited_party(f) and not same_party(credited_party(f), party)
                       for f in cited):
            continue
        new = strip_frame_credit(text, party, opinion=opinion, names=names)
        if new != text:
            out[i] = new
    return out


def allegation_uncredited(text: str, facts: Sequence[Fact]) -> str | None:
    """Whose allegation `text` states as fact: every cited fact is an
    allegation someone makes, and the line names none of them, credits no
    one and hedges nothing (alleged, accused). None otherwise."""
    if not facts or any(f.role != "allegation" or not credited_party(f) for f in facts):
        return None
    if own_credit(text) or _voices(text) or re.search(r"\b(?:alleg|accus|purported)", text or "", re.I) \
            or any(_party_named(text, credited_party(f)) for f in facts):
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
# Words that also mean nowadays ("the recipe most teams use today").
_NOWADAYS = frozenset({"today", "tonight", "today's", "tonight's"})
# The sentence dates its own story: "the strike began on March 3, and next
# week" and "he said in 1963 that he would march tomorrow" count from there.
_ANCHOR_RE = re.compile(
    r"\b(?:1[5-9]|20)\d\d\b|\b(?:January|February|March|April|May|June|July|August|September"
    r"|October|November|December)\s+\d{1,2}\b|\b\d{1,2}\s+(?:January|February|March|April|May"
    r"|June|July|August|September|October|November|December)\b")
# Someone's habit, question or possibility, not a day in this story: "asks
# whether they worked last week", "how many hours they worked this week".
# The line is about what is done on any such day, wherever in it the time
# stands: "On Mondays, Codex summarises last week's tickets", "each Friday".
_HABIT_RE = re.compile(rf"\b(?:(?:{_WEEKDAYS})s|(?:{_WEEKDAYS})\s+(?:mornings|afternoons|evenings"
                       rf"|nights)|(?:each|every)\s+(?:{_WEEKDAYS}|day|morning|afternoon|evening"
                       r"|night|week|month))\b")
# The line opens on the time its event happened, so a later "next week" counts
# from there: "In August, the mayor said the bridge would reopen next week".
_EVENT_TIME_RE = re.compile(
    rf"^(?:Back\s+in|In|During|By|Since)\s+(?:early\s+|late\s+|mid-)?(?:{_MONTHS})\b"
    r"|^At\s+the\s+time\b|^At\s+that\s+time\b")
# Works and forecasts: the day in them is not a day in this story.
_WORK_SAYS_RE = re.compile(r"\b(?:song|film|movie|novel|book|poem|play|lyrics?|show)\s+(?:says|tells"
                           r"|asks|promises)\b|\b(?:forecasts|predicts|reminds)\b|\bcan\b", re.I)
_PRESENT_RE = re.compile(r"\b(?!(?:is|was|has|does|says|follows|comes|marks|meets|begins|starts|opens"
                         r"|closes|ends|votes|decides|faces|plans)\b)[a-z]{2,}(?<!s)(?<!u)(?<!i)s\b")
_SETTLED_RE = re.compile(r"\b(?:is|are|was|were|has|have|had|will|would|did|does|says|said|follows"
                         r"|comes|came|marks|after|since)\b", re.I)


def _any_such_day(low: str, before: str, text: str) -> bool:
    """A time that counts from an event or a habit the line gives, by a
    simple reading of the words before it. Only decides whether a date is
    asked for, so it may miss some and is never relied on to keep a line."""
    if _HABIT_RE.search(text) or _EVENT_TIME_RE.match(text) or _WORK_SAYS_RE.search(before):
        return True
    if low in ("tomorrow", "next week") and re.search(r"\bhad\b", before):
        return True             # "She had promised to be back tomorrow"
    settled = _SETTLED_RE.search(before) or _PAST_RE.search(before)
    if low.endswith("'s"):
        return not settled      # "reads last night's messages", "log this week's hours"
    return bool(re.search(r"\bfor\s+$", before) and _PRESENT_RE.search(before) and not settled)


_ANY_DAY_RE = re.compile(
    r"\b(?:if|(?<!decide )(?<!deciding )(?<!decides )whether|whenever|how\s+(?:many|much|often|long)|lets?|letting|allows?|ask(?:s|ed)?"
    r"|every|each|any|imagine|suppose|such\s+as|like|users?|teens?|patients?|respondents?"
    r"|survey|poll|dashboard|app|tool|feature)\b", re.I)


def _deictics(text: str) -> list[tuple[str, bool]]:
    """(phrase, certain) for each time relative to the article's day that a
    line says. Not listed at all: a day word in a name ("USA Today", "This
    Week in Startups", the song "Yesterday") and a period the line itself
    places ("the last week of August", "the next week"). `certain` is False
    where the words can mean something else: no date is asked for there.
    Neither kind ever blocks a line."""
    t = text or ""
    out: list[tuple[str, bool]] = []
    for m in _DEICTIC_RE.finditer(t):
        said, before, after = m.group(0), t[:m.start()], t[m.end():]
        low = said.lower().replace("\u2019", "'")
        opens = bool(re.search(r"(?:^|[.!?:;\u2014\u2013]\s*|[\"\u201c\u2018(]\s*)$", before))
        words = said.split()
        if said[:1].isupper() and (not opens or any(w[:1].isupper() for w in words[1:])):
            continue        # inside a name, or a title in title case
        if said[:1].isupper() and re.search(r"[\"\u201c\u2018(]\s*$", before) \
                and re.match(r"[\"\u201d\u2019)]", after):
            continue        # a quoted title: the song "Yesterday"
        week = re.match(r"(?:last|next|past)\s+(?:week|night)", low)
        if week and (re.search(r"\bthe\s+$", before, re.I) or re.match(r"\s+of\b", after)
                     or re.search(r"['\u2019]s\s+$", before)):
            # "the last week of August", "the next week", "the tour's last
            # night". "Over the past week" is the article's, and is asked about.
            if not low.startswith("past") or re.match(r"\s+of\b", after):
                continue
            out.append((low, False))
            continue
        certain = low not in _NOWADAYS and not low.startswith("past")
        if re.search(r"\b(?:of|for|by|until|no|a|the|and|or|better|brighter)\s+$", before) \
                and low.startswith(("tomorrow", "yesterday")):
            certain = False         # "the workers of tomorrow", "a better tomorrow"
        if low in ("tomorrow's", "yesterday's"):
            certain = False         # "tomorrow's data centres"
        if said[:1].isupper() and len(words) == 1 and not re.match(r",", after):
            certain = False         # "Yesterday topped the chart"
        if _ANCHOR_RE.search(before) or _ANY_DAY_RE.search(before) \
                or _any_such_day(low, before, t):
            certain = False
        if re.search(r"[\"\u201c][^\"\u201d]*$", before) and re.search(r"[\"\u201d]", after):
            certain = False         # said on the quotation's day, which may be another
        out.append((low, certain))
    return list(dict.fromkeys(out))


def deictic_times(text: str) -> list[str]:
    """The deictic day or week words a spoken line says, quotations included
    (the listener hears them all the same)."""
    return list(dict.fromkeys(w for w, _ in _deictics(text)))


def deictic_certain(text: str) -> list[str]:
    """Those of deictic_times read as relative to the article's day: what a
    repair is asked for on, once. Never a reason to delete: two reviews in a
    row found true lines this reading was wrong about ("reads last night's
    messages"), and there will be others."""
    return list(dict.fromkeys(w for w, sure in _deictics(text) if sure))


def deictic_problem(text: str) -> str | None:
    """Why the writer is asked for a date, or None."""
    found = deictic_certain(text)
    if not found:
        return None
    return (f"says {', '.join(found)}, which is relative to the day the article ran; the story "
            f"is heard on a later day: give the date the facts give, or leave the time out")


_FUNCTION_WORDS = frozenset("""a an the this that these those of in on at by from to for with as
and or is are was were be been being has have had it its starting beginning earlier later
due""".split())
_MONTH_DATE = (rf"(?:\d{{1,2}}\s+)?(?:{_MONTHS})(?:\s+\d{{1,2}}\b)?(?:,?\s+(?:19|20)\d\d)?")
_DATE_WORD_RE = re.compile(rf"\b(?:(?:{_WEEKDAYS})(?:,?\s+{_MONTH_DATE})?|{_MONTH_DATE})\b")


def _content(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[\w$\u00a3\u20ac%][\w$\u00a3\u20ac%.,'-]*", names_mod.fold(text or "")):
        w = re.sub(r"'s$|[.,']+$", "", w.lower())
        w = "will" if w == "would" else w
        if w and w not in _FUNCTION_WORDS:
            out.append(w)
    return out


def ungrounded_date(before: str, after: str, facts: Sequence[Fact]) -> str | None:
    """A day, month or figure a rewrite brought in that no cited fact gives."""
    known = set(_content(" ".join(f.text for f in facts))) | set(_content(before))
    dates = {w for m in _DATE_WORD_RE.finditer(after or "") for w in _content(m.group(0))}
    new = [w for w in _content(after) if w not in known and (w in dates or re.search(r"\d", w))]
    return new[0] if new else None


def time_rewrite_problem(before: str, after: str, facts: Sequence[Fact]) -> str | None:
    """Why `after` may not stand in for `before`, a line whose only fault is
    its deictic time; None when it may. The line was sound, so the rewrite
    has to say everything else it said, in its order, add nothing but a date,
    and give the date when the cited facts give one. Two dates in them, and
    nothing here can tell which is this event's: the line stays."""
    if deictic_certain(after):
        return "still says when by the article's day"
    gone = set(deictic_certain(before))
    rest = _DEICTIC_RE.sub(lambda m: " " if m.group(0).lower().replace("\u2019", "'") in gone
                           else m.group(0), before or "")
    said, new = _content(rest), _content(after)
    left = iter(new)
    for w in said:
        if not any(w == x for x in left):
            return f"leaves out or moves {w!r}"
    dates = {tuple(_content(m.group(0))) for f in facts for m in _DATE_WORD_RE.finditer(f.text)}
    given = {w for d in dates for w in d}
    extra = list(new)
    for w in said:
        extra.remove(w)
    for w in extra:
        if w not in given:
            return f"adds {w!r}, which is not a date the cited facts give"
    if given and not extra:
        return "leaves out the date the cited facts give"
    if len(dates) > 1 and extra:
        return "the cited facts give more than one date"
    return None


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
                          extra_names: Sequence[str] = (), intro: str = "") -> dict[int, str]:
    """Line index -> why, for a credit by a surname alone ("Hart thinks", ",
    Zhao said", "according to Kao") where no earlier line, and nothing
    earlier in the same line, gives that person's full name. Only surnames of
    people the facts credit or describe (or `extra_names`, full names the
    source binds to speech) are read: a one-word organisation is not a
    surname. `intro`: what the listener has heard before the first line (the
    party the story frame names)."""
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
            said = " ".join([intro, *lines[:i], before])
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
_HOLE_NAME = r"(?:the\s+)?[A-Z][\w.&'-]*(?:\s+(?:of\s+|the\s+)?[A-Z][\w.&'-]*){0,4}"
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
                got = re.search(rf"(?<![\w-])(?i:{_spaced(head)})\s+(?!(?:{_WEEKDAYS})\b)"
                                rf"({_HOLE_NAME})", r)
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
    assert strip_frame_credit("Asana removed Enzyme, OpenAI says.", "OpenAI", names=["Asana"]) == "Asana removed Enzyme."
    assert strip_frame_credit("OpenAI says it removed Enzyme.", "OpenAI") == "OpenAI says it removed Enzyme."
    assert strip_frame_credit("Asana says it removed Enzyme.", "OpenAI") == "Asana says it removed Enzyme."
    assert strip_frame_credit("When a task is hard, OpenAI says Replit routes work to Sol.", "OpenAI") \
        == "When a task is hard, Replit routes work to Sol."
    for kept in ("OpenAI denied that user data was exposed.", "OpenAI announced a price cut for Luna.",
                 "OpenAI expects demand for the tool to double.", "OpenAI says the tool will cut its costs.",
                 "OpenAI says costs fell and expects more savings.", "In March, OpenAI said costs fell.",
                 "OpenAI said Tuesday that the tool was back.", "OpenAI said little about how the tool ran.",
                 "OpenAI said the same day the tool was back.", "OpenAI says why the model was late."):
        assert strip_frame_credit(kept, "OpenAI") == kept, kept
    assert not same_party("John Smith", "Jane Smith") and same_party("Smith", "Jane Smith")
    assert deictic_certain("The plant trains the workers of tomorrow.") == []
    assert deictic_times("The deal closed in the last week of August.") == []
    assert dropped_name("It was installed at a facility in.", ["It was in use at a facility in Taiwan."])
    assert dropped_name("This is the town she grew up in.", ["She grew up in Ohio."]) is None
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
