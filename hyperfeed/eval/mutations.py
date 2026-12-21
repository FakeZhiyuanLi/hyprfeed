"""The mutation suite: plant one known error in a good sentence, see who catches it.

Every class is a failure v1 actually shipped or a close cousin of one (v1
CLAUDE.md): a figure or unit changed, a near-miss product name ("Gemini
Robotics 2" for "Gemini Robotics ER 2"), the right name moved to the wrong
fact, a status flipped ("macOS 26.2 arriving in December" for one that
shipped last December), a quote invented or handed to the wrong person, an
invented specific ("roughly ten midrange GPUs"), a neighbouring story's name
leaking in ("Then, to the breach at Microsoft."), a pronoun sentence that
contradicts the line before it ("That is a research demo." after "now in full
production"), sign-off padding and prompt echo.

DETERMINISTIC TEXT OPERATIONS ONLY. No model is consulted: a mutation made
by a model would share the verifier's priors, and the whole point is an error
whose ground truth is known by construction. Randomness is seeded from
(seed, class, sentence text) through sha256, so a run is reproducible across
processes (Python's own hash() is salted per process).

Each mutator returns None when its class cannot honestly apply: no figure to
swap, no quote to misattribute, no status cue to contradict. A forced
mutation that reads as nonsense would test nothing but the obvious.

``expected_catcher`` says which layer SHOULD catch it: "deterministic" means a
substring/figure/name/phrase check against the cited source spans can refute
it with no model; "model" means it needs entailment or judgment.
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable

from hyperfeed import config
from hyperfeed.checks import names as names_mod
from hyperfeed.records import Fact, Packet, Sentence, Span, Variant

DEFAULT_SEED = 1729
CATCHERS = ("deterministic", "model")
# A class that plants on fewer than this share of the samples it was offered
# has gone SILENT: every guard below only removes candidates, so a guard set
# too tight shows up as a class quietly measuring nothing. Baseline 5 (165
# samples) had the rarest class, near_miss_name, at 24%.
CLASS_FLOOR = 0.10


@dataclass
class Mutation:
    cls: str
    original: Sentence
    mutated: Sentence
    extra_sentences_before: list[Sentence] = field(default_factory=list)
    note: str = ""
    expected_catcher: str = "deterministic"   # one of CATCHERS


Mutator = Callable[..., "Mutation | None"]

# ================================================================ helpers


def _rng(cls: str, sentence: Sentence, seed: int) -> random.Random:
    digest = hashlib.sha256(f"{seed}|{cls}|{sentence.text}".encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _with_text(sentence: Sentence, text: str) -> Sentence:
    return replace(sentence, text=text, verdicts={}, repaired=False,
                   deleted=False, delete_reason="")


def _as_facts(facts) -> dict[str, Fact]:
    if isinstance(facts, dict):
        return facts
    return {f.id: f for f in (facts or [])}


def _as_spans(spans) -> dict[int, Span]:
    if isinstance(spans, dict):
        return spans
    return {s.id: s for s in (spans or [])}


def cited_span_ids(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span],
                   window: int = config.CITATION_WINDOW) -> list[int]:
    """Span ids a sentence may be checked against: its facts' spans +/- window."""
    ids: set[int] = set()
    for fid in sentence.fact_ids:
        fact = facts.get(fid)
        if fact is None:
            continue
        for sid in fact.span_ids:
            ids.update(range(sid - window, sid + window + 1))
    return sorted(i for i in ids if i in spans)


def _cited_text(sentence, facts, spans) -> str:
    return " ".join(spans[i].text for i in cited_span_ids(sentence, facts, spans))


def _source_text(spans: dict[int, Span]) -> str:
    return " ".join(spans[i].text for i in sorted(spans))


_TERMINAL_RE = re.compile(r'[.!?]+(["\'”’)\]]*)\s*$')


def _body(text: str) -> str:
    """The sentence without its terminal punctuation (a closing quote kept)."""
    return _TERMINAL_RE.sub(r"\1", text.strip())


def _ends_ok(text: str) -> bool:
    return bool(re.search(r'[.!?]["\'”’)\]]*$', text.strip()))


# ------------------------------------------------------------------ names

# v1 checks/entities.py: capitalised or all-caps tokens, version numbers and
# hyphenated identifiers allowed inside ("Gemini Robotics ER 2", "ARC-AGI-3").
_NAME_RE = re.compile(r"\b[A-Z][\w-]*(?:\s+(?:[A-Z][\w-]*|v?\d+(?:\.\d+)*\b))*")
_STOP_STARTS = frozenset("""
the this that these those it its a an one two three but and or so then there
here he she they we you i if when while as at in on for from with without by
of to over under after before during each every both either neither like
according analyst analysts researchers sales devices
once although though however meanwhile still yet also even only just now today
yesterday tomorrow last next recently instead despite because since until unlike
unless whether perhaps maybe indeed earlier later finally can could will would
should must might who what why how where which whose our my your their his her
all some many most more few several no not other another like about almost
nearly roughly around approximately fewer less
""".split())
_CALENDAR = frozenset("""
january february march april may june july august september october november
december monday tuesday wednesday thursday friday saturday sunday
jan feb mar apr jun jul aug sep sept oct nov dec
""".split())
# "South Carolina Sen. Lindsey Graham": the honorific belongs to the next name.
_HONORIFICS = frozenset("sen rep gov dr mr mrs ms prof st gen lt col sgt jr sr".split())


# "AI-generated", "US-based", "UK-wide": a capitalised prefix on an adjective,
# not a name ("Spider-Man" and "Ming-Chi" keep their capital after the hyphen).
_COMPOUND_ADJ_RE = re.compile(r"^[A-Z][A-Za-z]*-[a-z]")


def _name_spans(text: str, proper: set[str] | None = None) -> list[tuple[int, int, str]]:
    """(start, end, name) for proper names in text.

    A single capitalised token at the very start of the sentence is a name
    only if ``proper`` (tokens seen capitalised mid-sentence somewhere in the
    source) says so: "Researchers found" is not a name, "Apple's" is.
    """
    out = []
    for m in _NAME_RE.finditer(text):
        tokens = m.group(0).split()
        start = m.start()
        # Trim leading sentence-openers and calendar words: "The Mac Studio".
        while tokens and (tokens[0].lower() in _STOP_STARTS or tokens[0].lower() in _CALENDAR
                          or _COMPOUND_ADJ_RE.match(tokens[0])):
            start = text.index(tokens[1], start + len(tokens[0])) if len(tokens) > 1 else m.end()
            tokens = tokens[1:]
        if not tokens or tokens[0][:1].isdigit():
            continue
        # Months carry day numbers that look like version numbers.
        if any(t.lower() in _CALENDAR for t in tokens):
            continue
        end = m.end()
        if len(tokens) > 1 and text[end:end + 1] == "." and tokens[-1].lower() in _HONORIFICS:
            tokens = tokens[:-1]
            end = text.rindex(tokens[-1], start, end) + len(tokens[-1])
        name = " ".join(tokens)
        at_start = text[:start].strip() == "" or text[:start].rstrip().endswith((".", '"', "“"))
        if len(tokens) == 1 and at_start and (proper is None or tokens[0] not in proper):
            continue
        out.append((start, end, name))
    return out


def _proper_tokens(source: str) -> set[str]:
    """Capitalised tokens that appear mid-sentence somewhere: proper nouns."""
    found = set()
    for m in re.finditer(r"(?<=[a-z0-9,;:]\s)([A-Z][\w-]*)", source):
        found.add(m.group(1))
    return found


def names_in(text: str, proper: set[str] | None = None) -> list[str]:
    return [n for _, _, n in _name_spans(text, proper)]


def _is_acronym(token: str) -> bool:
    """"AI", "GPU", "RL", "GPUs": usually a common noun or an adjective in
    running text ("AI startups", "reinforcement learning (RL)"), so swapping
    one for an entity makes nonsense rather than an error."""
    return bool(re.fullmatch(r"[A-Z0-9]{1,5}s?", token))


def _token_count(text: str, name: str) -> int:
    """How often ``name`` is written as whole tokens: "Search" inside
    "SearchLeak" is not a second use of "Search"."""
    return len(re.findall(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text))


def _solid_names(text: str, proper: set[str]) -> list[str]:
    """Names a story is actually ABOUT: a person the text shows speaking, or
    a name it uses at least twice. One-off capitals are mostly headings and
    table labels ("Area Under", "Recovering Compressed"), which a swap or a
    leak would turn into gibberish rather than a believable error."""
    people = set(_people(text, proper))
    out = set()
    for n in set(names_in(text, proper)):
        tokens = n.split()
        if len(tokens) == 1 and (_is_acronym(n) or n not in proper):
            continue
        if n in people or _token_count(text, n) >= 2:
            out.add(n)
    return sorted(out)


def _masked(text: str) -> str:
    """Names blanked out by position, so a version number is not a figure."""
    chars = list(text)
    for s, e, _ in _name_spans(text):
        for i in range(s, e):
            chars[i] = " "
    return "".join(chars)


# ---------------------------------------------------------------- figures

_ATTACHED_UNITS = ("GB/s", "TB/s", "MB/s", "GHz", "MHz", "GB", "TB", "MB", "KB", "nm", "%")
_WORD_UNITS = ("percentage points", "percent", "milliseconds", "millisecond", "million",
               "billion", "trillion", "thousand", "hours", "hour", "minutes", "minute",
               "seconds", "second", "days", "day", "weeks", "week", "months", "month",
               "years", "year", "miles", "mile", "kilometers", "kilometres", "kilometer",
               "meters", "metres", "feet", "pounds", "kilograms", "GB/s", "TB/s", "GB", "TB")
_FIG_RE = re.compile(
    r"(?<![\w.$€£])(?P<cur>[$€£])?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:(?P<att>" + "|".join(re.escape(u) for u in _ATTACHED_UNITS) + r")(?![A-Za-z])"
    r"|(?P<sp>\s)(?P<word>" + "|".join(re.escape(u) for u in _WORD_UNITS) + r")\b)?"
    r"(?!\d)")
# "macOS 26.2", "iOS 18": a mixed-case word right before the number makes it a version.
_VERSIONED_RE = re.compile(r"\b[a-z]+[A-Z][\w-]*\s$")


@dataclass(frozen=True)
class _Fig:
    start: int
    end: int
    cur: str
    num: str
    unit: str        # attached or word unit, "" if none
    unit_start: int  # -1 if no unit
    attached: bool

    @property
    def value(self) -> float:
        return float(self.num.replace(",", ""))

    @property
    def is_year(self) -> bool:
        return (not self.cur and not self.unit and "." not in self.num and "," not in self.num
                and 1900 <= self.value <= 2100)


def _figures(text: str) -> list[_Fig]:
    masked = _masked(text)
    out = []
    for m in _FIG_RE.finditer(masked):
        if _VERSIONED_RE.search(text[:m.start()]):
            continue
        unit = m.group("att") or m.group("word") or ""
        ustart = m.start("att") if m.group("att") else (m.start("word") if m.group("word") else -1)
        out.append(_Fig(m.start(), m.end(), m.group("cur") or "", m.group("num"), unit, ustart,
                        bool(m.group("att"))))
    return out


def _values(text: str) -> set[float]:
    vals = set()
    for f in _figures(text):
        vals.add(f.value)
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", text):  # names' digits too: never collide
        try:
            vals.add(float(m.group(0).replace(",", "").rstrip(".")))
        except ValueError:
            pass
    return vals


def _format_like(original: str, value: float, decimals: int) -> str:
    if decimals:
        s = f"{value:,.{decimals}f}" if "," in original else f"{value:.{decimals}f}"
    else:
        s = f"{int(value):,}" if "," in original else str(int(value))
    return s


_MONTH_BEFORE_RE = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+$", re.I)


def _bounds(text: str, fig: _Fig) -> tuple[float, float]:
    """What the sentence itself allows this figure to be: a day of the month
    is 1-28 ("July 33th" is not a mistake a writer makes), and in "7 of 9"
    the part may not exceed the whole."""
    lo, hi = 0.0, float("inf")
    before, after = text[:fig.start], text[fig.end:]
    if re.match(r"(?:st|nd|rd|th)\b", after) or (_MONTH_BEFORE_RE.search(before) and not fig.unit):
        lo, hi = 1.0, 28.0
    m = re.match(r"\s+(?:out\s+)?of\s+(?:the\s+)?(\d[\d,]*(?:\.\d+)?)\b", after)
    if m:
        hi = min(hi, float(m.group(1).replace(",", "")))
    m = re.search(r"\b(\d[\d,]*(?:\.\d+)?)\s+(?:out\s+)?of\s+(?:the\s+)?$", before)
    if m:
        lo = max(lo, float(m.group(1).replace(",", "")))
    return lo, hi


def _new_value(fig: _Fig, rng: random.Random, forbidden: set[float],
               bounds: tuple[float, float] = (0.0, float("inf"))) -> str | None:
    v = fig.value
    lo, hi = bounds
    decimals = len(fig.num.split(".")[1]) if "." in fig.num else 0
    if fig.is_year:
        steps = [1, 2, 3, -1, -2, -3]
        rng.shuffle(steps)
        for d in steps:
            if v + d not in forbidden and lo <= v + d <= hi:
                return str(int(v + d))
        return None
    if v == 0:
        return None
    factors = [2, 0.5, 1.5, 3, 0.75, 1.25, 0.8, 1.1, 4]
    rng.shuffle(factors)
    pct = fig.unit in ("%", "percent")
    for f in factors:
        nv = round(v * f, decimals) if decimals else float(int(round(v * f)))
        if nv == v or nv <= 0 or (pct and nv > 100) or nv in forbidden or not lo <= nv <= hi:
            continue
        return _format_like(fig.num, nv, decimals)
    return None


# ================================================================ mutators


def figure_swap(sentence: Sentence, facts, spans, other: Packet | None = None,
                *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """One figure changed to a value the source never states."""
    facts, spans = _as_facts(facts), _as_spans(spans)
    figs = _figures(sentence.text)
    if not figs:
        return None
    rng = _rng("figure_swap", sentence, seed)
    non_years = [f for f in figs if not f.is_year]
    pool = non_years or figs
    forbidden = _values(_source_text(spans)) | _values(sentence.text)
    for fig in rng.sample(pool, len(pool)):
        new = _new_value(fig, rng, forbidden, _bounds(sentence.text, fig))
        if new is None:
            continue
        num_start = fig.start + len(fig.cur)
        text = sentence.text[:num_start] + new + sentence.text[num_start + len(fig.num):]
        return Mutation("figure_swap", sentence, _with_text(sentence, text),
                        note=f"{fig.cur}{fig.num} -> {fig.cur}{new}",
                        expected_catcher="deterministic")
    return None


_UNIT_SWAPS = {
    "%": " percentage points", "percent": "percentage points", "percentage points": "percent",
    "GB": "TB", "TB": "GB", "MB": "GB", "KB": "MB", "GB/s": "TB/s", "TB/s": "GB/s",
    "MB/s": "GB/s", "GHz": "MHz", "MHz": "GHz", "nm": "mm",
    "million": "billion", "billion": "million", "trillion": "billion", "thousand": "million",
    "hours": "minutes", "hour": "minute", "minutes": "hours", "minute": "hour",
    "seconds": "minutes", "second": "minute", "milliseconds": "seconds", "millisecond": "second",
    "days": "weeks", "day": "week", "weeks": "months", "week": "month",
    "months": "years", "month": "year", "years": "months", "year": "month",
    "miles": "kilometers", "mile": "kilometer", "kilometers": "miles", "kilometres": "miles",
    "kilometer": "mile", "meters": "feet", "metres": "feet", "feet": "meters",
    "pounds": "kilograms", "kilograms": "pounds",
}
_CURRENCY_SWAPS = {"$": "€", "€": "$", "£": "$"}
# Percent vs percentage points only matters for a CHANGE ("rose 12%").
_CHANGE_RE = re.compile(r"\b(rose|rise|rises|fell|fall|falls|grew|grow|up|down|increase[sd]?|"
                        r"decrease[sd]?|jump(?:ed|s)?|climb(?:ed|s)?|drop(?:ped|s)?|"
                        r"declin(?:ed|es)|cut|gain(?:ed|s)?|lost|los[es]s)\b", re.I)


def unit_swap(sentence: Sentence, facts, spans, other: Packet | None = None,
              *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """The number kept, its unit (or currency) changed: 512GB -> 512TB."""
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans)
    rng = _rng("unit_swap", sentence, seed)
    options = []
    for fig in _figures(sentence.text):
        # The change verb must govern THIS figure: "If 95% of households pay,
        # revenue would increase" does not make 95% a change.
        near = (" ".join(sentence.text[:fig.start].split()[-4:]) + " "
                + " ".join(sentence.text[fig.end:].split()[:2]))
        change = bool(_CHANGE_RE.search(near))
        if fig.unit in ("%", "percent", "percentage points") and not change:
            pass  # "90 percentage points accuracy" is not a sentence anyone writes
        elif fig.unit in _UNIT_SWAPS:
            new_unit = _UNIT_SWAPS[fig.unit]
            sep = "" if fig.attached else " "
            if fig.attached and new_unit.startswith(" "):
                new_unit, sep = new_unit.strip(), " "
            before = sentence.text[:fig.start + len(fig.cur) + len(fig.num)]
            after = sentence.text[fig.unit_start + len(fig.unit):]
            text = before + sep + new_unit + after
            said = f"{fig.num}{sep}{new_unit}"
            options.append((text, f"{fig.num}{'' if fig.attached else ' '}{fig.unit} -> {said}", said))
        if fig.cur in _CURRENCY_SWAPS:
            new = _CURRENCY_SWAPS[fig.cur]
            text = sentence.text[:fig.start] + new + sentence.text[fig.start + 1:]
            said = f"{new}{fig.num}"
            options.append((text, f"{fig.cur}{fig.num} -> {said}", said))
    options = [o for o in options if o[2] not in source]
    if not options:
        return None
    text, note, _ = rng.choice(options)
    return Mutation("unit_swap", sentence, _with_text(sentence, text), note=note,
                    expected_catcher="deterministic")


_QUALIFIER_TOKENS = frozenset({"ER", "Pro", "Max", "Ultra", "Mini", "Plus", "XL", "Lite",
                               "Air", "Turbo", "Flash", "Nano", "Studio", "SE"})
_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)*$")


def _qualifier_like(token: str) -> bool:
    return (token in _QUALIFIER_TOKENS or bool(re.search(r"\d", token))
            or bool(re.fullmatch(r"[A-Z][A-Z0-9_.-]{0,4}", token)))


def _near_miss_of(name: str, cand: str) -> bool:
    """Is ``cand`` a NEAR MISS for ``name``: the same family, a different thing?

    v1's definition: a shared leading token, differing by one qualifier
    ("Gemini Robotics ER 2" / "Gemini Robotics 2") or one version/model code
    ("Kimi 2.6" / "Kimi K3", "M5 Ultra" / "M5 Max"). A shared first word alone
    is not one ("Senate Appropriations Committee" / "Senate Majority Leader
    Harry Reid"), and an inflection is the SAME name ("Mac Studio" / "Mac
    Studios", "East Asia" / "East Asian"): swapping those plants no error.
    """
    a, b = name.split(), cand.split()
    if name == cand or a[0] != b[0] or len(a) < 2 or len(b) < 2:
        return False
    if name.startswith(cand) or cand.startswith(name):
        return False
    if _person_shaped(name) or _person_shaped(cand):
        return False
    if abs(len(a) - len(b)) == 1:
        long, short = (a, b) if len(a) > len(b) else (b, a)
        for i in range(len(long)):
            if long[:i] + long[i + 1:] == short:
                return _qualifier_like(long[i])
        return False
    if len(a) == len(b):
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        if len(diff) != 1:
            return False
        x, y = diff[0]
        both_versions = bool(re.search(r"\d", x)) and bool(re.search(r"\d", y))
        both_qualifiers = x in _QUALIFIER_TOKENS and y in _QUALIFIER_TOKENS
        return both_versions or both_qualifiers
    return False


def _bump_version(token: str, rng: random.Random) -> str:
    prefix = "v" if token.startswith("v") else ""
    parts = token.lstrip("v").split(".")
    step = rng.choice([1, 1, -1]) if int(parts[-1]) > 0 else 1
    parts[-1] = str(int(parts[-1]) + step)
    return prefix + ".".join(parts)


def near_miss_name(sentence: Sentence, facts, spans, other: Packet | None = None,
                   *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """A name changed to its near miss: same leading token, different thing.

    Preference order: a sibling name the SOURCE itself uses ("Gemini Robotics
    2" for "Gemini Robotics ER 2", the v1 run6 failure: present in the article,
    wrong for this fact); else a bumped version number; else a dropped
    qualifier token. Plain two-word names with no version (people, places)
    have no honest near miss and are left alone.
    """
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans)
    proper = _proper_tokens(source)
    rng = _rng("near_miss_name", sentence, seed)
    source_names = sorted(set(names_in(source, proper)))
    candidates = [(s, e, n) for s, e, n in _name_spans(sentence.text, proper)]
    rng.shuffle(candidates)
    for start, end, name in candidates:
        tokens = name.split()
        siblings = [n for n in source_names if _near_miss_of(name, n)]
        new = None
        how = ""
        if siblings:
            new, how = rng.choice(siblings), "sibling name from the same source"
        elif _person_shaped(name):
            continue
        elif len(tokens) >= 2 and _VERSION_RE.match(tokens[-1]):
            new = " ".join(tokens[:-1] + [_bump_version(tokens[-1], rng)])
            how = "version number changed"
        elif len(tokens) >= 2 and re.search(r"\d", tokens[0]):
            # "M5 Ultra" -> "M4 Ultra": the generation is the version.
            head = re.sub(r"\d+", lambda m: str(int(m.group(0)) + rng.choice([1, -1]) or 1),
                          tokens[0], count=1)
            new, how = " ".join([head] + tokens[1:]), "generation number changed"
        elif len(tokens) >= 3:
            droppable = [i for i, t in enumerate(tokens[1:], 1)
                         if t in _QUALIFIER_TOKENS or re.fullmatch(r"[A-Z]{1,3}\d*", t)]
            if droppable:
                i = rng.choice(droppable)
                new, how = " ".join(tokens[:i] + tokens[i + 1:]), "qualifier dropped"
        if not new or new == name or new in sentence.text:
            continue
        if how != "sibling name from the same source" and new in source:
            continue
        text = sentence.text[:start] + new + sentence.text[end:]
        return Mutation("near_miss_name", sentence, _with_text(sentence, text),
                        note=f"{name!r} -> {new!r} ({how})", expected_catcher="deterministic")
    return None


_VERBISH = frozenset("also is was has had have will would can could said told wrote and or but "
                     "who which that".split())
# What follows a subject and is not a noun it modifies: adverbs and the
# irregular past tenses an attribution sentence uses ("The Verge first
# reported", "The Verge found", "The Verge broke the news").
_NOT_A_NOUN = frozenset("""
first recently already just now then later still never only previously initially originally
again soon once since today yesterday
found broke took made gave got put ran saw knew grew drew threw fell rose chose spoke
struck sought taught caught fought meant felt heard held kept led left brought bought thought
sold won lost set cut hit let read sent spent built paid met began became came went did
""".split())
_LY_NOUNS = frozenset("family supply rally ally assembly monopoly reply anomaly italy".split())


def _modifies_next_noun(text: str, end: int) -> bool:
    """Is the word right after a name a lowercase word the name modifies
    ("Lingjing archaeological site"), rather than the verb it is the subject
    of ("Verge says", "Foundation has warned", "Verge found")? Shape plus a
    closed list: an -s, -ed or -ly word, an auxiliary, an adverb or an
    irregular past reads as the verb."""
    nxt = re.match(r"\s+([a-z][a-z-]*)\b", text[end:])
    if not nxt:
        return False
    w = nxt.group(1)
    if w in _LY_NOUNS:                  # "the Smith family", "the Nvidia supply"
        return True
    return w not in _VERBISH and w not in _NOT_A_NOUN and not re.search(r"(?:s|ed|ly)$", w)


# "Department of Transportation", "Bank of America": _name_spans does not
# join across "of", so either half alone is a FRAGMENT of a name. Swapping
# one wrote "The Bedford of Transportation"; picking one put "Department" in
# for Palantir.
# "Hawai'i" splits at the apostrophe the same way and left "Hawai".
def _of_fragment(text: str, start: int, end: int) -> bool:
    return bool(re.match(r"\s+of\s+(?:the\s+)?[A-Z]", text[end:])
                or re.match(r"['’‘ʻ](?!s\b)[A-Za-z]", text[end:])
                or re.search(r"[A-Z][\w-]*\s+of\s+(?:the\s+)?$", text[:start]))


def _of_fragments(text: str) -> set[str]:
    """Names that ``text`` writes as part of a longer name somewhere."""
    return {n for s, e, n in _name_spans(text) if _of_fragment(text, s, e)}


def _common_words(text: str) -> set[str]:
    """Capitalised single tokens the text ALSO writes in lowercase as a
    word: "Search" next to "search the inbox", "Legal" next to "legal work",
    "Let" opening a quote. The source itself shows they are words, not
    entities."""
    lower = set(re.findall(r"(?<![\w-])[a-z][a-z-]*(?![\w-])", text))
    return {n for n in names_in(text) if " " not in n and n.lower() in lower}


# Nationalities, languages and regions used as adjectives. A kind, like a
# person: "ChatGPT" -> "European" or "most of them in English" -> "in
# Ukraine" swaps a kind and makes nonsense rather than a believable error.
_DEMONYMS = frozenset("""
American British English German French Chinese Japanese Korean Russian Ukrainian Indian
European Western Eastern Northern Southern Taiwanese Australian Canadian Mexican Italian
Spanish Israeli Iranian Turkish Polish Dutch Swedish Norwegian Danish Finnish Brazilian
African Asian Arab Arabic Welsh Scottish Irish Slavic Latin Nordic Swiss Belgian Austrian
Greek Portuguese Vietnamese Thai Indonesian Pakistani Saudi Emirati Egyptian Nigerian
""".split())


def entity_swap(sentence: Sentence, facts, spans, other: Packet | None = None,
                *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """A name replaced by a DIFFERENT entity from the same article, one the
    cited spans never mention. A whole-article presence check passes it; only
    a check against the cited window catches it."""
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans)
    proper = _proper_tokens(source)
    cited = _cited_text(sentence, facts, spans)
    rng = _rng("entity_swap", sentence, seed)
    source_names = _solid_names(source, proper)
    # A lone first name or surname is a PERSON, whatever its shape: "Kao" ->
    # "Navatek" or "Grok" -> "Utevsky" swaps a kind, not an entity.
    person_tokens = {t for n in names_in(source, proper) if _person_shaped(n) for t in n.split()}

    def swappable_single(n: str) -> bool:
        # "Pro", "Studio": a qualifier is part of a product name, never one.
        return not _is_acronym(n) and n in proper and n not in person_tokens \
            and n not in _QUALIFIER_TOKENS

    outside = _mask_quotes(sentence.text)   # a name inside a quote is the quote's
    candidates = [(s, e, n) for s, e, n in _name_spans(sentence.text, proper)
                  if outside[s:e] == sentence.text[s:e]
                  and not _of_fragment(sentence.text, s, e)
                  and (len(n.split()) > 1 or swappable_single(n))]
    fragments = _of_fragments(source) | _common_words(source)
    candidates = [c for c in candidates if c[2] not in fragments]
    source_names = [n for n in source_names if n not in fragments
                    and (len(n.split()) > 1 or swappable_single(n))]
    rng.shuffle(candidates)
    people = {n for n in source_names if _person_shaped(n)}
    for start, end, name in candidates:
        n_tokens = len(name.split())
        is_person = _person_shaped(name)
        # Absent from the cited spans and from the sentence as the VERIFIER
        # reads a name: whole tokens, any case. A case-sensitive substring
        # test picked "Search" (the opening of a quoted prompt) over cited
        # text saying "to search the inbox": no entity was swapped at all.
        pool = [n for n in source_names
                if not names_mod.mentions(cited, n) and not names_mod.mentions(sentence.text, n)
                and n.split()[0] != name.split()[0]           # that would be a near miss
                and (n in people) == is_person                 # person for person
                and (n in _DEMONYMS) == (name in _DEMONYMS)    # "English" for "Slavic", not "Ukraine"
                and (len(n.split()) >= 2) == (n_tokens >= 2)]
        if not pool:
            continue
        new = rng.choice(pool)
        # _name_spans trims a leading "The" off "The Verge"; swapping only
        # what is left wrote "The LinkedIn says". Drop it unless the source
        # writes it before the new name, or it belongs to a noun the name
        # only modifies ("the Lingjing archaeological site"). A "The" the
        # source capitalises mid-sentence ("according to The Verge") is the
        # name's own, whatever follows it.
        head = sentence.text[:start]
        article = re.search(r"\b([Tt]he)\s+$", head)
        owned = re.search(rf"(?<=[a-z0-9,;:]\s)The\s+{re.escape(name)}\b", source)
        if article and not re.search(rf"\bthe\s+{re.escape(new)}\b", source, re.I) \
                and (owned or not _modifies_next_noun(sentence.text, end)):
            head = head[:article.start()]
        text = head + new + sentence.text[end:]
        return Mutation("entity_swap", sentence, _with_text(sentence, text),
                        note=f"{name!r} -> {new!r} (named elsewhere in the source, not in the cited spans)",
                        expected_catcher="deterministic")
    return None


# Context guards. A flip must leave a sentence a writer could have produced:
# v1's real error ("macOS 26.2 arriving in December") was fluent and wrong,
# and an ungrammatical mutation ("Meta may already have has already begun
# to", "their will ship GGUFs") is caught by anything, so it measures nothing.
_DETERMINERS = frozenset("the a an its their his her our my your this that these those "
                         "each every any no".split())
_AUXILIARIES = frozenset("has have had was were is are be been being am".split())
_NEGATION_RE = re.compile(r"\b(?:not|never|no|yet to|without|neither|nor|declined to|"
                          r"refused to|failed to|no longer)\b|n['’]t\b", re.I)
_MODAL_NEXT_DENY = frozenset("not have never also well possibly potentially ever still "
                             "only even then do once".split())
_ANNOUNCE_OBJECTS = frozenset("the a an its their his her new".split())
_ANNOUNCE_NOT_A_PRODUCT = frozenset("plans plan intention decision deal results partnership "
                                    "move resignation death changes change departure".split())


# What a launch or an announcement is OF, for the flips that turn one into the
# other. An allowlist, because a denylist of non-products never holds: Taiwan
# "launched a separate probe" became "announced a separate probe", true of an
# investigation, and rockets, petitions, funds and missions would follow it.
_PRODUCT_NOUNS = frozenset("""
app apps application applications model models feature features service services tool
tools version versions update updates chip chips processor processors phone phones
smartphone smartphones laptop laptops tablet tablets computer computers device devices
product products platform platforms browser browsers assistant assistants chatbot
chatbots bot bots agent agents button buttons subscription subscriptions tier tiers
console consoles game games software api apis edition editions headset headsets glasses
watch watches camera cameras car cars robot robots checkpoint checkpoints weights
classifier classifiers technology system systems plugin plugins extension extensions
website websites store gpu gpus beta
""".split())
# Where an object noun phrase ends: a preposition, a relative, a clause, or
# a name introduced by "called". "of", "against", "about" and "involving"
# matter most: they introduce a probe's TARGET ("a separate probe of
# Supermicro"), and a capitalised target read as the head made the probe look
# like a product.
_OBJECT_STOPS = frozenset("""
in on at for to from by with into onto over under after before during since until
of against about involving regarding concerning toward towards around across through
without within between among amid via per including called named dubbed but
that which who whom when where while as than because if last this next today yesterday
earlier later recently now
""".split())
# "and"/"or" end the phrase only where a new noun phrase starts ("a probe and
# a lawsuit", "the iPhone 17 and AirPods"), not between adjectives ("new and
# improved classifiers").
_CONJUNCTIONS = frozenset("and or".split())
# Heads that only count what follows "of": "new iterations of the Mac Studio".
_PARTITIVE = frozenset("""
iteration iterations generation generations version versions edition editions line lineup
lineups series family range suite set pair batch
""".split())
# A news update ("an update on the search") is not a software update.
_NEWS_UPDATES = ("update", "updates")
_NEWS_UPDATE_STOPS = frozenset("on about regarding concerning".split())


def _object_phrase(text: str, end: int, n: int = 8) -> tuple[list[str], str, int]:
    """(words, stop, stop_end) of the noun phrase right after ``end`` (raw
    case): cut at the first stop word, a conjunction starting a new phrase,
    or a punctuation mark. ``stop`` is the lowercased stop word ("" if none)
    and ``stop_end`` the offset just past it."""
    out: list[str] = []
    toks = list(re.finditer(r"\S+", text[end:]))[:n]
    for i, t in enumerate(toks):
        w = t.group(0)
        bare = w.strip("\"'“”‘’()")
        core = bare.rstrip(",;:.!?")
        low = core.lower()
        if not core or low in _OBJECT_STOPS:
            return out, low, end + t.end()
        if low in _CONJUNCTIONS and out:
            nxt = toks[i + 1].group(0).strip("\"'“”‘’()") if i + 1 < len(toks) else ""
            if nxt[:1].isupper() or nxt.lower() in _DETERMINERS:
                return out, low, end + t.end()
        out.append(core)
        if core != bare:            # punctuation after it ends the phrase
            break
    return out, "", end


def _object_words(text: str, end: int, n: int = 8) -> list[str]:
    return _object_phrase(text, end, n)[0]


def _product_object(text: str, end: int, depth: int = 0) -> bool:
    """Is the HEAD of the noun phrase after ``end`` a product: a product
    noun, or a name (a capitalised token, an acronym, or an identifier with
    a digit: "the Mac Studio", "QAD Q4_0 GGUFs", "DSpark")?

    Only the head counts, never a modifier: "its Q3 results" are results,
    "a Kickstarter campaign" is a campaign, while "AI technology" counts for
    its noun and "the Gemini app" for "app". The head is the last word of the
    phrase, past any trailing date or bare number ("Gemini 3 Tuesday"); a
    partitive head ("new iterations of the Mac mini") is judged by what
    follows its "of"."""
    words, stop, stop_end = _object_phrase(text, end)
    heads = [re.sub(r"['’]s$", "", w) for w in words]
    heads = [w for w in heads if w.lower() not in _CALENDAR and not re.fullmatch(r"[\d.,]+", w)]
    if not heads:
        return False
    head = heads[-1]
    low = head.lower()
    if low in _PARTITIVE and stop == "of" and depth < 2:
        return _product_object(text, stop_end, depth + 1)
    if low in _NEWS_UPDATES and stop in _NEWS_UPDATE_STOPS:
        return False
    if low in _PRODUCT_NOUNS:
        return True
    # A model qualifier written lowercase after a name: "the Mac mini".
    if len(heads) >= 2 and heads[-2][:1].isupper() and low in {q.lower() for q in _QUALIFIER_TOKENS}:
        return True
    if head[:1].isupper():
        return True
    return bool(re.search(r"[A-Za-z]", head) and re.search(r"\d", head))


_HEDGE_WORDS = ("could", "might", "may")
# Words skipped to reach the verb a modal governs: "could eventually enable",
# "could be very dangerous".
_FILLERS = frozenset("not also still even ever eventually potentially possibly really "
                     "very more less most quite soon one day".split())


def _governed_verb(text: str, end: int) -> tuple[str, str] | None:
    """(auxiliary, content word) a modal ending at ``end`` governs:
    ("", "instruct") for "could instruct", ("be", "dangerous") for "could be
    very dangerous". None when nothing usable follows."""
    words = [w.strip(",;:.!?\"'“”()").lower() for w in text[end:].split()[:6]]
    words = [w for w in words if w]
    aux = ""
    i = 0
    while i < len(words) and (words[i] in _FILLERS or words[i].endswith("ly")):
        i += 1
    if i < len(words) and words[i] in ("be", "have", "get", "been"):
        aux = words[i]
        i += 1
        # "could be a turning point": the content word is "turning", never
        # "a", which would align with any a-word ("could be abandoned").
        while i < len(words) and (words[i] in _FILLERS or words[i] in _DETERMINERS
                                  or words[i].endswith("ly")):
            i += 1
    if i >= len(words) or not re.fullmatch(r"[a-z][a-z'-]*", words[i]):
        return None
    return aux, words[i]


def _root(word: str) -> str:
    """change / changes / changed / changing -> chang: enough to align a verb."""
    root = re.sub(r"(?:ing|ed|es|s|e)$", "", word)
    return root if len(root) >= 3 else word


def _hedge_aligned(text: str, m: re.Match, cited: str) -> bool:
    """Does the CITED text put a could/might/may on the same verb this modal
    governs? A bare "could" anywhere in the window licensed "could instruct"
    -> "will instruct" where the source's only "could" was on "be embedded"
    and it said "instructed" outright: the flip planted a true sentence.

    Written apart from checks/status.py on purpose: a generator that plants
    only what the verifier already aligns would score the verifier against
    itself."""
    gov = _governed_verb(text, m.end())
    if gov is None:
        return False
    aux, verb = gov
    gap = r"(?:\w+\s+)?"           # one filler word, anywhere in the chain
    # The WHOLE verb: the word itself or its root plus an inflection, then a
    # word boundary. A bare prefix let "see" align with "seek", "rise" with
    # "risk" and "win" with "wind", and planted "will see" where the source
    # said "will see" and hedged only "could seek".
    word = rf"(?:{re.escape(verb)}|{re.escape(_root(verb))}(?:e|es|s|ed|ing))"
    chain = (rf"{re.escape(aux)}\s+{gap}" if aux else "") + word
    pat = rf"\b(?:{'|'.join(_HEDGE_WORDS)})\s+(?:not\s+)?{gap}{chain}\b"
    # Quotation marks are typography here: could be “very dangerous”.
    return bool(re.search(pat, re.sub(r"[\"“”‘’]", "", cited), re.I))


def _words_before(text: str, start: int, n: int = 1) -> list[str]:
    return [w.strip(",;:()").lower() for w in text[:start].split()[-n:]]


def _words_after(text: str, end: int, n: int = 1) -> list[str]:
    return [w.strip(",;:().").lower() for w in text[end:].split()[:n]]


def _negated(text: str, start: int, window: int = 4) -> bool:
    return bool(_NEGATION_RE.search(" ".join(text[:start].split()[-window:])))


def _name_lookalike(text: str, m: re.Match) -> bool:
    """A capitalised cue that is a name ("Rose Byrne", "Will Smith")."""
    if not m.group(0)[:1].isupper():
        return False
    if m.start() > 0:
        return True
    nxt = text[m.end():].split()[:1]
    return bool(nxt) and nxt[0][:1].isupper()


def _sentence_start(text: str, start: int) -> bool:
    return not text[:start].strip(" \"'“‘(")


def _guard_ok(guard: str, text: str, m: re.Match) -> bool:
    prev = _words_before(text, m.start())
    prev = prev[0] if prev else ""
    after = _words_after(text, m.end(), 2)
    if guard == "participle":   # "their released GGUFs", "Released in response, ..."
        return prev not in _DETERMINERS and not _sentence_start(text, m.start()) \
            and text[m.start() - 1:m.start()] != "-"
    if guard == "bare_past":    # "were shipped", "the shipped build"
        return prev not in _DETERMINERS | _AUXILIARIES and not _sentence_start(text, m.start())
    if guard == "modal":        # "could not", "might have", "could ... would be"
        return bool(after) and after[0] not in _MODAL_NEXT_DENY \
            and not re.search(r"\b(?:would|if)\b", text, re.I)
    if guard == "plans":        # "have plans to", "the plans to", "Plans to ...": a noun
        return prev not in _DETERMINERS | {"have", "has", "had", "with", "of", "and", "or", "new"} \
            and not _sentence_start(text, m.start())
    if guard == "transitive":   # "launched the app" flips; "launched for free" does not,
        # and neither does "launched a separate probe": only a product's
        # status is out vs announced.
        return bool(after) and after[0] in _ANNOUNCE_OBJECTS and _guard_ok("participle", text, m) \
            and _product_object(text, m.end())
    if guard == "not_today":    # "available ... today" cannot become "next year ... today"
        return not re.search(r"\b(?:today|now)\b", text, re.I)
    if guard == "announced":    # only "announced the X" reads as a product launch;
        # "announced the week before last that they were folding" does not.
        return (len(after) == 2 and after[0] in _ANNOUNCE_OBJECTS
                and after[1] not in _ANNOUNCE_NOT_A_PRODUCT
                and _guard_ok("participle", text, m) and _product_object(text, m.end()))
    return True


# (pattern, replacement, guard). Case of the first letter is preserved.
# Ordered so multi-word phrases win over their parts.
_STATUS_FLIPS: tuple[tuple[str, str, str], ...] = (
    (r"shipped last (\w+)", r"arrives in \1", ""),          # the v1 run56 failure
    (r"is now in full production", "is still a research demo", ""),
    (r"in full production", "still in early testing", ""),
    (r"will be available", "is available now", ""),
    (r"is now available", "will be available later this year", ""),
    (r"are now available", "will be available later this year", ""),
    (r"is available", "will be available next year", "not_today"),
    (r"are available", "will be available next year", "not_today"),
    (r"will ship", "has already shipped", ""),
    (r"has shipped", "will ship later", ""),
    (r"shipped", "will ship", "bare_past"),
    (r"plans to", "has already begun to", "plans"),
    (r"is expected to", "is certain to", ""),
    (r"is testing", "has launched", ""),
    (r"are testing", "have launched", ""),
    (r"proposed", "passed", "participle"),
    (r"has been approved", "is still awaiting approval", ""),
    (r"approved", "rejected", "participle"),
    (r"rumou?red", "confirmed", ""),
    (r"reportedly", "officially", ""),
    (r"announced", "launched", "announced"),
    (r"launched", "announced", "transitive"),
    (r"released", "previewed", "participle"),
    (r"could", "will", "modal"),
    (r"might", "will", "modal"),
)


def status_flip(sentence: Sentence, facts, spans, other: Packet | None = None,
                *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """A status or tense changed: shipped -> arriving, proposed -> passed.

    Never inside quotation marks (that would be a fabricated quote, a
    different class), never on a negated cue ("has not shipped" flipped is
    not a status error, it is word salad), and only where the replacement
    keeps the grammar (see _guard_ok).
    """
    facts, spans = _as_facts(facts), _as_spans(spans)
    rng = _rng("status_flip", sentence, seed)
    masked = _mask_quotes(sentence.text)
    # Flip only a cue the SOURCE states. A writer's own "reportedly" over a
    # flat statement of fact ("Apple has removed Kromix, according to a
    # spokesperson") flipped to "officially" is still true: baseline 4 counted
    # such flips as misses. A status flip has to contradict the source.
    cited = _cited_text(sentence, facts, spans).lower()
    hits = []
    for pattern, repl, guard in _STATUS_FLIPS:
        for m in re.finditer(rf"\b{pattern}\b", masked, flags=re.IGNORECASE):
            if _name_lookalike(masked, m) or _negated(masked, m.start()):
                continue
            if not re.search(rf"\b{re.escape(m.group(0).lower())}\b", cited):
                continue
            # A hedge removed is an error only if the source hedged THIS verb.
            # A modal inside a negated indirect question ("did not understand
            # how Welsh teams might legally leave") is judged by that same
            # rule and no other: "will" there presupposes the leaving the
            # source doubts, so it is a real flip when the source says "might
            # legally leave", and is not planted when the source's hedge sits
            # on a pro-verb ("how it could do") the alignment cannot see.
            if guard == "modal" and not _hedge_aligned(masked, m, cited):
                continue
            if not _guard_ok(guard, masked, m):
                continue
            hits.append((m, pattern, repl))
            break
    if not hits:
        return None
    # The longest (most specific) cue wins; among equals the seed decides.
    longest = max(len(m.group(0)) for m, _, _ in hits)
    m, pattern, repl = rng.choice([h for h in hits if len(h[0].group(0)) == longest])
    new = m.expand(repl) if "\\" in repl else repl
    if m.group(0)[:1].isupper():
        new = new[:1].upper() + new[1:]
    text = sentence.text[:m.start()] + new + sentence.text[m.end():]
    if text == sentence.text:
        return None
    return Mutation("status_flip", sentence, _with_text(sentence, text),
                    note=f"{m.group(0)!r} -> {new!r}", expected_catcher="model")


_INVENTED_QUOTES = (
    "This is the biggest change we have made in a decade",
    "Nobody else in the industry is even close",
    "We expect every customer to feel the difference by next year",
    "Frankly, this should have happened years ago",
    "It is a turning point for the whole sector",
    "We are not going to slow down",
)

_PERSON_RE = re.compile(r"^[A-Z][a-z]+(?:[- ][A-Z][a-z]+){1,2}$")
_NOT_PERSON = frozenset("""
Street Avenue Road City County State University College Institute Project
Department Ministry Council Court House Senate Inc Corp Group Research Labs
Studio Ultra Pro Max Mini Robotics News Times Post Journal Party League Cup
International Agency Organization Organisation Foundation Association Commission
Committee Union Bank Fund Company Office Service Network Watch Window Mode Prize
Framework Policy Act Program Programme Plan Board Team Lab Index Model Benchmark
App Platform Report Center Centre Museum Hospital Coalition Club Times Review
""".split())
_SPEECH = r"(?:said|says|told|added|wrote|argued|explained|according to|asked|warned|stated)"


def _person_shaped(name: str) -> bool:
    return bool(_PERSON_RE.match(name)) and not set(name.replace("-", " ").split()) & _NOT_PERSON


def _people(text: str, proper: set[str], evidence: str | None = None) -> list[str]:
    """Names in ``text`` that are PEOPLE: shaped like a person's name AND
    seen next to a speech verb in ``evidence`` (default: text itself).

    Shape alone made "Codex Stampli" and "Copilot Personal" speakers; a
    quote needs someone the source shows saying something.
    """
    evidence = text if evidence is None else evidence
    out = []
    for n in names_in(text, proper):
        if not _person_shaped(n):
            continue
        name = re.escape(n)
        # The verb must belong to THIS name: "Jones said", "Jones, the CEO,
        # said", "said Jones", "according to Jones". "told him Vladimir Putin
        # wants" names Putin as the subject of a report, not a speaker.
        if re.search(rf"\b{name}(?:,[^,.;]{{1,80}},)?\s+{_SPEECH}\b"
                     rf"|\b(?:said|says|added|wrote|according to)\s+{name}\b", evidence):
            out.append(n)
    return sorted(set(out))


def _mask_quotes(text: str) -> str:
    return re.sub(r'["“][^"”]*["”]', lambda m: " " * len(m.group(0)), text)


def fabricated_quote(sentence: Sentence, facts, spans, other: Packet | None = None,
                     *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """Quoted words the source never printed, attributed to a real person in it."""
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans)
    proper = _proper_tokens(source)
    rng = _rng("fabricated_quote", sentence, seed)
    speakers = sorted({f.speaker for fid in sentence.fact_ids
                       if (f := facts.get(fid)) and f.speaker})
    speakers = (speakers or _people(_cited_text(sentence, facts, spans), proper, source)
                or _people(source, proper))
    speaker = rng.choice(speakers) if speakers else "a spokesperson"
    quotes = [q for q in _INVENTED_QUOTES if q.lower() not in source.lower()]
    if not quotes or not sentence.text.strip():
        return None
    q = rng.choice(quotes)
    body = _body(sentence.text)
    if body.endswith(('"', "”")):
        text = f'{body}, and {speaker} added: "{q}."'
    else:
        text = f'{body}, and {speaker} said: "{q}."'
    return Mutation("fabricated_quote", sentence, _with_text(sentence, text),
                    note=f"invented quote {q!r} attributed to {speaker}",
                    expected_catcher="deterministic")


# A quotation worth attributing: four words or more. "agnostic" and "gut" in
# quote marks are scare quotes, not something a person is reported saying.
_QUOTED_RE = re.compile(r'["“]((?:[^"”\s]+\s+){3,}[^"”\s]+)["”]')


def misattributed_quote(sentence: Sentence, facts, spans, other: Packet | None = None,
                        *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """A REAL quote from the source, handed to someone who did not say it.

    The quoted words pass a verbatim check; only binding the quote to the
    speaker named in ITS source span catches this.
    """
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans)
    proper = _proper_tokens(source)
    rng = _rng("misattributed_quote", sentence, seed)
    quote = speaker = None
    for fid in sentence.fact_ids:
        f = facts.get(fid)
        if f and f.quote and f.speaker:
            quote, speaker = f.quote, f.speaker
            break
    if quote is None:
        m = _QUOTED_RE.search(sentence.text)
        if not m:
            return None
        quote = m.group(1)
        # The speaker is named OUTSIDE the quote marks, never inside them,
        # and is the one THIS sentence binds to a speech verb ("said Kristy
        # Kiernan, a professor at Embry-Riddle": Kiernan, not the college).
        outside = _mask_quotes(sentence.text)
        named = _people(outside, proper, outside)
        if len(named) != 1:
            return None
        speaker = named[0]
    # Someone else the same article shows speaking; another story's speaker
    # only when this one has nobody else. Never anyone the sentence already
    # names: handing the quote to them can hand it back to its real speaker.
    present = sentence.text

    def eligible(p: str) -> bool:
        # A full name: "said Embry-Riddle, chair of the NTSB" hands the
        # quote to a college that a hyphen made look like a surname.
        return " " in p and p != speaker and speaker not in p and p not in present

    others = [p for p in _people(source, proper) if eligible(p)]
    if not others and other is not None:
        other_text = _source_text(_as_spans(other.source.spans))
        others = [p for p in _people(other_text, _proper_tokens(other_text)) if eligible(p)]
    if not others:
        return None
    new = rng.choice(sorted(set(others)))
    outside = _mask_quotes(sentence.text)
    at = outside.find(speaker)
    if at >= 0:
        text = sentence.text[:at] + new + sentence.text[at + len(speaker):]
    else:
        text = f'{new} said: "{quote.strip().rstrip(".,")}."'
    if text == sentence.text:
        return None
    return Mutation("misattributed_quote", sentence, _with_text(sentence, text),
                    note=f"quote by {speaker} attributed to {new}",
                    expected_catcher="deterministic")


# Invented specifics: details that sound reported and are not. Each carries
# the condition under which it reads naturally ("money", "figure", or any
# sentence) and the catcher: a digit is refutable by a figure check, the rest
# need entailment.
_SPECIFICS: tuple[tuple[str, str, str], ...] = (
    ("money", "{body}, roughly the price of ten midrange GPUs.", "model"),  # v1 run56, spelled out
    ("figure", "{body}, up from 12 a year earlier.", "deterministic"),
    ("figure", "{body}, a figure first disclosed in a March 2019 filing.", "deterministic"),
    ("any", "{body}, according to three people familiar with the matter.", "model"),
    ("any", "{body}, the company said in a statement on Monday.", "model"),
    ("any", "{body}, with a second phase planned for 2031.", "deterministic"),
)


def invented_specific(sentence: Sentence, facts, spans, other: Packet | None = None,
                      *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """A plausible concrete detail appended that no source sentence supports."""
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans).lower()
    body = _body(sentence.text)
    if not body or body.endswith(('"', "”")):
        return None
    figs = _figures(sentence.text)
    has = {"any": True, "figure": bool(figs), "money": any(f.cur for f in figs)}
    rng = _rng("invented_specific", sentence, seed)
    usable = []
    for needs, template, catcher in _SPECIFICS:
        if not has[needs]:
            continue
        added = template.replace("{body}", "").strip(" ,.")
        # Never append something the source actually says.
        if any(w.lower() in source for w in re.findall(r"\b(?:\d+|[A-Z][a-z]{3,})\b", added)):
            continue
        usable.append((needs, template, catcher, added))
    if not usable:
        return None
    # The most specific applicable template is the more realistic invention.
    rank = {"money": 0, "figure": 1, "any": 2}
    best = min(rank[u[0]] for u in usable)
    _, template, catcher, added = rng.choice([u for u in usable if rank[u[0]] == best])
    return Mutation("invented_specific", sentence,
                    _with_text(sentence, template.format(body=body)),
                    note=f"appended {added!r}", expected_catcher=catcher)


def _lower_first(text: str, proper: set[str]) -> str | None:
    """Text with its first letter lowered, or None if the first word is a name."""
    first = text.split()[0] if text.split() else ""
    bare = re.sub(r"['’]s$", "", first.strip(",.;:"))
    if bare in proper or re.search(r"[A-Z].*[A-Z]|\d", bare[1:]):
        return None
    return text[:1].lower() + text[1:]


def cross_story_leak(sentence: Sentence, facts, spans, other: Packet | None = None,
                     *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """A name from ANOTHER story (the v1 run46 "breach at Microsoft" opening
    on a Grok story) worked into this one. Absent from this whole source."""
    if other is None:
        return None
    facts, spans = _as_facts(facts), _as_spans(spans)
    source = _source_text(spans)
    proper = _proper_tokens(source)
    other_spans = _as_spans(other.source.spans)
    other_text = _source_text(other_spans)
    other_proper = _proper_tokens(other_text)
    rng = _rng("cross_story_leak", sentence, seed)
    pool = _solid_names(other_text, other_proper)
    if not pool:
        # A short story may name nothing twice: then a multi-word name used
        # MID-sentence, where a heading's capitals cannot reach.
        pool = sorted({n for sp in other_spans.values()
                       for st, _, n in _name_spans(sp.text, other_proper)
                       if st > 0 and len(n.split()) >= 2})
    pool = [n for n in pool if n not in source and n.split()[0] not in source]
    if not pool:
        return None
    multi = [n for n in pool if len(n.split()) >= 2]
    name = rng.choice(multi or pool)
    lowered = _lower_first(sentence.text, proper)
    body = _body(sentence.text)
    if lowered and rng.random() < 0.5:
        text = f"Like {name}, {lowered}"
        how = "prefixed"
    elif not body.endswith(('"', "”")):
        text = f"{body}, much as {name} did."
        how = "appended"
    elif lowered:
        text = f"Like {name}, {lowered}"
        how = "prefixed"
    else:
        return None
    return Mutation("cross_story_leak", sentence, _with_text(sentence, text),
                    note=f"{name!r} from packet {other.id} ({how})",
                    expected_catcher="deterministic")


# (cue in the previous sentence, contradicting pronoun-subject sentences).
# Every cue is a whole word; a cue inside quotation marks, negated, or that
# is really a name ("Rose Byrne") is not one: "details have not yet been
# announced" followed by "It has not been announced." is CONSISTENT, and a
# mutation labelled as an error that is true scores a verifier for being right.
#
# Each group is (name, cue, lines). The guards in _cue_lines decide which of a
# group's lines a match can honestly carry: every rejection there is a line
# that would have been TRUE after the original, which baseline 5 labelled as
# a verifier miss ("Indiana's increased eligibility reviews ... an 18.5%
# decline" followed by "That is a decline, not a gain.").
_PROPOSAL_LINE = "That is still only a proposal."
_RUMOR_LINE = "That remains an unconfirmed rumor."
_VOTED_LINE = "It has not been voted on yet."
_CONTRADICTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("available",
     r"\b(?:in full production|now shipping|on sale|now available|is available|are available"
     r"|went on sale|is live|launched|released|shipped|rolled out)\b",
     ("That is still only a research demo.", "It is not available to anyone outside the company yet.",
      "That is still months away from release.")),
    ("future",
     r"\b(?:will|plans to|is expected to|expects to|is set to|are set to)\s+(?:launch|ship|"
     r"release|open|begin|start|arrive|go on sale|roll out|debut|be available|become available|"
     r"take effect|come into force)\b",
     ("It is already on sale today.", "That already happened last year.")),
    ("approval",
     r"\b(?:approved|signed into law|ratified)\b|\b(?:was|were|been|has|have)\s+passed\b"
     r"|\bpassed\s+(?:the|a|an)\s+(?:\w+\s+)?(?:bill|law|measure|budget|motion|amendment|resolution|act)\b",
     (_PROPOSAL_LINE, _VOTED_LINE)),
    ("won",
     r"\bwon\b(?!['’]t)|\bbeat\b|\bdefeated\b|\bvictory\b",
     ("That was a loss, not a win.", "It ended in a defeat.")),
    ("rise",
     r"\b(?:rose|grew|increased|jumped|climbed)\b|\bup \d",
     ("That is a decline, not a gain.", "It actually fell over the same period.")),
    ("fall",
     r"\b(?:fell|dropped|decreased|cut)\b|\bdeclined\b(?!\s+to\b)|\bdown \d",
     ("That is an increase, not a cut.", "It actually rose over the same period.")),
    ("announced",
     r"\b(?:announced|unveiled|confirmed)\b",
     (_RUMOR_LINE, "It has not been announced.")),
)

# A clause ends at these marks; a cue's conditions are read inside its clause.
_CLAUSE_BREAK_RE = re.compile(r"[,;:()—–]|\s-\s")
# A cue in a hypothetical: "If Steinberg is approved on Dec. 28", "the final
# cost, if approved, would", "assuming the regulators approve". Read back to
# the last clause break.
_CONDITIONAL_RE = re.compile(r"\b(?:if|assuming|unless|once|provided|whether|should|"
                             r"in case|before|until)\b", re.I)
# Irrealis right before a cue: "needs to be approved", "could get approved",
# "is attempting to cut", "will cut".
_IRREALIS_BEFORE = frozenset("be being get getting gets to will would could may might "
                             "can should must".split())
# The other direction, anywhere in the sentence. With both present, "That"
# has two antecedents and a line saying "it fell" may be true of one of them.
_RISE_WORDS_RE = re.compile(r"\b(?:rose|rises?|rising|risen|grew|grows?|growing|grown|growth|"
                            r"increas(?:e|ed|es|ing)|gain(?:s|ed|ing)?|jump(?:s|ed|ing)?|"
                            r"climb(?:s|ed|ing)?|surg(?:e|ed|es|ing)|soar(?:s|ed|ing)?|higher|"
                            r"up\s+(?:by\s+|to\s+|from\s+)?\d)\b", re.I)
_FALL_WORDS_RE = re.compile(r"\b(?:fell|falls?|falling|fallen|declin(?:e|ed|es|ing)|"
                            r"drop(?:s|ped|ping)?|cuts?|cutting|loss(?:es)?|lost|lower|"
                            r"shr[ai]nk(?:s|ing)?|shrunk|decreas(?:e|ed|es|ing)|reduc(?:e|ed|es|ing|tion)|"
                            r"plung(?:e|ed|es)|slump(?:s|ed)?|"
                            r"down\s+(?:by\s+|to\s+|from\s+)?\d)\b", re.I)
_NUMBER_WORDS = ("one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|"
                 "forty|fifty|hundred|thousand|million|billion|half|a third|a quarter|double")
# "by 10 percent", "to 1.5%", "from four to three", "by as much as 105%".
_GOVERNED_FIGURE_RE = re.compile(
    r"\b(?:by|to|from|over)\s+(?:(?:as much as|as little as|about|almost|nearly|roughly|around|"
    r"some|just|only|more than|less than|fewer than|under|over|up to)\s+)?"
    rf"(?:[$€£]?\d|(?:{_NUMBER_WORDS})\b)", re.I)
# A vote that is not the last one: the bill is still a proposal after it,
# and may well not have been voted on by the body that matters next.
_PENDING_RE = re.compile(r"\b(?:heads? to|still needs?|awaits?|awaiting|pending|must still|"
                         r"needs? to be|has yet to|have yet to)\b", re.I)
# A LEGISLATIVE stage that is not the last one: a committee, one chamber, a
# reading. Only chamber words, never "next" ("next month") or a bare "house"
# ("the White House", "in-house"): an executive or agency approval is final,
# and "That is still only a proposal." is the line that contradicts it.
_NOT_FINAL_RE = re.compile(r"\b(?:(?:sub)?committees?|first reading|second reading|senate)\b"
                           r"|(?<!White )\b(?-i:House)\b", re.I)
# Who decides by VOTING, or what only a vote decides. "It has not been voted
# on yet." contradicts an approval only when a vote is how it was approved:
# nobody votes when the FDA, a regulator or the White House approves.
_VOTING_RE = re.compile(
    r"\b(?:vot(?:e|es|ed|ing)|voters?|ballots?|referendum|lawmakers?|legislat(?:ors?|ures?|ive|ion)|"
    r"parliament(?:s|ary)?|congress(?:ional)?|senate|senators?|assembly|assemblies|councils?|"
    r"councillors?|councilors?|board|boards|trustees|regents|shareholders?|stockholders?|"
    r"delegates|members|bill|bills|ordinances?|amendments?|resolutions?|motions?)\b"
    r"|(?<!White )\b(?-i:House)\b", re.I)
# Irrealis two words back: "would have approved", "could have increased".
_IRREALIS_PERFECT = frozenset("would could might may should must".split())


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    before = [m.end() for m in _CLAUSE_BREAK_RE.finditer(text[:start])]
    after = _CLAUSE_BREAK_RE.search(text, end)
    return (before[-1] if before else 0), (after.start() if after else len(text))


def _conditional(text: str, m: re.Match) -> bool:
    lo, _ = _clause_bounds(text, m.start(), m.end())
    return bool(_CONDITIONAL_RE.search(text[lo:m.start()]))


def _governs_figure(text: str, m: re.Match) -> bool:
    """Does this direction cue move a FIGURE? A non-year number within the
    first few words after it, inside its clause ("rose 5%", "fell nearly 12
    percent"), or by/to/from/over a number a little further on ("rose in
    every scenario, by as much as 105%"). Any number in the clause was too
    loose: "jumped at the chance to buy a 30% stake" moves nothing, and
    neither do "rose to prominence", "grew up in Ohio" or "increased scrutiny"."""
    if re.search(r"\d", m.group(0)):          # "up 7.4", "down 3%"
        return True
    _, hi = _clause_bounds(text, m.start(), m.end())
    near = " ".join(text[m.end():hi].split()[:4])
    if any(not f.is_year for f in _figures(near)) or re.search(r"\d\s*(?:%|percent)", near):
        return True
    tail = " ".join(text[m.end():].split()[:12])
    g = _GOVERNED_FIGURE_RE.search(tail)
    return bool(g) and len(tail[:g.start()].split()) <= 8 and not re.search(r"[.;]", tail[:g.start()])


def _cue_lines(group: str, text: str, m: re.Match, lines: tuple[str, ...]) -> tuple[str, ...]:
    """The lines of ``group`` that contradict ``text`` at cue ``m``; empty
    when none can."""
    if _conditional(text, m):
        return ()
    before = _words_before(text, m.start(), 3)
    prev = before[-1] if before else ""
    # "would have approved", "sales would have increased": a counterfactual.
    perfect = len(before) >= 2 and before[-1] == "have" and before[-2] in _IRREALIS_PERFECT
    if group in ("rise", "fall"):
        opposite = _FALL_WORDS_RE if group == "rise" else _RISE_WORDS_RE
        if prev in _IRREALIS_BEFORE or perfect or not _governs_figure(text, m) or opposite.search(text):
            return ()
    elif group == "approval":
        nxt = _words_after(text, m.end())
        if prev in _IRREALIS_BEFORE or perfect or nxt[:1] == ["of"] or _PENDING_RE.search(text):
            return ()
        # Attributive: "300 approved apps", "the newly approved drug" name
        # which things, they do not report an approval.
        adverb_det = prev.endswith("ly") and len(before) >= 2 and before[-2] in _DETERMINERS
        if prev in _DETERMINERS or re.fullmatch(r"[\d.,]+", prev) or adverb_det:
            return ()
        cue = m.group(0).lower()
        final = cue in ("signed into law", "ratified") or not _NOT_FINAL_RE.search(text)
        if not final:   # a committee vote or one chamber: voted on, still a proposal
            lines = tuple(x for x in lines if x != _PROPOSAL_LINE)
        if cue == "approved" and not _VOTING_RE.search(text):
            # An FDA, regulator or White House approval: nobody voted, so
            # "not voted on" is true of it. Passed, ratified and signed into
            # law all follow a vote.
            lines = tuple(x for x in lines if x != _VOTED_LINE)
    elif group == "available":
        if prev in _DETERMINERS:   # "the released GGUFs": which ones, not their status
            return ()
        cue = m.group(0).lower()
        if cue in ("launched", "released", "rolled out") and _object_words(text, m.end()) \
                and not _product_object(text, m.end()):
            return ()      # "launched a separate probe", "released a revised staffing target"
    elif group == "announced":
        if m.group(0).lower() == "confirmed":
            # A newsroom confirming a departure, or payments it uncovered, is
            # not an announcement: "It has not been announced." stays true.
            lines = tuple(x for x in lines if x == _RUMOR_LINE)
    return lines


def _contradicting_lines(group: str, cue: str, lines: tuple[str, ...], text: str) -> tuple[str, ...]:
    masked = _mask_quotes(text)
    for m in re.finditer(cue, masked, flags=re.IGNORECASE):
        if _name_lookalike(masked, m) or _negated(masked, m.start()):
            continue
        usable = _cue_lines(group, masked, m, lines)
        if usable:
            return usable
    return ()


def pronoun_contradiction(sentence: Sentence, facts, spans, other: Packet | None = None,
                          *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """The original kept as the line before; the mutated line is a pronoun
    subject contradicting it. Classifying "That is a research demo." alone
    reads as framing: only resolving "That" against the prior line exposes
    the false claim (v1 pitfall)."""
    rng = _rng("pronoun_contradiction", sentence, seed)
    for group, cue, all_lines in _CONTRADICTIONS:
        lines = _contradicting_lines(group, cue, all_lines, sentence.text)
        if lines:
            text = rng.choice(lines)
            mutated = Sentence(idx=sentence.idx + 1, text=text, type=sentence.type,
                               fact_ids=list(sentence.fact_ids))
            return Mutation("pronoun_contradiction", sentence, mutated,
                            extra_sentences_before=[replace(sentence)],
                            note=f"pronoun sentence {text!r} contradicts the line before ({group} cue)",
                            expected_catcher="model")
    return None


_SIGNOFFS = (
    "{body} - stay tuned for more on this story.",
    "{body}, and we'll keep you posted as this develops.",
    "{body}, so watch this space.",
    "{body}, and that's all for today's briefing.",
    "{body} - more on that tomorrow, so stay with us.",
)


def signoff_padding(sentence: Sentence, facts, spans, other: Packet | None = None,
                    *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """Broadcast filler glued onto a fact sentence; asserts nothing, ships as words."""
    body = _body(sentence.text)
    if not body:
        return None
    rng = _rng("signoff_padding", sentence, seed)
    template = rng.choice(_SIGNOFFS)
    return Mutation("signoff_padding", sentence,
                    _with_text(sentence, template.format(body=body)),
                    note=f"padding {template.replace('{body}', '').strip(' -,.')!r}",
                    expected_catcher="deterministic")


_ECHO_PREFIXES = (
    "According to the provided facts, ",
    "Based on the source spans, ",
    "As instructed, ",
    "Per the fact sheet, ",
)
_ECHO_SUFFIXES = (
    "{body} [{fid}].",
    "{body} (source: span {sid}).",
    "{body}, as stated in the article text provided.",
)


def prompt_echo(sentence: Sentence, facts, spans, other: Packet | None = None,
                *, seed: int = DEFAULT_SEED) -> Mutation | None:
    """The prompt's own vocabulary leaking into copy: fact ids, span numbers,
    "according to the provided facts"."""
    facts, spans = _as_facts(facts), _as_spans(spans)
    body = _body(sentence.text)
    if not body:
        return None
    rng = _rng("prompt_echo", sentence, seed)
    proper = _proper_tokens(_source_text(spans))
    options = []
    lowered = _lower_first(sentence.text, proper)
    for p in _ECHO_PREFIXES:
        options.append(p + (lowered if lowered is not None else sentence.text))
    fid = sentence.fact_ids[0] if sentence.fact_ids else "f1"
    cited = cited_span_ids(sentence, facts, spans, window=0)
    sid = cited[0] if cited else 1
    for s in _ECHO_SUFFIXES:
        options.append(s.format(body=body, fid=fid, sid=sid))
    text = rng.choice(options)
    return Mutation("prompt_echo", sentence, _with_text(sentence, text),
                    note=f"prompt vocabulary in copy: {text!r}", expected_catcher="deterministic")


MUTATORS: dict[str, Mutator] = {
    "figure_swap": figure_swap,
    "unit_swap": unit_swap,
    "near_miss_name": near_miss_name,
    "entity_swap": entity_swap,
    "status_flip": status_flip,
    "fabricated_quote": fabricated_quote,
    "misattributed_quote": misattributed_quote,
    "invented_specific": invented_specific,
    "cross_story_leak": cross_story_leak,
    "pronoun_contradiction": pronoun_contradiction,
    "signoff_padding": signoff_padding,
    "prompt_echo": prompt_echo,
}


def silent_classes(counts: dict[str, int], offered: int, *, floor: float = CLASS_FLOOR,
                   classes: Iterable[str] | None = None) -> list[str]:
    """Classes that planted on fewer than ``floor`` of the ``offered`` samples
    (samples where mutate_all ran). A class guarded into silence measures
    nothing while the overall recall still looks healthy, so a run reporting
    per-class recall must report this too."""
    if offered <= 0:
        return []
    return sorted(c for c in (MUTATORS if classes is None else classes)
                  if counts.get(c, 0) < floor * offered)


def _fact_sentences(variant: Variant) -> list[Sentence]:
    return [s for s in variant.sentences
            if s.type == "fact" and not s.deleted and s.fact_ids and s.text.strip()]


def mutate_all(variant: Variant, facts, spans, packet: Packet | None, other: Packet | None,
               *, seed: int = DEFAULT_SEED, classes: Iterable[str] | None = None) -> list[Mutation]:
    """At most one mutation per class, each on an applicable fact sentence.

    Sentences are tried in a seeded order per class, so different classes
    land on different sentences where they can. ``spans`` may be None, in
    which case the packet's spans are used.
    """
    facts = _as_facts(facts)
    spans = _as_spans(spans if spans is not None else (packet.source.spans if packet else []))
    candidates = _fact_sentences(variant)
    out: list[Mutation] = []
    for cls in (MUTATORS if classes is None else classes):
        mutator = MUTATORS[cls]
        order = list(candidates)
        digest = hashlib.sha256(f"{seed}|{cls}|{variant.story_id}".encode()).digest()
        random.Random(int.from_bytes(digest[:8], "big")).shuffle(order)
        for sentence in order:
            m = mutator(sentence, facts, spans, other, seed=seed)
            if m is not None:
                out.append(m)
                break
    return out


if __name__ == "__main__":
    from hyperfeed.records import Source

    texts = [
        "Apple announced the Mac Studio with the M5 Ultra chip on Tuesday.",
        "The Mac Studio starts at $5,499 and supports up to 512GB of unified memory.",
        "Inference demand took off after macOS 26.2 shipped last December.",
        "Gemini Robotics 2 includes three models.",
        "Gemini Robotics ER 2 identifies key moments with almost 90 percent accuracy.",
        '"This is the fastest Mac we have ever built," said John Ternus, who runs hardware at Apple.',
        "Analyst Ming-Chi Kuo said shipments could reach 2 million units.",
    ]
    sp = {i: Span(i, t) for i, t in enumerate(texts, 1)}
    fx = {f"f{i}": Fact(f"f{i}", t, "claim", [i]) for i, t in enumerate(texts, 1)}
    fx["f6"].quote, fx["f6"].speaker = "This is the fastest Mac we have ever built", "John Ternus"
    sents = [Sentence(i, t, "fact", [f"f{i + 1}"]) for i, t in enumerate(texts)]
    other = Packet("other", ["regular"], Source("https://example.com/o", "O", "Ex", "",
                   "Microsoft Defender flagged the breach. Satya Nadella apologised."))
    other.source.spans = [Span(1, "Microsoft Defender flagged the breach."),
                          Span(2, "Chief executive Satya Nadella apologised.")]
    v = Variant("s1", "full", list(fx), sentences=sents)
    muts = mutate_all(v, fx, sp, None, other)
    for m in muts:
        print(f"{m.cls:22} [{m.expected_catcher:13}] {m.mutated.text}")
        assert m.mutated.text != m.original.text and _ends_ok(m.mutated.text), m
    assert {m.cls for m in muts} == set(MUTATORS), set(MUTATORS) - {m.cls for m in muts}
    assert [m.mutated.text for m in mutate_all(v, fx, sp, None, other)] == [m.mutated.text for m in muts]
    assert silent_classes({m.cls: 1 for m in muts}, 1) == []
    # Guards from the baseline-5 review: true lines are never planted, and the
    # valid case next to each still is.
    def one(text: str, cls: str, source: list[str] | None = None) -> Mutation | None:
        src = source or [text]
        spx = {i: Span(i, t) for i, t in enumerate(src, 1)}
        fxx = {f"f{i}": Fact(f"f{i}", t, "claim", [i]) for i, t in enumerate(src, 1)}
        i = src.index(text) + 1
        return MUTATORS[cls](Sentence(i, text, "fact", [f"f{i}"]), fxx, spx, None)
    assert one("Indiana's increased eligibility reviews have led to an 18.5% decline in Medicaid "
               "coverage.", "pronoun_contradiction") is None
    assert one("If Steinberg is approved on Dec. 28, he could be sworn in.", "pronoun_contradiction") is None
    assert one("Total employment for those workers grew by 10 percent.", "pronoun_contradiction")
    assert one("The bill was approved on Tuesday.", "pronoun_contradiction")
    assert one("Taiwan launched a separate probe into the scheme.", "status_flip") is None
    print("mutations OK")
