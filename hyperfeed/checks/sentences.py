"""Deterministic checks on one written Sentence. Pure.

The contract: a sentence cites FACTS, facts cite SPANS, and every check here
goes back to the source spans the cited facts cite (+/- the citation
window) — never to the fact sheet's wording, which is derived and can carry
the very error being looked for (v1's run6 report put the wrong name in its
lede while its numbers had it right).

For a "fact" sentence:
  * it cites at least one fact, every cited fact exists, went through
    check_fact (an unchecked fact is not trusted) and passed;
  * every figure, name and quote it says is in the cited facts' spans. Found
    only within +/- `window` spans: a NON-blocking right_claim_wrong_citation.
    Found only further away: blocking for figures and quotes (the citation
    no longer supports the claim); for names, advisory only when a cited
    fact carries the name (resolved from an earlier paragraph), or the
    sentence credits a cited fact to the publisher the byline names, as the
    fact's checked attribution does; blocking otherwise (a name borrowed
    from elsewhere in the article). Found
    nowhere: blocking. A year found nowhere in the source is blocking too;
  * a quote is attributed to its fact's speaker when the sentence names
    anyone at all (a pronoun is left to the model-based step);
  * a figure is bound to the name the source attaches it to;
  * its status and tense agree with the source and with the cited facts.
For "transition" and "context" sentences: no figures, no quotes, and no name
the story's facts do not already carry ("Then, to the breach at Microsoft."
in a story about Grok was a fabricated fact read aloud).
Every sentence also gets prose.sentence_problems.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from hyperfeed import config
from hyperfeed.checks import names as names_mod
from hyperfeed.checks import numbers, prose, quotes, status
from hyperfeed.checks.facts import BLOCKING_FACT_CHECKS
from hyperfeed.checks.prose import Defect
from hyperfeed.records import BYLINE_SPAN_ID, SENTENCE_TYPES, Fact, Sentence, Span

__all__ = ["Defect", "anchor_span_ids", "check_sentence", "quoted_in"]

_QUOTED_RE = re.compile(r"[“\"]([^”\"]+)[”\"]|‘(.+?)’(?![A-Za-z])")


def quoted_in(text: str) -> list[str]:
    """The quoted passages in a sentence."""
    return [(a or b).strip() for a, b in _QUOTED_RE.findall(text or "")
            if (a or b).strip()]


def _window_ids(cited: set[int], spans: dict[int, Span], window: int) -> set[int]:
    return {i + d for i in cited for d in range(-window, window + 1)} & set(spans)


def _numbers_of(spans: list[Span]) -> list[tuple[int, numbers.Number]]:
    return [(s.id, n) for s in spans for n in numbers.numbers_in(s.text)
            if n.kind in numbers.SOURCE_FIGURE_KINDS]


def _where(found_ids: set[int], cited: set[int], window_ids: set[int]) -> str:
    if found_ids & cited:
        return "cited"
    if found_ids & window_ids:
        return "window"
    if found_ids:
        return "elsewhere"
    return "nowhere"


def _fact_defects(sentence: Sentence, facts: dict[str, Fact],
                  spans: dict[int, Span], window: int,
                  offered: Sequence[str] | None = None) -> list[Defect]:
    out: list[Defect] = []
    text = sentence.text or ""
    if not sentence.fact_ids:
        return [Defect("no_citation", True, "a fact sentence must cite a fact")]
    cited_facts = []
    for fid in sentence.fact_ids:
        fact = facts.get(fid)
        if fact is None:
            out.append(Defect("unknown_fact", True, f"cites {fid!r}, which does not exist"))
        elif not all(isinstance(fact.checks.get(k), dict) for k in BLOCKING_FACT_CHECKS):
            # Fact.ok defaults to True: a fact that never went through
            # check_fact would otherwise be trusted. Fail closed.
            out.append(Defect("unchecked_fact", True,
                              f"cites {fid!r}, which has not been through check_fact"))
        elif not fact.ok:
            failed = [k for k, v in fact.checks.items()
                      if isinstance(v, dict) and not v.get("ok", True)]
            out.append(Defect("failed_fact", True,
                              f"cites {fid!r}, which failed {failed or 'its checks'}"))
        else:
            cited_facts.append(fact)
    if not cited_facts:
        if not out:
            out.append(Defect("no_citation", True, "cites no usable fact"))
        return out

    cited = {i for f in cited_facts for i in f.span_ids if i in spans}
    if not cited:
        return out + [Defect("no_evidence", True,
                             "the cited facts cite no existing span")]
    window_ids = _window_ids(cited, spans, window)
    all_spans = [spans[k] for k in sorted(spans)]
    window_spans = [spans[i] for i in sorted(window_ids)]
    pool = _numbers_of(all_spans)

    # Figures.
    for n in numbers.figures_in(text):
        found = {sid for sid, m in pool if numbers.licensed_by(n, m)}
        where = _where(found, cited, window_ids)
        if where == "window":
            out.append(Defect("right_claim_wrong_citation", False,
                              f"{n.raw!r} is in neighbouring span "
                              f"{sorted(found & window_ids)}, not the cited "
                              f"{sorted(cited)}"))
        elif where == "elsewhere":
            out.append(Defect("figure_outside_citation", True,
                              f"{n.raw!r} is in span {sorted(found)}, outside "
                              f"the citation window {sorted(window_ids)}"))
        elif where == "nowhere":
            out.append(Defect("figure_unsourced", True,
                              f"{n.raw!r} is not in the source"))
    for y in numbers.years_in(text):
        if any(numbers.same_figure(y, m) for s in window_spans
               for m in numbers.years_in(s.text)):
            continue
        if any(numbers.same_figure(y, m) for s in all_spans
               for m in numbers.years_in(s.text)):
            out.append(Defect("year_unsourced", False,
                              f"year {y.raw!r} is not in the cited spans"))
        else:
            # A date the source never gives is an invented one: v1 turned
            # "last December" into a December still to come.
            out.append(Defect("year_unsourced", True,
                              f"year {y.raw!r} is not in the source"))

    # Names.
    known = [n for s in all_spans for n in names_mod.names_in(s.text)]
    fact_names = _carried(cited_facts)
    cited_texts = [spans[i].text for i in sorted(cited)]
    pairs = names_mod.acronym_pairs(s.text for s in all_spans)
    for name in names_mod.name_spans(text):
        found = {s.id for s in all_spans if _mentioned(name.text, s.text, known)}
        if not found:
            found = _straddling(name.text, spans, known)
        where = _where(found, cited, window_ids)
        if where == "cited":
            continue
        if where in ("elsewhere", "nowhere"):
            if any(names_mod.written_as_acronym(name.text, t, pairs) for t in cited_texts):
                out.append(Defect("name_written_otherwise", False,
                                  f"{name.text!r}: the cited span writes it as the "
                                  f"acronym the source defines for it"))
                continue
        if where == "window":
            out.append(Defect("right_claim_wrong_citation", False,
                              f"{name.text!r} is named in neighbouring span "
                              f"{sorted(found & window_ids)}, not the cited "
                              f"{sorted(cited)}"))
            continue
        if where == "elsewhere":
            # Advisory only when a cited fact carries the name (an extractor
            # resolved "the company" from an earlier paragraph, and
            # check_fact recorded it). Otherwise the sentence borrowed a name
            # from elsewhere in the article and hung this claim on it, which
            # neither the near-miss test nor the binding can see.
            carried = _mentioned(name.text, fact_names, known) \
                or _credited_publisher(name.text, text, cited_facts, spans, known)
            # Say WHICH facts give the name: the repair sees facts, never
            # spans, so "span [9]" told it nothing it could act on.
            givers = [] if carried else [
                fid for fid, f in sorted(facts.items(), key=lambda kv: _fact_order(kv[0]))
                if f.ok and fid not in sentence.fact_ids
                and (offered is None or fid in offered)
                and _mentioned(name.text, _carried([f]), known)]
            out.append(Defect("name_from_elsewhere", not carried,
                              f"{name.text!r} is named only in span "
                              f"{sorted(found)[:3]}, outside the citation"
                              + ("" if carried else
                                 ", and no cited fact carries it"
                                 + (f"; {', '.join(givers[:3])} "
                                    f"{'names' if len(givers) == 1 else 'name'} it: "
                                    f"cite {'it' if len(givers) == 1 else 'one'}, "
                                    f"or leave the name out" if givers else
                                    "; no fact names it: leave it out"))))
            continue
        miss = names_mod.near_miss(name.text, known)
        if miss:
            out.append(Defect("near_miss_name", True,
                              f"{name.text!r} is not in the source, which names "
                              f"{miss!r}"))
        else:
            out.append(Defect("name_unsourced", not name.weak,
                              f"{name.text!r} is not named anywhere in the source"))

    # Figure-name binding against the evidence.
    sentence_names = names_mod.names_in(text)
    for n in numbers.figures_in(text):
        for name in sentence_names:
            p = names_mod.figure_binding(n, name, window_spans)
            if p:
                out.append(Defect("figure_binding", True, p))

    # Quotes.
    sentence_names = [n for n in names_mod.names_in(_unquoted(text))]
    for q in quoted_in(text):
        speakers = [f.speaker for f in cited_facts if f.speaker and f.quote
                    and (quotes.quote_in_text(q, f.quote)
                         or quotes.quote_in_text(f.quote, q))]
        if speakers and sentence_names and not any(
                names_mod.speaker_named(sp, n) for sp in speakers
                for n in sentence_names):
            out.append(Defect("quote_speaker", True,
                              f"the quote is {speakers[0]!r}'s, but the sentence "
                              f"names {sentence_names}"))
        where_id = quotes.quote_in(q, window_spans)
        if where_id is not None:
            if where_id not in cited:
                out.append(Defect("right_claim_wrong_citation", False,
                                  f"the quote is in neighbouring span {where_id}"))
            continue
        elsewhere = quotes.quote_in(q, all_spans)
        if elsewhere is not None:
            out.append(Defect("quote_outside_citation", True,
                              f"the quote is in span {elsewhere}, outside the "
                              f"citation window {sorted(window_ids)}"))
        else:
            out.append(Defect("quote_unsourced", True,
                              "not verbatim in the source: "
                              + quotes.explain_miss(q, " ".join(s.text for s in window_spans))))

    # Status and tense: against the CITED source, then against the cited
    # facts. Cues are words, not parses, so the source's cue only counts in
    # the spans the claim rests on: judged against the window, "prosecutors
    # will go on to charge" in the next sentence made "Trump delivered the
    # longest State of the Union" a claim of shipping against an
    # announcement. Baseline 2 deleted eight true sentences that way.
    cited_texts = [spans[i].text for i in sorted(cited)]
    conflict = status.status_conflict("", cited_texts, claimed_text=text)
    # A hedge made a certainty: aligned on the verb, so it reads the window
    # (a hedge and its verb may sit in the sentence next to the cited one).
    upgrade = status.hedge_upgrade(_unquoted(text), [s.text for s in window_spans])
    if upgrade:
        out.append(Defect("hedge_upgrade", True, upgrade))
    if conflict:
        out.append(Defect("status_conflict", True, conflict))
    else:
        fact_statuses = {f.status for f in cited_facts} - {"n/a"}
        said = status.status_of(text)
        src, src_future = _status_cues(cited_texts)
        if not src and not src_future:
            # The cited spans say nothing about status ("The release adds a
            # redesigned Control Center."): the status is stated next door
            # ("Apple shipped macOS 26.2 last December."), so the window
            # corroborates the fact's status instead.
            src, src_future = _status_cues([s.text for s in window_spans])
        # A fact's status is the extractor's reading; it overrules the claim
        # only where the source corroborates it. Every session "live until
        # January 3" was filed as announced, and the source says nothing of
        # the kind.
        if fact_statuses and fact_statuses <= {"announced", "proposed", "rumored"} \
                and said & status.REALISED and not status.is_future(text) \
                and not src & status.REALISED \
                and (src & {"announced", "proposed", "rumored"} or src_future):
            out.append(Defect("status_vs_fact", True,
                              f"says {sorted(said & status.REALISED)} but the "
                              f"cited facts are {sorted(fact_statuses)}"))
        elif fact_statuses and fact_statuses <= status.REALISED \
                and status.is_future(text) and not said & status.REALISED \
                and src & status.REALISED and not src_future:
            out.append(Defect("status_vs_fact", True,
                              f"puts it in the future but the cited facts are "
                              f"{sorted(fact_statuses)}"))
    return out


def _unquoted(text: str) -> str:
    return _QUOTED_RE.sub(" ", text or "")


def _carried(cited_facts: list[Fact]) -> str:
    """Everything the cited facts say a name with: a name found here was
    resolved by the extractor, not borrowed by the writer."""
    return " ".join([f.text for f in cited_facts]
                    + [n for f in cited_facts for n in f.names]
                    + [f.speaker or "" for f in cited_facts]
                    + [g.name for f in cited_facts for g in f.figures])


# The verbs a sentence credits a claim with ("Liquid AI says", "according to
# OpenAI"). Only a name in that position is crediting anyone.
_CREDIT_VERBS = ("says|said|say|reports|reported|notes|noted|writes|wrote|estimates|"
                 "estimated|claims|claimed|argues|argued|states|stated|adds|added|"
                 "explains|explained|describes|described|believes|expects|hopes|"
                 "announced|announces|told|tells|calls|called|warns|warned")


def _credits(name: str, text: str) -> bool:
    """Does `text` credit a claim to `name`: name + a credit verb, or
    "according to" + name?"""
    n = re.escape(name)
    return bool(re.search(rf"(?<![\w-]){n}\s+(?:also\s+)?(?:{_CREDIT_VERBS})\b"
                          rf"|\baccording\s+to\s+{n}(?![\w-])", text or "", re.I))


def _credited_publisher(name: str, text: str, cited_facts: list[Fact],
                        spans: dict[int, Span], known: list[str]) -> bool:
    """Does the sentence credit a cited fact to the article's PUBLISHER, by
    the name the fact's attribution gives and the byline names? An
    organisation's post rarely names itself ("we"), so only the byline (span
    0, which no fact can cite) names it, and "Liquid AI says the checkpoints
    are on Hugging Face" of Liquid AI's own post was a blocking name from
    elsewhere whenever the fact's text left the name out. Narrow on purpose:
    the publisher only (an attribution named in the article's own text can be
    checked against that text, and a stored "Google notes" for Ars's own
    voice was one such misattribution), only once check_fact verified the
    attribution, and only in the crediting position, so the name never
    becomes a subject ("In OpenAI, developers can ...")."""
    byline = spans.get(BYLINE_SPAN_ID)
    if byline is None or not _mentioned(name, byline.text, known) or not _credits(name, text):
        return False
    for f in cited_facts:
        check = f.checks.get("attribution")
        if f.attribution and isinstance(check, dict) and check.get("ok") \
                and _mentioned(name, f.attribution, known):
            return True
    return False


def anchor_span_ids(claims: Sequence[str], fact_ids: Sequence[str], facts: dict[str, Fact],
                    spans: dict[int, Span], window: int = config.CITATION_WINDOW) -> set[int]:
    """The span that first names each name a claim uses, when the cited spans
    (+/- window) never name it but a cited fact carries it. That is the
    advisory name_from_elsewhere case: the source says "It achieves ..." and
    named the subject paragraphs earlier, and the extractor resolved it. A
    verifier shown only the cited spans cannot resolve "It" and fails a true
    claim: 27 of the 63 FactCG deletions in the first full M1 baseline were
    this. A name no cited fact carries gets no anchor; check_sentence already
    blocks it."""
    cited_facts = [facts[f] for f in fact_ids if f in facts]
    cited = {i for f in cited_facts for i in f.span_ids if i in spans}
    if not cited:
        return set()
    window_ids = _window_ids(cited, spans, window)
    all_spans = [spans[k] for k in sorted(spans)]
    known = [n for s in all_spans for n in names_mod.names_in(s.text)]
    carried = _carried(cited_facts)
    out: set[int] = set()
    for claim in claims:
        for name in names_mod.name_spans(claim or ""):
            found = {s.id for s in all_spans if _mentioned(name.text, s.text, known)}
            if _where(found, cited, window_ids) == "elsewhere" \
                    and (_mentioned(name.text, carried, known)
                         or _credited_publisher(name.text, claim or "", cited_facts,
                                                spans, known)):
                out.add(min(found))
    return out


# How the old splitter broke a sentence inside a name: after a closing quote
# with no terminator before it.
_QUOTE_SPLIT_END_RE = re.compile(r'[^\s.!?]["”]$')


def _status_cues(texts: list[str]) -> tuple[set[str], bool]:
    """The statuses `texts` assert, and whether any places something later."""
    return (set().union(*(status.status_of(t) for t in texts)),
            any(status.is_future(t) for t in texts))


def _straddling(name: str, spans: dict[int, Span], known: list[str]) -> set[int]:
    """Ids of two ADJACENT spans that name `name` only when read together.
    Spans are frozen with the packet, so a sentence the splitter broke in
    the middle of a name ("Sam “Kold”" | "Kolder have posted") stays broken
    in every later run; without this the name is "not in the source". Only
    across THAT split: a heading joined to the next paragraph ("...GPT-5" |
    "Pro subscribers get...") names nothing."""
    ids = sorted(spans)
    for a, b in zip(ids, ids[1:]):
        if b == a + 1 and _QUOTE_SPLIT_END_RE.search(spans[a].text.rstrip()) \
                and _mentioned(name, spans[a].text + " " + spans[b].text, known):
            return {a, b}
    return set()


def _fact_order(fid: str) -> tuple:
    """f2 before f10."""
    m = re.match(r"(\D*)(\d+)$", fid)
    return (m.group(1), int(m.group(2))) if m else (fid, 0)


def _mentioned(name: str, text: str, known: list[str]) -> bool:
    if names_mod.mentions(text, name):
        return True
    full = names_mod.expand(name, known)
    if full != name and names_mod.mentions(text, full):
        return True
    return any(names_mod.expand(n, known).lower() == full.lower()
               for n in names_mod.names_in(text))


def _bridge_defects(sentence: Sentence, facts: dict[str, Fact]) -> list[Defect]:
    out: list[Defect] = []
    text = sentence.text or ""
    for n in numbers.figures_in(text):
        out.append(Defect("figure_in_" + sentence.type, True,
                          f"a {sentence.type} sentence carries the figure "
                          f"{n.raw!r}; figures belong in fact sentences"))
    for q in quoted_in(text):
        out.append(Defect("quote_in_" + sentence.type, True,
                          f"a {sentence.type} sentence quotes {q!r}"))
    fact_text = " ".join(
        [f.text for f in facts.values()]
        + [n for f in facts.values() for n in f.names]
        + [f.speaker or "" for f in facts.values()]
        + [fig.name for f in facts.values() for fig in f.figures])
    known = [n for f in facts.values() for n in names_mod.names_in(f.text) + list(f.names)]
    for name in names_mod.name_spans(text):
        if _mentioned(name.text, fact_text, known):
            continue
        out.append(Defect("name_not_in_story", not name.weak,
                          f"{name.text!r} is in none of this story's facts"))
    return out


def check_sentence(sentence: Sentence, facts: dict[str, Fact],
                   spans: dict[int, Span], *,
                   window: int = config.CITATION_WINDOW,
                   examples: Sequence[str] = (),
                   offered: Sequence[str] | None = None) -> list[Defect]:
    """Every deterministic defect in `sentence`. `facts` are the story's
    facts by id (already through check_fact); `spans` are the story
    source's spans by id; `examples` are worked examples the writer's prompt
    showed, which must never come back verbatim; `offered` are the fact ids
    the writer (and so the repair) may cite, when narrower than `facts`."""
    if sentence.deleted:
        return []
    if sentence.type not in SENTENCE_TYPES:
        return [Defect("bad_type", True, f"unknown sentence type {sentence.type!r}")]
    source_text = " ".join(spans[k].text for k in sorted(spans))
    out = prose.sentence_problems(sentence.text, source_text=source_text,
                                  examples=examples)
    if any(d.check in ("blank", "punctuation_only") for d in out):
        return out
    if sentence.type == "fact":
        out.extend(_fact_defects(sentence, facts, spans, window, offered))
    else:
        out.extend(_bridge_defects(sentence, facts))
    return out


if __name__ == "__main__":
    from hyperfeed.checks.facts import check_fact
    spans = {1: Span(1, "Apple released macOS 26.2 last December."),
             2: Span(2, "The update speeds up local inference by 30%."),
             3: Span(3, "It runs on M5 Macs.")}
    facts = {"f1": check_fact(Fact("f1", "Apple released macOS 26.2 last December.",
                                   "event", [1], status="available"), spans),
             "f2": check_fact(Fact("f2", "The update speeds up local inference by 30%.",
                                   "figure", [2]), spans)}
    assert facts["f1"].ok and facts["f2"].ok, (facts["f1"].checks, facts["f2"].checks)
    ok = check_sentence(Sentence(0, "Apple's macOS 26.2 speeds up local inference by 30%.",
                                 "fact", ["f1", "f2"]), facts, spans)
    assert not [d for d in ok if d.blocking], ok
    december = check_sentence(Sentence(1, "macOS 26.2 is arriving in December.",
                                       "fact", ["f1"]), facts, spans)
    assert any(d.check == "status_conflict" for d in december), december
    gpus = check_sentence(Sentence(2, "That is roughly ten midrange GPUs of speed.",
                                   "fact", ["f2"]), facts, spans)
    assert any(d.check == "figure_unsourced" and d.blocking for d in gpus), gpus
    hop = check_sentence(Sentence(3, "Then, to the breach at Microsoft.", "transition"),
                         facts, spans)
    assert any(d.check == "name_not_in_story" and d.blocking for d in hop), hop
    print("sentences OK")
