"""Deterministic checks on one extracted Fact, against its cited SOURCE
spans. Pure; never a model, never the fact sheet as evidence.

check_fact() records every check in fact.checks[name] = {"ok", "detail"} and
sets fact.ok = all BLOCKING checks pass. Correctness fails closed: a figure
that cannot be found, a quote that is not verbatim, a name that nearly
matches the source's, a status the source contradicts, or a claim that is
only vendor marketing ("extreme-codesigned" was promoted to a verified fact
in v1 and built into a script) all fail the fact.

Two checks were added for baseline 6, whose attribution audit traced 36 of
54 wrong credits to the fact's attribution field:
- voice (advisory): a fact in quoted or speech voice credited to anyone but
  the publisher must have that party SPEAKING in its own cited spans, by name
  bound to a crediting verb or by a word referring back to it ("he said",
  "the company says"). Replayed over 7,938 stored facts it fired on 117
  distinct texts: ~85 were wrong credits (OpenAI's narration credited to
  Asana, Stampli and Replit; Ars Technica's own voice credited to Apple and
  Google; Liquid AI's posts credited to Hugging Face) and ~30 were right
  (a news outlet narrating a third party's research over several
  paragraphs, a bulleted announcement, a speaker named five spans back).
  A veto must be right every time, so it only sends the fact back to the
  extractor once (stages.extract) and is recorded.
- references (blocking): a fact whose text leans on something outside it
  ("that claim", "after the piece was published", a pronoun subject, an
  unquoted first person). The extractor gets one redraft first.
"""

from __future__ import annotations

import re

from hyperfeed.checks import names as names_mod
from hyperfeed.checks import numbers, quotes, status
from hyperfeed.records import FACT_KINDS, STATUS_WORDS, VOICES, Fact, Span
from hyperfeed.text import spans as spanizer

BLOCKING_FACT_CHECKS = ("shape", "citations", "figures", "quote", "binding",
                        "near_miss", "status", "hedge", "marketing")
# Blocking too, but recorded only by checks added after facts were first
# stored, so their absence is not "unchecked" (checks.sentences requires
# every BLOCKING_FACT_CHECKS entry): an unresolvable reference ("that
# claim", "after the piece was published") withholds the fact. Replayed
# over 7,938 stored facts it fires on 48 (8 distinct texts), every one a
# referent outside the fact, and on none of 486 trial facts.
LATER_BLOCKING_FACT_CHECKS = ("references",)
# Recorded for the operator, never blocking: an extractor resolves "the
# company" to its name from context, so a name absent from the cited spans is
# not evidence of an error unless it nearly matches one that is there.
ADVISORY_FACT_CHECKS = ("names_unsourced", "attribution", "voice", "attribution_unbound",
                        "relative_time")

# A claim that is only these, with no number and nothing checkable behind it.
MARKETING_TERMS = frozenset("""
revolutionary groundbreaking game-changing gamechanging best-in-class
industry-leading world-class world-leading cutting-edge state-of-the-art
next-generation next-gen breakthrough unprecedented unparalleled unmatched
unrivaled unrivalled seamless seamlessly innovative innovation powerful
blazing blazing-fast lightning-fast incredible amazing stunning remarkable
transformative disruptive paradigm-shifting leading premier ultimate magical
extraordinary exceptional superior best greatest finest most advanced
first-of-its-kind one-of-a-kind visionary iconic legendary epic insanely
codesigned co-designed
""".split())
# Intensifier compounds coined in press releases: extreme-codesigned,
# ultra-efficient, hyper-optimised.
_COINED_RE = re.compile(r"\b(?:extreme|ultra|hyper|super|mega|giga)-[a-z]+\b", re.I)

_FILLER = frozenset("""
a an the of on in at to for from with by and or but its it is was were be
been being that this these those as into over under than then so has have
had their his her our your which who whom also very truly highly more most
now new its it's what all any both each such can will would could may might
says said say claims claimed claim calls called call describes described
touts touted boasts boasted promises promised offers offered offer delivers
delivered deliver provides provided provide features featured feature brings
brought bring represents represent makes made make enables enable according
company firm product platform solution system
""".split())


def _set(fact: Fact, name: str, ok: bool, detail: str) -> None:
    fact.checks[name] = {"ok": bool(ok), "detail": detail}


def _neighbours(spans: dict[int, Span], ids: list[int], window: int = 1) -> list[Span]:
    want = {i + d for i in ids for d in range(-window, window + 1)}
    return [spans[i] for i in sorted(want) if i in spans]


_PRONOUN_SAID_RE = re.compile(
    r"\b(?:he|she|they)\s+(?:also\s+)?(?:said|says|added|adds|told|tells|wrote|writes|"
    r"noted|notes|explained|explains|continued|argued|argues|warned|warns|replied)\b|"
    r"\b(?:said|says|added|adds|wrote|writes)\s+(?:he|she|they)\b", re.I)
SPEAKER_LOOKBACK = 5


_QUOTE_MARKS_RE = re.compile(r'["\u201c\u201d]')
QUOTE_MAX_SPANS = 5


def _quote_extent(spans: dict[int, Span], where: int) -> tuple[int, int]:
    """The spans a quotation runs across, from the one that opens it to the
    one that closes it. A reporter's multi-sentence quote opens in one span
    and closes several later, and the attribution sits at either end."""
    def marks(i: int) -> int:
        return len(_QUOTE_MARKS_RE.findall(spans[i].text)) if i in spans else 0
    first = where
    if marks(where) % 2 == 0:            # no unbalanced mark here: a middle span
        for i in range(where - 1, where - QUOTE_MAX_SPANS, -1):
            if i not in spans:
                break
            if marks(i) % 2 == 1:
                first = i
                break
            if marks(i):
                break
    last = first
    if marks(first) % 2 == 1:
        for i in range(first + 1, first + QUOTE_MAX_SPANS):
            if i not in spans:
                break
            last = i
            if marks(i) % 2 == 1:
                break
        else:
            last = first
    return first, max(last, where)


def speaker_in_reach(speaker: str, spans: dict[int, Span], where: int) -> bool:
    """Is `speaker` the one the source credits with the quote in span `where`?

    The quote's own extent is found first (it may open spans before `where`
    and close spans after). The speaker counts when named in that extent or
    the span either side of it. Or: the quote is credited there to a PRONOUN
    ("...," she said), and the nearest earlier span that names anyone names
    the speaker. Reporters name a speaker once and then write "she said";
    baseline 4 withheld 15 of 80 quotes, most of them one of these two ways.
    The nearest-name rule is what keeps a quote from being handed to a
    person named earlier when someone else was named since.
    """
    first, last = _quote_extent(spans, where)
    reach = [spans[i] for i in range(first - 1, last + 2) if i in spans]
    if any(names_mod.speaker_named(speaker, s.text) for s in reach):
        return True
    if not any(_PRONOUN_SAID_RE.search(s.text) for s in reach):
        return False
    for j in range(first - 1, first - 1 - SPEAKER_LOOKBACK, -1):
        if j not in spans:
            continue
        text = spans[j].text
        if names_mod.speaker_named(speaker, text):
            return True
        # Anyone else named since is the nearer antecedent. An acronym (the
        # BBC, NTSB) is an organisation, and words inside quotation marks are
        # what someone said, not who is speaking.
        outside = re.sub(r"[\"\u201c][^\"\u201d]*[\"\u201d]", " ", text)
        if any(not n.isupper() for n in names_mod.names_in(outside)):
            return False
    return False


# ---------------------------------------------------------------- voice

# Verbs that credit a claim to whoever is their subject: speech, writing,
# belief, estimate, finding. "announced" is deliberately absent: "Apple
# announced two chips: ... the M5 Ultra, now the most powerful chip in the
# lineup" has Apple announce the chips and Ars Technica rank them, and
# baseline 6 shipped "Apple says" for that ranking in every sample.
_CREDIT_VERBS = (
    r"(?:said|says|say|saying|told|tells|tell|added|adds|noted|notes|note|argued|argues"
    r"|argue|arguing|warned|warns|warn|warning|wrote|writes|write|explained|explains"
    r"|claimed|claims|claim|claiming|acknowledged|acknowledges|stated|states|insisted"
    r"|insists|believes|believed|believe|pointed\s+out|points\s+out|suggested|suggests"
    r"|suggest|cautioned|cautions|admitted|admits|predicted|predicts|predict|recalled"
    r"|recalls|thinks|think|thought|estimated|estimates|estimate|expects|expect|hopes"
    r"|hope|hoped|reported|reports|report|described|describes|describe|calls|called"
    r"|call|confirmed|confirms|denied|denies|deny|disputed|disputes|dispute|maintains"
    r"|maintained|contends|contended|agreed|agrees|concluded|concludes|found|finds"
    r"|find|feels|felt|feel|fears|feared|worries|worried|considers|considered|touted"
    r"|touts|boasts|boasted|promised|promises|projected|projects|forecast|forecasts"
    r"|reckons|reckoned|asserted|asserts|alleged|alleges|accused|accuses|testified"
    r"|posted|tweeted|shared|blamed|blames|praised|praises|criticized|criticised"
    r"|questioned|questions|disagreed|disagrees|countered|responded|replied|answered"
    r"|announced\s+that|showed|shows|show|measured|calculated|project|asked|urged"
    r"|documented|documents|revealed|reveals|discovered|uncovered|detailed|details|flagged"
    r"|flags|identified|indicated|indicates|suspected|suspects|suspect|determined|recorded"
    r"|records|counted|mocked|mocks|joked|jokes|quipped|deadpanned|teased|ridiculed|framed"
    r"|frames|frame|pitched|pitches|presented|presents|hailed|hails|insisted|conceded"
    r"|concedes|emphasi[sz]ed|stressed|highlighted|highlights|observed|observes|added)")
# Between a party and its verb: an appositive (", the company's CTO,"), an
# auxiliary or adverb ("has long argued"), or the words naming who spoke for
# it ("a spokesperson for Meta said", "Meta spokesperson Andy Stone said",
# "OpenAI's own testing found", "Apple said in a statement").
_VOICE_NOUNS = (
    r"(?:spokes(?:person|woman|man|people)|representatives?|officials?|executives?|chief"
    r"|ceo|cto|cfo|coo|founder|co-?founder|president|director|head|chair(?:man|woman)?"
    r"|researchers?|scientists?|analysts?|engineers?|economists?|team|lawyers?|attorneys?"
    r"|staff|leadership|statement|blog|post|report|filing|paper|study|survey|data"
    r"|analysis|testing|tests|evaluations?|benchmarks?|estimates?|figures|numbers"
    r"|website|announcement|press|release|own|internal|new|latest|of|for|at|the|its"
    r"|their|and|in|a|an|annual|recent|research|letter|complaint|lawsuit|suit|memo"
    r"|documents?|model|models|administration|government|department|ministry|office"
    r"|campaign|company|firm|agency|union|court|board|council|committee|police|army"
    r"|military|investigation|inquiry|probe|review|audit|records|policy|policies|rules"
    r"|guidelines|count|security|economic|forecasters)")
_SPEAKER_AFTER_RE = re.compile(
    rf"^(?:['’]s)?(?:\s*\([^)]{{1,40}}\))?(?:\s*,[^.;:]{{1,120}}?,)?(?:\s+(?:[A-Z][\w.&'’-]*|(?i:{_VOICE_NOUNS}))){{0,4}}?"
    rf"(?:\s+(?:has|have|had|also|once|later|then|again|long|now|still|previously|publicly"
    rf"|privately|repeatedly|did|does|do|would|will|could|may|might|not|is|are|was|were"
    rf"|been|n['’]t|[a-z]+ly))*\s+{_CREDIT_VERBS}\b")
_SPEAKER_BEFORE_RE = re.compile(
    rf"(?:(?:(?:[,\"”:]|^)\s*(?i:{_CREDIT_VERBS}))(?:\s+(?:(?i:{_VOICE_NOUNS})"
    rf"|[A-Z][\w.&'’-]*)){{0,5}}|\b(?i:according\s+to|per)(?:\s+[\w’'-]+){{0,6}})\s+$")
_SPEAKER_WORDS_RE = re.compile(r"^['’]s\s+(?:own\s+)?(?:words|view|account|telling|estimate|count"
                               r"|estimates|figures|numbers|data|testing|tests|benchmarks?"
                               r"|evaluations?|analysis|study|survey|report|research)\b", re.I)
# A speaker referred back to: "..., he said", "the company says", "They know".
_REFERRING = (r"(?:he|she|they|it|we|i|the\s+(?:\w+\s+)?(?:company|firm|startup|agency|group"
              r"|organi[sz]ation|department|ministry|government|court|lab|laboratory|team"
              r"|maker|chipmaker|automaker|carrier|airline|network|studio|club|league|union"
              r"|council|board|office|campaign|researchers|authors|scientists|study|report"
              r"|paper|spokes(?:person|woman|man)|executive|official|officials|source"
              r"|sources|outlet|publication|newspaper|bank|lender|insurer|retailer"
              r"|developer|platform|service|school|university|hospital|police|prosecutors"
              r"|regulator|watchdog|administration|senator|governor|president|minister"
              r"|mayor|judge|coach|manager|player|band|singer|actor|director|author"
              r"|journalist|reporter|expert|experts|analyst|analysts|host|hosts|comedian"
              r"|writer|columnist|creators?|firm))")
_REFERRING_SPEECH_RE = re.compile(
    rf"\b{_REFERRING}(?:\s+(?:has|have|had|also|once|later|then|again|long|now|still"
    rf"|did|does|do|would|will|not|is|are|was|were|n['’]t|[a-z]+ly))*\s+{_CREDIT_VERBS}\b"
    rf"|(?:[,\"”]\s*){_CREDIT_VERBS}\s+(?:he|she|they|the\s+\w+)\b"
    rf"|\baccording\s+to\s+(?:him|her|them|it|the\s+\w+)\b"
    rf"|\b(?:read|reads|said|says)\s+(?:a|the|its|their)\s+(?:\w+\s+)?(?:statement|post"
    rf"|release|letter|filing|announcement)\b|\b(?:in|from)\s+(?:a|the|its|their)\s+"
    rf"(?:\w+\s+)?statement\b", re.I)
_PERSONAL_REFERRING_RE = re.compile(
    rf"\b(?:he|she)(?:\s+(?:has|have|had|also|once|later|then|again|long|now|still|did"
    rf"|does|would|will|not|is|was|n['’]t|[a-z]+ly))*\s+{_CREDIT_VERBS}\b"
    rf"|(?:[,\"”]\s*){_CREDIT_VERBS}\s+(?:he|she)\b|\baccording\s+to\s+(?:him|her)\b", re.I)
_FIRST_SINGULAR_SPEECH_RE = re.compile(r"\b(?:I|I['’]m|I['’]ve|I['’]d|I['’]ll)\s|\b(?:me|my)\b")
_FIRST_PERSON_ANY_RE = re.compile(r"\b(?:I|we|We|our|Our|us|me|my|My)\b")
REFERRING_LOOKBACK = 3


# A party described rather than named ("Stanford researchers", "a former
# Schatz staffer") speaks through its head noun ("the researchers found").
_ROLE_NOUN_RE = re.compile(r"^[a-z]{3,}(?:ers?|ors?|ists?|ians?|ants?|ents?|ees?|men|man"
                           r"|people|staff|team|group|officials?)$")


def _party_forms(party: str, pairs: list[tuple[str, str]] = ()) -> list[str]:
    """The ways a source may write the party: each name in it, a multi-word
    name's last word (a surname, never a first name or a title alone), the
    other half of an acronym the source defines, the initials of a
    multi-word organisation, and a described party's role nouns."""
    whole = re.sub(r"\s*\([^)]*\)", "", party).strip()
    forms: list[str] = [whole]
    caps = [t for t in re.findall(r"[A-Za-z][\w&'’-]*", whole)
            if t[:1].isupper() and t.lower() != "the"]
    if len(caps) >= 2 and len(caps) == len([t for t in whole.split() if t[:1].isupper()]):
        forms.append("".join(t[0] for t in caps))
    for form in names_mod.names_in(party) or [whole]:
        forms.append(form)
        toks = form.split()
        if len(toks) >= 2 and len(toks[-1]) > 2 and toks[-1][0].isupper():
            forms.append(toks[-1])
        for short, long_ in pairs:
            if names_mod._same(form, long_):
                forms.append(short)
            elif names_mod.fold(form).strip() == short:
                forms.append(long_)
    forms += [t for t in re.findall(r"[A-Za-z]+", party) if _ROLE_NOUN_RE.match(t.lower())]
    return list(dict.fromkeys(f for f in forms if f.strip()))


def _party_mentions(party: str, text: str, pairs: list[tuple[str, str]] = (),
                    first_names: bool = False) -> list[tuple[int, int]]:
    """Where `text` writes the party, in any of _party_forms; with
    first_names, a person's first name too (a customer story names "Will
    Daney" once and then has "Will estimates")."""
    out: list[tuple[int, int]] = []
    folded = names_mod.fold(text)
    forms = _party_forms(party, pairs)
    if first_names:
        toks = party.split()
        if len(toks) == 2 and all(t[:1].isupper() and t[1:].islower() for t in toks):
            forms.append(toks[0])
    for c in forms:
        words = [t for t in re.split(r"[\s\-]+", names_mod.fold(c).strip()) if t]
        # Initials and acronyms match by case: "FT", never "ft".
        flags = 0 if c.isupper() else re.I
        pat = re.compile(r"(?<![\w-])" + r"[\s\-]+".join(map(re.escape, words))
                         + r"(?![\w-])", flags)
        out += [(m.start(), m.end()) for m in pat.finditer(folded)]
    return out


def _named_speaker(party: str, text: str, pairs: list[tuple[str, str]] = (),
                   first_names: bool = False) -> bool:
    """Does `text` bind the party, by name, to a verb that credits a claim?"""
    folded = names_mod.fold(text)
    for start, end in _party_mentions(party, folded, pairs, first_names):
        if _SPEAKER_AFTER_RE.match(folded[end:]) or _SPEAKER_WORDS_RE.match(folded[end:]) \
                or _SPEAKER_BEFORE_RE.search(folded[:start]):
            return True
    return False


def _unquoted(text: str) -> str:
    return re.sub(r"[\"\u201c][^\"\u201d]*[\"\u201d]", " ", text)


def party_speaks(party: str, spans: dict[int, Span], cited: list[int], *,
                 first_party: bool = False) -> bool:
    """Is `party` the one a cited span shows saying, claiming, estimating or
    believing something? By name, bound to a crediting verb; or by a word
    referring back ("he said", "the company says", "read a statement") when
    the party is named in that span or one of the REFERRING_LOOKBACK spans
    before it; or by a first person singular ("I think") when the article
    names the party at all, because an interview or a column speaks as its
    author. In a first-party post only a person may be referred back to:
    "the company believes" in OpenAI's post about Asana is OpenAI telling
    the reader what Asana believes, and "Asana says" turned that into a
    statement Asana never made."""
    referring = _PERSONAL_REFERRING_RE if first_party else _REFERRING_SPEECH_RE
    pairs = names_mod.acronym_pairs(s.text for s in spans.values())
    # A first name speaks for a person only once the article has given the
    # whole name somewhere.
    known = any(names_mod.mentions(s.text, party) for k, s in spans.items() if k != 0)
    for i in sorted(set(cited)):
        span = spans.get(i)
        if span is None:
            continue
        if _named_speaker(party, span.text, pairs, first_names=known):
            return True
        plain = _unquoted(span.text)
        if referring.search(plain):
            window = [spans[j].text for j in range(i - REFERRING_LOOKBACK, i + 1)
                      if j in spans and j != 0]
            if any(_party_mentions(party, t, pairs) for t in window):
                return True
        if first_party:
            continue
        # Inside a quotation that runs across spans, or an interview: the
        # speaker is whoever the nearby text names.
        window = [spans[j].text for j in range(i - REFERRING_LOOKBACK, i + 1)
                  if j in spans and j != 0]
        quoting = _FIRST_PERSON_ANY_RE.search(span.text) or _QUOTE_MARKS_RE.search(span.text)
        if quoting and any(_party_mentions(party, t, pairs) for t in window):
            return True
        if _FIRST_SINGULAR_SPEECH_RE.search(span.text) and any(
                _party_mentions(party, s.text, pairs) for k, s in spans.items() if k != 0):
            return True
    return False


def is_publisher(party: str, spans: dict[int, Span]) -> bool:
    byline = spans.get(0)
    return bool(byline and party and names_mod.speaker_named(party, byline.text))


def voice_problems(fact: Fact, spans: dict[int, Span], *, first_party: bool = False) -> list[str]:
    """The fact's voice against its attribution and its cited spans.

    Fact-internal consistency first (a voice that credits someone names who;
    none credits no one; the publisher's voice is credited to the publisher
    in a first-party post). Then, for speech and quoted voices credited to
    anyone but the publisher, the party must be the one SPEAKING in the
    fact's own cited spans: mentioned is not enough, and the +/-1 window the
    other checks use is not either, because the misattributions baseline 6
    shipped all had the party named next door."""
    voice = fact.voice
    party = (fact.attribution or "").strip()
    if voice not in VOICES:
        return [] if not voice else [f"unknown voice {voice!r}"]
    if voice == "none":
        return [f"voice none credits no one, yet the attribution is {party!r}"] if party else []
    if not party:
        return [f"voice {voice} needs the party it is credited to"]
    publisher = is_publisher(party, spans)
    if voice == "publisher":
        if first_party and not publisher and 0 in spans:
            return [f"the article's own narration belongs to its publisher "
                    f"({spans[0].text}), not {party!r}"]
        return []
    if publisher:
        return []
    cited = list(fact.span_ids)
    if voice == "quoted" and fact.quote:
        # The quote check owns a quote: it finds the speaker by the quote
        # (and blocks the fact when it cannot). The party need only be that
        # speaker; a party other than the speaker must be shown speaking.
        quote_check = fact.checks.get("quote") or {}
        if not quote_check.get("ok", True):
            return []
        if fact.speaker and (names_mod.speaker_named(party, fact.speaker)
                             or names_mod.speaker_named(fact.speaker, party)):
            return []
    if party_speaks(party, spans, cited, first_party=first_party):
        return []
    how = "quoted" if voice == "quoted" else "saying or believing it"
    return [f"{party!r} is not the one the cited spans show {how}; credit the claim to "
            f"whoever the cited sentences give as its speaker, or to the article's own "
            f"voice when it says the claim itself"]


# The party is still the one speaking later in the same sentence ("James
# Maynard, who has won the Fields Medal, the highest prize in mathematics,
# who said"). Verbs of speech and belief only: "Apple announced two new
# chips: ..., the M5 Ultra, now the most powerful" is Ars Technica's claim.
_SAID_LATER_RE = re.compile(
    r"[^.;!?]{0,160}?\b(?:said|says|told|tells|claims|claimed|believes|believed|thinks"
    r"|thought|argues|argued|wrote|writes|estimates|estimated|predicts|predicted|expects"
    r"|expected|hopes|hoped|warns|warned|insists|insisted|reckons|contends)\b", re.I)


def credit_dropped(old: Fact, new: Fact, spans: dict[int, Span]) -> str | None:
    """A redraft that turns a quoted or speech fact into one credited to no
    one, when the source does not support dropping the credit. The voice
    check misfires on about a quarter of the correct credits it rejects (a
    speaker behind a nested appositive, a bulleted announcement), and a
    redraft told it was wrong may simply drop the credit: trial 2 replaced
    "Hart believes" credited to Robert Hart with the same words in voice
    none. Refused when the corrected text still has someone speaking, or when
    a span it cites names the old party ahead of a crediting verb in the same
    sentence."""
    if old.voice not in ("speech", "quoted") or (new.voice != "none" and new.attribution):
        return None
    party = (old.attribution or old.speaker or "").strip()
    text = _unquoted(new.text or "")
    for n in names_mod.names_in(text) + ([party] if party else []):
        if _named_speaker(n, text):
            return f"the corrected text still has {n!r} saying it, credited to no one"
    if not party:
        return None
    pairs = names_mod.acronym_pairs(s.text for s in spans.values())
    for i in new.span_ids:
        span = spans.get(i)
        if span is None or i == 0:
            continue
        folded = names_mod.fold(span.text)
        for start, end in _party_mentions(party, folded, pairs):
            if _SAID_LATER_RE.match(folded[end:]):
                return f"span {i} still shows {party!r} saying it"
    return None


# A fact must stand on its own: the writer sees it without its neighbours.
# "One of the papers says it builds on two researchers' progress, and that
# claim was later changed" (ai-math f8) shipped in all three samples reading
# as the paper's acknowledgement retracted, when the article says OpenAI's
# own claim was. Each pattern names something only an outside sentence can
# identify.
_CLAIM_REFERENT_RE = re.compile(
    r"\b(?:that|this|these|those)\s+(?:(?P<claim>claim|claims|statement|statements"
    r"|assertion|assertions|remark|remarks|comment|comments|argument|arguments"
    r"|accusation|allegation)|(?P<figure>figure|figures|estimate|estimates|number"
    r"|numbers))\b", re.I)
# What, earlier in the same fact, a "that claim" or "that figure" can point
# at: someone saying something, or a number. "OpenAI said Astra solved ten
# problems and later revised that claim to eight" stands on its own. The
# cost, accepted because a veto must be right every time: ai-math's "One of
# the papers says it builds on two researchers' progress, and that claim was
# later changed" also reads as self-contained, though the article's changed
# claim was OpenAI's. Its wrongness is the claim's, not a dangling reference.
_CLAIM_SOURCE_RE = re.compile(
    rf"\b(?:{_CREDIT_VERBS}|announc\w+|accus\w+|alleg\w+|found|finds|show\w*|promis\w+)\b",
    re.I)


def _referent_inside(m: re.Match, text: str) -> bool:
    before = text[:m.start()]
    if m.group("figure"):
        return bool(re.search(r"\d", before) or numbers.numbers_in(before))
    return bool(_CLAIM_SOURCE_RE.search(before))


_REFERENCE_RES = (
    ("a claim referred back to", _CLAIM_REFERENT_RE),
    # Not an episode, a podcast or an interview: those are often the news
    # itself ("The episode was released on Netflix on Friday").
    ("the article itself as an event", re.compile(
        r"\b(?:the|this)\s+(?:piece|article|post|story|blog\s+post)\s+(?:was|is|went"
        r"|had\s+been|has\s+been)\s+(?:first\s+)?(?:published|posted|updated|live|out)\b",
        re.I)),
    ("a pronoun subject", re.compile(
        r"^\W*(?:(?:He|She|They)\s+(?:is|was|are|were|has|have|had|said|says|know|knows"
        r"|did|does|do|will|would|can|could|may|might)|It\s+(?:said|says|added|told)"
        r"|(?:That|This)\s+(?:is|was)\s+(?:a|an|the|not|why|what|how|because))\b")),
)
# Lowercase anywhere; capitalised only where a sentence starts, because a
# capitalised "My" mid-sentence is a title ("That's My Jam").
_FIRST_PERSON_RE = re.compile(r"(?:^\W*(?:We|Our|My)\b|\b(?:we|our|us|me|my|ours)\b)(?!['’-])")
# "I" is a speaker only before a verb, and never after a capitalised word:
# a roman numeral or an initial is not one ("Schedule I to", "Phase I
# trial", "World War I and", "Charles I was", "Title I schools", and in
# lowercase "type I diabetes", "part I of").
_I_RE = re.compile(r"(?<![\w’'-])I\s+([a-z][\w’'-]*)")
_I_VERBS = frozenset("""am was have had do did don't didn't can can't cannot could will
would should shall may might must think thought believe believed know knew feel felt
want say said see saw mean meant hope wrote write told tell asked ask went go got get
found find started love like need guess suspect worry also really never just still
actually always often only even probably personally spent made make took take came
come became use tried try wish expect agree disagree remember call understand
understood decided learned learnt heard hear looked look spoke speak argue argued
""".split())


def _first_person_i(text: str) -> str | None:
    for m in _I_RE.finditer(text):
        prev = re.findall(r"[\w’'.-]+", text[:m.start()])
        if prev and prev[-1][:1].isupper():
            continue
        word = m.group(1).lower()
        if word in _I_VERBS or (word.endswith("ed") and len(word) > 4):
            return m.group(0).strip()
    return None
_SINGLE_QUOTED_RE = re.compile(r"(?<![\w’'])[‘'][^‘’'\n]*(?:[’'](?=[\w])[^‘’'\n]*)*[’'](?![\w])")


def reference_problems(fact: Fact) -> list[str]:
    """Words in the fact's text whose referent lies outside the fact."""
    text = _SINGLE_QUOTED_RE.sub(" ", _unquoted(fact.text or ""))
    if fact.quote:
        text = text.replace(fact.quote, " ")
    out = []
    for what, pattern in _REFERENCE_RES:
        m = next((m for m in pattern.finditer(text)
                  if pattern is not _CLAIM_REFERENT_RE or not _referent_inside(m, text)), None)
        if m:
            out.append(f"{what} ({m.group(0).strip()!r}) whose referent is outside the fact")
    if not (fact.quote or fact.kind == "quote"):
        m = _FIRST_PERSON_RE.search(text)
        first = m.group(0) if m else _first_person_i(text)
        if first:
            out.append(f"first person ({first!r}) outside a quotation: name who it is")
    return out


# ------------------------------------------------------------ relative_time
# A time said relative to the article's own date is wrong on the day the
# briefing plays: baseline 7 spoke "tomorrow" (BBC business), "the week
# before last" (Oakland, every sample) and "will go on to charge" for a
# charge already brought (Trump timeline, 3 of 3 samples). Day- and
# week-scale words only: "this year" and "last month" stay true for weeks.
_RELATIVE_TIME_RE = re.compile(
    r"\b(?:today|tonight|tomorrow|yesterday|this\s+(?:morning|afternoon|evening|weekend)"
    r"|(?:this|last|next|past)\s+week(?:end)?|the\s+(?:week|day)\s+(?:before|after)\s+(?:last|next)"
    r"|(?:earlier|later)\s+this\s+week|the\s+day\s+after\s+tomorrow|last\s+night"
    r"|will\s+go\s+on\s+to)\b", re.I)


def relative_time_problems(fact: Fact) -> list[str]:
    """Day- and week-scale times relative to the article's date in the
    fact's own words (a quotation is the speaker's and is left alone), and
    a past event narrated in the future ("will go on to")."""
    text = _SINGLE_QUOTED_RE.sub(" ", _unquoted(fact.text or ""))
    if fact.quote:
        text = text.replace(fact.quote, " ")
    found = list(dict.fromkeys(m.group(0).lower() for m in _RELATIVE_TIME_RE.finditer(text)
                               if not _in_proper_name(text, m)))
    if not found:
        return []
    return [f"time relative to the article's date ({', '.join(found)}): drop that relative time "
            f"and keep every name as written, and write a past event in the past tense"]


def _in_proper_name(text: str, m: re.Match) -> bool:
    """A day word that is part of a name (USA Today, The Tonight Show, the
    Today programme): capitalised anywhere but a sentence's start."""
    return m.group(0)[:1].isupper() and not re.search(r"(?:^|[.!?:;—–\"“]\s*)$", text[:m.start()])


def _comparable_numbers(text: str) -> list[numbers.Number]:
    return [n for n in numbers.numbers_in(text) if n.kind in numbers.SOURCE_FIGURE_KINDS]


def _figure_problems(fact: Fact, cited: list[Span], spans: dict[int, Span]) -> list[str]:
    problems: list[str] = []
    pool = [(s.id, n) for s in cited for n in _comparable_numbers(s.text)]
    elsewhere = [(s.id, n) for s in spans.values() if s not in cited
                 for n in _comparable_numbers(s.text)]

    def where_else(n) -> str:
        ids = sorted({sid for sid, m in elsewhere if numbers.licensed_by(n, m)})
        return f" (found in uncited span {ids[0]})" if ids else ""

    for fig in fact.figures:
        n = numbers.parse(fig.value, fig.unit)
        if n is None:
            hay = " ".join(quotes.canonical(s.text) for s in cited)
            if quotes.canonical(fig.value) and quotes.canonical(fig.value) in hay:
                continue
            problems.append(f"figure {fig.value!r} is not a number and is not "
                            "written in the cited spans")
            continue
        if n.kind not in ("figure", "count"):
            # A year, date or version listed as a figure: the same kind with
            # the same value must be in the cited spans ("2025" is not 2,025).
            if not any(m.kind == n.kind and m.value == n.value
                       for s in cited for m in numbers.numbers_in(s.text)):
                problems.append(f"{n.kind} {fig.value!r} is not in the cited spans")
            continue
        if not any(numbers.licensed_by(n, m) for _, m in pool):
            problems.append(f"figure {fig.value!r}{' ' + fig.unit if fig.unit else ''} "
                            f"is not in the cited spans{where_else(n)}")
    for n in numbers.figures_in(fact.text):
        if not any(numbers.licensed_by(n, m) for _, m in pool):
            problems.append(f"{n.raw!r} in the fact text is not in the cited "
                            f"spans{where_else(n)}")
    return problems


def _marketing_only(fact: Fact) -> str | None:
    if fact.quote or fact.figures or numbers.figures_in(fact.text):
        return None
    text = fact.text or ""
    low = text.lower().replace("’", "'")
    hits = [t for t in MARKETING_TERMS if re.search(rf"(?<![\w-]){re.escape(t)}(?![\w-])", low)]
    hits += [m.group(0).lower() for m in _COINED_RE.finditer(text)]
    if not hits:
        return None
    name_tokens: set[str] = set()
    for n in names_mod.names_in(text) + list(fact.names):
        name_tokens.update(re.split(r"[\s\-]+", n.lower()))
    words = re.findall(r"[a-z][a-z'\-]*", low)
    content = [w for w in words if w not in _FILLER and w not in MARKETING_TERMS
               and w not in name_tokens and not _COINED_RE.fullmatch(w)
               and not any(w.startswith(h) for h in hits)]
    if len(content) <= 1:
        return (f"only marketing language ({', '.join(sorted(set(hits)))}) with "
                f"nothing checkable behind it")
    return None


def _quote_found(quote: str, cited: list[Span]) -> int | None:
    """The first span holding the quote verbatim, or None. An article breaks a
    long quotation to say who is speaking ("... finance laws," said X. "At no
    point ..."), so a quote of several sentences is also verbatim when each
    sentence is, in spans that follow one another, and each after the first
    begins its span: "The threat is over" is not found in "I would not say the
    threat is over". That the second span is the same speaker is not checked."""
    where = quotes.quote_in(quote, cited)
    if where is not None:
        return where
    parts = spanizer.split(quote)
    found = [quotes.quote_in(p, cited) for p in parts]
    texts = {s.id: quotes.canonical(s.text).lower() for s in cited}
    if len(found) > 1 and None not in found and all(0 <= b - a <= 1 for a, b in zip(found, found[1:])) \
            and all(texts[i].startswith(quotes.canonical(p).lower()) for p, i in zip(parts[1:], found[1:])):
        return found[0]
    return None


def check_fact(fact: Fact, spans: dict[int, Span], *, first_party: bool = False) -> Fact:
    """Run every deterministic check on `fact` against `spans` (the whole
    source's spans, by id). Mutates and returns the fact. `first_party`: the
    extractor read the article as its publisher writing about itself."""
    fact.checks = {k: v for k, v in fact.checks.items()
                   if k not in BLOCKING_FACT_CHECKS + LATER_BLOCKING_FACT_CHECKS
                   + ADVISORY_FACT_CHECKS}

    shape = []
    if not (fact.text or "").strip():
        shape.append("empty text")
    if fact.kind not in FACT_KINDS:
        shape.append(f"unknown kind {fact.kind!r}")
    if fact.status not in STATUS_WORDS:
        shape.append(f"unknown status {fact.status!r}")
    _set(fact, "shape", not shape, "; ".join(shape) or "ok")

    missing = [i for i in fact.span_ids if i not in spans]
    if not fact.span_ids:
        _set(fact, "citations", False, "cites no span")
    elif missing:
        _set(fact, "citations", False, f"cites spans that do not exist: {missing}")
    else:
        _set(fact, "citations", True, f"cites {sorted(set(fact.span_ids))}")
    cited = [spans[i] for i in sorted(set(fact.span_ids)) if i in spans]
    cited_texts = [s.text for s in cited]

    if not cited:
        for name in ("figures", "quote", "binding", "near_miss", "status", "hedge"):
            _set(fact, name, False, "nothing cited to check against")
    else:
        problems = _figure_problems(fact, cited, spans)
        _set(fact, "figures", not problems, "; ".join(problems) or "ok")

        if fact.quote or fact.kind == "quote":
            if not (fact.quote or "").strip():
                _set(fact, "quote", False, "a quote fact with no quoted words")
            else:
                where = _quote_found(fact.quote, cited)
                if where is None:
                    _set(fact, "quote", False, "not verbatim in the cited spans: "
                         + quotes.explain_miss(fact.quote, " ".join(cited_texts)))
                elif not (fact.speaker or "").strip():
                    _set(fact, "quote", False, "the quote has no speaker")
                elif not speaker_in_reach(fact.speaker, spans, where):
                    _set(fact, "quote", False,
                         f"{fact.speaker!r} is not named in span {where} or "
                         "its neighbours")
                else:
                    _set(fact, "quote", True, f"verbatim in span {where}")
        else:
            _set(fact, "quote", True, "no quote")

        binding = []
        for fig in fact.figures:
            if fig.name:
                p = names_mod.figure_binding(numbers.parse(fig.value, fig.unit)
                                             or fig.value, fig.name, cited)
                if p:
                    binding.append(p)
        text_names = names_mod.names_in(fact.text)
        for n in numbers.figures_in(fact.text):
            for name in text_names:
                p = names_mod.figure_binding(n, name, cited)
                if p and p not in binding:
                    binding.append(p)
        _set(fact, "binding", not binding, "; ".join(binding) or "ok")

        known = [n for s in spans.values() for n in names_mod.names_in(s.text)]
        there = [n for t in cited_texts for n in names_mod.names_in(t)]
        joined = " ".join(cited_texts)
        claimed = list(dict.fromkeys(list(fact.names) + text_names
                                     + [f.name for f in fact.figures if f.name]))
        # A fact that uses both names has not written one for the other.
        others = [n for n in there if not names_mod.mentions(fact.text, n)]
        misses, absent = [], []
        for name in claimed:
            full = names_mod.expand(name, known)
            if names_mod.mentions(joined, name) or names_mod.mentions(joined, full) \
                    or any(names_mod.expand(t, known).lower() == full.lower() for t in there):
                continue
            miss = names_mod.near_miss(name, others, known=known)
            if miss:
                misses.append(f"{name!r} is not in the cited spans, which name {miss!r}")
            else:
                absent.append(name)
        _set(fact, "near_miss", not misses, "; ".join(misses) or "ok")
        _set(fact, "names_unsourced", not absent,
             f"not named in the cited spans: {absent}" if absent else "ok")

        conflict = status.status_conflict(fact.status if fact.status in STATUS_WORDS
                                          else "", cited_texts,
                                          claimed_text=fact.text)
        _set(fact, "status", conflict is None, conflict or "ok")

        # The extractor is told to copy hedges; this checks that it did,
        # because a fact made certain is a sentence made certain downstream.
        upgrade = status.hedge_upgrade(fact.text, [x.text for x in _neighbours(spans, fact.span_ids)])
        _set(fact, "hedge", upgrade is None, upgrade or "ok")

        if fact.attribution:
            near = " ".join(x.text for x in _neighbours(spans, fact.span_ids, window=2))
            if 0 in spans:                      # the byline: the publisher's own claims
                near += " " + spans[0].text
            named = names_mod.speaker_named(fact.attribution, near)
            _set(fact, "attribution", named,
                 "ok" if named else f"{fact.attribution!r} is not named within two "
                                    f"sentences of the cited spans")

        if fact.voice:                          # "" = extracted before voice existed
            problems = voice_problems(fact, spans, first_party=first_party)
            _set(fact, "voice", not problems, "; ".join(problems) or "ok")

        if fact.voice in ("speech", "quoted", "publisher"):
            # fix7/sourcing: one fact merged from two clauses and filed under
            # the party speaking in one, or a source's words folded into the
            # writer's own voice (advisory: it sends the fact back).
            from hyperfeed.checks import credit
            unbound = credit.fact_attribution_unbound(fact, spans) \
                or credit.fact_voice_absorbed(fact, spans)
            _set(fact, "attribution_unbound", not unbound, "; ".join(unbound) or "ok")

    rel = relative_time_problems(fact)
    _set(fact, "relative_time", not rel, "; ".join(rel) or "ok")

    refs = reference_problems(fact)
    _set(fact, "references", not refs, "; ".join(refs) or "ok")

    marketing = _marketing_only(fact)
    _set(fact, "marketing", marketing is None, marketing or "ok")

    fact.ok = all(fact.checks[name]["ok"] for name in BLOCKING_FACT_CHECKS
                  + LATER_BLOCKING_FACT_CHECKS if name in fact.checks)
    return fact


if __name__ == "__main__":
    from hyperfeed.records import Figure
    spans = {1: Span(1, "Gemini Robotics 2 includes three models."),
             2: Span(2, "Gemini Robotics ER 2 identifies key moments with almost "
                        "90 percent accuracy."),
             3: Span(3, "Nvidia calls the Vera Rubin platform extreme-codesigned."),
             4: Span(4, "“We are shipping it now,” said Jensen Huang.")}
    good = check_fact(Fact("f1", "Gemini Robotics ER 2 identifies key moments with "
                           "almost 90% accuracy.", "figure", [2],
                           figures=[Figure("90%", "%", "Gemini Robotics ER 2")]), spans)
    assert good.ok, good.checks
    bad = check_fact(Fact("f2", "Gemini Robotics 2 identifies key moments with 90% "
                          "accuracy.", "figure", [2]), spans)
    assert not bad.ok and not bad.checks["binding"]["ok"], bad.checks
    hype = check_fact(Fact("f3", "Nvidia says Vera Rubin is extreme-codesigned.",
                           "claim", [3]), spans)
    assert not hype.ok and not hype.checks["marketing"]["ok"], hype.checks
    q = check_fact(Fact("f4", "Huang said they are shipping it now.", "quote", [4],
                        status="shipped", quote="We are shipping it now",
                        speaker="Jensen Huang"), spans)
    assert q.ok, q.checks
    print("facts OK")
