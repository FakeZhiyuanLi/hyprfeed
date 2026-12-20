"""Deterministic checks on one extracted Fact, against its cited SOURCE
spans. Pure; never a model, never the fact sheet as evidence.

check_fact() records every check in fact.checks[name] = {"ok", "detail"} and
sets fact.ok = all BLOCKING checks pass. Correctness fails closed: a figure
that cannot be found, a quote that is not verbatim, a name that nearly
matches the source's, a status the source contradicts, or a claim that is
only vendor marketing ("extreme-codesigned" was promoted to a verified fact
in v1 and built into a script) all fail the fact.
"""

from __future__ import annotations

import re

from hyperfeed.checks import names as names_mod
from hyperfeed.checks import numbers, quotes, status
from hyperfeed.records import FACT_KINDS, STATUS_WORDS, Fact, Span

BLOCKING_FACT_CHECKS = ("shape", "citations", "figures", "quote", "binding",
                        "near_miss", "status", "hedge", "marketing")
# Recorded for the operator, never blocking: an extractor resolves "the
# company" to its name from context, so a name absent from the cited spans is
# not evidence of an error unless it nearly matches one that is there.
ADVISORY_FACT_CHECKS = ("names_unsourced", "attribution")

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


def check_fact(fact: Fact, spans: dict[int, Span]) -> Fact:
    """Run every deterministic check on `fact` against `spans` (the whole
    source's spans, by id). Mutates and returns the fact."""
    fact.checks = {k: v for k, v in fact.checks.items()
                   if k not in BLOCKING_FACT_CHECKS + ADVISORY_FACT_CHECKS}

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
                where = quotes.quote_in(fact.quote, cited)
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
        misses, absent = [], []
        for name in claimed:
            full = names_mod.expand(name, known)
            if names_mod.mentions(joined, name) or names_mod.mentions(joined, full) \
                    or any(names_mod.expand(t, known).lower() == full.lower() for t in there):
                continue
            miss = names_mod.near_miss(name, there, known=known)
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

    marketing = _marketing_only(fact)
    _set(fact, "marketing", marketing is None, marketing or "ok")

    fact.ok = all(fact.checks[name]["ok"] for name in BLOCKING_FACT_CHECKS
                  if name in fact.checks)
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
