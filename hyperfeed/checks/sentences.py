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
    fact carries the name (resolved from an earlier paragraph, or as the
    acronym the source defines), or the sentence credits a cited fact to the
    publisher the byline names, as the fact's checked attribution does, or
    the name is the publisher narrating its own post, the credited speaker's
    affiliation as the source gives it, a quoted "we" or a pronoun of the
    cited span resolved to a name just before it, the name in the place of
    a reference phrase of the cited span ("its English counterpart", "our
    model", "Company researchers") where the source itself ties the two (a
    cited fact resolves it, or a span sets the name beside the phrase's
    noun), the author ("By X"), or an interview's guest in the crediting
    position when a cited fact credits the guest (_resolved_elsewhere);
    blocking otherwise (a name borrowed from elsewhere in the article). A
    name the source writes in two parts ("Susannah Streeter, chief
    investment strategist, Wealth Club") is found where it does so; a run
    gluing the article's own identifiers together ("LFM2.5-350M QAD Q4"),
    two single words that are no conflation ("Replit Agent"), or a
    sentence-initial descriptor the source applies to a name ("Creator Matti
    Haapoja") is judged name by name. Found nowhere: blocking, as a near
    miss only when the shared leading word is not a place. A year found
    nowhere in the source is blocking too;
  * a quote is attributed to its fact's speaker when the sentence names
    anyone at all (a pronoun is left to the model-based step);
  * a figure is bound to the name the source attaches it to;
  * a paraphrase is credited to whom the cited facts credit (speaker_swap,
    blocking, gated narrowly: see speaker_swap_defects), and a name a cited
    fact merely carries is not put in another name's role in the cited span
    (subject_swap, advisory: a maker and its product, or a parent and its
    subsidiary, swap truthfully as often as falsely);
  * its status and tense agree with the source and with the cited facts;
  * it keeps the source's hedges: a figure every statement of which in the
    article is hedged ("about 90,000", "up to 40 percent") is not said flat
    or with the hedge turned around (figure_hedge_dropped; blocking, but
    advisory for a dropped FLOOR, "more than 15%" said as "15%"), and an
    "appears to", "seemingly", downward "nearly doubled" or "within
    evaluation variance" is not dropped (hedge_dropped, blocking). The whole
    article counts for the flat statement that licenses dropping it, stat
    callouts included (check_sentence's article_text).
For "transition" and "context" sentences: no figures, no quotes, and no name
the story's facts do not already carry ("Then, to the breach at Microsoft."
in a story about Grok was a fabricated fact read aloud).
Every sentence, of every type, is also checked for details appended from
nowhere, against the whole article: a weekday given as a date
(date_unsourced), anonymous sourcing (anonymous_sourcing_unsourced) and "in
a statement" (statement_unsourced), all blocking. Anonymous sourcing in a
sentence that cites facts is judged against the cited spans (+/- the
window) instead, and never licensed when the cited spans credit the claim
to someone named. And every sentence gets prose.sentence_problems.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Sequence

from hyperfeed import config
from hyperfeed.checks import names as names_mod
from hyperfeed.checks import numbers, prose, quotes, status
from hyperfeed.checks.facts import BLOCKING_FACT_CHECKS
from hyperfeed.checks.prose import Defect
from hyperfeed.checks.spoken import has_pronoun_subject
from hyperfeed.records import BYLINE_SPAN_ID, SENTENCE_TYPES, Fact, Sentence, Span

__all__ = ["Defect", "check_sentence", "quoted_in"]

# The writer mostly quotes with straight single marks, and until baseline 10
# those were never read: "Kimmel said, 'It's so wild that OpenAI is begging ...'"
# aired where he said "these companies". The mark is also an apostrophe ('90s,
# workers'), so it opens a quotation only before a letter, and only a passage
# of four words or more counts. One cut short at "the workers'" is still the
# speaker's own words, so it passes.
_QUOTED_RE = re.compile(
    r"[“\"]([^”\"]+)[”\"]|‘(.+?)’(?![A-Za-z])"
    r"|(?<![\w'’])'(?!(?:til|tis|twas|cause|em|n)\b)(?=[A-Za-z])"
    r"((?:[^'\s]|(?<=\w)'(?=\w))+(?:\s+(?:[^'\s]|(?<=\w)'(?=\w))+){3,})'(?!\w)")


def quoted_in(text: str) -> list[str]:
    """The quoted passages in a sentence."""
    return [q.strip() for q in ("".join(m) for m in _QUOTED_RE.findall(text or "")) if q.strip()]


def _window_ids(cited: set[int], spans: dict[int, Span], window: int) -> set[int]:
    return {i + d for i in cited for d in range(-window, window + 1)} & set(spans)


def _numbers_of(spans: list[Span]) -> list[tuple[int, numbers.Number]]:
    return [(s.id, n) for s in spans for n in numbers.numbers_in(s.text)
            if n.kind in numbers.SOURCE_FIGURE_KINDS]


_LETTERS_RE = re.compile(r"[^\W\d_]{4,}")


def _one_slip(a: str, b: str) -> bool:
    """One letter added, lost or changed, or two neighbours swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[i + 1:] == b[i + 1:] or a[i:] == b[i + 1:] or a[i + 1:] == b[i:] \
        or a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:]


def _plain_word(word: str) -> str:
    """Without case or accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c)).casefold()


def _misspelt(name: str, spans, near: str = "") -> list[tuple[str, str]]:
    """Words of a name that are one slip away from a name's word in the source,
    which never writes them so. The reader reads past these (24 of 30 planted).
    Another last letter is an ending ("Russian", "Germans"), except beside the
    name this one nearly is (`near`): "Meyers" for the source's "Meyer"."""
    source = " ".join(s.text for s in spans)
    known = {_plain_word(w) for w in _LETTERS_RE.findall(source)}
    named = [w for w in dict.fromkeys(_LETTERS_RE.findall(source))
             if w[0].isupper() and len(w) > 5]
    close = [w for w in _LETTERS_RE.findall(near) if len(w) > 4]
    out = []
    for w in _LETTERS_RE.findall(name):
        f = _plain_word(w)
        right = None if f in known else next(
            (k for k in close if _one_slip(f, _plain_word(k))), None) or next(
            (k for k in named if len(w) > 5 and f[-1] == _plain_word(k)[-1]
             and _one_slip(f, _plain_word(k))), None)
        if right:
            out.append((w, right))
    return out


def _words_in_source(name: str, spans) -> bool:
    """Is every word of the name a word of the article, or the start of one,
    or the other way round ("Israeli", "Israel")? Not a name with a number:
    "ER 3" beside "ER 2" is another model, whatever else says 3."""
    if re.search(r"\d", name):
        return False
    has: set[str] = set()
    for span in spans:
        words = [w.strip(".,;:!?()[]\"'") for w in names_mod.fold(span.text).lower().split()]
        has.update(words, map("".join, zip(words, words[1:])))    # "Open AI", "OpenAI"
    return all(any(w == h or min(len(w), len(h)) >= 5 and (w.startswith(h) or h.startswith(w))
                   for h in has)
               for w in names_mod.fold(name).lower().split())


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
                  offered: Sequence[str] | None = None,
                  article_text: str = "") -> list[Defect]:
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
    out.extend(_hedge_defects(text, pool, all_spans, window_spans, article_text))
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
    window_texts = [s.text for s in window_spans]
    # (name, the run it was split from by _composed, or None)
    queue = [(n, None) for n in names_mod.name_spans(text)]
    while queue:
        name, whole = queue.pop(0)
        found = {s.id for s in all_spans if _mentioned(name.text, s.text, known)}
        if not found:
            found = _straddling(name.text, spans, known)
        if not found:
            found = _found_in_parts(name, text, spans, known)
        if not found:
            # A run of capitals that glues the article's own names together
            # ("LFM2.5-350M QAD Q4_0") or puts a sentence-initial common word
            # before one ("Creator Matti Haapoja"): judge each name alone.
            pieces = _composed(name, text, known, spans, cited_texts)
            if pieces:
                queue[:0] = [(p, name.text) for p in pieces]
                continue
            pieces = _descriptor_led(name, text, spans)
            if pieces:
                queue[:0] = [(p, whole) for p in pieces]
                continue
        where = _where(found, cited, window_ids)
        if where == "cited":
            continue
        if where in ("elsewhere", "nowhere"):
            # The cited span, or its neighbour (as a name found there would
            # be), writes it as the acronym the source defines: "They argued"
            # beside "the AFA wrote".
            if any(names_mod.written_as_acronym(name.text, t, pairs) for t in window_texts):
                out.append(Defect("name_written_otherwise", False,
                                  f"{name.text!r}: the cited span or its neighbour writes "
                                  f"it as the acronym the source defines for it"))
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
            # A piece of a split run is carried only where a cited fact
            # writes it apart from that run: an extractor writing "California
            # Supreme Court" (or "California's Supreme Court") over "the state
            # Supreme Court" inferred the state (see
            # test_a_borrowed_or_wrong_name_still_blocks).
            carrier = fact_names if whole is None else re.sub(
                r"(?:['’]s)?[\s\-]+".join(re.escape(w) for w in whole.split()), " ",
                fact_names, flags=re.I)
            carried = _mentioned(name.text, carrier, known) \
                or names_mod.written_as_acronym(name.text, carrier, pairs) \
                or _credited_publisher(name.text, text, cited_facts, spans, known)
            why = None if carried or whole is not None else _resolved_elsewhere(
                name, text, cited_facts, spans, cited, found, known)
            if why:
                out.append(Defect("name_from_elsewhere", False,
                                  f"{name.text!r} is named only in span {sorted(found)[:3]}, "
                                  f"outside the citation; {why}"))
                continue
            if carried:
                # Carried is about presence, not role: the cited span may
                # put another name before what this sentence says it did.
                other = subject_swap(name.text, name.end, text, cited_texts,
                                     [s.text for s in window_spans]
                                     + [f.text for f in cited_facts], known, pairs)
                if other:
                    out.append(Defect("subject_swap", False,
                                      f"the cited source says {other!r} does what this "
                                      f"sentence says {name.text!r} does: name {other!r}"))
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
        # "California Supreme Court" / "California Anti-Death Penalty
        # Coalition", "English Rugby Football Union" / "English Prem": a
        # shared place word is not a shared name. Still not in the source,
        # so still blocking below, but not as a near miss of those.
        miss = names_mod.near_miss(
            name.text, [k for k in known
                        if not names_mod.place_led(name.text, names_mod.expand(k, known))],
            known=known)
        if miss:
            out.append(Defect("near_miss_name", True,
                              f"{name.text!r} is not in the source, which names "
                              f"{miss!r}"))
        elif not name.weak and _words_in_source(name.text, all_spans):
            # "ICAEW Suren Thiru" for "Suren Thiru, chief economist at ICAEW",
            # "Israeli" for "Israel": both deleted a true line in baseline 9.
            # An alarm, which the reader answers with the article.
            out.append(Defect("name_from_elsewhere", True,
                              f"the source has the words of {name.text!r} but not the name"))
        else:
            out.append(Defect("name_unsourced", not name.weak,
                              f"{name.text!r} is not named anywhere in the source"))
        for wrong, right in _misspelt(name.text, all_spans, miss or ""):
            out.append(Defect("name_misspelt", False,
                              f"{wrong!r}: the source spells it {right!r}"))

    # Figure-name binding against the evidence.
    sentence_names = names_mod.names_in(text)
    for n in numbers.figures_in(text):
        for name in sentence_names:
            p = names_mod.figure_binding(n, name, window_spans, pairs=pairs)
            if p:
                out.append(Defect("figure_binding", True, p))

    # Quotes.
    sentence_names = [n for n in names_mod.names_in(_unquoted(text))]
    for q in quoted_in(text):
        speakers = [f.speaker for f in cited_facts if f.speaker and f.quote
                    and (quotes.quote_in_text(q, f.quote)
                         or quotes.quote_in_text(f.quote, q))]
        # A sentence credited to a pronoun ("He said the G20 was 'a very Trumpy
        # affair'") names no speaker to compare; who "he" is, the reader judges.
        if speakers and sentence_names and not has_pronoun_subject(text) and not any(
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

    # A paraphrase credited to the wrong person (quote_speaker needs quote marks).
    if not any(d.check == "quote_speaker" for d in out):
        out.extend(speaker_swap_defects(text, cited_facts, spans, cited))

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


def _hedge_defects(text: str, pool: list[tuple[int, numbers.Number]], all_spans: list[Span],
                   window_spans: list[Span], article_text: str) -> list[Defect]:
    """A hedge the source puts on every statement of a figure, or on the
    verb or word it governs, that the sentence drops (baseline 7 planted 24
    and caught 3; FactCG scores a hedged line and its mutant alike). The
    whole article counts as the source here, so a stat callout the spans
    dropped as chrome ("$12K" above its label) states its figure flat."""
    out: list[Defect] = []
    occurrences = [m for _, m in pool] + list(_article_numbers(article_text))
    for n in numbers.figures_in(text):
        why = numbers.hedge_dropped(n, occurrences, text)
        if why:
            out.append(Defect("figure_hedge_dropped", why[1], why[0]))
    plain = [s.text for s in all_spans] + ([article_text] if article_text else [])
    dropped = status.hedge_dropped(_unquoted(text), [s.text for s in window_spans], plain)
    if dropped:
        out.append(Defect("hedge_dropped", True, dropped))
    return out


@functools.lru_cache(maxsize=8)
def _article_numbers(article_text: str) -> tuple[numbers.Number, ...]:
    """The article's source numbers, parsed once per article, not per line."""
    return tuple(m for m in numbers.numbers_in(article_text)
                 if m.kind in numbers.SOURCE_FIGURE_KINDS)


def _unquoted(text: str) -> str:
    return _QUOTED_RE.sub(" ", text or "")


def _carried(cited_facts: list[Fact]) -> str:
    """Everything the cited facts say a name with: a name found here was
    resolved by the extractor, not borrowed by the writer."""
    return " ".join([f.text for f in cited_facts]
                    + [n for f in cited_facts for n in f.names]
                    + [f.speaker or "" for f in cited_facts]
                    + [g.name for f in cited_facts for g in f.figures])


# --------------------------------------------- names written another way
# Baseline 6 deleted true lines for names it could not find, or found only
# outside the citation, when the source gives the same name another way.
# Each rule below is narrow: it only says where the name IS, or makes
# name_from_elsewhere advisory; the reader (stages/verify.py) judges the claim.

# "Ing" and "ed" only, never "ly": Kelly, Emily and Billy are first names.
# Fred, Ted, Sterling and Reed still match, so the source must ALSO use the
# word as a word before the surname (_participle_before).
_PARTICIPLE_RE = re.compile(r"^[A-Z][a-z]+(?:ing|ed)$")
_PART_GAP_RE = re.compile(r"^\s*,\s*(?:[a-z][\w’'-]*,?\s+){0,6}?(?:(?:of|at|for)\s+)?,?\s*$")
# An appositive gives a CURRENT title; a relative clause or a "former" gives
# history. "Ilya Sutskever, who co-founded OpenAI" is not "Ilya Sutskever of
# OpenAI", and "Mira Murati, OpenAI's former CTO" is not either. A gap (or
# the title after a possessive affiliation) holding one of these words, or a
# past-tense verb, is not an affiliation.
_NOT_AFFILIATION = frozenset("""who whom whose which that where when former formerly ex
previously once onetime one-time erstwhile late until then later now since left quit
departed joined founded co-founded cofounded ran led was were is are has had have been
being having worked served""".split())


def _current_title(words: Sequence[str]) -> bool:
    for w in words:
        w = w.strip(",").lower()
        if w in _NOT_AFFILIATION or (len(w) > 4 and w.endswith("ed")):
            return False
    return True


def _occurrences(part: str, text: str) -> list[tuple[int, int]]:
    words = [re.escape(w) for w in names_mod.fold(part).split()]
    if not words:
        return []
    pattern = r"(?<![\w-])" + r"[\s\-]+".join(words) + r"(?:['’]s)?(?![\w-])"
    return [(m.start(), m.end()) for m in re.finditer(pattern, names_mod.fold(text), re.I)]


def _together(a: str, b: str, text: str) -> bool:
    """Does `text` write person-or-body `a` with `b` as its affiliation:
    "A, chief investment strategist, B", "A, the director general of B",
    "head of A, B", or "B's A"?"""
    t = names_mod.fold(text)
    for a0, a1 in _occurrences(a, t):
        for b0, b1 in _occurrences(b, t):
            if b0 >= a1 and _PART_GAP_RE.match(t[a1:b0]) \
                    and _current_title(t[a1:b0].split()) \
                    and (not re.search(r"['’]s$", t[b0:b1])
                         or _current_title(re.findall(r"[\w’'-]+", t[b1:])[:3])):
                return True
            if a0 >= b1 and not t[b1:a0].strip() and re.search(r"['’]s$", t[b0:b1]):
                return True
    return False


# Words that join two names, so "Sterling and Peters" is two people.
_JOINING = frozenset("and or nor with but plus versus vs".split())


def _participle_before(word: str, rest: str, body: Sequence[Span]) -> bool:
    """Does a span write `word` as a WORD before `rest`: "Assuming that
    Steinberg", one or two lowercase words between and none joining two
    people? A first name shaped like a participle ("Fred Ortberg" over
    "Robert Ortberg") is never written that way."""
    surname = r"[\s\-]+".join(re.escape(w) for w in rest.split())
    pat = re.compile(rf"\b{re.escape(word)}\s+((?:[a-z]+\s+){{1,2}}){surname}\b")
    for s in body:
        for m in pat.finditer(s.text):
            if not set(m.group(1).split()) & _JOINING:
                return True
    return False


def _found_in_parts(name, text: str, spans: dict[int, Span], known: list[str]) -> set[int]:
    return _name_parts(name, text, spans, known)[1]


def _name_parts(name, text: str, spans: dict[int, Span],
                known: list[str]) -> tuple[list[str], set[int]]:
    """Spans that write `name` in two parts. A run of capitals can join two
    names the source writes apart: "Susannah Streeter of Wealth Club" over
    "Susannah Streeter, chief investment strategist, Wealth Club", "head of
    Firefox Ajit Varma" over "head of Firefox, Ajit Varma". Each part must be
    a name, and the source must give the second as the first's affiliation
    in one span (an appositive or a possessive): two halves found
    anywhere would pass a near miss ("Unleash Next-gen Magic"). And a
    sentence-initial participle is not part of a name: "Assuming Steinberg"
    over "Assuming that Steinberg", when the source never capitalises the
    word mid-sentence. Returns the parts and the spans."""
    toks = name.text.split()
    body = [spans[k] for k in sorted(spans) if k != BYLINE_SPAN_ID]
    if len(toks) >= 2 and not text[:name.start].strip(" \"“‘'(") \
            and _PARTICIPLE_RE.match(toks[0]) \
            and not any(re.search(rf"[a-z,]\s+{toks[0]}\b", s.text) for s in body):
        rest = " ".join(toks[1:])
        if names_mod.names_in(rest) and _participle_before(toks[0], rest, body):
            hit = {s.id for s in body if _mentioned(rest, s.text, known)}
            if hit:
                return [rest], hit
    for i in range(1, len(toks)):
        a, b = toks[:i], toks[i:]
        if b and b[0].lower() in ("of", "at"):
            b = b[1:]
        if not a or not b or a[-1].lower() in names_mod._CONNECTORS:
            continue
        a_s, b_s = " ".join(a), " ".join(b)
        if names_mod.names_in(a_s) != [a_s] or names_mod.names_in(b_s) != [b_s]:
            continue
        hit = {s.id for s in body if _together(a_s, b_s, s.text)}
        if hit:
            return [a_s, b_s], hit
    return [], set()


# ------------------------------------------- names the source never writes
# Baseline 7 deleted ten true QAD lines as a near miss of "LFM2.5-230M":
# "the LFM2.5-230M and LFM2.5-350M QAD Q4_0 checkpoints" made one run of
# capitals, "LFM2.5-350M QAD Q4", that the article writes as two names. It
# deleted "Creator Matti Haapoja's video" for a name the source writes as
# "content creators including Matti Haapoja". Both pieces are names the
# article itself writes; the check asks about each.


def _composed(name, text: str, known: list[str], spans: dict[int, Span],
              cited_texts: Sequence[str] = ()) -> list:
    """`name` split into two or more names the article itself writes, each
    whole (fewest pieces), or []. Never when a name the article writes
    opens and closes on the same words with a different middle, or a span
    writes two neighbouring pieces with a few words between them, either
    way round: that is the near miss itself ("Microsoft Copilot" beside
    "Microsoft 365 Copilot"), or a title dropped from between them ("Nvidia
    Jensen Huang" beside "Nvidia CEO Jensen Huang", "BlackRock Larry Fink"
    beside "Larry Fink, CEO of BlackRock"), which stays blocked as before."""
    seg = text[name.start:name.end]
    toks = [(m.group(0), name.start + m.start(), name.start + m.end())
            for m in re.finditer(r"\S+", seg)]
    if len(toks) < 2:
        return []
    whole = names_mod._norm_tokens(name.text)
    written = {" ".join(names_mod._norm_tokens(k)) for k in known}
    for k in known:
        kt = names_mod._norm_tokens(k)
        if len(kt) >= 2 and kt != whole and kt[0] == whole[0] and kt[-1] == whole[-1]:
            return []
    best: dict[int, list | None] = {len(toks): []}
    for i in range(len(toks) - 1, -1, -1):
        best[i] = None
        for j in range(len(toks), i, -1):
            if (i, j) == (0, len(toks)) or best[j] is None:
                continue
            piece = text[toks[i][1]:toks[j - 1][2]]
            if " ".join(names_mod._norm_tokens(piece)) not in written \
                    or not any(names_mod._is_cap(t[0]) for t in toks[i:j]):
                continue
            cand = [names_mod.Name(re.sub(r"\s+", " ", piece), toks[i][1], toks[j - 1][2],
                                   False)] + best[j]
            if best[i] is None or len(cand) < len(best[i]):
                best[i] = cand
    pieces = best[0] if best[0] and len(best[0]) >= 2 else []
    # Words of people and organisations glue into the conflation the near-miss
    # test exists for: "Brian Kao" from Brian Schatz and Martin Kao, "Kolder
    # PR manager" over "Higgsfield PR manager", "Google Satya Nadella". So
    # either identifiers only (every word carries a digit or is an acronym,
    # one carries a digit: "LFM2.5-350M" + "QAD Q4"), or two single words
    # the second of which the cited span names and which ends no longer name
    # the article writes ("Replit" + the span's "Agent", where "Kao" ends
    # "Martin Kao", "PR" ends "Higgsfield PR", and "Brian Hawaiian" puts a
    # word the citation never names after Brian Schatz's first name).
    if not pieces:
        return []
    if not (all(_identifier(p.text) for p in pieces)
            and any(re.search(r"\d", p.text) for p in pieces)):
        last = names_mod._norm_tokens(pieces[-1].text)
        if len(pieces) != 2 or any(len(names_mod._norm_tokens(p.text)) != 1 for p in pieces) \
                or not any(names_mod.mentions(t, pieces[-1].text) for t in cited_texts) \
                or any(len(kt) >= 2 and kt[-1] == last[0]
                       for kt in map(names_mod._norm_tokens, known)):
            return []
    texts = [names_mod.fold(spans[k].text) for k in sorted(spans)]
    for a, b in zip(pieces, pieces[1:]):
        pa, pb = (r"[\s\-]+".join(re.escape(w) for w in names_mod.fold(x.text).split())
                  for x in (a, b))
        apart = re.compile(rf"(?<![\w-]){pa}(?:['’]s)?,?\s+(?:\S+\s+){{1,3}}{pb}(?![\w-])"
                           rf"|(?<![\w-]){pb},\s+(?:\S+\s+){{1,4}}{pa}(?![\w-])", re.I)
        if any(apart.search(t) for t in texts):
            return []
    return pieces


def _identifier(piece: str) -> bool:
    return all(re.search(r"\d", w) or (w.isupper() and len(re.sub(r"\W", "", w)) >= 2)
               for w in piece.split())


def _descriptor_led(name, text: str, spans: dict[int, Span]) -> list:
    """[the rest of `name`] when its first word is a sentence-initial common
    noun that a source span applies to the rest, in lowercase ("Creator
    Matti Haapoja" over "content creators including Matti Haapoja", or
    "Matti Haapoja, a creator"), and that the source never capitalises
    mid-sentence; else []. Applied, never merely present: "Governor Adams"
    over "The governor praised Adams" is a title given to the wrong man."""
    toks = list(re.finditer(r"\S+", text[name.start:name.end]))
    if len(toks) < 2 or text[:name.start].strip(" \"“‘'(") \
            or not re.fullmatch(r"[A-Z][a-z]+", toks[0].group(0)):
        return []
    word = toks[0].group(0)
    body = [spans[k].text for k in sorted(spans) if k != BYLINE_SPAN_ID]
    if any(re.search(rf"[a-z,;:]\s+{word}s?\b", t) for t in body):
        return []
    start = name.start + toks[1].start()
    rest = names_mod.Name(re.sub(r"\s+", " ", text[start:name.end]), start, name.end, False)
    r = r"[\s\-]+".join(re.escape(w) for w in names_mod.fold(rest.text).split())
    w = re.escape(word.lower())
    applied = re.compile(
        rf"\b{w}s?\s+(?:(?:including|such\s+as|like|named|called)\s+)?{r}\b"
        rf"|\b{r},\s+(?:a|an|the|another|fellow)\s+(?:[\w-]+\s+){{0,2}}{w}\b")
    if not any(applied.search(names_mod.fold(t)) for t in body):
        return []
    return [rest]


_SUBJECT_PRONOUNS = frozenset("we they he she it".split())
_SPAN_QUOTE_RE = re.compile(r"[“\"][^”\"]*(?:[”\"]|$)")
# How many spans before the citation an antecedent may sit.
ANTECEDENT_SPANS = 3


def _loose(word: str) -> str:
    return re.sub(r"(?:ing|ed|es|s)$", "", word) if len(word) > 3 else word


def _resolves_pronoun(name, text: str, cited: set[int], spans: dict[int, Span],
                      found: set[int]) -> bool:
    """The sentence writes `name` where a cited span has a subject pronoun
    ("if Europe stands still" over "If we stand still", Aschbacher speaking
    for Europe one span earlier): the same two words follow both, and the
    name is in one of the ANTECEDENT_SPANS spans before the citation, where
    an antecedent sits. Which antecedent is right is the reader's to judge;
    it is not a name from nowhere. A "we" counts
    only inside a quote: the publisher's own "We built ..." is the
    publisher, and resolving it to any earlier name ("GPU Management built")
    is how an entity swap would pass."""
    first = min(cited)
    near = [i for i in found if first - ANTECEDENT_SPANS <= i < first]
    if not near:
        return False
    after = [_loose(w) for w, _, _ in _toks(text[name.end:])[:2]]
    if len(after) < 2:
        return False
    before = [_loose(w) for w, _, _ in _toks(text[:name.start])[-1:]]
    for i in sorted(cited):
        t = spans[i].text
        quoted = [(m.start(), m.end()) for m in _SPAN_QUOTE_RE.finditer(t)]
        toks = _toks(t)
        for k, (w, a, _) in enumerate(toks):
            nxt = [_loose(x[0]) for x in toks[k + 1:k + 3]]
            # The same two words after, or, for a quoted "we" whose speaker
            # names it in his own quoted words just before, the same word
            # before and the second word after: "if Europe stood still" over
            # Aschbacher's "If we stand still", after his "Europe has made a
            # historic decision". Any other near name ("what Alongside
            # classifies as" over LinkedIn's "what we classify as") is not
            # the speaker's side.
            same = nxt == after or (
                w == "we" and before and k > 0 and [_loose(toks[k - 1][0])] == before
                and len(nxt) == 2 and nxt[1] == after[1]
                and any(names_mod.mentions(q.group(0), name.text)
                        for j in near for q in _SPAN_QUOTE_RE.finditer(spans[j].text)))
            if w in _SUBJECT_PRONOUNS and same \
                    and (w != "we" or any(q0 < a < q1 for q0, q1 in quoted)) \
                    and (w == "we" or not _named_between(name.text, max(near), i, a, spans)):
                return True
    return False


def _named_between(name: str, j: int, i: int, at: int, spans: dict[int, Span]) -> bool:
    """Does anyone other than `name` get named between its last mention in
    span `j` and offset `at` of span `i`? Then "he" (or she, they, it) more
    likely means that nearer name: "Alice Smith praised the merger. Bob
    Jones criticised it. He resigned." A quoted "we" is the speaker's side,
    and the speaker is named between by design, so it is not asked this."""
    last = spans[j].text
    cut = max((m.end() for m in re.finditer(
        r"[\s\-]+".join(re.escape(w) for w in name.split()), last, re.I)), default=0)
    between = [last[cut:]] + [spans[k].text for k in range(j + 1, i) if k in spans] \
        + [spans[i].text[:at]]
    return any(not names_mod.mentions(name, n) for n in names_mod.names_in(" ".join(between)))


# Job titles names.py does not split names on (lowercase in every stored
# case), which an affiliation may stand before: "EFF staff technologist
# Cooper Quintin" over the source's own "EFF staff technologist Cooper
# Quintin told Ars", in a span outside the citation.
_MORE_TITLES = frozenset("""technologist correspondent strategist economist attorney lawyer
counsel fellow adviser advisor activist campaigner specialist consultant architect
designer columnist journalist writer producer organizer organiser historian
""".split())


def _affiliation_of_credited(name, text: str, cited_facts: list[Fact],
                             spans: dict[int, Span]) -> bool:
    """`name` is the affiliation in a title the sentence gives the person a
    cited fact credits ("Esa director general Josef Aschbacher", "Esa's
    director general warned") and one source span gives that person the
    same title with that name ("Josef Aschbacher, the director general of
    Esa")."""
    m = re.match(r"(?:['’]s)?((?:\s+[a-z][a-z-]*){1,5})", text[name.end:])
    if not m:
        return False
    words = m.group(1).split()
    last = max((i for i, w in enumerate(words)
                if w in names_mod._JOINERS or w in _MORE_TITLES), default=None)
    if last is None:
        return False
    title = words[last]
    people = [w for f in cited_facts for w in (f.speaker, f.attribution)
              if w and w.strip() and w.strip().lower() not in names_mod._PRONOUNS]
    after = text[name.end + m.start(1):]
    nxt = next(iter(names_mod.name_spans(after)), None)
    if nxt is not None and not after[:nxt.start].strip(" ,") \
            and " ".join(words[:last + 1]) in after[:nxt.start]:
        people.append(nxt.text)
    for s in spans.values():
        if s.id == BYLINE_SPAN_ID or not re.search(rf"\b{re.escape(title)}\b", s.text, re.I):
            continue
        if not names_mod.mentions(s.text, name.text):
            continue
        if any(names_mod.speaker_named(p, s.text) for p in people):
            return True
    return False


def _publisher_subject(name: str, cited_facts: list[Fact], spans: dict[int, Span],
                       cited: set[int], text: str, known: list[str]) -> bool:
    """The publisher the byline names, made the subject of its own post's
    narration ("Mistral AI has launched Agentic Search" over Mistral's
    "Agentic Search builds on your existing search index"): a cited fact's
    checked attribution is the publisher, and the cited spans name nobody
    the sentence leaves out. A customer story names its customer there
    ("Asana removed Enzyme"), so "OpenAI removed Enzyme" stays blocked."""
    byline = spans.get(BYLINE_SPAN_ID)
    if byline is None or not _mentioned(name, byline.text, known):
        return False
    if not any(f.attribution and isinstance(f.checks.get("attribution"), dict)
               and f.checks["attribution"].get("ok") and _mentioned(name, f.attribution, known)
               for f in cited_facts):
        return False
    for i in cited:
        for n in names_mod.names_in(spans[i].text):
            if not _mentioned(n, text, known) and not _mentioned(n, byline.text, known):
                return False
    return True


def _resolved_elsewhere(name, text: str, cited_facts: list[Fact], spans: dict[int, Span],
                        cited: set[int], found: set[int], known: list[str]) -> str | None:
    """Why a name found only outside the citation, and carried by no cited
    fact, is still not a name borrowed from elsewhere; None when it is."""
    whole = any(_mentioned(name.text, s.text, known) for s in spans.values())
    parts, _ = ([], set()) if whole else _name_parts(name, text, spans, known)
    if len(parts) == 2 and any(_mentioned(p, _carried(cited_facts), known) for p in parts):
        return (f"the source writes {parts[0]!r} and {parts[1]!r} together, and a cited "
                f"fact carries one")
    if _publisher_subject(name.text, cited_facts, spans, cited, text, known):
        return "the publisher, narrating its own post"
    if _affiliation_of_credited(name, text, cited_facts, spans):
        return "the source gives it as the credited speaker's affiliation"
    if _resolves_pronoun(name, text, cited, spans, found):
        return "it resolves the cited span's pronoun"
    if _fills_reference(name, text, [spans[i].text for i in sorted(cited)],
                        cited_facts, spans):
        return "it names what the cited span refers to without a name"
    # The author ("By X", "Posted by X"; never the byline, whose publisher has
    # its own rules) and an interview's guest, only in the crediting
    # position: "..., according to Hart" over the guest's unlabelled answer.
    # The guest only where a cited fact credits the guest: the extractor
    # read the transcript's turn. Anyone else the guest's article quotes
    # (Schmitt, OpenAI) credited to the guest is the swap.
    if _credits(name.text, text):
        body = [spans[k] for k in sorted(spans) if k != BYLINE_SPAN_ID]
        if _authored(name.text, body, byline_only=True):
            return "the source shows it as the article's author"
        if _interviewee(name.text, spans) and any(
                names_mod.speaker_named(w, name.text)
                for f in cited_facts for w in (f.attribution, f.speaker) if w):
            return "the article introduces it as the person it interviews"
    return None


# A cited span that refers to someone without a name: "its English
# counterpart", "our model", "Company researchers". Baseline 7 deleted true
# lines that put the name in its place ("approached the RFU to make the
# case", "Tenet substantially outperforms", "projects Asana believes are
# practical") as a name borrowed from elsewhere, or as a swapped speaker.
# Filling the slot is not enough: any name fits a slot, and a swapped name
# ("who will run Americas" over "who will run the division") fills it just as
# well. The SOURCE must tie this name to the phrase (_tied_to_phrase).
_REF_DETS = frozenset("the its our their his her".split())
# Only an organisation's own word: "our models" or "its models" says nothing
# about which country "models from China" names.
_REF_MODIFIERS = frozenset("company company's firm firm's".split())
# "Researchers at Adversa", "engineers from Asana": the head noun is the claim's.
_HEAD_BEFORE_RE = re.compile(r"\b([a-z]+)\s+(?:at|of|from|with)\s+(?:the\s+)?$")
_APPOSED_DETS = r"(?:the|a|an|its|our|their|his|her)"


def _phrases(t: str, toks: list) -> list[tuple[int, int]]:
    """Token ranges [k, e) of reference phrases in span text `t`: a
    determiner and one to three words, ending on a lowercase word."""
    out = []
    for k, (w, _, _) in enumerate(toks):
        if w not in _REF_DETS:
            continue
        for e in range(k + 2, min(k + 5, len(toks) + 1)):
            head = t[toks[e - 1][1]:toks[e - 1][2]]
            if head.isalpha() and head.islower():
                out.append((k, e))
                break
    return out


def _initialism_of(name: str, text: str) -> bool:
    """`name` is the initials of the closing words of a name `text` writes:
    "RFU" for the extractor's "English Rugby Football Union", which resolved
    the span's "its English counterpart"."""
    short = name.strip()
    if not re.fullmatch(r"[A-Z]{2,6}", short):
        return False
    for n in names_mod.names_in(text or ""):
        words = n.split()
        if any(names_mod._initials(" ".join(words[i:])) == short for i in range(len(words))):
            return True
    return False


def _tied_to_phrase(name: str, head: str, cited_facts: list[Fact],
                    spans: dict[int, Span], *, prep: bool = False) -> bool:
    """Does the source itself tie `name` to the reference phrase whose head
    noun is `head`? Either a cited fact resolves it (writes the name, or a
    name whose initials it is), or a span sets the name beside that noun:
    "Harvey Tenet, our first post-trained open-weight model", "a model
    called Tenet", "its model, Tenet"; with `prep`, "a researcher at
    security firm Adversa" for "Researchers at Adversa"."""
    carried = _carried(cited_facts)
    if not prep and (names_mod.mentions(carried, name) or _initialism_of(name, carried)):
        return True
    h = re.escape(head) + r"(?:s|es)?"
    for k in sorted(spans):
        if k == BYLINE_SPAN_ID:
            continue
        t = names_mod.fold(spans[k].text)
        for n in names_mod.name_spans(t):
            if not names_mod.mentions(n.text, name):
                continue
            before, after = t[:n.start], t[n.end:]
            if prep:
                if re.search(rf"\b{h}\s+(?:at|of|from|with)\s+(?:the\s+)?(?:[\w-]+\s+){{0,2}}$",
                             before, re.I):
                    return True
                continue
            if re.match(rf",\s+{_APPOSED_DETS}\s+(?:[\w-]+\s+){{0,4}}{h}\b", after, re.I) \
                    or re.search(rf"\b{h},?\s+(?:(?:which|that)\s+(?:\S+\s+){{1,2}})?"
                                 rf"(?:called|calling|named|dubbed|known\s+as)\s+$", before, re.I) \
                    or re.search(rf"\b{_APPOSED_DETS}\s+(?:[\w-]+\s+){{0,2}}{h},\s+$",
                                 before, re.I):
                return True
    return False


def _fills_reference(name, text: str, cited_texts: Sequence[str],
                     cited_facts: list[Fact], spans: dict[int, Span]) -> bool:
    """Does the sentence put `name` where a cited span has a reference
    phrase, with the same two words after it ("the RFU to make" over "its
    English counterpart to make"), or say "<noun> at NAME" where the span
    says "Company <noun>" ("Researchers at Adversa" over "Company
    researchers"), AND does the source tie that name to that phrase
    (_tied_to_phrase)? Which referent is right is the reader's to judge;
    this only says the name is not one borrowed from nowhere."""
    possessive = bool(re.match(r"['’]s\b", text[name.end:]))
    after = [_loose(w) for w, _, _ in _toks(re.sub(r"^['’]s\b", "", text[name.end:]))[:2]]
    claim_before = [w for w, _, _ in _toks(text[:name.start])]
    hb = _HEAD_BEFORE_RE.search(text[:name.start].lower())
    head = hb.group(1) if hb else None
    for t in cited_texts:
        toks = _toks(t)
        if len(after) == 2 and not possessive:
            for k, e in _phrases(t, toks):
                # Lowercase words after it: in "the state Supreme Court"
                # the phrase is part of a name, and a state read into it is
                # the inference names.py declines ("Texas Supreme Court").
                # And the sentence must not say the phrase itself before the
                # name: "the resulting Metal draft models" over "the
                # resulting draft models" put a name INTO the phrase.
                nxt = toks[e:e + 2]
                if [_loose(x[0]) for x in nxt] == after \
                        and all(t[a:b].islower() for _, a, b in nxt) \
                        and [w for w, _, _ in toks[k:e]] != claim_before[-(e - k):] \
                        and _tied_to_phrase(name.text, toks[e - 1][0], cited_facts, spans):
                    return True
        if head and len(head) > 3:
            for k in range(1, len(toks)):
                if _loose(toks[k][0]) == _loose(head) and toks[k - 1][0] in _REF_MODIFIERS \
                        and _tied_to_phrase(name.text, _loose(head), cited_facts, spans,
                                            prep=True):
                    return True
    return False


_INTERVIEW_BEFORE_RE = re.compile(
    r"\b(?:(?:talking|speaking|spoke|talked|chatting|chatted|sat\s+down|sitting\s+down)"
    r"\s+(?:with|to)|interview(?:ing|ed)?(?:\s+with)?|joined\s+by"
    r"|guests?\s+(?:today\s+)?(?:is|are|was))\s+$", re.I)


def _interviewee(name: str, spans: dict[int, Span]) -> bool:
    """The article is an interview and introduces `name` as the person it
    talks with ("Today on Decoder, I'm talking with Robert Hart"). A
    transcript then gives that person's answers with no name beside them,
    so a line crediting the guest names someone the citation never does."""
    body = [spans[k] for k in sorted(spans) if k != BYLINE_SPAN_ID]
    if not any(re.search(r"\binterview", s.text, re.I) for s in body):
        return False
    for s in body:
        for n in names_mod.name_spans(s.text):
            if len(n.text.split()) >= 2 and _INTERVIEW_BEFORE_RE.search(s.text[:n.start]) \
                    and names_mod.speaker_named(n.text, name):
                return True
    return False


# ------------------------------------------------------- invented specifics
# Details a writer appends that a model judge waved through: baseline 5 shipped
# 13 tails like "..., the company said in a statement on Monday.". Each
# check below is licensed by the WHOLE article (attribution usually sits in
# another paragraph from the fact it covers), and each claim pattern is
# narrow on purpose: these veto without a model, so every real sentence in
# every stored run was replayed against them before they were made blocking.

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WEEKDAY_RE = re.compile(r"(?<![\w-])(" + "|".join(_WEEKDAYS) + r")(?![\w-])", re.I)
# A weekday is a date only after one of these, or before a time of day:
# "a Monday-morning problem", "Cyber Monday" and "Saturday Night Live" are not.
# A reporting verb counts too: "Google said Monday it will ship".
_DATE_BEFORE = frozenset("on last this next by until till since from through early late "
                         "every said says announced confirmed reported revealed unveiled "
                         "launched released told".split())
_DATE_AFTER_RE = re.compile(r"\s+(?:morning|afternoon|evening|night)\b(?!-)")
_DAY_ALT = "Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
# Proper names that carry a weekday and say nothing about a date. Masked in
# the source before it licenses a day ("Saturday Night Live" in the Variety
# article must not license an invented "on Saturday") and skipped in the claim.
# A LIST, never "a weekday before a capitalised word": that masked the dated
# day of "On Tuesday Google announced", "Late Friday OpenAI said" and
# "Thursday ET", so the source licensed nothing and a true sentence that kept
# the day was blocked; and it hid "On Monday Apple released" in a claim.
_WEEKDAY_NAMES_RE = re.compile(
    r"\b(?:Mail|Independent|Scotland|Wales|Observer|Sunday) on Sunday\b"
    r"|\b(?:Black|Cyber|Super|Good|Ash|Fat|Giving|Easter|Palm|Holy|Maundy|Bloody|Blue"
    rf"|Manic|Shrove|Low|Whit|Trinity|Super Bowl|Girl|Man|Joe) (?:{_DAY_ALT})\b"
    rf"|\b(?:{_DAY_ALT}) (?:Night (?:Live|Football|Baseball|Basketball|Raw|Lights|Smackdown"
    r"|Fights|Night)|Evening Post|Business Post|Times|Telegraph|Mirror|Express|Post|Herald"
    r"|Tribune|Independent|Mail|People|World|Star|Sport|Age|Ticket|School|Service)\b"
    rf"|\bMonday\.com\b")
# "Tue.", "Thurs.": an abbreviated day in the source licenses the full name.
_DAY_ABBREV_RE = re.compile(r"(?<!The )\b(Mon|Tues?|Wed|Thu(?:rs?)?|Fri|Sat|Sun)\.")
_ABBREV_DAY = {"mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday",
               "thu": "thursday", "thur": "thursday", "thurs": "thursday", "fri": "friday",
               "sat": "saturday", "sun": "sunday"}
_MONTH_NUM = {m: i for i, m in enumerate(
    "january february march april may june july august september october november "
    "december".split(), 1)}
_MONTH_NUM.update({m[:3]: i for m, i in list(_MONTH_NUM.items())})
_MONTH_NUM["sept"] = 9
_MONTH_ALT = "|".join(sorted(_MONTH_NUM, key=len, reverse=True))
# Full dates only (day, month AND year): "16 December 2026", "December 16,
# 2026", "Dec. 16, 2026", "2026-12-16".
_FULL_DATE_RES = (
    re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_ALT})\.?,?\s+(\d{{4}})\b", re.I),
    re.compile(rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I),
    re.compile(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?!\d)"),
)


def _derived_weekdays(texts: Sequence[str]) -> set[str]:
    """The weekdays of every full date the texts give."""
    import datetime
    out: set[str] = set()
    for t in texts:
        for i, pattern in enumerate(_FULL_DATE_RES):
            for m in pattern.finditer(t or ""):
                g = m.groups()
                try:
                    if i == 0:
                        y, mo, d = int(g[2]), _MONTH_NUM[g[1].lower()], int(g[0])
                    elif i == 1:
                        y, mo, d = int(g[2]), _MONTH_NUM[g[0].lower()], int(g[1])
                    else:
                        y, mo, d = int(g[0]), int(g[1]), int(g[2])
                    out.add(_WEEKDAYS[datetime.date(y, mo, d).weekday()])
                except (ValueError, KeyError):
                    continue
    return out


def _dated_weekdays(text: str) -> list[str]:
    """Weekdays `text` uses as a date ("on Monday", "last Friday", "Tuesday
    evening"), outside quotes and outside names that carry one."""
    text = _unquoted(text)
    masked = _WEEKDAY_NAMES_RE.sub(lambda m: "x" * len(m.group(0)), text)
    out = []
    for m in _WEEKDAY_RE.finditer(masked):
        before = re.findall(r"[A-Za-z]+", masked[max(0, m.start() - 20):m.start()])
        dated = bool(before and before[-1].lower() in _DATE_BEFORE) \
            or bool(_DATE_AFTER_RE.match(masked, m.end()))
        if dated:
            out.append(m.group(1).lower())
    return out


def date_defects(text: str, source_texts: Sequence[str], published: str = "") -> list[Defect]:
    """A weekday given as a date that the source never gives: the weekday
    counterpart of year_unsourced. names.py splits names on calendar words,
    so an invented "on Monday" reached no other check. Licensed by the day's
    full name anywhere in the source (after masking names that carry one), or
    by the weekday of a full date in the source or its publication date."""
    days = _dated_weekdays(text)
    if not days:
        return []
    source = _WEEKDAY_NAMES_RE.sub(" ", " ".join(source_texts))
    named = {m.group(1).lower() for m in _WEEKDAY_RE.finditer(source)}
    named |= {d for d in _WEEKDAYS if re.search(rf"\b{d}s\b|\b{d}['’]s\b", source, re.I)}
    named |= {_ABBREV_DAY[m.group(1).lower()] for m in _DAY_ABBREV_RE.finditer(source)}
    named |= _derived_weekdays(list(source_texts) + [published or ""])
    return [Defect("date_unsourced", True,
                   f"{day.capitalize()!r} is not a day the source gives: leave the day out")
            for day in dict.fromkeys(days) if day not in named]


_SOURCING_NOUNS = (r"(?:people|persons?|person|sources?|officials?|executives?|employees?"
                   r"|insiders?|staffers?|individuals?|aides?)")
_COUNT = r"(?:(?:two|three|four|five|six|seven|eight|nine|ten|several|multiple|many|\d+)\s+)?"
# "people familiar with" is sourcing only when someone is quoted through it:
# "About 2,000 people close to the fire were told to evacuate" and "Employees
# familiar with AI tools saved two hours per week" are not.
_SOURCING_GOVERNED = (
    rf"\b{_COUNT}{_SOURCING_NOUNS}\s+(?:who\s+(?:are|were|is|was)\s+)?"
    r"(?:familiar\s+with|briefed\s+on|with\s+(?:direct\s+)?knowledge\s+of|close\s+to"
    r"|not\s+authori[sz]ed\s+to)\b")
# These say anonymity outright and need no frame.
_SOURCING_FRAMES = (
    rf"\b{_SOURCING_NOUNS}\s+who\s+(?:spoke|asked|requested|declined)\s+"
    r"(?:on\s+(?:the\s+)?condition|not\s+to\s+be|anonymity|to\s+be\s+(?:named|identified)"
    r"|to\s+remain\s+anonymous)",
    r"\bon\s+(?:the\s+)?condition\s+of\s+anonymity\b",
    r"\bspeaking\s+anonymously\b",
    r"\bwho\s+asked\s+not\s+to\s+be\s+(?:named|identified)\b",
    r"\b(?:unnamed|anonymous)\s+sources?\b",
)
_GOVERNED_RE = re.compile(_SOURCING_GOVERNED, re.I)
_SOURCING_RE = re.compile("|".join(f"(?:{p})" for p in _SOURCING_FRAMES), re.I)
# The frame that makes "people familiar with" a source: directly after
# "according to", "citing", "per" or a speech verb, or as the subject of an
# active speech verb later in the same clause ("..., two people familiar with
# the plans said"; never the passive "were told").
_GOVERN_BEFORE_RE = re.compile(
    r"\b(?:according\s+to|citing|per|said|says|say|told\s+(?:[A-Z][\w.&'’-]*\s+){1,4}"
    r"|reported|reports)\s+(?:(?:a|an|the)\s+)?$", re.I)
_GOVERN_AFTER_RE = re.compile(
    r"^[^.;:!?]{0,100}?(?<!\bwere)(?<!\bwas)(?<!\bare)(?<!\bis)(?<!\bbe)(?<!\bbeen)"
    r"\s+(?:said|say|says|told|confirmed|cautioned|warned|added)\b", re.I)
# What licenses anonymous sourcing in the source: any frame above, governed
# or not, and the plainer ways news copy cites someone it does not name.
_SOURCING_LICENSE_RE = re.compile(
    rf"\b(?:sources?|people|persons?|officials?|insiders?|executives?|employees?|staffers?"
    r"|aides?)\s+(?:said|say|says|told)\b"
    rf"|\b(?:unnamed|anonymous|unidentified)\s+(?:[\w-]+\s+)?{_SOURCING_NOUNS}"
    rf"|\b(?:according\s+to|citing|per)\s+(?:(?:a|an|one|the)\s+)?{_COUNT}(?:[\w-]+\s+){{0,2}}?"
    rf"{_SOURCING_NOUNS}\b"
    rf"|\b{_SOURCING_NOUNS}\s+(?:involved\s+in|knowledgeable|in\s+the\s+know|privy\s+to"
    r"|briefed|with\s+(?:direct\s+)?knowledge)", re.I)


def _governed(text: str):
    """The first "people familiar with" frame through which `text` quotes
    someone, or None."""
    for m in _GOVERNED_RE.finditer(text):
        if _GOVERN_BEFORE_RE.search(text[:m.start()]) or _GOVERN_AFTER_RE.match(text[m.end():]):
            return m
    return None


def _anonymous(text: str) -> bool:
    return bool(_SOURCING_RE.search(text) or _GOVERNED_RE.search(text)
                or _SOURCING_LICENSE_RE.search(text))


# A claim the cited span credits to someone NAMED: "..., the Financial Times
# reported last month", "according to Reuters".
_NAMED_CREDIT_AFTER_RE = re.compile(
    r"^(?:\s*,[^,.;:]{1,90},)?(?:\s+(?:has|have|had|also|first|previously|earlier))*"
    r"\s+(?:reported|reports|revealed|reveals|said|says|wrote|writes|found)\b")
_NAMED_CREDIT_BEFORE_RE = re.compile(
    r"\b(?:according\s+to|citing|reported\s+by)\s+(?:the\s+)?$", re.I)
# The credit a reporter appends to a claim: ", Bloomberg reported." Preferred
# over a name at the head of the clause, which is usually the claim's own
# actor ("Apple has told suppliers ..., Bloomberg reported").
_TRAILING_CREDIT_BEFORE_RE = re.compile(r"[,;]\s*(?:the\s+)?$", re.I)


def _named_credit(text: str) -> str | None:
    found = None
    for n in names_mod.name_spans(text):
        if _NAMED_CREDIT_BEFORE_RE.search(text[:n.start]):
            return n.text
        if _NAMED_CREDIT_AFTER_RE.match(text[n.end:]):
            if _TRAILING_CREDIT_BEFORE_RE.search(text[:n.start]):
                return n.text
            found = found or n.text
    return found


def sourcing_defects(text: str, source_texts: Sequence[str],
                     cited_texts: Sequence[str] | None = None,
                     window_texts: Sequence[str] | None = None) -> list[Defect]:
    """Anonymous sourcing the source never uses ("according to three people
    familiar with the matter" over a company's own blog post). Licensed only
    by anonymous sourcing in the source, in any of its usual forms; single
    words are not enough ("an unnamed internal model", "familiar file-system
    operations").

    A sentence that cites facts is licensed only by the cited spans (+/- the
    citation window), not by the whole article: baseline 6 shipped "The
    Financial Times reported ... a prototype of super sensing AI glasses,
    according to three people familiar with the matter", licensed by "sources
    familiar with Meta's thinking" one span later, about another claim. And
    when the cited spans themselves credit the claim to someone named ("the
    Financial Times reported") and carry no anonymous sourcing, the sourcing
    in the window belongs to the neighbouring claim, not this one."""
    plain = _unquoted(text)
    m = _SOURCING_RE.search(plain) or _governed(plain)
    if not m:
        return []
    frame = m.group(0).strip()
    if cited_texts is None:
        if _anonymous(" ".join(source_texts)):
            return []
        return [Defect("anonymous_sourcing_unsourced", True,
                       f"{frame!r}: the source cites no anonymous or unnamed "
                       f"sources: leave the sourcing out")]
    cited_text = " ".join(cited_texts)
    if _anonymous(cited_text):
        return []
    named = _named_credit(cited_text)
    if named:
        return [Defect("anonymous_sourcing_unsourced", True,
                       f"{frame!r}: the cited source credits this to {named!r}, not to "
                       f"anonymous sources: leave the sourcing out")]
    if _anonymous(" ".join(window_texts or ())):
        return []
    return [Defect("anonymous_sourcing_unsourced", True,
                   f"{frame!r}: the cited source cites no anonymous or unnamed "
                   f"sources: leave the sourcing out")]


# Only a statement as a channel of speech: "in its opening statement" in a
# trial is a phase of argument, so the claim may modify "statement" with
# these words and no others.
_STATEMENT_MOD = (r"(?:(?:brief|short|written|separate|joint|official|public|prepared"
                  r"|emailed|e-mailed|later|subsequent|new|follow-up|lengthy|terse|formal"
                  r"|shared|statement)\s+)?")
_STATEMENT_CLAIM_RE = re.compile(
    rf"\b(?:in|via|through)\s+(?:a|an|its|his|her|their|the)\s+{_STATEMENT_MOD}statements?\b"
    r"|\b(?:issued|released|put\s+out|published|sent)\s+(?:a|an|its|his|her|their)\s+"
    rf"{_STATEMENT_MOD}statements?\b", re.I)
_STATEMENT_SOURCE_RE = re.compile(r"\b(?<!-)statements?\b", re.I)
# "Financial statements" and their kin are documents, not something said.
_NOT_SAID_BEFORE = frozenset("financial income bank mission vision cash-flow flow balance "
                             "problem fashion earnings account".split())
# Any other written or relayed channel licenses "in a statement" too: a press
# release, an emailed comment, a spokesperson's reply, a company telling a
# publication. What the check exists for is a channel added to a bare "X
# said". Constructions, never bare nouns: "the 1.6 release", "user comments"
# and "launch emails" are not channels of speech.
_CHANNELS = (r"(?:press\s+release|news\s+release|release|e-?mail|comment|response|reply"
             r"|letter|memo|blog(?:\s+post)?|post|filing|note|remarks|announcement|interview"
             r"|speech|testimony|message|update|tweet|video|press\s+conference"
             r"|(?:conference|earnings|investor)\s+call)s?")
_CHANNEL_RE = re.compile(
    r"(?i:\b(?:press|news)\s+release\b"
    rf"|\b(?:in|via|through|from)\s+(?:a|an|its|his|her|their|the)\s+(?:[\w’'-]+\s+){{0,2}}?"
    rf"{_CHANNELS}\b"
    r"|\be-?mailed\s+(?:comment|statement|response|reply|remarks)"
    r"|\bannouncement\s+(?:said|says|stated|states)\b"
    r"|\bspokes(?:person|man|woman|people)\b[^.]{0,60}?\b(?:said|says|told)\b"
    r"|\b(?:said|says|told)\b[^.]{0,30}?\bspokes(?:person|man|woman)\b)"
    r"|\btold\s+(?:The\s+)?[A-Z]")


def statement_defects(text: str, source_texts: Sequence[str]) -> list[Defect]:
    """Said "in a statement" where the article reports no statement, and no
    other written or relayed channel either, only that someone said it."""
    plain = _unquoted(text)
    m = next((x for x in _STATEMENT_CLAIM_RE.finditer(plain)
              if not set(re.findall(r"[a-z-]+", x.group(0).lower())) & _NOT_SAID_BEFORE), None)
    if not m:
        return []
    source = " ".join(source_texts)
    for s in _STATEMENT_SOURCE_RE.finditer(source):
        before = re.findall(r"[A-Za-z-]+", source[max(0, s.start() - 25):s.start()])
        if not before or before[-1].lower() not in _NOT_SAID_BEFORE:
            return []
    if _CHANNEL_RE.search(source):
        return []
    return [Defect("statement_unsourced", True,
                   f"{m.group(0).strip()!r}: the source reports no statement: say only "
                   f"who said it")]


def sourcing_frame_defects(text: str, spans: dict[int, Span],
                           published: str = "", cited: set[int] | None = None,
                           window: int = config.CITATION_WINDOW) -> list[Defect]:
    """date_unsourced, anonymous_sourcing_unsourced and statement_unsourced
    for one sentence, against the whole source; anonymous sourcing against
    the `cited` spans (+/- `window`) when the sentence cites any."""
    texts = [spans[k].text for k in sorted(spans)]
    cited_texts = window_texts = None
    if cited:
        cited_texts = [spans[i].text for i in sorted(cited)]
        window_texts = [spans[i].text for i in sorted(_window_ids(cited, spans, window))]
    return (date_defects(text, texts, published)
            + sourcing_defects(text, texts, cited_texts, window_texts)
            + statement_defects(text, texts))


# --------------------------------------------------------------- speakers
# Who said it. quote_speaker binds a QUOTE to its speaker; a paraphrase has no
# quote marks, so "Steve Truong said Mozilla is looking at digital
# sovereignty" (Ajit Varma's remark, Truong speaking in the next span) passed
# every check, and FactCG scored it 0.76 because the premise held both men.

_SPEECH_VERBS = (r"(?:said|says|say|told|tells|added|adds|noted|notes|argued|argues|warned"
                 r"|warns|wrote|writes|explained|explains|claimed|claims|acknowledged"
                 r"|acknowledges|stated|states|insisted|insists|believes|believed"
                 r"|pointed\s+out|points\s+out|suggested|suggests|cautioned|cautions"
                 r"|admitted|admits|predicted|predicts|recalled|recalls|thinks|thought)")
# "P has said", "P also said", "P previously said" are P speaking too.
_SPEECH_AFTER_RE = re.compile(
    rf"(?:\s*,[^,.;:]{{1,90}},)?(?:\s+(?:has|have|had|also|once|later|then|again|long"
    rf"|[a-z]+ly))*\s+{_SPEECH_VERBS}\b")
# ", said P" (never "Mozilla said Truong will...": there Truong is the news),
# "according to P", "per P".
_SPEECH_BEFORE_RE = re.compile(
    rf"(?:[,\"”]\s*{_SPEECH_VERBS}|\baccording\s+to|\bper)\s+$", re.I)
_WORD_RE = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")
_STOP = frozenset("""
a an the and or but of to in on for with at by from as is are was were be been
being it its this that these those he she they his her their them we our you
your i not no so if than then there here which who whom whose what when where
why how all any some more most also just very can could will would should may
might must has have had do does did said says say told added according per
about into over after before while only even still such own same other s
""".split())


def _content(text: str, drop: Sequence[str] = ()) -> set[str]:
    text = text or ""
    for n in drop:
        text = re.sub(re.escape(n), " ", text, flags=re.I)
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOP and len(w) > 2}


# Right after a speech verb a name is what was SAID, not who said it: "The
# company says DSpark adds a speculative decoding path" has DSpark adding a
# path, and baseline 6 deleted it as DSpark speaking. There it counts as a
# speaker only before a verb that is nothing but speech.
_REPORTED_BEFORE_RE = re.compile(rf"\b{_SPEECH_VERBS}\s+(?:that\s+)?$", re.I)
_PURE_SPEECH_AFTER_RE = re.compile(
    r"(?:\s+(?:has|have|had|also|once|later|then|again|[a-z]+ly))*\s+(?:said|says|say|told"
    r"|tells|argued|argues|warned|warns|insisted|insists|claimed|claims|explained|explains)\b")


def _speech_bound(text: str, *, claim: bool = False) -> list[str]:
    """Names `text` binds to a speech verb: "P said", "P, the CTO, said",
    ", said P", "according to P", "per P", "in P's words". In a `claim`
    (the sentence, not the source), a name right after a speech verb is the
    reported clause's subject unless a pure speech verb follows it."""
    out = []
    for n in names_mod.name_spans(text):
        before, after = text[:n.start], text[n.end:]
        if re.match(r"['’]s\s+words\b", after):
            bound = bool(re.search(r"\bin\s+$", before, re.I))
        elif re.match(r"['’]s\b", after):
            bound = False       # "Varma's team said": the team spoke
        elif claim and _REPORTED_BEFORE_RE.search(before) \
                and not _SPEECH_BEFORE_RE.search(before):
            # ", said P" (a comma or quote before the verb) is P speaking,
            # the inverted attribution _SPEECH_BEFORE_RE binds; only "The
            # company says P adds ..." makes P the reported clause's subject.
            bound = bool(_PURE_SPEECH_AFTER_RE.match(after))
        else:
            bound = bool(_SPEECH_AFTER_RE.match(after) or _SPEECH_BEFORE_RE.search(before))
        if bound:
            out.append(n.text)
    return out


_PRONOUN_SPEECH_RE = re.compile(
    rf"\b(?:he|she|they|we|i)\s+{_SPEECH_VERBS}\b|\b{_SPEECH_VERBS}\s+(?:he|she)\b"
    r"|\baccording\s+to\s+(?:him|her|them)\b", re.I)


# Who wrote the publisher's words: "Posted by Sundar Pichai, CEO of Google,
# who wrote this update" on Google's own blog.
_AUTHOR_BEFORE_RE = re.compile(r"(?:\b(?:posted|written|authored|published)\s+by|^\W*by)\s+$",
                               re.I)
_AUTHOR_AFTER_RE = re.compile(r"^(?:\s*,[^.;:]{1,90}?,)?\s+(?:who\s+)?(?:wrote|writes"
                              r"|has\s+written)\b", re.I)


_NOT_BYLINE_AFTER_RE = re.compile(r"\s*(?:['’]s\b|(?!and\b|with\b)[a-z])")


def _authored(p: str, spans: Sequence[Span], *, byline_only: bool = False) -> bool:
    """The source shows `p` as an author of its own text. `byline_only`:
    only as "By P" or "Posted by P", never "P writes", which any quoted
    party (or the outlet quoting itself: "The Guardian writes:") does."""
    for s in spans:
        for n in names_mod.name_spans(s.text):
            # "By Elon Musk's own account, ..." is no byline.
            by = _AUTHOR_BEFORE_RE.search(s.text[:n.start]) \
                and not _NOT_BYLINE_AFTER_RE.match(s.text[n.end:])
            if _same_person(n.text, p) and (by or (not byline_only
                                                   and _AUTHOR_AFTER_RE.match(s.text[n.end:]))):
                return True
    return False


def _publisher_voice(plain: str, cited_facts: list[Fact], spans: dict[int, Span],
                     cited: set[int]) -> list[Defect]:
    """The cited facts are the publisher's own words (every one is
    attributed to the byline's outlet and none has a speaker), yet the
    sentence has someone else say it: "LinkedIn says it sounds as if the
    changes may be making a difference" over The Verge's own hedge. A name
    the cited spans mention at all is left alone (the outlet attribution may
    be the extractor's misreading of "P has said"), and so is an author the
    source names ("Posted by P"), and so is everything when the cited spans
    report speech by a pronoun ("..., he said")."""
    byline = spans.get(BYLINE_SPAN_ID)
    if byline is None or any(f.speaker for f in cited_facts) or not all(
            f.attribution and names_mod.speaker_named(f.attribution, byline.text)
            for f in cited_facts):
        return []
    cited_texts = [spans[i].text for i in sorted(cited) if i in spans]
    if any(_PRONOUN_SPEECH_RE.search(t) for t in cited_texts):
        return []
    speaking = [n for t in cited_texts for n in _speech_bound(t)]
    # fix6/extract-write: a publisher-voice fact may say who believes what
    # inside the publisher's claim ("projects Asana believes are practical").
    # That name may speak only beside the publisher's own credit ("OpenAI says
    # ... Asana believes"); "Asana says" alone is the swap this check exists for.
    # "OpenAI reports that ... Asana believes" credits the publisher too:
    # "reports" is a credit verb (_credits), not one _speech_bound reads.
    if any(names_mod.speaker_named(f.attribution, p)
           for p in _speech_bound(plain) for f in cited_facts) \
            or any(f.attribution and _credits(f.attribution, plain) for f in cited_facts):
        speaking += [n for f in cited_facts for n in _speech_bound(f.text)]
    cited_text = " ".join(cited_texts)
    out = []
    claim_names = names_mod.name_spans(plain)
    for p in _speech_bound(plain, claim=True):
        if any(_same_person(p, n) for n in speaking) \
                or names_mod.mentions(cited_text, p) \
                or names_mod.mentions(byline.text, p) or any(
                names_mod.speaker_named(f.attribution, p) for f in cited_facts) \
                or _authored(p, [spans[k] for k in sorted(spans)]):
            continue
        # "projects Asana believes are practical" over the publisher's
        # "projects the company believes are practical": the publisher
        # reports the company's belief, and the sentence names the company.
        # EVERY mention of it must be that: "Asana says ... projects Asana
        # believes" still has Asana speak the publisher's words.
        mine = [n for n in claim_names if _same_person(n.text, p)]
        if mine and all(_fills_reference(n, plain, cited_texts, cited_facts, spans)
                        for n in mine):
            continue
        out.append(Defect("speaker_swap", True,
                          f"the cited source says this in the publisher's own voice "
                          f"({cited_facts[0].attribution}); the sentence has {p!r} say "
                          f"it: say it without crediting {p!r}"))
    return out


def _surname(name: str) -> str:
    toks = [t for t in re.split(r"\s+", name.strip()) if t]
    while len(toks) > 1 and toks[-1].rstrip(".").lower() in ("jr", "sr", "ii", "iii", "iv"):
        toks = toks[:-1]
    return toks[-1] if toks else ""


def _same_person(a: str, b: str) -> bool:
    if names_mod._same(a, b):
        return True
    sa, sb = _surname(a), _surname(b)
    return bool(sa) and len(sa) > 2 and sa.lower() == sb.lower() \
        and (len(a.split()) == 1 or len(b.split()) == 1 or a.split()[0].lower() == b.split()[0].lower())


def _bare(text: str) -> set[str]:
    return {re.sub(r"['’]s$", "", w) for w in _content(text)}


def _affiliated(credited: str, p: str, spans: Sequence[Span]) -> bool:
    """`credited` (an organisation or a title, not a person) is said of `p`
    in some span: "Sam Altman, OpenAI's chief executive, said" makes a later
    "the OpenAI chief executive said" or "He said", credited to OpenAI, a
    thing Altman may have said."""
    need = _bare(credited)
    if not need:
        return False
    sur = _surname(p)
    for s in spans:
        if s.id == BYLINE_SPAN_ID:
            continue
        if names_mod.mentions(s.text, p) or (
                len(sur) > 2 and re.search(rf"\b{re.escape(sur)}\b", s.text)):
            if need <= _bare(s.text):
                return True
    return False


def speaker_swap_defects(text: str, cited_facts: list[Fact], spans: dict[int, Span],
                         cited: set[int]) -> list[Defect]:
    """A paraphrase credited to someone the cited facts do not credit, who is
    shown speaking elsewhere in the source. Fires only when every gate holds:
    the cited facts credit someone (speaker or attribution) and the sentence
    names none of them; a person in the sentence is bound to a speech verb,
    speaks elsewhere in the source, is in no cited span and no cited fact;
    and the sentence's wording is closer to the cited facts than to what that
    person says (otherwise it is the neighbouring span's claim, cited one
    span off: right_claim_wrong_citation, advisory). When everyone credited
    is an organisation or title the source attaches to that person, the
    credit may be a later reference to them, by title or pronoun, that the
    content gate cannot see, so nothing fires."""
    credited = [w for f in cited_facts for w in (f.speaker, f.attribution)
                if w and w.strip() and w.strip().lower() not in names_mod._PRONOUNS]
    if not credited:
        return []
    plain = _unquoted(text)
    byline = spans.get(BYLINE_SPAN_ID)
    if byline is not None:
        # The publisher is credited: only the publisher's-voice test applies.
        if all(names_mod.speaker_named(w, byline.text) for w in credited):
            return _publisher_voice(plain, cited_facts, spans, cited)
        credited = [w for w in credited if not names_mod.speaker_named(w, byline.text)]
    all_spans = [spans[k] for k in sorted(spans)]
    pairs = names_mod.acronym_pairs(s.text for s in all_spans)
    if any(names_mod.speaker_named(w, plain) or names_mod.written_as_acronym(w, plain, pairs)
           or any(names_mod.written_as_acronym(n, w, pairs) for n in names_mod.names_in(plain))
           for w in credited):
        return []
    # Who the source shows speaking, by span: full names of two or more words.
    speakers: dict[str, set[int]] = {}
    for s in all_spans:
        if s.id == BYLINE_SPAN_ID:
            continue
        for n in _speech_bound(s.text):
            if len(n.split()) >= 2:
                speakers.setdefault(n, set()).add(s.id)
    if not speakers:
        return []
    carried = _carried(cited_facts)
    cited_text = " ".join(spans[i].text for i in sorted(cited) if i in spans)
    out = []
    for p in _speech_bound(plain, claim=True):
        if len(p.split()) >= 2:
            matches = [n for n in speakers if _same_person(p, n)]
        else:
            matches = [n for n in speakers if _surname(n).lower() == p.lower()]
            if len({_surname(n).lower() + n.split()[0].lower() for n in matches}) != 1:
                continue
        if not matches:
            continue
        who = matches[0]
        if byline is not None and names_mod.mentions(byline.text, p):
            continue
        # Only a byline: "Steve Truong wrote the sandbox" makes nobody the
        # author. The guest of an interview needs no rule here: a fact the
        # extractor credits to the guest names them, and returned above.
        if _authored(p, [x for x in all_spans if x.id != BYLINE_SPAN_ID], byline_only=True):
            continue
        if any(names_mod.speaker_named(who, t) or names_mod.mentions(t, p)
               for t in (cited_text, carried)):
            continue
        if any(names_mod.speaker_named(w, who) or names_mod.speaker_named(who, w)
               for w in credited):
            continue
        if all(not any(_same_person(w, n) for n in speakers) and _affiliated(w, p, all_spans)
               for w in credited):
            continue
        names = names_mod.names_in(plain)
        body = _content(plain, names)
        mine = body & _content(" ".join([f.text for f in cited_facts]
                                        + [f.quote or "" for f in cited_facts]))
        theirs = max((len(body & _content(spans[i].text + " "
                                          + (spans[i + 1].text if i + 1 in spans else "")))
                      for n in matches for i in speakers[n]), default=0)
        if len(mine) <= theirs:
            continue
        out.append(Defect("speaker_swap", True,
                          f"the cited facts credit this to {credited[0]!r}; the sentence "
                          f"credits {p!r}, who says something else in the source: name "
                          f"{credited[0]!r}"))
    return out


# ------------------------------------------------------------ subject swap
# name_from_elsewhere is advisory when a cited fact carries the name: the
# extractor resolved it. But "carries" ignores ROLE. "Under that spec, OpenAI
# should not use romantic language" passed because f9 says "OpenAI's updated
# model spec"; the cited span puts ChatGPT before "should not use romantic".
# ADVISORY, though no stored sentence trips it: the ChatGPT -> OpenAI swap it
# was built for is a product-for-maker swap, and so is a true one ("Meta will
# start showing ads to Threads users" over "Threads will start showing ads"),
# as is parent-for-subsidiary ("Alphabet will spend" over "Google will
# spend"). Strict name compatibility cannot tell those apart, and a veto that
# is wrong some of the time is not a veto.

_PRED_TOKENS = 4
_TOK_RE = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")


def _toks(text: str) -> list[tuple[str, int, int]]:
    return [(m.group(0).lower().replace("’", "'"), m.start(), m.end())
            for m in _TOK_RE.finditer(text or "")]


def _compatible(a: str, b: str, known: list[str], pairs) -> bool:
    """Strictly the same thing: equal after expanding shorthand, a leading
    shortening, or an acronym the source itself defines. A shared token is
    NOT enough (Financial Times / New York Times)."""
    ea, eb = names_mod.expand(a, known), names_mod.expand(b, known)
    if names_mod._same(ea, eb) or names_mod._shortening(ea, eb) \
            or names_mod._shortening(a, b):
        return True
    return any((names_mod._same(x, long_) and names_mod.fold(y).strip() == short)
               for x, y in ((a, b), (b, a), (ea, b), (a, eb))
               for short, long_ in pairs)


def _name_before(text: str, at: int) -> tuple[str, bool] | None:
    """The name that ends right before offset `at`, and whether it is a
    possessive there ("ChatGPT's rules", not "ChatGPT workflows")."""
    head = text[:at].rstrip()
    m = re.search(r"['’]s$", head)
    if m:
        head = head[:m.start()]
    for n in names_mod.name_spans(text[:len(head)]):
        if n.end == len(head):
            return n.text, bool(m)
    return None


def _runs(text: str, pred: list[str]) -> list[int]:
    """Start offsets of `pred` as consecutive tokens of `text`."""
    t = _toks(text)
    k = len(pred)
    return [t[i][1] for i in range(len(t) - k + 1) if [x[0] for x in t[i:i + k]] == pred]


def subject_swap(name: str, end: int, text: str, cited_texts: Sequence[str],
                 evidence_texts: Sequence[str], known: list[str], pairs) -> str | None:
    """A cited span puts a different, incompatible name directly before the
    words that follow `name` in the sentence, and nothing in the window or
    the cited facts puts `name` there."""
    possessive = bool(re.match(r"['’]s\b", text[end:]))
    after = re.sub(r"^['’]s\b", "", text[end:])
    pred = [w for w, _, _ in _toks(after)[:_PRED_TOKENS]]
    if len(pred) < _PRED_TOKENS:
        return None
    for t in evidence_texts:
        for at in _runs(t, pred):
            m = _name_before(t, at)
            if m and _compatible(name, m[0], known, pairs):
                return None
    for t in cited_texts:
        for at in _runs(t, pred):
            m = _name_before(t, at)
            # The same role only: a possessor for a possessor, a subject for
            # a subject ("his ChatGPT workflows" names no owner).
            if m and m[1] == possessive and not _compatible(name, m[0], known, pairs) \
                    and not names_mod.mentions(t, name):
                return m[0]
    return None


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
                   offered: Sequence[str] | None = None,
                   published: str = "", article_text: str = "") -> list[Defect]:
    """Every deterministic defect in `sentence`. `facts` are the story's
    facts by id (already through check_fact); `spans` are the story
    source's spans by id; `examples` are worked examples the writer's prompt
    showed, which must never come back verbatim; `offered` are the fact ids
    the writer (and so the repair) may cite, when narrower than `facts`;
    `published` is the source's publication date (ISO), which can give the
    weekday a sentence names; `article_text` is the whole article, whose
    flat statement of a figure or claim (a stat callout the spans dropped)
    licenses dropping a hedge the spans carry."""
    if sentence.deleted:
        return []
    if sentence.type not in SENTENCE_TYPES:
        return [Defect("bad_type", True, f"unknown sentence type {sentence.type!r}")]
    source_text = " ".join(spans[k].text for k in sorted(spans))
    out = prose.sentence_problems(sentence.text, source_text=source_text,
                                  examples=examples)
    if any(d.check in ("blank", "punctuation_only") for d in out):
        return out
    cited = {i for fid in sentence.fact_ids if fid in facts
             for i in facts[fid].span_ids if i in spans} if sentence.type == "fact" else set()
    out.extend(sourcing_frame_defects(sentence.text, spans, published, cited, window))
    if sentence.type == "fact":
        out.extend(_fact_defects(sentence, facts, spans, window, offered, article_text))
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
