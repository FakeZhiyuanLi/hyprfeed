"""credit_swap: a sentence credits a claim to a party its cited source
sentences do not credit with it. Pure. ADVISORY.

Granite reads a credit frame as decoration: "Oakland Roots argues that the
uprooting says a lot..." (a columnist's argument; the club argues nothing)
failed FactCG at 0.25 and Granite rescued it, and so did "Mark Rubinstein
reckons the market ... could grow to $1 trillion", which the source gives as
Blackstone's estimate that Rubinstein only reports ("Blackstone ... reckons
...," writes Rubinstein). Eight of baseline 6's 146 rescues were wrong, and
every one put the claim on the wrong party or changed its scope.

Two rules, both read from the CITED spans (never the window, never the fact
sheet alone: the extractor credited Ars Technica's own voice to Google, and
the cited span says nothing about Google):

  party: the sentence binds a name to a speech or belief verb ("P says",
  "P reckons", ", said P", "according to P"), and nothing credits P with it:
  P is not shown speaking in a cited span, not mentioned in one that a cited
  fact credits to P, not the publisher or an author the source names, and
  not tied by the source to someone who speaks in a cited span ("LinkedIn
  says" over its chief product officer's words). A cited span that reports
  speech by pronoun or title ("..., the company said") lends its credit to
  whoever the cited facts credit. A quote cited one span away from its
  speaker counts too.
  stance: the sentence gives P a belief or forecast verb (reckons, believes,
  expects, estimates, predicts...), the cited spans use that same verb, and
  never with P as its subject: P reports a view someone else holds.

Read as the same party, so the check stays quiet: a surname or first name
of one full name the source writes ("Will" and "Daney" for Will Daney), an
organisation and the person the source titles with it ("Jefferies analyst
Edison Lee", "EU competition chief Teresa Ribera"), a nominal subject ("the
company expects" under a CEO's "said") for the stance rule, and a few
government bodies under their other names (_ALIASES). A cited span whose
nominal or first-person speaker the cited fact's own text resolves ("the company believes",
fact: "Asana believes") credits that party.

  dropped holder: the sentence has P SAY a claim (no stance verb), P is
  shown reporting it in a cited span, and that span gives the claim to a
  named holder Q ("Blackstone ... reckons ...," writes Rubinstein) whom the
  sentence leaves out: "Mark Rubinstein says the market could grow".

ADVISORY because it is not right every time (a party credited through a
paragraph-level frame the cited span does not repeat is a true credit it
cannot see). Its one effect, in stages/verify.py: it is recorded on a line
FactCG failed, and the repair is told. It barred Granite's rescue of such a
line until the reader, which can judge a credit, replaced Granite.

fix7/sourcing adds two checks here, each replayed over every kept headline,
bullet and spoken line of every stored run (see their sections below):
attribution_unbound (a party credited with words the article says in its
own voice or credits to someone else) and column_outlet_credit (a signed
column's argument credited to its outlet). Each blocks only on its proof
tier; the rest is advisory, because the frames are read by regexes and a
phrasing no stored run held ("X announced on Tuesday that", "That's
according to X") was read as the narrator's voice in review.
fact_attribution_unbound is the same reading applied to one extracted
fact, advisory there: it sends a merged fact back to the extractor once."""

from __future__ import annotations

import re
from collections.abc import Sequence

from hyperfeed.checks import names as names_mod
from hyperfeed.checks.sentences import (_PRONOUN_SPEECH_RE, _affiliated, _authored,
                                        _same_person, _speech_bound, _unquoted)
from hyperfeed.records import BYLINE_SPAN_ID, Fact, Span, byline_genre

# Belief and forecast verbs: the subject HOLDS the view. Report verbs (says,
# writes, notes, according to) only pass a view on, so a stance verb moved
# onto the reporter changes whose view it is.
_STANCE = {
    "reckon": "reckons|reckon|reckoned",
    "believe": "believes|believe|believed",
    "think": "thinks|think|thought",
    "expect": "expects|expect|expected",
    "estimate": "estimates|estimate|estimated",
    "predict": "predicts|predict|predicted",
    "forecast": "forecasts|forecast|forecasted",
    "hope": "hopes|hope|hoped",
    "fear": "fears|fear|feared",
    "suspect": "suspects|suspect|suspected",
    "doubt": "doubts|doubt|doubted",
    "project": "projects|projected",
    "anticipate": "anticipates|anticipate|anticipated",
}
_STANCE_FORMS = {f: lemma for lemma, forms in _STANCE.items() for f in forms.split("|")}
_STANCE_ALT = "|".join(sorted(_STANCE_FORMS, key=len, reverse=True))
# "P reckons", "P, the CTO, reckons", "P also expects", "P has long believed".
_STANCE_AFTER_RE = re.compile(
    rf"^(?:\s*,[^,.;:]{{1,90}},)?(?:\s+(?:has|have|had|also|now|still|once|later|long"
    rf"|[a-z]+ly))*\s+({_STANCE_ALT})\b(?!\s+tanks?\b)")
# Speech verbs _speech_bound does not know, credited the same way.
_MORE_SPEECH = (r"(?:reports|reported|estimates|estimated|expects|expected|reckons|reckoned"
                r"|hopes|hoped|fears|feared|forecasts|forecast|projects|projected|describes"
                r"|described|calls|called|says|said|quipped|quips|joked|jokes"
                r"|tweeted|tweets|replied|replies|responded|responds|countered|counters"
                r"|conceded|concedes|stressed|stresses|emphasi[sz]ed|emphasi[sz]es|remarked"
                r"|remarks|wondered|added|adds|told|wrote|writes|saying|telling|noting"
                r"|arguing|warning|writing|claiming|insisting|explaining)")
# "the developer, P, warning that": a name in apposition, then a gerund.
_APPOS_GERUND_RE = re.compile(r"^\s*,\s+(?:saying|telling|noting|arguing|warning|writing|claiming"
                              r"|insisting|explaining)\b")
# ', quipped P' and 'P quipped.' the way _speech_bound reads ', said P'.
_MORE_BEFORE_RE = re.compile(rf"(?:[,\"”]\s*{_MORE_SPEECH}|\baccording\s+to\s+the)\s+$", re.I)
_MORE_AFTER_RE = re.compile(
    rf"^(?:\s*,[^,.;:]{{1,90}},)?(?:\s+(?:has|have|had|also|once|later|then|again|long"
    rf"|[a-z]+ly))*\s+{_MORE_SPEECH}\b")
# Speech whose speaker is a title or a pronoun: "the company said", "said a
# spokesperson", "according to the firm".
_NOMINAL_SPEECH_RE = re.compile(
    r"\b(?:the|a|an|its|their|his|her)\s+(?:[\w-]+\s+){0,3}?(?:company|firm|startup|lab"
    r"|group|team|maker|spokes(?:person|man|woman)|representative|official|executive|ceo"
    r"|founder|researchers?|authors?|study|report|paper|organi[sz]ation|agency|union"
    r"|league|club|government|department|ministry|office|campaign|airline|bank|developer"
    r"|carrier|regulator|court|police|board)\s+(?:has\s+|also\s+)?(?:said|says|told|added"
    r"|adds|noted|notes|wrote|writes|explained|claimed|claims|stated|states|argued|argues"
    r"|believes|estimates|expects|reported|reports|warned|warns|announced)\b"
    r"|\b(?:said|says|told|added|noted|wrote)\s+(?:the|a|an)\s+(?:[\w-]+\s+){0,3}?"
    r"(?:company|firm|spokes(?:person|man|woman)|representative|official|executive)\b"
    r"|\baccording\s+to\s+(?:the|a|an|its)\s+(?:[\w-]+\s+){0,3}?(?:company|firm|startup"
    r"|lab|group|team|study|report|paper|researchers?|agency|organi[sz]ation|union)\b",
    re.I)
# "P is the author of ...", "P is a columnist for ...": the source names P
# as the writer of its own text, so its unattributed voice is P's.
_AUTHOR_BIO_AFTER_RE = re.compile(
    r"^\s+(?:is|was)\s+(?:the|a|an)\s+(?:[\w’'-]+\s+){0,3}?(?:author|columnist|writer"
    r"|journalist|reporter|contributor|correspondent|editor|critic|essayist)\b", re.I)
# First person in a cited span: the span reports its speaker's own words.
# "US" (the country) and a roman numeral "I" are not first person: lowercase
# "us" only, and "I" only before a lowercase word ("World War I and" aside).
_FIRST_PERSON_RE = re.compile(r"\b(?:[Ww]e|[Oo]ur|[Mm]y|us)\b|\bI(?:['’](?:m|ve|d|ll))?\s+[a-z]")
_NUMERAL_BEFORE_I_RE = re.compile(r"\b(?:War|Phase|Type|Class|Part|Chapter|Title|Article|Level"
                                  r"|Stage|Tier|Section|Volume|Season|Series|Act|Book|Gen|Mark|Henry"
                                  r"|George|Charles|Elizabeth|Edward|James|William|Louis)\s+$")


def _first_person(text: str) -> bool:
    for m in _FIRST_PERSON_RE.finditer(text):
        if m.group(0).startswith("I") and _NUMERAL_BEFORE_I_RE.search(text[:m.start()]):
            continue
        return True
    return False


# "Christian Perez claimed a shock 3-1 victory": a win, not a claim.
_CLAIMED_THING_RE = re.compile(
    r"^(?:\s+(?:has|have|had|also|then|later|again|[a-z]+ly))*\s+claim(?:s|ed|ing)?\s+"
    r"(?:(?:a|an|the|his|her|their|its|this|that|another|[\w'’.-]+)\s+){0,4}?"
    r"(?:victory|victories|win|wins|title|titles|crown|prize|medal|medals|gold|silver|bronze"
    r"|seat|seats|spot|place|lead|point|points|trophy|championship|pole|lives|life|record"
    r"|honou?rs|award|scalp|draw|sweep|double|treble|share|stake|top)\b", re.I)
# The same body under another name. Kept short and by hand: a match only
# keeps the check quiet.
_ALIASES = (frozenset({"pentagon", "defense department", "department of defense", "dod",
                       "defence department", "department of war", "war department"}),
            frozenset({"european commission", "eu", "european union"}))
# Double quotes only: a curly single quote is far more often an apostrophe.
_QUOTE_MARK_RE = re.compile(r"[\"“”]")
# "P has found", "Anthropic and P have also disclosed": the cited span has P
# itself make the finding or the report public.
_DISCLOSE_AFTER_RE = re.compile(
    r"^(?:\s*,[^,.;:]{1,90},)?(?:\s+(?:has|have|had|also|now|recently|previously|first))*\s+"
    r"(?:found|finds|discovered|discovers|disclosed|discloses|revealed|reveals|confirmed"
    r"|confirms|reported|reports|published|publishes|announced|announces|shared|shares"
    r"|detailed|details|unveiled|unveils|released|releases)\b", re.I)


def credit_bound(text: str) -> list[tuple[str, str | None]]:
    """(name, stance lemma or None) for every name `text` credits a claim to,
    outside quotation marks: "P says", ", said P", "according to P", "P
    reckons"."""
    plain = _unquoted(text)
    out: list[tuple[str, str | None]] = []
    bound = set(_speech_bound(plain))
    for n in names_mod.name_spans(plain):
        after = plain[n.end:]
        if re.match(r"['’]s\b", after) or _CLAIMED_THING_RE.match(after) \
                or re.search(r"\b(?:at|of|from|with|for)\s+(?:the\s+)?$", plain[:n.start], re.I):
            # A win, not a claim; or a name inside a title ("Suren Thiru at
            # ICAEW said": Thiru speaks).
            continue
        m = _STANCE_AFTER_RE.match(after)
        if m:
            out.append((n.text, _STANCE_FORMS[m.group(1).lower()]))
        elif n.text in bound or _MORE_AFTER_RE.match(after):
            out.append((n.text, None))
    return out


def _initials(name: str) -> str:
    return "".join(w[0] for w in re.findall(r"[A-Za-z][\w&'’-]*", name)
                   if w[0].isupper() and w.lower() != "the")


def _norm(name: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", re.sub(r"^the\s+", "", (name or "").lower())))


class _Ctx:
    """What the source says about names: acronym pairs it defines, and every
    name of two or more words it writes (so "Will" and "Daney" can be read as
    one person)."""

    def __init__(self, spans: Sequence[Span]):
        texts = [s.text for s in spans]
        self.pairs = names_mod.acronym_pairs(texts)
        self.full = {n.text for t in texts for n in names_mod.name_spans(t)
                     if len(n.text.split()) >= 2}
        self.spans = list(spans)


def _same_party(a: str, b: str, ctx: _Ctx) -> bool:
    """The same person or body, written another way: a surname, a leading
    shortening, an acronym the source defines, initials ("FT" for the
    Financial Times, which the source need not define), the first name and the
    surname of one full name the source writes, or a listed alias. Loose on purpose: a match only
    keeps the check quiet."""
    if not (a and b):
        return False
    for x, y in ((a, b), (b, a)):
        if re.fullmatch(r"[A-Z]{2,6}", x.strip()) and _initials(y) == x.strip():
            return True
    na, nb = _norm(a), _norm(b)
    if any(na in g and nb in g for g in _ALIASES):
        return True
    if (_same_person(a, b) or names_mod.speaker_named(a, b) or names_mod.speaker_named(b, a)
            or names_mod._shortening(a, b) or names_mod.written_as_acronym(a, b, ctx.pairs)
            or names_mod.written_as_acronym(b, a, ctx.pairs)):
        return True
    # A first name and a surname of one full name ("Will" and "Daney").
    if len(na.split()) != 1 or len(nb.split()) != 1 or na == nb:
        return False
    return any({na, nb} == {t[0], t[-1]} for t in (_norm(f).split() for f in ctx.full)
               if 2 <= len(t) <= 3)


def _bound(text: str) -> list[str]:
    """Every name `text` credits anything to, quotes included: who speaks
    or holds a view in a source span."""
    out = list(_speech_bound(text))
    for n in names_mod.name_spans(text):
        after = text[n.end:]
        if n.text not in out and not re.match(r"['’]s\b", after) and (
                _STANCE_AFTER_RE.match(after) or _MORE_AFTER_RE.match(after)
                or _MORE_BEFORE_RE.search(text[:n.start])
                or (_APPOS_GERUND_RE.match(after) and re.search(r",\s*$", text[:n.start]))):
            out.append(n.text)
    return out


def _speaker_of_own(text: str) -> bool:
    """Does this span name or point at its own speaker?"""
    return bool(_bound(text) or _PRONOUN_SPEECH_RE.search(text) or _NOMINAL_SPEECH_RE.search(text))


_BETWEEN_STOP_RE = re.compile(rf"^(?:{_MORE_SPEECH}|and|or|but|that|to|than|according|per|while"
                              r"|whereas|not|versus|vs|nor|who|which)$", re.I)


def _titled(p: str, n: str, ctx: _Ctx) -> bool:
    """The source writes `p` in the title next to the person `n`: in front
    ("Jefferies analyst Edison Lee", "EU competition chief Teresa Ribera",
    "Economists at Goldman Sachs led by Jan Hatzius") with at most three
    words between, or after ("Sam Altman, OpenAI's chief executive,", "Will
    Daney at NVIDIA") within six words; never across a speech verb, a
    conjunction or a sentence break. The party rule also takes
    checks.sentences._affiliated (any span holding both), which is looser;
    the stance rules take only this."""
    for s in ctx.spans:
        for m in names_mod.name_spans(s.text):
            if not _same_party(m.text, n, ctx):
                continue
            words = re.findall(r"[\w’'&.-]+", re.split(r"[.;:!?]\s", s.text[:m.start])[-1])[-7:]
            for j in range(len(words), max(len(words) - 3, 0) - 1, -1):
                if any(_BETWEEN_STOP_RE.match(w) for w in words[j:]):
                    break
                for k in range(max(0, j - 4), j):
                    head = re.sub(r"['’]s$", "", " ".join(words[k:j]))
                    if words[k][:1].isupper() and _same_party(p, head, ctx):
                        return True
            after = re.findall(r"[\w’'&.-]+", re.split(r"[.;:!?](?:\s|$)", s.text[m.end:])[0])[:6]
            for k in range(len(after)):
                if _BETWEEN_STOP_RE.match(after[k]):
                    break
                for j in range(k + 1, min(len(after), k + 4) + 1):
                    head = re.sub(r"['’]s$", "", " ".join(after[k:j]))
                    if after[k][:1].isupper() and _same_party(p, head, ctx):
                        return True
    return False


# A nominal subject right before a stance verb: "the company expects".
_NOMINAL_SUBJECT_RE = re.compile(
    r"\b(?:the|a|an|its|their|his|her|our)\s+(?:[\w-]+\s+){0,3}?(?:company|firm|startup|lab"
    r"|group|team|maker|bank|business|economists?|analysts?|researchers?|executives?|board"
    r"|management|government|agency|department|ministry|airline|carrier|developer|club"
    r"|league|union|organi[sz]ation|study|report|paper)\s+(?:\w+ly\s+|also\s+|still\s+|now\s+"
    r"|has\s+|have\s+|had\s+|long\s+)*$", re.I)


def _holder(text: str, at: int) -> str | None:
    """Who holds the view of the stance verb at `at`: the last name before it
    in its span, or "" when that is undecidable here (a pronoun, a relative,
    a nominal subject, no name at all)."""
    before = text[:at]
    if re.search(r"\b(?:he|she|they|it|we|i|who)\s+(?:\w+ly\s+|also\s+|still\s+|now\s+"
                 r"|has\s+|have\s+|had\s+|long\s+)*$", before, re.I) \
            or _NOMINAL_SUBJECT_RE.search(before):
        return ""
    subject = None
    for n in names_mod.name_spans(before):
        subject = n.text
    return subject or ""


def _holds(p: str, lemma: str, texts: Sequence[str], ctx: _Ctx) -> bool | None:
    """Does any of `texts` use the stance verb `lemma` with `p` as its
    subject? None when no text uses the verb at all. An undecidable subject
    (_holder ""), the same party, or a person the source titles with p
    ("Microsoft CEO Satya Nadella estimates") is taken as p."""
    used = False
    for text in texts:
        for h in re.finditer(rf"\b(?:{_STANCE[lemma]})\b", text, re.I):
            used = True
            q = _holder(text, h.start())
            if not q or _same_party(p, q, ctx) or _titled(p, q, ctx) or _titled(q, p, ctx):
                return True
    return False if used else None


# "Blackstone has built a platform, and reckons ...": a stance verb in a
# second clause of the same subject.
_STANCE_COORD_RE = re.compile(
    rf"^\s+(?:has|have|had|is|are|was|were)?[^.;:“”\"]{{0,80}}?,?\s+and\s+(?:\w+ly\s+|also\s+)?"
    rf"(?:{'|'.join(f for f in _STANCE_FORMS if f.endswith(('s', 'ed')))})\b")


def _dropped_holder(p: str, texts: Sequence[str], sentence: str, ctx: _Ctx) -> str | None:
    """`p` is shown reporting in a cited span that binds a stance verb to
    another named holder (its subject: "Blackstone ... reckons"), not tied to
    p, whom `sentence` does not mention. Returns that holder."""
    for text in texts:
        if not any(_same_party(p, n, ctx) for n in _bound(text)):
            continue
        for n in names_mod.name_spans(text):
            after = text[n.end:]
            if re.match(r"['’]s\b", after) or not (_STANCE_AFTER_RE.match(after)
                                                   or _STANCE_COORD_RE.match(after)):
                continue
            q = n.text
            if not _same_party(p, q, ctx) and not _titled(p, q, ctx) and not _titled(q, p, ctx) \
                    and not any(_same_party(q, m.text, ctx) for m in names_mod.name_spans(sentence)):
                return q
    return None


def _discloses(p: str, texts: Sequence[str], ctx: _Ctx) -> bool:
    """A cited span has `p` itself find, report or reveal something, and
    credits no one else in it."""
    for t in texts:
        if any(not _same_party(p, n, ctx) for n in _bound(t)):
            continue
        for n in names_mod.name_spans(t):
            if _same_person(n.text, p) and _DISCLOSE_AFTER_RE.match(t[n.end:]):
                return True
    return False


def _bio_author(p: str, spans: Sequence[Span]) -> bool:
    """The source introduces `p` as a writer ("P is the author of...")."""
    for s in spans:
        for n in names_mod.name_spans(s.text):
            if _same_person(n.text, p) and _AUTHOR_BIO_AFTER_RE.match(s.text[n.end:]):
                return True
    return False


def _mentioned(p: str, texts: Sequence[str], ctx: _Ctx) -> bool:
    """`p` is written in one of `texts`, in full or as the same party
    ("quote from Maynard" for James Maynard)."""
    return any(names_mod.mentions(t, p) or any(_same_party(p, n.text, ctx)
                                               for n in names_mod.name_spans(t))
               for t in texts)


def credit_swap(text: str, cited_facts: Sequence[Fact], spans: dict[int, Span]) -> list[str]:
    """Why the credits in `text` are not the cited spans' credits; [] when
    they are (or when the sentence credits nobody). Advisory."""
    claims = credit_bound(text)
    if not claims or not cited_facts:
        return []
    cited = sorted({i for f in cited_facts for i in f.span_ids if i in spans and i != BYLINE_SPAN_ID})
    if not cited:
        return []
    cited_texts = [spans[i].text for i in cited]
    cited_text = " ".join(cited_texts)
    all_spans = [spans[k] for k in sorted(spans)]
    ctx = _Ctx(all_spans)
    byline = spans.get(BYLINE_SPAN_ID)
    credited = [w for f in cited_facts for w in (f.speaker, f.attribution)
                if w and w.strip() and w.strip().lower() not in names_mod._PRONOUNS]
    speaking = [n for t in cited_texts for n in _bound(t)]
    # A quote cited one span from its speaker: the speaker's span counts,
    # but only for a quote that does not name its own speaker.
    for i in cited:
        if _QUOTE_MARK_RE.search(spans[i].text) and not _speaker_of_own(spans[i].text):
            for j in (i - 1, i + 1):
                if j in spans and j != BYLINE_SPAN_ID and j not in cited:
                    speaking += _bound(spans[j].text)
    nominal = bool(_PRONOUN_SPEECH_RE.search(cited_text) or _NOMINAL_SPEECH_RE.search(cited_text))
    reported = nominal or _first_person(cited_text)
    out = []
    for p, lemma in claims:
        by_fact = any(_same_party(p, w, ctx) for w in credited)
        # A nominal or first-person speaker the cited fact's own text resolves,
        # with the same verb: span "the company believes", fact "Asana
        # believes"; span "When I took on the role...", fact "Gorman says".
        resolved = reported and any(_same_party(p, q, ctx) and fl == lemma
                                   for f in cited_facts for q, fl in credit_bound(f.text))
        ok = (any(_same_party(p, n, ctx) for n in speaking)
              or (by_fact and (_mentioned(p, cited_texts, ctx) or reported))
              or resolved
              or (byline is not None and names_mod.mentions(byline.text, p))
              or _discloses(p, cited_texts, ctx)
              or _authored(p, all_spans) or _bio_author(p, all_spans)
              or any(_affiliated(p, n, all_spans) or _titled(p, n, ctx) for n in speaking))
        if not ok:
            out.append(f"credits {p!r}, whom the cited source sentences do not credit with it")
            continue
        if lemma is not None and _holds(p, lemma, cited_texts, ctx) is False:
            out.append(f"has {p!r} hold a view the cited source sentences give to someone "
                       f"else ({lemma})")
            continue
        if lemma is None:
            q = _dropped_holder(p, cited_texts, text, ctx)
            if q:
                out.append(f"has {p!r} assert what the cited source sentences give as "
                           f"{q!r}'s view")
    return out


if __name__ == "__main__":
    spans = {0: Span(0, "This article was published by The Verge."),
             1: Span(1, "\u201cBlackstone has built a platform, and reckons the market could grow "
                        "to $1 trillion,\u201d writes Rubinstein."),
             2: Span(2, "The arm costs $4,200, the company said.")}
    f1 = Fact("f1", "Blackstone reckons the market could grow to $1 trillion.", "claim", [1],
              attribution="Mark Rubinstein")
    f2 = Fact("f2", "The arm costs $4,200.", "figure", [2], attribution="Harbor")
    assert credit_swap("Mark Rubinstein reckons the market could grow to $1 trillion.", [f1], spans)
    assert not credit_swap("Mark Rubinstein writes that Blackstone reckons the market could grow "
                           "to $1 trillion.", [f1], spans)
    assert not credit_swap("Harbor says the arm costs $4,200.", [f2], spans)
    assert credit_swap("Ada Moss says the arm costs $4,200.", [f2], spans)
    assert not credit_swap("The arm costs $4,200.", [f2], spans)
    print("credit OK")


# ======================================================== attribution_unbound
#
# A claim credited to a party P the article never has saying it: the words
# that carry the claim stand in the article's own voice, and P's name (or a
# word referring back to P) is not bound to them. Baseline 7's audit counted
# about 25 of its 70 wrong credits this way, and about 13 of its 35 extractor
# attribution errors were one fact merged from two clauses and filed under
# the party speaking in only one of them: "Federal law at the time barred
# ... $2,600 ..., and Kao estimated ..." shipped as "Kao said federal law at
# the time barred ...", and "Renee Good ... is shot and killed ..." (The
# Guardian's report) shipped as "Donald Trump says ..." in 3 of 3 samples.
#
# Read clause by clause, because a speech verb credits only the clause it
# governs: forward from the verb to the end of its sentence ("P said A, and
# B"), back to the sentence's start only from an attribution placed last
# (", P said."). Beyond the sentence, P's credit reaches a sentence that
# continues a paraphrase P began in the one before, a quotation's extent, a
# list P introduces, and a sentence a quotation right after it comments on
# ("Gemini has grown increasingly resistant." / "We can't attribute the
# change," the security firm said). The publisher, a column's author and a
# release's issuer own the article's voice, so crediting them is never
# unbound, and an interview has no narrator's voice at all.
#
# Conservative: when ANY clause of the article that carries enough of the
# claim is credited to P, or to a speaker the span leaves unnamed (a
# pronoun, a title, a quotation whose speaker is not found), there is no
# flag; and only clauses in the cited spans +/- the window can raise one.

_CLAUSE_SPLIT_RE = re.compile(r"\s*;\s+|\s+[—–-]{1,2}\s+|,\s+(?=(?:and|but|while|whereas|although"
                              r"|though|yet|so|even\s+as|as\s+well\s+as)\b)")
# Not a participle ("When crunching the numbers, the researchers found"):
# that clause has no subject of its own.
_LEADING_SUB_RE = re.compile(r"^\W*(?:While|Although|Though|Whereas|As|After|Before|Since|When"
                             r"|Despite|Even\s+as|Even\s+though|If|Unless|Because)\s+(?![a-z]+ing\b)"
                             r"[^,]{3,160},\s+")
# An attribution placed last reaches back over its sentence only when little
# follows its verb: ", Tom's Hardware reported." / "Kimmel explained, along
# with dozens of world leaders."
POSTPOSED_MAX_WORDS = 8
CLAIM_MIN_WORDS = 3
CLAIM_MIN_SHARE = 0.34
CLAIM_COVER_SHARE = 0.6
LIST_LOOKBACK = 12
_UNBOUND_STOP = frozenset("""
a an the and or but of to in on for with at by from as is are was were be been being it its
this that these those he she they his her their them we our you your not no so if than then
there here which who whom whose what when where why how all any some more most also just very
can could will would should may might must has have had do does did about into over after
before while only even still such own same other one two new now first last year years
""".split())
_SPEECH_ALT = (r"(?:said|says|say|saying|told|tells|added|adds|noted|notes|argued|argues|argue"
               r"|warned|warns|wrote|writes|explained|explains|claimed|claims|claim|stated|states"
               r"|believes|believed|believe|thinks|thought|estimated|estimates|estimate|expects"
               r"|expected|reported|reports|according|confirmed|confirms|announced|announces"
               r"|projects|projected|reckons|reckoned|predicts|predicted|insists|insisted"
               r"|acknowledged|acknowledges|suggested|suggests|revealed|reveals|found|finds)")
# "P opened the show with news that ...": a host relaying news is speaking.
_NEWS_THAT_RE = re.compile(r"^[^.;:!?]{0,80}?\b(?:with|on|in)\s+(?:the\s+)?(?:news|word|reports?"
                           r"|claims?|remarks?|comments?|a\s+(?:joke|monologue|segment|post|tweet"
                           r"|statement|video))\s+(?:that|about)\b", re.I)
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-•*–]\s|\d{1,2}[.)](?:\s|$))")
_PRONOUN_SUBJECT_RE = re.compile(r"\b(?:he|she|they|it|his|her|their|its)\b", re.I)
_SUBJECTLESS_RE = re.compile(r"^\W*(?:and|but|yet|while)\s+(?:also\s+|then\s+|later\s+)?"
                             r"(?!(?:the|this|that|these|those|its|his|her|their|a|an)\b)"
                             r"[a-z]+(?:ed|es|s)\b")


def _stem(w: str) -> str:
    return w[:5]


def _claim_words(text: str, drop: Sequence[str] = ()) -> set[str]:
    t = re.sub(r"[\"“”]", " ", text or "")
    for d in drop:
        if d:
            t = re.sub(r"(?<![\w-])" + re.escape(d) + r"(?![\w-])", " ", t, flags=re.I)
    t = re.sub(rf"\b{_SPEECH_ALT}\b", " ", t, flags=re.I)
    return {_stem(w) for w in re.findall(r"[a-z0-9][a-z0-9'’.-]*[a-z0-9]|[a-z0-9]", t.lower())
            if w not in _UNBOUND_STOP and len(w) > 2}


def _blank_quotes(text: str) -> str:
    """`text` with every character inside double quotation marks blanked and
    the marks kept, so positions still index the original."""
    out, inside = [], False
    for ch in text:
        if ch in "“”\"":
            inside = (ch == "“") or (ch == '"' and not inside)
            out.append(ch)
        else:
            out.append(" " if inside else ch)
    return "".join(out)


def _inside_quote(text: str, at: int) -> bool:
    return len(re.findall(r"[\"“”]", text[:at])) % 2 == 1


def clauses(text: str) -> list[tuple[int, int]]:
    """(start, end) of each clause of one sentence: split at a semicolon, a
    dash, a comma before a coordinating word, and after a leading
    subordinate clause ("While the House still needs to pass the bill, ...")."""
    cuts = [0]
    m = _LEADING_SUB_RE.match(text)
    if m:
        cuts.append(m.end())
    for m in _CLAUSE_SPLIT_RE.finditer(text):
        if m.start() > cuts[-1] and not _inside_quote(text, m.start()):
            cuts.append(m.end())
    cuts = sorted(set(cuts)) + [len(text)]
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if text[a:b].strip()]


def _tail_words(text: str, at: int) -> int:
    return len(re.findall(r"[\w’'-]+", text[at:]))


class _Frame:
    __slots__ = ("party", "start", "end", "postposed")

    def __init__(self, party, start, end, postposed):
        self.party, self.start, self.end, self.postposed = party, start, end, postposed


# An announcement that governs a CLAUSE: "P announced on Tuesday that ...",
# "P on Tuesday announced plans to ...", "P announced in a blog post it
# will ...". facts._CREDIT_VERBS keeps a bare "announced" out on purpose
# ("Apple announced two chips: ... the M5 Ultra, now the most powerful chip
# in the lineup" has Apple announce chips and Ars Technica rank them), so
# only a clause complement counts here, never a noun object. The adjuncts
# allowed between are time and venue words.
_ADJUNCT = (r"(?:on|in|at|during|this|last|late|early|earlier|a|an|its|his|her|their|the"
            r"|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day|today|yesterday|morning|afternoon"
            r"|evening|night|week|month|year|blog|post|statement|filing|regulatory|securities"
            r"|stock|exchange|news|conference|press|release|call|earnings|letter|video|interview"
            r"|memo|email|note|investors?|analysts?|shareholders?|employees?|staff|event|keynote"
            r"|website|social|media|X|LinkedIn|\d{1,2}(?:st|nd|rd|th)?"
            r"|(?:Jan|Feb|March|April|May|June|July|Aug|Sept?|Oct|Nov|Dec)\w*\.?|[a-z]+ly)")
_ANNOUNCE_AFTER_RE = re.compile(
    rf"^(?:['’]s)?(?:\s*,[^.;:]{{1,120}}?,)?(?:\s+{_ADJUNCT}|\s*,)*?"
    rf"\s+(?:has\s+|have\s+|had\s+|also\s+|now\s+)*(?:announced|announces|announce|disclosed"
    rf"|discloses|unveiled|unveils|declared|declares|confirmed|confirms|revealed|reveals)"
    rf"(?:\s+{_ADJUNCT}|\s*,)*?\s+(?:that\b|plans?\s+to\b|(?:it|they|he|she|we|the\s+(?:company"
    rf"|firm|group|agency|government|department))\s+(?:will|would|is|was|are|were|has|had"
    rf"|have|plans|planned|intends|intended|expects|expected|aims|aimed|could|can)\b)")


def _bound_after(plain: str, end: int) -> int | None:
    """Where the crediting verb after a party mention ends: "P said", "P's
    report says", "P opened the show with news that", "P finished 2025 with
    ... but expects"."""
    from hyperfeed.checks import facts as fc
    after = plain[end:]
    m = fc._SPEAKER_AFTER_RE.match(after) or fc._SPEAKER_WORDS_RE.match(after) \
        or _NEWS_THAT_RE.match(after) or _ANNOUNCE_AFTER_RE.match(after)
    if m:
        return end + m.end()
    # A second verb of the same subject: "The FAA finished ... but expects".
    sentence = re.split(r"[.;!?](?:\s|$)", after)[0][:160]
    c = re.search(rf"\b(?:and|but)\s+(?:also\s+|now\s+|still\s+)?(?:{fc._CREDIT_VERBS})\b",
                  sentence)
    if c and not names_mod.name_spans(sentence[:c.start()]):
        return end + c.end()
    return None


def _frames(text: str, party: str = "", ctx: "_Ctx | None" = None) -> list[_Frame]:
    """Every speech frame in one span, outside quotation marks: a name bound
    to a crediting verb (party = the name), a pronoun, title or nominal
    speaker (party = None: someone this span does not name), and, given
    `party`, every mention of it in any form the source uses (a role noun
    too: "archaeologists generally believed")."""
    from hyperfeed.checks import facts as fc
    plain = _blank_quotes(text)
    out: list[_Frame] = []

    def add(name: str, start: int, end: int) -> None:
        verb_end = _bound_after(plain, end)
        if verb_end is not None:
            post = start > 0 and re.search(r"[,”\"]\s*$", plain[:start]) is not None \
                and _tail_words(plain, verb_end) <= POSTPOSED_MAX_WORDS
            out.append(_Frame(name, start, verb_end, post))
            return
        b = fc._SPEAKER_BEFORE_RE.search(plain[:start])
        if b:
            # ", said P" closes the sentence it follows; "according to P," opens
            # it, and ", according to P." placed last closes it like ", said P"
            # (every clause before it: "A, and B, according to Bloomberg").
            opener = re.search(r"\b(?:according\s+to|per)\b", plain[b.start():start], re.I)
            post = _tail_words(plain, end) <= POSTPOSED_MAX_WORDS and (
                not opener or (b.start() > 0 and re.search(r"[,—–]\s*$", plain[:b.start()])
                               is not None and re.match(r"\s*(?:[.!?)]|,\s+(?:which|who|whose"
                                                        r"|the|a|an|an?\s+\w+)\b|\(|$)",
                                                        plain[end:]) is not None))
            out.append(_Frame(name, b.start(), end, post))

    for n in names_mod.name_spans(plain):
        add(n.text, n.start, n.end)
    if party and ctx is not None:
        for a, b in fc._party_mentions(party, plain, ctx.pairs):
            if not any(f.start <= a < f.end for f in out):
                add(party, a, b)
    for m in fc._REFERRING_SPEECH_RE.finditer(plain):
        if any(f.start <= m.start() < f.end for f in out):
            continue
        out.append(_Frame(None, m.start(), m.end(),
                          _tail_words(plain, m.end()) <= POSTPOSED_MAX_WORDS
                          and re.search(r"[,”\"]\s*$", plain[:m.start()]) is not None))
    return out


def _covering(a: int, b: int, frames: list[_Frame]) -> list[_Frame]:
    """The frames whose reach covers the clause [a, b) of their span: inside
    it, before it in the same sentence, or placed last after it."""
    return [f for f in frames
            if (a <= f.start < b) or f.end <= a or (f.start >= b and f.postposed)]


def _status(frames: Sequence[_Frame], p: str, ctx: "_Ctx") -> str:
    """Whose credit these frames give: "p", "unknown" (a speaker this span
    does not name), "other" (a named party that is not p), or ""."""
    if any(f.party is None for f in frames):
        return "unknown"
    if any(_same_party(p, f.party, ctx) or _titled(p, f.party, ctx) or _titled(f.party, p, ctx)
           for f in frames):
        return "p"
    return "other" if frames else ""


def _span_status(spans: dict[int, Span], i: int, p: str, ctx: "_Ctx") -> str:
    """How span i as a whole is spoken, from outside its own frames."""
    from hyperfeed.checks import facts as fc
    text = spans[i].text
    if fc._QUOTE_MARKS_RE.search(text) or _in_quotation(spans, i, ctx) \
            or _first_person(_blank_quotes(text)):
        # A quotation whose speaker this span names is that speaker's, even
        # when p is named in the sentence next to it (", said Mike Inacay,
        # Schatz's communications director" is not Kao's, though Kao was
        # named one sentence before).
        plain = _blank_quotes(text)
        frames = _frames(text, p, ctx)
        tags = [f for f in frames if re.search(r"[”\"]", plain[max(0, f.start - 3):f.start + 2])
                or re.search(r"[”\"][\s,]*(?:[a-z’']+\s+){0,4}$", plain[:f.start])
                or re.match(r"\s*[:,]?\s*[“\"]", plain[f.end:])]
        if tags and not any(f.party is None for f in frames) and _status(tags, p, ctx) == "other":
            return "other"
        return "p" if fc.speaker_in_reach(p, spans, i) else "unknown"
    if _LIST_ITEM_RE.match(text) or (i - 1 in spans and re.fullmatch(r"\s*\d{1,2}[.)]\s*",
                                                                       spans[i - 1].text)):
        # A list item: whoever introduces the list says it.
        for j in range(i - 1, i - 1 - LIST_LOOKBACK, -1):
            if j not in spans or j == BYLINE_SPAN_ID:
                break
            t = spans[j].text
            if _LIST_ITEM_RE.match(t) or re.fullmatch(r"\s*\d{1,2}[.)]\s*", t) \
                    or (j - 1 in spans and re.fullmatch(r"\s*\d{1,2}[.)]\s*", spans[j - 1].text)):
                continue
            if _party_written(p, t, ctx):
                return "p"
            return _status(_frames(t, p, ctx), p, ctx)
    prev = spans.get(i - 1)
    own = _frames(text, p, ctx)
    if prev is not None and i - 1 != BYLINE_SPAN_ID and re.search(r":\s*$", prev.text) \
            and _party_written(p, prev.text, ctx):
        # "In a filing, the Justice Department laid out its case:" introduces
        # the sentence after it as the party's.
        return "p"
    if prev is not None and i - 1 != BYLINE_SPAN_ID and not any(f.party for f in own):
        # A paraphrase run on from a speaker named in the sentence before,
        # unless this sentence names its own ("Supermicro has confirmed
        # changes." / "It also fired ..., Tom's Hardware reported.": the
        # firing is Tom's Hardware's).
        st = _status([f for f in _frames(prev.text, p, ctx) if not f.postposed], p, ctx)
        if st in ("p", "unknown"):
            return st
    nxt = spans.get(i + 1)
    if nxt is not None:
        frames = _frames(nxt.text, p, ctx)
        if _BACK_CREDIT_RE.match(nxt.text):
            # "That's according to IDC." / "So says IDC.": the sentence after
            # credits this one whole.
            if _party_written(p, nxt.text, ctx):
                return "p"
            st = _status(frames, p, ctx)
            if st:
                return st
        if re.match(r"^\W{0,3}[“\"]", nxt.text) and not own:
            # A quotation opening the next sentence comments on a sentence
            # that credits no one itself.
            st = _status(frames, p, ctx) or ("p" if fc.speaker_in_reach(p, spans, i + 1) else "")
            if st in ("p", "unknown"):
                return st
        opening = [f for f in frames if f.start <= 2
                   and not re.match(r"\W*(?:according\s+to|per)\b", nxt.text[f.start:], re.I)
                   and _tail_words(_blank_quotes(nxt.text), f.end) <= POSTPOSED_MAX_WORDS]
        st = _status(opening, p, ctx)
        if st:
            return st
    return ""


_BACK_CREDIT_RE = re.compile(
    r"^\W{0,3}(?:(?:That|This|These|Those|It|All\s+that|All\s+this)(?:['’]s|['’]re|\s+(?:is|was|are"
    r"|were))\s+(?:all\s+|also\s+|partly\s+|largely\s+|mostly\s+)?(?:according\s+to|per|from"
    r"|based\s+on|the\s+(?:finding|findings|conclusion|estimate|view|word|claim|account|verdict)"
    r"\s+of)\b|So\s+(?:says|said|say|claims|claimed|reports|reported)\b)", re.I)

QUOTE_LOOKBACK = 4


def _in_quotation(spans: dict[int, Span], i: int, ctx: "_Ctx") -> bool:
    """Span i (no quotation mark of its own) sits inside a quotation opened
    in an earlier span and not yet closed. An attribution between ("Huang
    said at the time.") ends it: extraction drops closing marks often
    enough that an unclosed mark alone would swallow the rest of a story."""
    for j in range(i - 1, i - 1 - QUOTE_LOOKBACK, -1):
        if j not in spans or j == BYLINE_SPAN_ID:
            return False
        t = spans[j].text
        marks = re.findall(r"[\"“”]", t)
        if marks:
            return len(marks) % 2 == 1 and marks[-1] in "“\""
        if any(f.party or f.party is None for f in _frames(t)):
            return False
    return False


def _party_written(p: str, text: str, ctx: "_Ctx") -> bool:
    from hyperfeed.checks import facts as fc
    return bool(fc._party_mentions(p, text, ctx.pairs)) or names_mod.speaker_named(p, text)


def _is_owner(p: str, spans: dict[int, Span]) -> bool:
    b = spans.get(BYLINE_SPAN_ID)
    return bool(b and p and (names_mod.speaker_named(p, b.text) or names_mod.mentions(b.text, p)))


def _party_tokens(p: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z][\w’'-]+", p) if t[:1].isupper()]


def unbound_parts(claim: str, p: str, spans: dict[int, Span], pool: Sequence[int],
                  ctx: "_Ctx", *, conservative: bool = True) -> dict | None:
    """Where the article carries `claim`, and whether p is bound there.

    None when the claim is found nowhere clearly enough, or when p is bound
    (or possibly bound) to a clause carrying it. Else {"tier", "where"}:
    where lists [span id, clause, how] for the clauses found in `pool`; how
    is "narrator" (no frame reaches the clause) or "other" (a named party
    other than p does). tier "span": p is not written in those spans;
    "clause": it is, but its verb's reach ends before the claim.
    `conservative` (spoken lines): a clause anywhere in the article that
    carries the claim and that p, or an unnamed speaker, reaches clears it.
    Otherwise (facts) the best-matching clause in `pool` decides."""
    drop = [p] + _party_tokens(p)
    words = _claim_words(claim, drop)
    if len(words) < CLAIM_MIN_WORDS:
        return None
    need = max(CLAIM_MIN_WORDS, CLAIM_MIN_SHARE * len(words))
    found = []
    ids = sorted(spans) if conservative else list(pool)
    for i in ids:
        if i not in spans or i == BYLINE_SPAN_ID:
            continue
        text = spans[i].text
        cl = [(a, b, words & _claim_words(text[a:b], drop)) for a, b in clauses(text)]
        # To CLEAR a claim, a clause sharing one of its figures and one more
        # word is enough ("the Stampli team estimates ... 243 ..."): a
        # shorter match there can only keep the check quiet.
        cl = [c for c in cl if len(c[2]) >= need or (
            conservative and len(c[2]) >= 2 and any(re.match(r"\d", w) for w in c[2]))]
        if not cl:
            continue
        frames = _frames(text, p, ctx)
        whole = _span_status(spans, i, p, ctx)
        for a, b, got in cl:
            st = _status(_covering(a, b, frames), p, ctx)
            how = ("unknown" if "unknown" in (st, whole) else "p" if "p" in (st, whole)
                   else "other" if "other" in (st, whole) else "narrator")
            found.append((len(got), i, a, b, how, got))
    if not found:
        return None
    found.sort(key=lambda x: (-x[0], x[1]))
    if conservative:
        if any(h in ("p", "unknown") for *_, h, _ in found):
            return None
        bad = [x for x in found if x[1] in set(pool) and x[0] >= need]
    else:
        if found[0][4] in ("p", "unknown"):
            return None
        bad = [found[0]]
    if not bad:
        return None
    covered = set().union(*(x[5] for x in bad))
    if len(covered) < CLAIM_COVER_SHARE * len(words):
        return None
    tier = "clause" if any(_party_written(p, spans[x[1]].text, ctx) for x in bad) else "span"
    return {"tier": tier, "strong": all(_strong(x, p, spans, ctx) for x in bad),
            "where": [[x[1], spans[x[1]].text[x[2]:x[3]].strip(), x[4]] for x in bad[:3]]}


def _strong(hit: tuple, p: str, spans: dict[int, Span], ctx: "_Ctx") -> bool:
    """Is this unbound clause proof, rather than a frame the reading missed?

    The reading of frames is a regex over open-ended phrasing ("announced on
    Tuesday that", "That's according to IDC"), so a clause can read as the
    narrator's only because P's frame went unrecognised. That cannot happen
    when P is written nowhere near it: not in the clause's sentence nor the
    one either side. The one near case that is proof is a merge: P's own
    frame is recognised in the same sentence, AFTER the clause, and governs
    a clause of its own ("Federal law at the time barred ..., and Kao
    estimated ..."). Everything else is advisory."""
    _n, i, a, b, how, _got = hit
    if how != "narrator":
        return False
    near = [j for j in (i - 1, i, i + 1) if j in spans and j != BYLINE_SPAN_ID]
    if not any(_party_written(p, spans[j].text, ctx) for j in near):
        return True
    if any(_party_written(p, spans[j].text, ctx) for j in near if j != i):
        return False
    from hyperfeed.checks import facts as fc
    own = [f for f in _frames(spans[i].text, p, ctx)
           if f.party and _same_party(p, f.party, ctx)]
    if not own:
        return False
    # Every mention of P in the sentence starts after the clause, and P's
    # frame is not placed last over it.
    marks = fc._party_mentions(p, _blank_quotes(spans[i].text), ctx.pairs)
    return all(f.start >= b and not f.postposed for f in own) and all(m[0] >= b for m in marks)


_CONFIRM_AFTER_RE = re.compile(r"^(?:\s+(?:has|have|had|also|now|later|publicly))*\s+"
                               r"(?:confirmed|confirms|acknowledged|acknowledges|admitted|admits)"
                               r"\b(?!\s+(?:the|a|an|its|his|her|their)\s+(?:appointment|deal|"
                               r"acquisition|nomination)\b)")


def _credited_parties(text: str, spans: dict[int, Span]) -> list[str]:
    """credit_bound's parties, less what is not a credit: "adds" with no
    reported clause after it ("Agentic Search adds a retrieval loop" is a
    feature), and a party credited jointly with the publisher ("OpenAI and
    AWS say they will keep working together" in OpenAI's own post)."""
    out = []
    plain = _unquoted(text)
    bound = [p for p, _lemma in credit_bound(text)]
    # "Supermicro has confirmed it fired ...": a confirmation credits its
    # clause too (baseline 7 shipped that for Tom's Hardware's report).
    for n in names_mod.name_spans(plain):
        if n.text not in bound and _CONFIRM_AFTER_RE.match(plain[n.end:]):
            bound.append(n.text)
    for p in bound:
        m = re.search(rf"(?<![\w-]){re.escape(p)}(?![\w-])", plain)
        after = plain[m.end():] if m else ""
        before = plain[:m.start()] if m else ""
        # Not a speaker: the subject of the reported clause (", said Europe
        # has made ...": the speaker is named before), or one place in a list
        # inside an appositive ("workers in Illinois, Indiana, Kansas and
        # Missouri, said ...").
        if re.search(r"\b(?:said|says|told|added|wrote|argued|noted)\s+$", before) \
                and not re.match(r"\s*(?:[,.;:!?)—–]|$)", after):
            continue
        if re.search(r"\b(?:in|of|from|at|across|and|including)\s+(?:[A-Z][\w.’'-]*,\s+)+$", before):
            continue
        if re.match(r"^\s+(?:also\s+)?add(?:s|ed)?\b(?!\s+(?:that|:)|\s*,)", after):
            continue
        joint = re.search(r"(?:^|\s)([A-Z][\w.&’'-]*(?:\s+[A-Z][\w.&’'-]*){0,3})\s+and\s+$", before) \
            or re.match(r"^\s+and\s+([A-Z][\w.&’'-]*(?:\s+[A-Z][\w.&’'-]*){0,3})", after)
        if joint and _is_owner(joint.group(1), spans):
            continue
        out.append(p)
    return out


def attribution_unbound(text: str, cited_facts: Sequence[Fact], spans: dict[int, Span],
                        window: int = 2) -> list[str]:
    """Spoken lines: each party `text` credits a claim to ("P says", ",
    said P", "according to P", "P reckons"), other than the publisher, a
    column's author or a release's issuer, that the article never binds to
    the clauses carrying the claim. Raised only from the cited facts' spans
    +/- `window`. [] when the line credits nobody, or the credit is bound.
    Every flag, strong or not: attribution_unbound_defects says which block."""
    return [why for why, _blocking in attribution_unbound_defects(text, cited_facts, spans, window)]


def attribution_unbound_defects(text: str, cited_facts: Sequence[Fact], spans: dict[int, Span],
                                window: int = 2) -> list[tuple[str, bool]]:
    """(why, blocking) for each flag attribution_unbound raises. BLOCKING
    only when every unbound clause is proof (_strong): the party is written
    nowhere near it, or its recognised frame governs another clause of the
    same sentence. A flag that could be a frame the regexes do not know
    ("X announced in a filing that", "That's according to X") is advisory:
    recorded, and it bars the reader's rescue of a FactCG fail."""
    if not cited_facts or byline_genre(spans.get(BYLINE_SPAN_ID)) == "interview":
        return []
    parties = _credited_parties(text, spans)
    if not parties:
        return []
    cited = sorted({i for f in cited_facts for i in f.span_ids if i in spans and i != BYLINE_SPAN_ID})
    if not cited:
        return []
    pool = sorted({i + d for i in cited for d in range(-window, window + 1)} & set(spans)
                  - {BYLINE_SPAN_ID})
    ctx = _Ctx([spans[k] for k in sorted(spans)])
    out = []
    for p in parties:
        if _is_owner(p, spans):
            continue
        got = unbound_parts(text, p, spans, pool, ctx, conservative=True)
        if got:
            where = "; ".join(f"[{i}] {how}: {t[:90]!r}" for i, t, how in got["where"])
            out.append((f"credits {p!r} with words the article says without them "
                        f"({got['tier']}){' [proof]' if got['strong'] else ''}: {where}",
                        got["strong"]))
    return out


def fact_attribution_unbound(fact: Fact, spans: dict[int, Span]) -> list[str]:
    """Facts: the party a speech or quoted fact is credited to is not bound
    to some clause of the fact, which the article states in its own voice or
    credits to someone else: one fact merged from two clauses ("Federal law
    at the time barred ..., and Kao estimated ..."). Each clause of the
    fact's text that does not itself name the party (or refer to it by a
    pronoun) is looked up over the cited spans +/- 1, and the best-matching
    article clause decides. An interview has no narrator's voice."""
    from hyperfeed.records import fact_voice
    p = (fact.attribution or "").strip()
    cited = sorted({i for i in fact.span_ids if i in spans and i != BYLINE_SPAN_ID})
    if fact_voice(fact) not in ("speech", "quoted") or not p or not cited \
            or _is_owner(p, spans) or byline_genre(spans.get(BYLINE_SPAN_ID)) == "interview":
        return []
    pool = sorted({i + d for i in cited for d in (-1, 0, 1)} & set(spans) - {BYLINE_SPAN_ID})
    ctx = _Ctx([spans[k] for k in sorted(spans)])
    text = fact.text or ""
    named_before = False
    for a, b in clauses(text):
        part = text[a:b]
        # A clause with no subject of its own ("..., and emphasized that")
        # shares the one before it.
        if _party_written(p, part, ctx) or _PRONOUN_SUBJECT_RE.search(part) \
                or (named_before and _SUBJECTLESS_RE.match(part)):
            named_before = True
            continue
        named_before = False
        got = unbound_parts(part, p, spans, pool, ctx, conservative=False)
        if got:
            where = "; ".join(f"[{i}] {how}" for i, _, how in got["where"])
            return [f"{p!r} is credited with {part.strip()[:80]!r}, which span {where} states "
                    f"without {p!r}: make that clause a fact of its own, in the voice the "
                    f"article gives it"]
    return []


_THIRD_PERSON_FRAME_RE = re.compile(r"\W*(?:he|she|they)\b", re.I)


def _a_subject(f: "_Frame", plain: str, spans: dict[int, Span]) -> bool:
    """A named frame that is a speaker, not a misread: not governed by a
    preposition ("ChatGPT for Teens, an experience designed to help teens
    learn, think ..."), and not a lone capitalised word the article never
    writes capitalised mid-sentence ("Testing found", "Basically, if")."""
    if re.search(r"\b(?:of|for|in|on|at|with|by|from|to)\s+$", plain[:f.start]):
        return False
    if len(f.party.split()) > 1:
        return True
    mid = re.compile(rf"[^.!?:\s]\s+{re.escape(f.party)}\b")
    return any(mid.search(sp.text) for i, sp in spans.items() if i != BYLINE_SPAN_ID)


def fact_voice_absorbed(fact: Fact, spans: dict[int, Span]) -> list[str]:
    """Facts in the publisher's (or a column author's) own voice: a clause
    the article gives to someone else, a named party or a third-person
    pronoun's speaker, absorbed into the writer's argument. The trial of
    fix7/sourcing shipped "the author adds" and "the column says" for
    Vikrant Vig's point in The Verge's column ("when I talked to Stanford
    University's Vikrant Vig, he noted that the majority of GPU loans were
    made with Nvidia chips as collateral"), which the extractor had folded
    into the column's thesis. Advisory: it sends the fact back once."""
    from hyperfeed.records import fact_voice
    cited = sorted({i for i in fact.span_ids if i in spans and i != BYLINE_SPAN_ID})
    if fact_voice(fact) != "publisher" or not cited \
            or byline_genre(spans.get(BYLINE_SPAN_ID)) == "interview":
        return []
    pool = sorted({i + d for i in cited for d in (-1, 0, 1)} & set(spans) - {BYLINE_SPAN_ID})
    ctx = _Ctx([spans[k] for k in sorted(spans)])
    text = fact.text or ""
    # Finer than clauses(): a thesis folds its premises in with because and
    # since ("..., since the majority of GPU loans were already made ...").
    parts = [p for a, b in clauses(text)
             for p in re.split(r",?\s+(?=(?:because|since|as|after|given\s+that)\b)", text[a:b])]
    for part in parts:
        words = _claim_words(part)
        if len(words) < CLAIM_MIN_WORDS:
            continue
        need = max(CLAIM_MIN_WORDS, CLAIM_MIN_SHARE * len(words))
        best = None
        for i in pool:
            t = spans[i].text
            for ca, cb in clauses(t):
                got = len(words & _claim_words(t[ca:cb]))
                if got >= need and (best is None or got > best[0]):
                    best = (got, i, ca, cb)
        if best is None or best[0] < CLAIM_COVER_SHARE * len(words):
            continue
        _got, i, ca, cb = best
        # Only a frame in the clause's own sentence: carried over from the
        # sentence before, a paraphrase is indistinguishable from the
        # writer's comment on it (replayed, the carry flagged 7 facts and
        # every one was the writer's own).
        cover = _covering(ca, cb, _frames(spans[i].text, "", ctx))
        plain = _blank_quotes(spans[i].text)
        who = [f.party or plain[f.start:f.end].strip() for f in cover
               if (f.party and not _is_owner(f.party, spans) and _a_subject(f, plain, spans)
                   # "Nvidia has agreed to pay ...": the claim is about the
                   # party, written in the fact itself, not its speech.
                   and not re.search(rf"(?<![\w-]){re.escape(f.party)}(?![\w-])", part))
               or (f.party is None and _THIRD_PERSON_FRAME_RE.match(plain[f.start:f.end]))]
        if who:
            return [f"{part.strip()[:80]!r} is credited to the writer, but span [{i}] gives it to "
                    f"{who[0]!r}: make it a fact of its own, credited to the one the article "
                    f"has saying it"]
    return []


# ======================================================== column_outlet_credit
#
# A signed column's argument is its author's: baseline 7 shipped 16 of the
# Oakland Roots column's 31 credits as "The Guardian says ..." for Leander
# Schaerlaeckens's argument, and "The Verge reports ..." / "CalMatters
# reports ..." for two unsigned opinion pieces. Span 0 says when the source
# is an opinion column and who wrote it (records.byline). With an author,
# any credit to the outlet is the wrong party; without one, a reporting verb
# turns an argument into reporting.
_REPORTING_VERB_RE = re.compile(r"^\s+(?:also\s+)?(?:reports?|reported|notes?|noted|finds|found"
                                r"|reveals?|revealed|confirms?|confirmed|documents?|documented)\b"
                                r"|^\s*,?\s+(?:according\s+to)", re.I)


def _outlet_speaks(outlet: str, spans: dict[int, Span]) -> bool:
    """The column's own text credits its outlet with something."""
    ctx = _Ctx([spans[k] for k in sorted(spans)])
    for i, sp in spans.items():
        if i == BYLINE_SPAN_ID:
            continue
        if any(f.party and (_same_party(outlet, f.party, ctx)
                            or names_mod.speaker_named(outlet, f.party))
               for f in _frames(sp.text, outlet, ctx)):
            return True
    return False


def column_outlet_credit(text: str, spans: dict[int, Span]) -> list[tuple[str, bool]]:
    """(why, blocking) for each credit `text` gives an opinion column's
    outlet; [] otherwise. BLOCKING when span 0 names the column's author:
    replayed over every stored run it flagged 16 lines of baseline 7, all
    16 of the audit's wrong Oakland credits, and nothing else. ADVISORY
    without an author ("CalMatters reports that ..."): the baseline-6 and
    baseline-7 audits judged the same unsigned commentary line right in one
    run and wrong in the other (7 of 13 flags were judged right)."""
    b = spans.get(BYLINE_SPAN_ID)
    if byline_genre(b) != "opinion":
        return []
    m = re.search(r"(?:written by (?P<author>.+?) and )?published by (?P<outlet>.+?)\.?$", b.text)
    if not m:
        return []
    outlet, author = m.group("outlet").strip(), (m.group("author") or "").strip()
    plain = _unquoted(text)
    out = []
    for p, _lemma in credit_bound(text):
        if not (names_mod.speaker_named(p, outlet) or names_mod.speaker_named(outlet, p)):
            continue
        if author:
            # A column may cite its own outlet's reporting ("As the Guardian
            # reported in October, ..."): then the credit can be true, and
            # this is advisory.
            own = _outlet_speaks(p, spans)
            out.append((f"credits {p!r}, the outlet, with what {author} argues in a signed "
                        f"column: credit {author}"
                        + (" (the column cites its outlet's reporting, so check which)" if own else ""),
                        not own))
            continue
        at = re.search(rf"(?<![\w-]){re.escape(p)}(?![\w-])", plain)
        before = plain[:at.start()] if at else ""
        if (at and _REPORTING_VERB_RE.match(plain[at.end():])) \
                or re.search(r"\baccording\s+to\s+(?:the\s+)?$", before, re.I):
            out.append((f"has {p!r} report what its opinion column argues: say the column "
                        f"argues it", False))
    return out
