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
    rf"|[a-z]+ly))*\s+({_STANCE_ALT})\b")
# Speech verbs _speech_bound does not know, credited the same way.
_MORE_SPEECH = (r"(?:reports|reported|estimates|estimated|expects|expected|reckons|reckoned"
                r"|hopes|hoped|fears|feared|forecasts|forecast|projects|projected|describes"
                r"|described|calls|called|says|said)")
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
_FIRST_PERSON_RE = re.compile(r"\b(?:we|our|us|i|my)\b", re.I)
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
        if re.match(r"['’]s\b", after):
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


def _same_party(a: str, b: str, pairs) -> bool:
    """The same person or body, written another way: a surname, a leading
    shortening, an acronym the source defines, or initials ("FT" for the
    Financial Times, which the source need not define). Loose on purpose:
    a match only keeps the check quiet."""
    if not (a and b):
        return False
    for x, y in ((a, b), (b, a)):
        if re.fullmatch(r"[A-Z]{2,6}", x.strip()) and _initials(y) == x.strip():
            return True
    return (_same_person(a, b) or names_mod.speaker_named(a, b) or names_mod.speaker_named(b, a)
            or names_mod._shortening(a, b) or names_mod.written_as_acronym(a, b, pairs)
            or names_mod.written_as_acronym(b, a, pairs))


def _bound(text: str) -> list[str]:
    """Every name `text` credits anything to, quotes included: who speaks
    or holds a view in a source span."""
    out = list(_speech_bound(text))
    for n in names_mod.name_spans(text):
        after = text[n.end:]
        if n.text not in out and not re.match(r"['’]s\b", after) and (
                _STANCE_AFTER_RE.match(after) or _MORE_AFTER_RE.match(after)):
            out.append(n.text)
    return out


def _holds(p: str, lemma: str, texts: Sequence[str], pairs) -> bool | None:
    """Does any of `texts` use the stance verb `lemma` with `p` as its
    subject (the last name before the verb in its own span)? None when no
    text uses the verb at all. A pronoun or relative subject ("he reckons",
    "P, who reckons") and a verb with no name before it are taken as p: who
    they mean is not decidable here."""
    used = False
    for text in texts:
        for h in re.finditer(rf"\b(?:{_STANCE[lemma]})\b", text, re.I):
            used = True
            before = text[:h.start()]
            if re.search(r"\b(?:he|she|they|it|we|i|who)\s+(?:\w+ly\s+|also\s+|still\s+|now\s+"
                         r"|has\s+|have\s+|had\s+|long\s+)*$", before, re.I):
                return True
            subject = None
            for n in names_mod.name_spans(before):
                subject = n.text
            if subject is None or _same_party(p, subject, pairs):
                return True
    return False if used else None


def _discloses(p: str, texts: Sequence[str]) -> bool:
    """A cited span has `p` itself find, report or reveal something."""
    for t in texts:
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
    pairs = names_mod.acronym_pairs(s.text for s in all_spans)
    byline = spans.get(BYLINE_SPAN_ID)
    credited = [w for f in cited_facts for w in (f.speaker, f.attribution)
                if w and w.strip() and w.strip().lower() not in names_mod._PRONOUNS]
    speaking = [n for t in cited_texts for n in _bound(t)]
    # A quote cited one span from its speaker: the speaker's span counts.
    for i in cited:
        if _QUOTE_MARK_RE.search(spans[i].text):
            for j in (i - 1, i + 1):
                if j in spans and j != BYLINE_SPAN_ID and j not in cited:
                    speaking += _bound(spans[j].text)
    reported = bool(_PRONOUN_SPEECH_RE.search(cited_text) or _NOMINAL_SPEECH_RE.search(cited_text)
                    or _FIRST_PERSON_RE.search(cited_text))
    out = []
    for p, lemma in claims:
        by_fact = any(_same_party(p, w, pairs) for w in credited)
        ok = (any(_same_party(p, n, pairs) for n in speaking)
              or (by_fact and (names_mod.mentions(cited_text, p) or reported))
              or (byline is not None and names_mod.mentions(byline.text, p))
              or _discloses(p, cited_texts)
              or _authored(p, all_spans) or _bio_author(p, all_spans)
              or any(_affiliated(p, n, all_spans) for n in speaking))
        if not ok:
            out.append(f"credits {p!r}, whom the cited source sentences do not credit with it")
            continue
        if lemma is not None and _holds(p, lemma, cited_texts, pairs) is False:
            out.append(f"has {p!r} hold a view the cited source sentences give to someone "
                       f"else ({lemma})")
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
