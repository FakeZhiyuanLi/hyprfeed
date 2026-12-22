"""Proper names, near-miss names, and whether a figure hangs on the right
name. Pure.

The v1 failure this exists for (run6): "Gemini Robotics 2 identifies the key
moments with almost 90% accuracy" — the article credits that 90% to Gemini
Robotics ER 2, one of three models "Gemini Robotics 2" is the FAMILY name
for. Presence is not the test, because "Gemini Robotics 2" IS in that
article. The unit of comparison is (figure, name): take the source spans
carrying the figure and require the claimed name to be one used THERE.

Only a NEAR MISS is refuted: two names sharing a leading token that are not
the same name and where neither is a plain shortening of the other ("Google"
for "Google DeepMind" is a shortening; "Gemini Robotics 2" for "Gemini
Robotics ER 2" is not). A name sharing nothing with the source's is more
likely honest paraphrase than misattribution, and a deterministic veto has
to be right every time, so it declines the ambiguous case. A leading token
that is a place ("California", "English") is not a shared name either
(place_led): the sentence checks ask about such names as names never
written, not as near misses.

Names: multi-word runs of capitalised tokens, single-token org and product
names ("Grok", "Meta", "OpenAI", "iPhone"), hyphenated or versioned
identifiers ("ARC-AGI-3", "GPT-5.6", "Gemini Robotics ER 2"). A version
number is part of a name. Titles split a run ("OpenAI Chief Executive Sam
Altman" is two names, or a true claim naming only "OpenAI" matches nothing),
hyphenated titles included ("Google Vice-president Jane Doe", "Vogue
Editor-in-chief Anna Wintour", "UN Secretary-General", "Ex-employee"). A
capitalised compound ending in a title word is a product, not a title
("Kimi-Researcher", "AI Co-Scientist"), unless it is a known title.
Sentence-initial "The/This/It" and other common openers are not names.

A capitalised compound with a lowercase part ("Next-gen", "Self-driving")
is not a name on its own and never starts or ends one, but it may sit
INSIDE one, between two capitalised words on one line: baseline 5 dropped
"AI" from the quoted tagline "Unleash Next-gen AI Magic" three times, and
every check missed it, because the run split at "Next-gen" and each
fragment ("Unleash", "Magic") was found somewhere in the source.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from hyperfeed.checks.numbers import (SOURCE_FIGURE_KINDS, licensed_by, numbers_in,
                                     parse)
from hyperfeed.records import Span

# U+2010/U+2011 are hyphens too: OpenAI's pages print "GPT‑5.6" with a
# non-breaking one, and the name must stay one token as it does with "-".
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9&]*(?:[-\u2010\u2011.'’][A-Za-z0-9&]+)*")
_NUM_TOKEN_RE = re.compile(r"v?\d+(?:\.\d+)*")
# What follows a number that makes it a quantity, not part of a name.
_QUANTITY_AFTER_RE = re.compile(
    r"\s*(?:%|percent\b|per cent\b|x\b|×|thousand\b|million\b|billion\b|"
    r"trillion\b|[kKMB]\b)")

_DETERMINERS = frozenset("the a an this that these those its their his her "
                         "our my your".split())

# Sentence-initial words that are not names. Only the FIRST token of a
# sentence is judged against this; mid-sentence capitals are names.
_STARTERS = frozenset("""
the a an this that these those it its it's there here they them their he she
his her we our you your i my me us if when while as at in on for from with
without by of to over under after before during each every both either
neither but and or so then also however meanwhile still yet now today
yesterday tomorrow tonight last next earlier later instead indeed even only
just already once first second third finally separately elsewhere overall
besides moreover furthermore additionally nevertheless nonetheless thus
therefore hence otherwise though although because since unless until whether
what which who whom whose why how where some many most more much several few
all any no none not nor another other such same according despite unlike like
among between within beyond across around about above below behind near
nearly almost roughly approximately again ever never always often sometimes
usually perhaps maybe probably clearly notably importantly interestingly
surprisingly specifically similarly likewise critics analysts researchers
experts officials users customers investors developers engineers scientists
shares sales revenue prices people companies yes oh well sure thanks thank
goodbye welcome good great big new old one two three four five half plus let
let's consider imagine remember note see take think look start staying
turning moving speaking unrelated related story stories news early late
recent recently currently previously originally eventually ultimately
initially following upon amid against toward towards along via per whatever
whoever anyone everyone someone nobody everything something nothing anything
that's there's here's what's it's they're we're you're i'm don't doesn't
can't won't isn't aren't wasn't weren't
""".split())

# Words that JOIN two names rather than belonging to either. A greedy run
# swallows a title whole; splitting recovers both names.
_JOINERS = frozenset("""
chief executive officer president founder co-founder cofounder director head
lead researcher scientist engineer spokesperson spokesman spokeswoman
professor doctor dr mr mrs ms senator representative rep sen secretary
minister vice deputy senior junior former ceo cto cfo coo vp chair chairman
chairwoman analyst reporter editor general manager
""".split())

# "Next-gen", "Self-driving", "Editor-in-chief": a capital, then lowercase
# parts. Never a name on its own (_is_cap refuses it); see name_spans.
_LOWER_COMPOUND_RE = re.compile(r"[A-Z][a-z]+(?:[-\u2010\u2011][a-z]+)+")
_HYPHENS_RE = re.compile(r"[-\u2010\u2011]")
# Hyphenated titles written with capitals throughout. Listed, because a
# capitalised compound ending in a title word is more often a product
# ("Kimi-Researcher", "GPT-Researcher", "AI Co-Scientist").
_TITLE_COMPOUNDS = frozenset("""
secretary-general attorney-general director-general solicitor-general
inspector-general surgeon-general governor-general editor-in-chief
commander-in-chief co-ceo co-chair co-chairman co-chairwoman co-president
co-head co-director
""".split())
# "Vice-President", "Deputy-Director", "Ex-CEO", "Ex-employee". An "Ex-"
# before a name stays part of the name ("Ex-Im Bank").
_TITLE_PREFIXES = frozenset("vice deputy ex".split())

_MONTHS_DAYS = frozenset("""
january february march april may june july august september october november
december jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday
wednesday thursday friday saturday sunday
""".split())

# Single tokens too generic to be a name on their own.
_GENERIC = frozenset("""
ai agi ml llm llms gpu gpus cpu cpus npu tpu api apis ceo cto cfo coo us u.s
uk u.k eu un pc pcs tv faq ok i a ii iii iv inc ltd corp co llc plc ai's
""".split())

_CONNECTORS = frozenset("of de van von der den del della la le du da di al bin "
                        "y".split())

_INITIAL_BEFORE = set(".!?")
_OPENERS = set("\"“‘'([")


@dataclass(frozen=True)
class Name:
    text: str
    start: int
    end: int
    weak: bool   # a lone sentence-initial plain word: maybe not a name at all


@dataclass
class _Tok:
    text: str
    start: int
    end: int
    initial: bool
    possessive: bool


def _tokens(text: str) -> list[_Tok]:
    out: list[_Tok] = []
    for m in _TOKEN_RE.finditer(text):
        raw, start, end = m.group(0), m.start(), m.end()
        possessive = False
        if raw.endswith(("'s", "’s")) and len(raw) > 2:
            raw, end, possessive = raw[:-2], end - 2, True
        j = start - 1
        saw_newline = False
        while j >= 0 and (text[j].isspace() or text[j] in _OPENERS):
            saw_newline |= text[j] == "\n"
            j -= 1
        initial = j < 0 or saw_newline or text[j] in _INITIAL_BEFORE
        out.append(_Tok(raw, start, end, initial, possessive))
    return out


def _is_cap(tok: str) -> bool:
    if not tok or not tok[0].isalpha():
        return False
    parts = re.split(r"[-\u2010\u2011.'’]", tok)
    if len(parts) > 1 and any(p.isalpha() and p.islower() for p in parts):
        return False  # AI-focused, torch.compile, state-of-the-art
    return tok[0].isupper() or any(c.isupper() for c in tok[1:])


def _is_num(tok: str) -> bool:
    return bool(_NUM_TOKEN_RE.fullmatch(tok))


def _gap_ok(text: str, a: _Tok, b: _Tok) -> bool:
    gap = text[a.end:b.start]
    if a.possessive:
        return False
    return bool(re.fullmatch(r"[ \t]*\n?[ \t]*", gap) and gap) or \
        bool(re.fullmatch(r"\s*&\s*", gap))


def _clean_segment(seg: list[_Tok]) -> list[_Tok]:
    while seg and (seg[0].text.lower() in _DETERMINERS
                   or (seg[0].initial and seg[0].text.lower() in _STARTERS)
                   or _is_num(seg[0].text)
                   or seg[0].text.lower() in _CONNECTORS
                   or _LOWER_COMPOUND_RE.fullmatch(seg[0].text)):
        seg = seg[1:]
    while seg and (seg[-1].text.lower() in _CONNECTORS
                   or _LOWER_COMPOUND_RE.fullmatch(seg[-1].text)):
        seg = seg[:-1]
    return seg


def _joiner(tok: _Tok) -> bool:
    """Is `tok` a title or calendar word that splits a run? A hyphenated
    compound is a title when it is a listed one ("Secretary-General",
    "Editor-in-chief"); when its parts after the first are lowercase and it
    ends in a title word or opens with Vice-, Deputy- or Ex-
    ("Vice-president", "Ex-employee"); or when Vice-, Deputy- or Ex- opens a
    title ("Vice-President", "Ex-CEO"). Nothing else: "Kimi-Researcher" and
    "Ex-Im" are names, "General-Purpose" is not a title."""
    low = tok.text.lower().rstrip(".")
    if low in _JOINERS or low in _MONTHS_DAYS or low in _TITLE_COMPOUNDS:
        return True
    parts = _HYPHENS_RE.split(low)
    if len(parts) < 2:
        return False
    if _LOWER_COMPOUND_RE.fullmatch(tok.text.rstrip(".")):
        return parts[-1] in _JOINERS or parts[0] in _TITLE_PREFIXES
    rest = "-".join(parts[1:])
    return parts[0] in _TITLE_PREFIXES and (rest in _JOINERS or rest in _TITLE_COMPOUNDS)


def name_spans(text: str) -> list[Name]:
    """Every name in `text`, with offsets and whether it is weak."""
    text = text or ""
    toks = _tokens(text)
    names: list[Name] = []
    i = 0
    while i < len(toks):
        if not _is_cap(toks[i].text):
            i += 1
            continue
        run = [toks[i]]
        j = i
        while j + 1 < len(toks) and _gap_ok(text, toks[j], toks[j + 1]):
            nxt = toks[j + 1]
            if _is_cap(nxt.text):
                run.append(nxt)
                j += 1
                continue
            if _is_num(nxt.text) and not _QUANTITY_AFTER_RE.match(text, nxt.end) \
                    and not re.match(r",\d", text[nxt.end:nxt.end + 2]):
                run.append(nxt)
                j += 1
                continue
            if nxt.text.lower() in _CONNECTORS and j + 2 < len(toks) \
                    and _gap_ok(text, nxt, toks[j + 2]) and _is_cap(toks[j + 2].text):
                run.extend([nxt, toks[j + 2]])
                j += 2
                continue
            # "Unleash Next-gen AI Magic": a lowercase compound joins a run
            # already open, only between two capitalised words on one line
            # (a heading or list item breaks a line on either side of it).
            if _LOWER_COMPOUND_RE.fullmatch(nxt.text) and not nxt.initial \
                    and j + 2 < len(toks) and _gap_ok(text, nxt, toks[j + 2]) \
                    and "\n" not in text[nxt.end:toks[j + 2].start] \
                    and _is_cap(toks[j + 2].text):
                run.extend([nxt, toks[j + 2]])
                j += 2
                continue
            break
        # Split the run at titles and calendar words.
        segments: list[list[_Tok]] = [[]]
        for tok in run:
            if _joiner(tok):
                segments.append([])
            else:
                segments[-1].append(tok)
        for seg in segments:
            seg = _clean_segment(seg)
            if not seg or not any(_is_cap(t.text) for t in seg):
                continue
            if len(seg) == 1:
                tok = seg[0]
                low = tok.text.lower()
                if low in _GENERIC or (tok.initial and low in _STARTERS) \
                        or len(tok.text) == 1:
                    continue
            # A possessive marks a proper noun ("Microsoft's breach").
            weak = (len(seg) == 1 and seg[0].initial and not seg[0].possessive
                    and seg[0].text[0].isupper() and seg[0].text[1:].islower())
            names.append(Name(re.sub(r"\s+", " ", text[seg[0].start:seg[-1].end]),
                              seg[0].start, seg[-1].end, weak))
        i = j + 1
    # A weak name seen capitalised mid-sentence elsewhere is a real name.
    strong = {n.text.lower() for n in names if not n.weak}
    return [Name(n.text, n.start, n.end, n.weak and n.text.lower() not in strong)
            for n in names]


def names_in(text: str) -> list[str]:
    """Proper names in order of first appearance, deduplicated."""
    seen: set[str] = set()
    out: list[str] = []
    for n in name_spans(text):
        if n.text.lower() not in seen:
            seen.add(n.text.lower())
            out.append(n.text)
    return out


# ------------------------------------------------------------------ comparing

# Typography that writes ONE name several ways. Baseline 2 deleted sixteen
# true sentences, several of them verbatim copies of the source, as naming
# something "not named anywhere in the source": the source printed
# "GPT‑5.6" with a non-breaking hyphen (U+2011) and the claim an ASCII one.
# A comparison folds these first. Dashes that separate clauses (en, em) are
# NOT hyphens and stay as they are.
_FOLD = str.maketrans({
    **{c: "-" for c in "\u2010\u2011\u2012\u2043\u2212\ufe63\uff0d"},
    **{c: " " for c in "\u00a0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
                       "\u2008\u2009\u200a\u202f\u205f\u3000"},
    **{c: None for c in "\u00ad\u200b\u200c\u200d\u2060\ufeff"},
    **{c: "'" for c in "\u2018\u2019\u201a\u201b"},
    **{c: '"' for c in "\u201c\u201d\u201e\u201f"},
})

# Sam "Kold" Kolder, Paul 'Gazza' Gascoigne: ONE capitalised token, quoted,
# between two capitalised words. Never a phrase: dropping 'the best laptop'
# from MacBook "the best laptop" Pro would invent "MacBook Pro".
_NICKNAME_RE = re.compile(
    r"\b([A-Z][\w.-]*)\s+([\"'])[A-Z0-9][\w.-]{0,19}\2\s+(?=[A-Z])")
# United Soccer League (USL) Championship: a long form, then its acronym.
_ACRONYM_RE = re.compile(
    r"(?<![\w-])((?:[A-Z][\w&'-]*\s+(?:(?:of|and|for|the|on|&)\s+)?){2,8})"
    r"\(([A-Z][A-Za-z0-9&]{1,9})\)")


def fold(text: str) -> str:
    """`text` with look-alike hyphens, spaces and quotes made plain."""
    return (text or "").translate(_FOLD)


def _acronym_forms(m: re.Match) -> tuple[str, str] | None:
    """(short, long) for "Long Form (LF)", when the acronym's capitals are the
    initials of the words before it; None when they are not, because then the
    parenthesis is not this name's acronym and saying so would invent one."""
    words = m.group(1).split()
    letters = [c for c in m.group(2) if c.isupper()]
    caps = [i for i, w in enumerate(words) if w[0].isupper()]
    if len(letters) < 2 or len(caps) < len(letters):
        return None
    first = caps[-len(letters)]
    if [words[i][0] for i in caps[-len(letters):]] != letters:
        return None
    short = " ".join(words[:first] + [m.group(2)]) + " "
    return short, m.group(1)


@lru_cache(maxsize=8192)
def _readings(text: str) -> tuple[str, ...]:
    """Ways `text` writes its names: as folded; with quotation marks read as
    spaces (Mikyle "N3on" Rafiq); without a quoted nickname (Sam Kolder);
    and a "Long Form (LF)" read as "LF" and as "Long Form". Every reading
    only removes typography or a parenthesis the source itself wrote."""
    base = fold(text)
    out = [base]
    if '"' in base or "'" in base:
        if '"' in base:
            out.append(base.replace('"', " "))
        dropped = _NICKNAME_RE.sub(r"\1 ", base)
        if dropped != base:
            out.append(dropped)
    if "(" in base:
        def form(which: int):
            def sub(m: re.Match) -> str:
                forms = _acronym_forms(m)
                return m.group(0) if forms is None else forms[which]
            return sub
        for which in (0, 1):
            alt = _ACRONYM_RE.sub(form(which), base)
            if alt != base:
                out.append(alt)
    return tuple(dict.fromkeys(out))


def _norm_tokens(name: str) -> list[str]:
    name = fold(name)
    name = re.sub(r"'s\b", "", name)
    return [t for t in re.split(r"[\s\-]+", name.lower().strip(" .,;:\"'")) if t]


def mentions(text: str, name: str) -> bool:
    """Is `name` written in `text`? Case-insensitive, whole tokens, with a
    hyphen and a space treated alike ("ARC-AGI-3" and "ARC AGI 3"), a hyphen
    the text leaves out ("Co-pilot" in "Copilot"), a possessive between
    words read as the attributive ("Apple's self-driving project" writes
    "Apple Self-driving Project"), and typography folded (see _readings).
    The hyphen and the possessive matter once a lowercase compound joins a
    name: name_spans splits a source's name at a possessive and never joins
    "Copilot", so without them a true sentence's joined name is nowhere in
    the source."""
    if not _norm_tokens(name):
        return False
    body = re.sub(r"'s\b", "", fold(name)).lower().strip(" .,;:\"'")
    parts = re.split(r"([\s\-]+)", body)
    pattern = re.compile(r"(?<![A-Za-z0-9])" + "".join(
        re.escape(p) if k % 2 == 0 else
        r"(?:'s)?[\s\-]+" if re.search(r"\s", p) else r"[\s\-]*"
        for k, p in enumerate(parts)) + r"(?![A-Za-z0-9])", re.I)
    return any(pattern.search(t) for t in _readings(text or ""))


# Baseline 3 deleted true sentences that wrote "Association of Flight
# Attendants" over a cited "AFA" the source defines. Three reviews narrowed
# what may count as another way of writing a name to this one case, because
# every looser rule let a wrong name through: initials the source never
# defined ("AI" for "Apple Intelligence"), a title or a state inferred from
# context (a mayor made governor, the wrong state's court), a plural ("NFL
# GMs" naming GM), an acronym inside another name ("ARC Prize Foundation"
# for "Alignment Research Center"), a long form matched without its capitals
# ("its own online safety act" for "the OSA"). The sentences those rules
# would have kept stay deleted: a veto that is wrong the other way is worse.

_CONNECTOR_WORDS = frozenset("of and for the on & de du la le von van".split())
# "Long Form (LF)" and "LF (Long Form)".
_LONG = r"((?:[A-Z][\w&'-]*\s+(?:(?:of|and|for|the|on|&)\s+)?){1,7}[A-Z][\w&'-]*)"
_DEFINED_RE = (re.compile(rf"(?<![\w-]){_LONG}\s+\(([A-Z][A-Z0-9&]{{1,9}})\)"),
               re.compile(rf"(?<![\w-])([A-Z][A-Z0-9&]{{1,9}})\s+\({_LONG}\)"))
_CAP_RUN_RE = re.compile(
    r"(?<![\w-])[A-Z][\w&'-]*(?:\s+(?:(?:of|and|for|the|on|&)\s+)?[A-Z][\w&'-]*)+")


def _initials(phrase: str) -> str:
    return "".join(w[0] for w in phrase.split() if w.lower() not in _CONNECTOR_WORDS)


def _trimmed_long(long_: str, short: str) -> str | None:
    """The trailing words of `long_` whose initials are `short`, or None."""
    words = long_.split()
    for i in range(len(words)):
        if words[i][0].isupper() and _initials(" ".join(words[i:])) == short:
            return " ".join(words[i:])
    return None


def acronym_pairs(texts: Iterable[str]) -> list[tuple[str, str]]:
    """(short, long) for each acronym the texts define, in either order, whose
    capitals are the initials of the long form. Dropped: an acronym of under
    three letters or a generic one (AI, US, EU); one whose initials ALSO
    belong to another capitalised phrase anywhere in the texts ("Air Force
    Association" beside "Association of Flight Attendants"), defined or not."""
    texts = [fold(t or "") for t in texts]
    found: dict[str, str] = {}
    for t in texts:
        for pattern, (li, si) in zip(_DEFINED_RE, ((1, 2), (2, 1))):
            for m in pattern.finditer(t):
                short = m.group(si)
                long_ = _trimmed_long(m.group(li), short)
                if long_:
                    found.setdefault(short, long_)
    out: list[tuple[str, str]] = []
    for short, long_ in found.items():
        if len(short) < 3 or short.lower() in _GENERIC:
            continue
        others = {" ".join(_norm_tokens(x)) for t in texts for m in _CAP_RUN_RE.finditer(t)
                  for x in [_trimmed_long(m.group(0), short)] if x}
        if others - {" ".join(_norm_tokens(long_))}:
            continue
        out.append((short, long_))
    return out


def _written_exactly(text: str, phrase: str) -> bool:
    """`phrase` as written, capitals and all, as whole words in `text`."""
    words = r"\s+".join(re.escape(w) for w in fold(phrase).split())
    return bool(re.search(rf"(?<![\w-]){words}(?:'s)?(?![\w-])", fold(text or "")))


def written_as_acronym(name: str, text: str, pairs: Iterable[tuple[str, str]]) -> bool:
    """Does `text` write `name` as the other half of a pair the source
    defines? The acronym must be a name of its own in `text` ("the AFA
    asked", never "WGA East"), and the long form must be written with its
    capitals ("Online Safety Act", never "its own online safety act")."""
    for short, long_ in pairs:
        if _same(name, long_) and short in names_in(text or ""):
            return True
        if fold(name).strip() == short and _written_exactly(text, long_):
            return True
    return False


_PRONOUNS = frozenset("he she they it we i you him her them us one someone "
                      "somebody".split())


def speaker_named(speaker: str, text: str) -> bool:
    """Is the person (or body) `speaker` describes named in `text`?

    A name in the speaker string counts when it is written in full, or, for a
    name of two or more words, by its LAST word (a surname: "Huang said").
    A first name alone ("Sam" for Sam Altman, shared with Sam Bankman-Fried)
    and a title alone ("chief executive") never count, and a pronoun is not
    a speaker at all. A speaker with no proper name in it ("a company
    spokesperson") must appear as written.
    """
    speaker = (speaker or "").strip()
    if not speaker or speaker.lower() in _PRONOUNS:
        return False
    found = names_in(speaker)
    if not found:
        return mentions(text, speaker)
    for name in found:
        if mentions(text, name):
            return True
        toks = name.split()
        last = toks[-1] if len(toks) >= 2 else ""
        if last and last.lower() not in _GENERIC and not _is_num(last) \
                and len(last) > 2 and mentions(text, last):
            return True
    return False


def expand(name: str, known: Iterable[str]) -> str:
    """A shorthand expanded to the longest known name it is a token-suffix
    of: an article introduces "Gemini Robotics ER 2" and then writes "ER 2"."""
    toks = _norm_tokens(name)
    best, best_len = name, len(toks)
    if not toks:
        return name
    for cand in known:
        ct = _norm_tokens(cand)
        if len(ct) > best_len and ct[-len(toks):] == toks:
            best, best_len = cand, len(ct)
    return best


def _same(a: str, b: str) -> bool:
    return _norm_tokens(a) == _norm_tokens(b)


def _shortening(a: str, b: str) -> bool:
    """One name is a leading prefix of the other: "Google" / "Google
    DeepMind". A shortening is not a near miss."""
    ta, tb = _norm_tokens(a), _norm_tokens(b)
    if not ta or not tb:
        return False
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    return long_[:len(short)] == short


# Places and their adjectives. A name that shares only one of these as its
# leading token with another shares a place, not a name: baseline 7 judged
# "California Supreme Court" a near miss of "California Anti-Death Penalty
# Coalition" and "English Rugby Football Union" one of "English Prem".
_PLACES = frozenset("""
alabama alaska arizona arkansas california colorado connecticut delaware florida
georgia hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland
massachusetts michigan minnesota mississippi missouri montana nebraska nevada ohio
oklahoma oregon pennsylvania tennessee texas utah vermont virginia washington
wisconsin wyoming
america american americas britain british england english scotland scottish wales
welsh ireland irish northern uk us usa europe european eu asia asian africa african
australia australian canada canadian mexico mexican brazil brazilian argentina
china chinese japan japanese korea korean india indian pakistan russia russian
ukraine ukrainian france french germany german italy italian spain spanish portugal
dutch netherlands belgium belgian swiss switzerland austria austrian sweden swedish
norway norwegian denmark danish finland finnish poland polish greece greek turkey
turkish israel israeli iran iranian iraq saudi egypt egyptian nigeria nigerian kenya
taiwan taiwanese singapore vietnam indonesia philippines thailand
london paris berlin tokyo beijing moscow brussels dublin edinburgh rome madrid
sydney toronto chicago boston seattle atlanta dallas houston miami denver phoenix
detroit oakland sacramento manhattan brooklyn hollywood
federal national state global international
""".split())


def place_led(a: str, b: str) -> bool:
    """Do `a` and `b` share ONLY a leading place word ("California Supreme
    Court" / "California Anti-Death Penalty Coalition")?"""
    ta, tb = _norm_tokens(a), _norm_tokens(b)
    if not ta or not tb or ta[0] != tb[0] or ta[0] not in _PLACES:
        return False
    return len(ta) < 2 or len(tb) < 2 or ta[1] != tb[1]


def near_miss(name: str, candidates: Iterable[str], *,
              known: Iterable[str] | None = None) -> str | None:
    """The candidate `name` nearly is, or None.

    None when the name (after expanding shorthand against `known`, which
    defaults to the candidates) IS one of the candidates, when it is only a
    shortening of one, or when it shares no leading token with any.
    """
    cands = [c for c in candidates if c]
    pool = list(known) if known is not None else cands
    claimed = expand(name, pool)
    expanded = [(c, expand(c, pool)) for c in cands]
    if any(_same(claimed, e) for _, e in expanded):
        return None
    ct = _norm_tokens(claimed)
    if not ct:
        return None
    for original, e in expanded:
        et = _norm_tokens(e)
        if not et or et[0] != ct[0]:
            continue
        if _shortening(claimed, e):
            continue
        return original
    return None


def _span_list(spans) -> list[Span]:
    if isinstance(spans, dict):
        return [spans[k] for k in sorted(spans)]
    return list(spans)


def figure_binding(figure_value, claimed_name: str, spans,
                   pairs: Iterable[tuple[str, str]] = ()) -> str | None:
    """Does the source attach this figure to `claimed_name`?

    `spans` are the spans to judge against (a list or {id: Span}). Takes the
    spans carrying the figure and returns a problem when the names used
    THERE include a near miss of the claimed name and not the name itself.
    None when no span carries the figure, when the claimed name (or a
    shortening of it) is used there, or when nothing there is near it.
    `pairs` are the acronyms the source defines (acronym_pairs): a span that
    writes the claimed name as its acronym uses the name. Without them,
    "the European Space Agency had contracts worth around €790m" was bound
    to "European Moon", because the span's "ESA" was not the name and its
    "Moon" expanded to a name in the next span.
    """
    figure = parse(figure_value) if not hasattr(figure_value, "value") else figure_value
    if figure is None or not (claimed_name or "").strip():
        return None
    span_list = _span_list(spans)
    known: list[str] = []
    for s in span_list:
        known.extend(names_in(s.text))
    claimed = expand(claimed_name, known)
    carrying = [s for s in span_list
                if any(licensed_by(figure, n) or licensed_by(n, figure)
                       for n in numbers_in(s.text) if n.kind in SOURCE_FIGURE_KINDS)]
    pairs = list(pairs)
    if pairs and any(written_as_acronym(claimed_name, s.text, pairs) for s in carrying):
        return None
    there: list[tuple[str, int]] = []
    for s in carrying:
        there.extend((expand(n, known), s.id) for n in names_in(s.text))
    if not there:
        return None
    for n, _ in there:
        if _same(claimed, n) or _shortening(claimed, n):
            return None
    miss = near_miss(claimed, [n for n, _ in there], known=known)
    if miss is None:
        return None
    span_id = next(sid for n, sid in there if n == miss)
    return (f"span {span_id} attributes {figure.raw or figure.value} to "
            f"{miss!r}, not to {claimed_name!r}")


if __name__ == "__main__":
    assert names_in("OpenAI Chief Executive Sam Altman said OpenAI Codex "
                    "resolves 90% of issues.") == ["OpenAI", "Sam Altman", "OpenAI Codex"], \
        names_in("OpenAI Chief Executive Sam Altman said OpenAI Codex resolves 90% of issues.")
    assert names_in("The model beat ARC-AGI-3 and GPT-5.6.") == ["ARC-AGI-3", "GPT-5.6"]
    assert names_in("Gemini Robotics ER 2 hits 90 percent.") == ["Gemini Robotics ER 2"]
    assert names_in("This is big. It ships. Meta and Grok disagree.") == ["Meta", "Grok"]
    assert names_in("AI-focused labs use torch.compile.") == []
    assert names_in("The tagline was Unleash Next-gen AI Magic.") == ["Unleash Next-gen AI Magic"]
    assert names_in("Meta's next-gen AI chips ship.") == ["Meta"]
    assert names_in("Google Vice-president Jane Doe said so.") == ["Google", "Jane Doe"]
    assert near_miss("Gemini Robotics 2", ["Gemini Robotics ER 2"]) == "Gemini Robotics ER 2"
    assert near_miss("ER 2", ["Gemini Robotics ER 2"]) is None
    assert near_miss("Google", ["Google DeepMind"]) is None
    assert place_led("California Supreme Court", "California Anti-Death Penalty Coalition")
    assert not place_led("Gemini Robotics 2", "Gemini Robotics ER 2")
    assert near_miss("Ars Technica", ["Gemini Robotics ER 2"]) is None
    spans = [Span(1, "Gemini Robotics 2 includes three models."),
             Span(2, "Gemini Robotics ER 2 identifies key moments with almost "
                     "90 percent accuracy.")]
    assert figure_binding("90%", "Gemini Robotics 2", spans)
    assert figure_binding("90%", "Gemini Robotics ER 2", spans) is None
    assert figure_binding("90%", "the robot", spans) is None
    assert speaker_named("Sundar Pichai, Google's chief executive", "Pichai said so.")
    assert not speaker_named("Sam Altman", "Sam Bankman-Fried said so.")
    assert not speaker_named("he", "he said so.")
    print("names OK")
