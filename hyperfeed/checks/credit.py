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
cannot see). Its one effect, in stages/verify.py: Granite may not overrule a
FactCG fail on a sentence it fires on. A FactCG pass is untouched."""

from __future__ import annotations

import re
from collections.abc import Sequence

from hyperfeed.checks import names as names_mod
from hyperfeed.checks.sentences import (_PRONOUN_SPEECH_RE, _affiliated, _authored,
                                        _same_person, _speech_bound, _unquoted)
from hyperfeed.records import BYLINE_SPAN_ID, Fact, Span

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
