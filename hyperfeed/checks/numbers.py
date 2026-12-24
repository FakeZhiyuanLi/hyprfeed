"""Numbers in text, and whether two of them are the same figure. Pure.

A figure is the one claim that can be checked by arithmetic, so this module
reads numbers the way they are actually written AND said: "5,000", "5k",
"$5B", "$5 billion", "38.3%", "3.18x", "two hundred forty-three", "ten to
twenty thousand". Every Number carries a KIND, because most digits in news
copy are not figures:

  figure   a quantity the text claims ("5,000 labs", "38.3%", "$5B")
  year     "2026", "twenty twenty-six", the "26" of "2025-26"
  count    a small spelled-out counting word ("two things stand out")
  version  part of a NAME ("Gemini Robotics 2", "macOS 26.2", "Windows 11")
  date     a day of a month ("December 5")

figures_in() returns only figures. v1 lessons carried here:
  * A version number is part of the name, not a measurement: counting the
    "2" of "Gemini Robotics 2" made the family-name sentence look like it
    carried the claim's figure.
  * "twenty twenty-six" is a year, not 46; "seventy-seven" is one token, not
    7007. The spelling separates them.
  * A comma ends a spoken number: "230 million, 350 million" is two figures.
  * "32k" is 32,000; a range shares its scale ("ten to twenty thousand").
  * A rounding of a real figure IS the figure ("almost seventy" for 68), but
    "248" for 243 is an invented number. The difference is not distance, it
    is that 70 is a number someone rounded to and 248 is one someone stated.
    So rounding is judged by PRECISION, and the claim may be coarser than
    the source, never finer: licensed_by() is directional.
  * A hedge is part of the figure. Every Number records the hedge written on
    it ("about", "up to", "or so", one before a range or a bracketed
    conversion covering both) and its direction: a bound is never crossed by
    rounding ("more than 5,000" is false of 4,500). hedge_dropped() says when
    a claim drops or turns around the hedge EVERY statement of the figure in
    the source carries: baseline 7 shipped "$6 million" for "roughly $6
    million", and FactCG cannot see the difference. The claim side is read
    leniently: any wording that still qualifies the figure nearest it
    ("limited to 80", "younger than 13", "$6 million, roughly") keeps the
    hedge, because that is how a repair told to restore one writes it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

KINDS = ("figure", "year", "count", "version", "date", "name_part")
# Numbers a source may license a claimed figure with: a model name's size
# ("LFM2.5-2.6B") licenses "the 2.6B model". Never claimed figures themselves.
SOURCE_FIGURE_KINDS = ("figure", "count", "name_part")

# Rounding a source figure may move it at most this much (relative to the
# source). "three times" for 3.18x is 5.7%; "5,000" for 4,500 is 11% and is
# no longer a rounding anybody would accept unhedged.
ROUNDING_MAX_DRIFT = 0.10
# ...unless the claim says it is approximate ("roughly", "about", "nearly").
APPROX_MAX_DRIFT = 0.20

# Spelled out, unscaled and below this, a number word counts the briefing
# rather than the world ("two things stand out", "one of the researchers").
COUNTING_WORD_CEILING = 10

YEAR_RANGE = (1900, 2100)


@dataclass(frozen=True)
class Number:
    value: float
    unit: str = ""                 # "", "%", "pp", "x", "USD", "GB", "hour", ...
    raw: str = ""                  # the text that carried it
    span: tuple[int, int] = (0, 0)  # character offsets in the text
    kind: str = "figure"           # one of KINDS
    precision: float = 1.0         # the place it is stated to: 5,000 -> 1000
    approx: bool = False           # "roughly", "about", "nearly", "~", any hedge
    hedge: str = ""                # the hedge itself: "about", "up to", "or so"
    bound: str = ""                # "upper" ("up to", "under"), "lower" ("more than")
    loose: bool = False            # the hedge word may be no hedge ("over 3 days")
    # the text calls it an estimate ("roughly $6 million estimate"), so a
    # claim's "estimate" is that word copied, not the dropped hedge restored
    estimated: bool = field(default=False, compare=False)


# ------------------------------------------------------------------ lexicon

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
         "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000,
           "billion": 1_000_000_000, "trillion": 1_000_000_000_000}
_NUMBER_WORDS = set(_UNITS) | set(_TENS) | set(_SCALES)

# A quantity with no number in it: "more than half", "dozens of".
_VAGUE = frozenset("half quarter third double triple twice few several many "
                   "most some dozens hundreds thousands millions billions "
                   "couple handful".split())

_MONTHS = frozenset("""january february march april may june july august
september october november december jan feb mar apr jun jul aug sep sept oct
nov dec""".split())

# Joined scale suffixes: "32k", "$5B", "$5bn", "1.2T", "$3m".
_SUFFIXES = {"k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6, "b": 1e9, "B": 1e9,
             "bn": 1e9, "T": 1e12, "tn": 1e12}
_SUFFIX_RE = re.compile(r"(bn|tn|[kKmMbBT])(?![A-Za-z0-9])")

# Units that change what a figure MEANS. Count nouns ("people", "labs") are
# deliberately absent: "5,000 researchers" and "5,000 people" must compare.
_UNIT_WORDS = {
    "percent": "%", "per cent": "%", "percentage points": "pp",
    "percentage point": "pp", "pp": "pp",
    "dollars": "USD", "dollar": "USD", "usd": "USD", "euros": "EUR",
    "euro": "EUR", "eur": "EUR", "gbp": "GBP", "yen": "JPY",
    "kb": "KB", "mb": "MB", "gb": "GB", "tb": "TB", "pb": "PB",
    "kilobytes": "KB", "megabytes": "MB", "gigabytes": "GB",
    "terabytes": "TB", "petabytes": "PB",
    "w": "W", "kw": "kW", "mw": "MW", "gw": "GW", "watts": "W",
    "kilowatts": "kW", "megawatts": "MW", "gigawatts": "GW",
    "hz": "Hz", "mhz": "MHz", "ghz": "GHz", "nm": "nm", "fps": "fps",
    "ms": "ms", "milliseconds": "ms", "millisecond": "ms",
    "seconds": "second", "second": "second", "secs": "second", "s": "second",
    "minutes": "minute", "minute": "minute", "mins": "minute",
    "hours": "hour", "hour": "hour", "hrs": "hour",
    "days": "day", "day": "day", "weeks": "week", "week": "week",
    "months": "month", "month": "month", "years": "year", "year": "year",
    "tokens": "token", "token": "token",
    "parameters": "param", "parameter": "param", "params": "param",
    "x": "x", "×": "x",
}
# "+47.3pp" too: a source writes it joined, and a spoken sentence says "47.3
# points" (the writer rightly does not read "pp" aloud), so an unparsed source
# figure deleted a true sentence.
_JOINED_UNIT_RE = re.compile(
    r"(KB|MB|GB|TB|PB|kW|KW|MW|GW|W|GHz|MHz|Hz|nm|ms|fps|pp|x|×)(?![A-Za-z0-9])")
# A joined "s" is seconds ("p90 drops 255s") only beside a word about time:
# otherwise it is a plural ("the 747s", "Model 3s", "1s and 0s"), and reading
# it as seconds both licensed a wrong count and deleted a true sentence.
_JOINED_S_RE = re.compile(r"s(?![A-Za-z0-9'’])")
_TIME_CONTEXT_RE = re.compile(
    r"\b(?:latenc\w*|p50|p90|p95|p99|took|takes|taking|runtime|run time|duration|"
    r"timeout|wall[- ]clock|seconds?|response times?|load times?|ttft|time to first)\b",
    re.I)
_SPACED_UNIT_RE = re.compile(
    r"[\s-]{1,2}(percentage points?|per cent|percent|pp|dollars?|usd|euros?|eur|"
    r"gbp|yen|kilobytes|megabytes|gigabytes|terabytes|petabytes|kb|mb|gb|tb|pb|"
    r"kilowatts|megawatts|gigawatts|watts|kw|mw|gw|ghz|mhz|hz|nm|fps|"
    r"milliseconds?|ms|seconds?|secs|minutes?|mins|hours?|hrs|days?|weeks?|"
    r"months?|years?|tokens?|parameters?|params)(?![A-Za-z0-9])", re.I)
_PERCENT_RE = re.compile(r"\s?%")
# A bare number before a SINGULAR "speedup", or before a performance word
# and a singular "improvement", is a multiplier that lost its "x": Liquid
# AI's "up to 3.18 throughput improvement" (its title says 3.2x). Baseline 6
# deleted "up to 3.18x throughput" as a figure the source never gives. Only
# a word that names what got faster may sit between: "a 2.5 point
# improvement" is points, "Version 2 improvement notes" a version, and a
# count would be plural ("3 improvements"). An "improvement" also needs a
# decimal or "up to" before it, as a benchmark multiplier is written.
_MULTIPLIER_NOUN_RE = re.compile(
    r"\s+(?:(throughput|speed|performance|efficiency|inference|training|latency|"
    r"decoding|generation|prefill|compute|bandwidth|energy|power)\s+)?"
    r"(improvement|speedup|speed-up)\b(?!s)", re.I)
_UP_TO_RE = re.compile(r"\bup\s+to\s+$", re.I)


def _multiplier_noun(text: str, start: int, pos: int, decimal: bool) -> bool:
    m = _MULTIPLIER_NOUN_RE.match(text, pos)
    if not m:
        return False
    if m.group(2).lower() != "improvement":
        return True
    return bool(m.group(1)) and (decimal or bool(_UP_TO_RE.search(text[max(0, start - 12):start])))
_TIMES_RE = re.compile(r"\s+times\s+(?:as|more|less|faster|slower|larger|"
                       r"bigger|smaller|higher|lower|cheaper|better|greater|"
                       r"the)\b", re.I)
_SPACED_SCALE_RE = re.compile(r"[\s-]+(thousand|million|billion|trillion)\b", re.I)
_CURRENCY = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY",
             "A$": "AUD", "C$": "CAD"}

_DIGIT_RE = re.compile(
    r"(?P<cur>US\$|A\$|C\$|[$€£¥])?\s?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
_WORD_RE = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")

# A capitalised word directly before a number makes it a version when it is
# one of these is NOT the case: sentence starters and quantity words.
_NOT_NAME_BEFORE_NUMBER = frozenset("""
the a an this that these those it its in on at by for from to of over under
about around roughly nearly almost approximately some up than more less fewer
just only with without after before since until during between top and or but
so then now today yesterday last next first all some each every both
page section chapter rule article part step level tier
""".split())

# Words that sit between a range's bounds.
_RANGE_GAP_RE = re.compile(r"\s*(?:-|–|—|to|through)\s*", re.I)
_BETWEEN_RE = re.compile(r"\bbetween\s+$", re.I)


# ------------------------------------------------------------------ helpers

def _precision_of_digits(num: str) -> float:
    plain = num.replace(",", "")
    if "." in plain:
        return 10.0 ** -len(plain.split(".", 1)[1])
    return _trailing_place(int(plain))


def _trailing_place(n: int) -> float:
    n = abs(int(n))
    if n == 0:
        return 1.0
    place = 1
    while place < 10 ** 15 and n % (place * 10) == 0:
        place *= 10
    return float(place)


def _precision_of_value(value: float) -> float:
    if value != int(value):
        text = repr(float(value))
        decimals = len(text.split(".", 1)[1].rstrip("0")) if "." in text else 0
        return 10.0 ** -decimals
    return _trailing_place(int(value))


def _prev_word(text: str, start: int) -> tuple[str, int]:
    """The word ending just before `start` (skipping one run of spaces)."""
    m = re.search(r"([A-Za-z][\w.'’]*)\s+$", text[max(0, start - 40):start])
    if not m:
        return "", -1
    word = m.group(1)
    return word, start - len(m.group(0))


# ------------------------------------------------------------------ hedges
# A hedge on a figure says where the true value lies: near it (POINT), at or
# under it (CEILING: "up to 40 percent"), close to it (NEAR: "nearly 10%",
# "close to 2,000") or over it (FLOOR: "more than 5,000"). Only a CEILING or
# a FLOOR is a bound rounding may not cross: "close to 2,000" is true of
# 2,040, and "nearly" is used as loosely in the articles. Baseline 7
# planted dropped hedges and caught 3 of 24, because nothing compared them:
# "about 90,000" licensed a flat "90,000", and "as much as 52%" was not even
# read as hedged (the old test compared "much as" with "as much").
_HEDGE_KINDS: dict[str, str] = {}
for _kind, _phrases in (
        ("point", "about|around|roughly|approximately|approx|approx.|circa|ca.|some|"
                  "estimated|est.|an estimated|an approximate|give or take|modeled|modelled|"
                  "projected|forecast|expected|~"),
        # A claim the line itself calls possible ("or possibly 30 million"
        # for "or perhaps as many as 30 million") keeps any hedge.
        ("possible", "possibly|perhaps|maybe|potentially|probably|likely"),
        ("near", "nearly|almost|close to|just under|just shy of|shy of|not quite|nearly all"),
        ("ceiling", "up to|as much as|as many as|as high as|at most|no more than|"
                    "not more than|less than|fewer than|under|below|a maximum of|maximum of"),
        ("floor", "more than|over|above|at least|upwards of|upward of|in excess of|north of|just over|"
                  "no fewer than|no less than|not less than|as few as|as little as|as low as|"
                  "a minimum of|minimum of")):
    for _p in _phrases.split("|"):
        _HEDGE_KINDS[_p] = _kind
# Written after the figure: "16 hours or so", "5,000+", "40-ish", "5,000
# people or more" (one word may sit between).
_AFTER_ATTACHED = {"-ish": "point", "ish": "point", "-odd": "point", "+": "floor"}
_AFTER_SPACED = {"or so": "point", "or thereabouts": "point", "give or take": "point",
                 "or more": "floor", "or above": "floor", "and up": "floor",
                 "and counting": "floor", "or less": "ceiling", "or fewer": "ceiling",
                 "or under": "ceiling", "at most": "ceiling"}
_AFTER_ATTACHED_RE = re.compile(r"(-?ish|-odd)\b|(\+)")
_AFTER_SPACED_RE = re.compile(
    r"(?:\s+[A-Za-z]+)?\s+(" + "|".join(p.replace(" ", r"\s+") for p in _AFTER_SPACED)
    + r")\b", re.I)
# "twice as much as $5" is a multiple of $5, not a bound on it.
_MULTIPLE_BEFORE = frozenset("twice thrice times half".split())
# Hedge words that are often no hedge at all. The figure still counts as
# approximate in a CLAIM (lenient), but a SOURCE figure with one of these is
# not treated as hedged (strict), so no flat claim is convicted on it.
_ABOUT_TOPIC = frozenset("""talk talks talked talking care cares cared worry worries worried
concern concerns concerned question questions asked ask asks know knew known learn learned
learns think thinks thought news story stories details information complaint complaints claims
lawsuit lawsuits suit case cases debate debates conversation conversations warned warn warns
something nothing anything everything wrote write writes read reads said says spoke speak joke
joked report reports reported article articles post posts curious excited serious""".split())
_PARTICLE_VERBS = frozenset("""took take takes taken taking handed hand hands turned turn turns
won win wins passed pass passes carried carry rolled roll spread spanning spanned stretched ran
run runs fought argued signed presided ruled looked watched pored went goes go came come
comes""".split())
_TIME_UNITS = frozenset("second minute hour day week month year ms".split())
# "built around 5 priorities" names what a thing is organised on, not a
# figure near 5; nor is "operating under 3 brands" one below 3.
_AROUND_VERBS = frozenset("""built build builds building centered centred centering centring
center centre centers centres revolve revolves revolved revolving organized organised organize
organise structured structure focused focussed based designed design wrapped wrap oriented
clustered cluster grouped group arranged arrange pivot pivots pivoted pivoting framed frame
anchored anchor shaped shape""".split())
_UNDER_VERBS = frozenset("""operate operates operated operating trade trades traded trading
sold sells sell selling market markets marketed marketing filed file files listed list lists
registered register classified grouped fall falls fell falling falls come comes came
branded brand released publish published""".split())
_UNDER_NOUNS = frozenset("""brand brands name names label labels banner banners heading
headings category categories umbrella umbrellas roof roofs contract contracts license licenses
licence licences agreement agreements program programs programme programmes plan plans
deal deals scheme schemes rule rules regime regimes pillar pillars""".split())
# "supports up to 512GB" and "supports 512GB" say the same: a capacity. So do
# a ceiling a modal or forecast already states, and one a verb of capability
# states ("can achieve up to 1.2TB per second"); the mutation generator skips
# the same ones, so the eval never counts them as errors.
_CAPACITY_BEFORE_RE = re.compile(
    r"\b(?:support\w*|hold\w*|held|accommodat\w*|fits?|fitting|stor(?:e|es|ed|ing)|"
    r"seats?|seating|configur\w*|max|maximum|achieve[sd]?|achieving|reach(?:es|ed|ing)?|"
    r"deliver(?:s|ed|ing)?|hit(?:s|ting)?|offer(?:s|ed|ing)?|provide[sd]?|providing|"
    r"scale[sd]?|scaling|extend(?:s|ed|ing)?|last(?:s|ed|ing)?|draw(?:s|ing)?|"
    r"consume[sd]?|consuming|process(?:es|ed|ing)?|transfer(?:s|red|ring)?|"
    r"rated\s+at|tops?\s+out\s+at|speeds?\s+of|rates?\s+of)\s*$"
    r"|\b(?:can|could|may|might|will|would|should|expects?|expected|forecasts?|forecast|"
    r"projects?|projected|predicts?|predicted)\b(?:\s+\S+){0,3}\s*$", re.I)
_UPPER_BOUND_WORDS = frozenset({"up to", "as much as", "as many as", "as high as"})
# An estimate a claim may name ("a modeled 243 role-hours"), but in a source
# as often the verb of a plain report ("Silicon Data projected 20%").
_VERB_LIKE = frozenset({"modeled", "modelled", "projected", "forecast", "expected"})


def hedge_kind(phrase: str) -> str:
    """ "point", "possible", "near", "ceiling" or "floor" for a hedge
    phrase; "" for none."""
    return _HEDGE_KINDS.get(phrase) or _AFTER_SPACED.get(phrase) \
        or _AFTER_ATTACHED.get(phrase) or ""


def _hedge_before(text: str, start: int) -> tuple[str, int]:
    """The hedge phrase written directly before `start` ("about", "as much
    as", "roughly a"), and where it starts; ("", -1) if none."""
    before = text[max(0, start - 50):start]
    offset = max(0, start - 50)
    low = before.lower()
    if low.rstrip().endswith("~"):
        return "~", offset + low.rstrip().rfind("~")
    words = list(re.finditer(r"[a-z~.]+", low))
    if not words or low[words[-1].end():].strip():
        return "", -1   # something other than space between: "over, 5"
    if words[-1].group(0) in ("a", "an") and len(words) > 1:
        words = words[:-1]   # "roughly a three-fold", "up to a 3.18 throughput"
    for k in (3, 2, 1):
        if len(words) < k:
            continue
        run = words[-k:]
        if any(low[a.end():b.start()].strip() for a, b in zip(run, run[1:])):
            continue
        phrase = " ".join(w.group(0) for w in run)
        if phrase in _HEDGE_KINDS:
            if phrase.startswith("as ") and len(words) > k \
                    and words[-k - 1].group(0) in _MULTIPLE_BEFORE:
                return "", -1
            return phrase, offset + run[0].start()
    return "", -1


def _hedge_after(text: str, end: int) -> str:
    """A hedge written after the figure, normalised; "" if none."""
    m = _AFTER_ATTACHED_RE.match(text, end)
    if m:
        return (m.group(1) or m.group(2)).lower()
    m = _AFTER_SPACED_RE.match(text, end)
    return " ".join(m.group(1).lower().split()) if m else ""


def _hedge(text: str, start: int, end: int, unit: str) -> tuple[str, str, bool]:
    """(phrase, bound, loose) for the figure at text[start:end]."""
    phrase, at = _hedge_before(text, start)
    if not phrase:
        after = _hedge_after(text, end)
        kind = hedge_kind(after)
        if not kind:
            return "", "", False
        return after, {"floor": "lower", "ceiling": "upper"}.get(kind, ""), False
    kind = _HEDGE_KINDS[phrase]
    bound = {"floor": "lower", "ceiling": "upper"}.get(kind, "")
    head = text[max(0, at - 60):at]
    prev = (re.findall(r"[A-Za-z’']+", head)[-1:] or [""])[0].lower()
    nxt = (re.findall(r"[A-Za-z]+", text[end:end + 40])[:1] or [""])[0].lower()
    loose = phrase in _VERB_LIKE or (phrase == "about" and prev in _ABOUT_TOPIC) \
        or (phrase == "around" and prev in _AROUND_VERBS) \
        or (phrase in ("over", "under", "above", "below")
            and (prev in _PARTICLE_VERBS or unit in _TIME_UNITS
                 or nxt in _UNDER_NOUNS or prev in _UNDER_VERBS)) \
        or (phrase in _UPPER_BOUND_WORDS and bool(_CAPACITY_BEFORE_RE.search(head))) \
        or (phrase == "up to" and prev in _UP_PARTICLE)
    return phrase, "" if loose else bound, loose


# "set up to four agents": "up" is the verb's particle, not a bound.
_UP_PARTICLE = frozenset("""set sets setting pick picks picked sign signs signed show shows
showed end ends ended line lines lined open opens opened break breaks broke give gives gave
back backs backed build builds built step steps stepped ramp ramps ramped make makes made add
adds added sum sums summed sped speed speeds come comes came shore shores shored spin spins
spun stand stands stood start starts started team teams teamed fire fires fired gear gears
geared power powers powered warm warms""".split())


# Hedges that make even a small spelled number a quantity claim: nobody says
# "roughly nine" of the things a briefing is counting. Narrower than
# _HEDGE_KINDS on purpose: "under one roof", "took over two firms".
_HEDGED_QUANTITY_RE = re.compile(
    r"(?:\b(?:about|around|roughly|nearly|almost|approximately|circa|"
    r"more than|fewer than|less than|up to|close to|as many as|at least|"
    r"at most)|~)\s*$", re.I)


def _hedged_quantity(text: str, start: int) -> bool:
    return bool(_HEDGED_QUANTITY_RE.search(text[max(0, start - 20):start]))


def _unit_after(text: str, pos: int) -> tuple[str, int]:
    m = _SPACED_UNIT_RE.match(text, pos)
    if not m:
        return "", pos
    return _UNIT_WORDS.get(m.group(1).lower(), ""), m.end()


def _month_before(text: str, start: int) -> bool:
    word, _ = _prev_word(text, start)
    return word.lower().rstrip(".") in _MONTHS


def _month_after(text: str, end: int) -> bool:
    m = re.match(r"\s+([A-Za-z]+)", text[end:end + 15])
    return bool(m) and m.group(1).lower() in _MONTHS and m.group(1)[0].isupper()


def _version_before(text: str, start: int) -> bool:
    """A number right after a name token is part of the name."""
    word, _ = _prev_word(text, start)
    if not word or word.endswith(("'s", "’s")):
        return False
    bare = word.rstrip(".")
    if word.endswith(".") and bare.lower() not in ("no", "nos", "vol", "v"):
        return False  # the previous sentence ended on a name
    if bare.lower() in _NOT_NAME_BEFORE_NUMBER or bare.lower() in _MONTHS:
        return False
    return bare[0].isupper() or any(c.isupper() for c in bare[1:])


# ------------------------------------------------------------------ digits

_NAME_HEAD_RE = re.compile(r"[A-Za-z0-9._-]+$")


def _in_model_name(text: str, hyphen: int) -> bool:
    """Is the hyphen at `hyphen` inside a name such as "LFM2.5-"? The run
    of name characters before it must start with a letter, hold a digit and
    hold a capital: names_in extracts that shape, so the name checks see a
    swapped size ("LFM2.5-1.6B" for "LFM2.5-1.2B"). A lowercase id
    ("gemma-3-27b") is invisible to them, so its size stays a figure."""
    m = _NAME_HEAD_RE.search(text[:hyphen])
    if not m:
        return False
    head = m.group(0).lstrip("-._")
    return (bool(head) and head[0].isalpha() and any(c.isdigit() for c in head)
            and any(c.isupper() for c in head))


@dataclass
class _Raw:
    mantissa: float
    mult: float
    unit: str
    raw: str
    start: int
    end: int
    kind: str
    precision: float
    spelled: bool = False


def _digit_numbers(text: str) -> list[_Raw]:
    found: list[_Raw] = []
    for m in _DIGIT_RE.finditer(text):
        start = m.start("cur") if m.group("cur") else m.start("num")
        num_start, end = m.start("num"), m.end("num")
        prev = text[start - 1] if start > 0 else ""
        prev2 = text[start - 2] if start > 1 else ""
        # Inside an identifier: B200, GPT-5, K2.6, Q3, 1.2.3, 3:30, 24/7.
        if prev.isalnum() or prev == "_":
            continue
        if prev in "-." and prev2.isalpha():
            continue
        # Inside a hyphenated model name whose first part ends in a digit:
        # LFM2.5-230M, Llama-3.1-8B, Qwen3-235B. The name starts with a
        # letter, so in a CLAIM the number names a model and measures nothing;
        # baseline 4 bound "230M" in "LFM2.5-230M" to the wrong product and
        # deleted two true bullets. It stays a number of kind "name_part":
        # in the SOURCE it still licenses the shorthand "the 2.6B model". A
        # range ("7B-70B", "5-10%") starts with a digit.
        in_name = prev == "-" and _in_model_name(text, start - 1)
        if prev in ".:/" and prev2.isdigit():
            continue
        nxt = text[end:end + 2]
        if len(nxt) == 2 and nxt[0] in ".:/" and nxt[1].isdigit():
            continue
        cur = m.group("cur") or ""
        num = m.group("num")
        mantissa = float(num.replace(",", ""))
        mult, unit, pos = 1.0, _CURRENCY.get(cur, ""), end
        suffix = _SUFFIX_RE.match(text, pos)
        unit_m = _JOINED_UNIT_RE.match(text, pos)
        if suffix and not (suffix.group(1) in ("m", "b") and not cur
                           and text[pos:pos + 2].lower() == "ms"):
            mult = _SUFFIXES[suffix.group(1)]
            pos = suffix.end()
        elif not unit_m and _JOINED_S_RE.match(text, pos) and not cur \
                and not num.endswith("0") \
                and not re.search(r"[A-Z][\w-]*\s+$", text[max(0, start - 40):start]) \
                and _TIME_CONTEXT_RE.search(text[max(0, start - 60):end + 40]):
            # Never a decade ("the 1990s"), a currency plural ("$20s") or a
            # product ("iPhone 5s"), and only beside a word about time.
            unit, pos = "second", end + 1
        elif unit_m:
            unit = unit or _UNIT_WORDS.get(unit_m.group(1).lower(), unit_m.group(1))
            if unit_m.group(1) in ("x", "×"):
                unit = "x"
            pos = unit_m.end()
        elif pos < len(text) and text[pos].isalpha():
            continue  # 5G, 4o, 3D, 1st, 22nd: an identifier or an ordinal
        pct = _PERCENT_RE.match(text, pos)
        if pct:
            unit, pos = "%", pct.end()
        else:
            if mult == 1.0:
                scale = _SPACED_SCALE_RE.match(text, pos)
                if scale:
                    mult = _SCALES[scale.group(1).lower()]
                    pos = scale.end()
            word_unit, new_pos = _unit_after(text, pos)
            if word_unit and (not unit or unit == word_unit):
                unit, pos = word_unit, new_pos
            elif _TIMES_RE.match(text, pos) or (
                    not unit and _multiplier_noun(text, start, pos, "." in num)):
                unit = "x"
        precision = _precision_of_digits(num) * mult
        plain = not cur and mult == 1.0 and not unit
        kind = "figure"
        value = mantissa
        if plain and _month_before(text, start) and value == int(value) and value <= 31:
            kind = "date"
        elif plain and _month_after(text, end) and value == int(value) and value <= 31:
            kind = "date"
        elif (plain and re.fullmatch(r"\d{4}", num)
              and YEAR_RANGE[0] <= value <= YEAR_RANGE[1]):
            kind = "year"
        elif plain and "," not in num and _version_before(text, start):
            kind = "version"
        elif prev == "#":
            kind = "version"
        # Never a year ("Q4-2025" still says 2025), and never a lowercase
        # size ("Qwen3-32b"): opening a sentence, names_in calls that token
        # weak, so the name check would not stop a swapped size either.
        if in_name and kind == "figure" and not text[start:pos][-1:].islower():
            kind = "name_part"
        found.append(_Raw(mantissa, mult, unit, text[start:pos], start, pos,
                          kind, precision))
    return found


# ------------------------------------------------------------------ words

def _spoken_value(words: list[str]) -> float | None:
    """The value of a run of number words, or None if it is not one.
    "point" switches to reading digits: "three point one eight" is 3.18."""
    if not words:
        return None
    total = current = 0
    seen = False
    for i, word in enumerate(words):
        if word == "and":
            continue
        if word == "point":
            fraction = ""
            for tail in words[i + 1:]:
                if tail in _UNITS and _UNITS[tail] < 10:
                    fraction += str(_UNITS[tail])
                else:
                    break
            if not fraction or not seen:
                return None
            return float(f"{int(total + current)}.{fraction}")
        if word in ("a", "an"):
            current, seen = 1, True
        elif word in _UNITS:
            current += _UNITS[word]
            seen = True
        elif word in _TENS:
            current += _TENS[word]
            seen = True
        elif word in _SCALES:
            if not seen:
                return None
            if _SCALES[word] == 100:
                current *= 100
            else:
                total += current * _SCALES[word]
                current = 0
        else:
            return None
    return float(total + current) if seen else None


def _year_value(tokens: list[str]) -> float | None:
    """ "twenty twenty-six" is 2026. TWO tokens, the first not hyphenated:
    "seventy-seven" is one token and must stay 77."""
    if len(tokens) != 2 or "-" in tokens[0]:
        return None
    first, second = tokens
    parts = [first, *second.split("-")]
    if any(p in _SCALES or p in ("point", "a", "an", "and") for p in parts):
        return None
    century = _TENS.get(first, _UNITS.get(first))
    if century is None or not 10 <= century <= 99:
        return None
    rest = _spoken_value(second.split("-"))
    if rest is None or not 10 <= rest <= 99:
        return None  # "twenty five" is 25, not the year 2005
    return float(century * 100 + int(rest))


def _unit_compound(parts: list[str]) -> tuple[float, str] | None:
    """ "two-hour", "twenty-four-hour", "five-year", "ten-fold": a spelled
    number fused to its unit by hyphens. "three-year-old" is not one."""
    if len(parts) < 2 or parts[-1] in _NUMBER_WORDS:
        return None
    unit = "x" if parts[-1] == "fold" else _UNIT_WORDS.get(parts[-1], "")
    if not unit or unit == "x" and parts[-1] != "fold":
        return None
    if not all(p in _NUMBER_WORDS for p in parts[:-1]):
        return None
    value = _spoken_value(parts[:-1])
    return None if value is None else (value, unit)


def _word_numbers(text: str, taken: list[tuple[int, int]]) -> list[_Raw]:
    tokens = [m for m in _WORD_RE.finditer(text)
              if not any(a <= m.start() < b for a, b in taken)]
    found: list[_Raw] = []
    i = 0
    while i < len(tokens):
        word = tokens[i].group(0).lower()
        parts = word.split("-")
        starts_article = (word in ("a", "an") and i + 1 < len(tokens)
                          and tokens[i + 1].group(0).lower() in _SCALES
                          and text[tokens[i].end():tokens[i + 1].start()].isspace())
        compound = _unit_compound(parts)
        if compound is not None:
            value, unit = compound
            tok = tokens[i]
            found.append(_Raw(value, 1.0, unit, tok.group(0), tok.start(), tok.end(),
                              "figure", _precision_of_value(value), spelled=True))
            i += 1
            continue
        if not starts_article and (word in ("and", "point")
                                   or not all(p in _NUMBER_WORDS for p in parts)):
            i += 1
            continue
        # "half a million" is vague, and "a" must not read it as one million.
        if starts_article and i > 0 and tokens[i - 1].group(0).lower() in _VAGUE:
            i += 2
            continue
        run = [tokens[i]]
        j = i + 1
        while j < len(tokens):
            gap = text[run[-1].end():tokens[j].start()]
            if not gap.isspace():
                break  # a comma, or anything else, ends a number
            nxt = tokens[j].group(0).lower()
            nparts = nxt.split("-")
            if nxt == "and" or nxt == "point":
                # only when another number word follows
                if j + 1 < len(tokens) and tokens[j + 1].group(0).lower().split("-")[0] \
                        in _NUMBER_WORDS and text[tokens[j].end():tokens[j + 1].start()].isspace():
                    run.append(tokens[j])
                    j += 1
                    continue
                break
            if all(p in _NUMBER_WORDS for p in nparts):
                run.append(tokens[j])
                j += 1
                continue
            break
        words: list[str] = []
        for t in run:
            words.extend(t.group(0).lower().split("-"))
        value = _year_value([t.group(0).lower() for t in run])
        kind = "year" if value is not None else "figure"
        if value is None:
            value = _spoken_value(words)
        if value is None:
            i = j
            continue
        start, end = run[0].start(), run[-1].end()
        has_scale = any(w in _SCALES for w in words)
        if kind == "figure" and value < COUNTING_WORD_CEILING and not has_scale \
                and not _hedged_quantity(text, start):
            kind = "count"
        unit, pos = "", end
        pct = re.match(r"\s+(percent|per cent)\b", text[pos:], re.I)
        if pct:
            unit, pos = "%", pos + pct.end()
        else:
            word_unit, new_pos = _unit_after(text, pos)
            if word_unit:
                unit, pos = word_unit, new_pos
            elif _TIMES_RE.match(text, pos) or (
                    not unit and _multiplier_noun(text, start, pos, False)):
                unit = "x"
        if unit and kind == "count":
            kind = "figure"
        mult = 1.0
        mantissa = value
        for scale_word in ("trillion", "billion", "million", "thousand"):
            if words[-1] == scale_word:
                mult = float(_SCALES[scale_word])
                mantissa = value / mult
                break
        if "point" in words:
            decimals = len(words) - words.index("point") - 1
            precision = 10.0 ** -decimals
        else:
            precision = _precision_of_value(value)
        found.append(_Raw(mantissa, mult, unit, text[start:pos], start, pos,
                          kind, precision, spelled=True))
        i = j
    return found


# ------------------------------------------------------------------ ranges

def _share_ranges(text: str, raws: list[_Raw]) -> None:
    """ "ten to twenty thousand", "$5-10 billion", "10-20%": the bounds share a
    scale, a currency and a unit. Mutates in place."""
    for a, b in zip(raws, raws[1:]):
        gap = text[a.end:b.start]
        between = _BETWEEN_RE.search(text[max(0, a.start - 10):a.start])
        if not _RANGE_GAP_RE.fullmatch(gap) \
                and not (between and re.fullmatch(r"\s+and\s+", gap)):
            continue
        if a.kind == "year" and b.kind != "year" and re.fullmatch(r"\s*[-–]\s*", gap) \
                and b.mantissa < 100 and b.mult == 1.0 and not b.unit:
            b.kind = "year"
            continue
        if a.kind in ("year", "version", "date", "name_part") \
                or b.kind in ("version", "date", "name_part"):
            continue
        if a.mult == 1.0 and b.mult > 1.0 and a.mantissa < b.mantissa:
            a.mult = b.mult
            a.precision = a.precision * b.mult
        if not a.unit and b.unit:
            a.unit = b.unit
        elif a.unit and not b.unit:
            b.unit = a.unit
        for r in (a, b):
            if r.kind in ("count", "year") and (r.mult > 1.0 or r.unit):
                r.kind = "figure"


# ------------------------------------------------------------------ public

def numbers_in(text: str) -> list[Number]:
    """Every number in `text`, of every kind, in order of appearance."""
    text = text or ""
    raws = _digit_numbers(text)
    taken = [(r.start, r.end) for r in raws]
    raws.extend(_word_numbers(text, taken))
    raws.sort(key=lambda r: r.start)
    _share_ranges(text, raws)
    hedges = [_hedge(text, r.start, r.end, r.unit) for r in raws]
    for i, (a, b) in enumerate(zip(raws, raws[1:])):
        # A hedge before a range covers both bounds ("roughly 25-40", "About
        # 19% to 37%"), and one before a figure covers the conversion that
        # directly follows it in brackets ("around €790m (£660m)").
        if hedges[i + 1][0] or not hedges[i][0]:
            continue
        gap = text[a.end:b.start]
        ranged = _ranged(text, a, b) and units_compatible(a.unit, b.unit) \
            and a.mantissa * a.mult < b.mantissa * b.mult     # "roughly 20% to $5 billion" is no range
        if ranged or (re.fullmatch(r"\s*\(\s*", gap) and a.unit and b.unit):
            hedges[i + 1] = hedges[i]
    out = []
    for r, (phrase, bound, loose) in zip(raws, hedges):
        value = r.mantissa * r.mult
        near = text[max(0, r.start - 60):r.end + 40]
        out.append(Number(value=value, unit=r.unit, raw=r.raw,
                          span=(r.start, r.end), kind=r.kind,
                          precision=r.precision, approx=bool(phrase),
                          hedge=phrase, bound=bound, loose=loose,
                          estimated=bool(phrase) and bool(_ESTIMATE_RE.search(near))))
    return out


# "between roughly 19 and 37 percent": the hedge sits after "between".
_BETWEEN_HEDGED_RE = re.compile(r"\bbetween\s+(?:[a-z~.]+\s+){0,3}$", re.I)


def _ranged(text: str, a: _Raw, b: _Raw) -> bool:
    gap = text[a.end:b.start]
    between = _BETWEEN_HEDGED_RE.search(text[max(0, a.start - 40):a.start])
    return bool(_RANGE_GAP_RE.fullmatch(gap)) or bool(between and re.fullmatch(r"\s+and\s+", gap))


def figures_in(text: str) -> list[Number]:
    """Figures only: not years, versions, dates or small counting words."""
    return [n for n in numbers_in(text) if n.kind == "figure"]


def years_in(text: str) -> list[Number]:
    return [n for n in numbers_in(text) if n.kind == "year"]


def parse(text: str, unit: str = "") -> Number | None:
    """The first number in a short string such as a Figure.value ("$5B",
    "38.3%", "5,000"). `unit` fills in a unit the string does not carry."""
    found = [n for n in numbers_in(text) if n.kind != "version"] or numbers_in(text)
    if not found:
        return None
    n = found[0]
    if unit and not n.unit:
        # Read as written: "102.1" of "tokens per second" is in tokens, and
        # "26.4" of "billion parameters" is no small number.
        whole = numbers_in(f"{text} {unit}")
        if whole and whole[0].unit and whole[0].span[0] == n.span[0]:
            return whole[0]
    extra = normalise_unit(unit)
    if extra and not n.unit:
        n = replace(n, unit=extra)
    return n


def normalise_unit(unit: str) -> str:
    """A Figure.unit as extraction writes it ("USD", "percent", "%", "people")
    to this module's vocabulary. Count nouns become "" on purpose."""
    u = (unit or "").strip()
    if not u:
        return ""
    if u in _CURRENCY:
        return _CURRENCY[u]
    if u.upper() in ("USD", "EUR", "GBP", "JPY", "AUD", "CAD"):
        return u.upper()
    return _UNIT_WORDS.get(u.lower(), "" if u.replace(" ", "").isalpha() and u.islower() else u)


def _as_number(x) -> Number | None:
    if isinstance(x, Number):
        return x
    if isinstance(x, (int, float)):
        return Number(float(x), raw=str(x), precision=_precision_of_value(float(x)))
    return parse(str(x))


def _round_to(value: float, step: float) -> float:
    if step <= 0:
        return value
    q = (Decimal(repr(value)) / Decimal(repr(step))).quantize(Decimal(1), ROUND_HALF_UP)
    return float(q * Decimal(repr(step)))


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def units_compatible(a: str, b: str) -> bool:
    return not a or not b or a == b


# Units that change what KIND of claim a figure is. A claim may drop one (it
# is then less specific), but never add one the source did not state:
# "5 billion users" does not license "$5 billion", nor "38 labs" "38%".
# Count-like units (tokens, hours, GB) stay permissive both ways, because a
# source routinely carries them in a noun ("a 32k context").
STRICT_UNITS = frozenset({"%", "pp", "x", "USD", "EUR", "GBP", "JPY", "AUD", "CAD"})


def licensed_by(claim, source) -> bool:
    """Does `source` license saying `claim`? Equal, or the claim is a
    rounding of the source at the claim's own (coarser) precision. Never the
    other way: a source's "5,000" does not license a claim of "4,980"."""
    c, s = _as_number(claim), _as_number(source)
    if c is None or s is None:
        return False
    if not units_compatible(c.unit, s.unit):
        return False
    if c.unit in STRICT_UNITS and not s.unit:
        return False
    if _close(c.value, s.value):
        return True
    if c.precision <= s.precision:
        return False
    if not _close(_round_to(s.value, c.precision), c.value):
        return False
    if s.value == 0:
        return False
    # Rounding never crosses a bound: "more than 5,000" is false of 4,500
    # however approximate the claim says it is, nor "under 5,000" of 5,100.
    if c.bound == "lower" and s.value < c.value or c.bound == "upper" and s.value > c.value:
        return False
    drift = abs(c.value - s.value) / abs(s.value)
    return drift <= (APPROX_MAX_DRIFT if c.approx else ROUNDING_MAX_DRIFT)


# A source hedge a claim may not drop, and the claim hedges that keep it. A
# ceiling stated as a typical value ("about 40 percent faster" for "up to
# 40 percent") changes the claim as much as dropping it does.
_CEILING_WORDS_RE = re.compile(
    r"\b(?:limit\w*|caps?|capped|ceiling|maxim\w*|max|peak\w*|tops?\s+out|at\s+most|up\s+to|"
    r"as\s+(?:much|many|high)\s+as)\b", re.I)
_KEEPS = {"point": {"point", "near", "ceiling", "floor", "possible"},
          "near": {"point", "near", "ceiling", "possible"},
          "ceiling": {"near", "ceiling", "possible"},
          "floor": {"point", "floor", "possible"},
          "possible": {"point", "near", "ceiling", "floor", "possible"}}


# What still qualifies a figure in the CLAIM, read leniently because a
# repair told to restore a hedge writes it in words no lexicon lists: "are
# limited to 80 messages" or "capped at 30%" for "up to", "younger than 13"
# for "under 13", "estimates the savings at $6 million", "on the order of",
# "$6 million, roughly". These anywhere in the line keep the hedge; the
# common words below only next to the figure.
_ESTIMATE_RE = re.compile(r"\b(?:estimat\w*|project(?:ed|ion\w*)|forecast\w*|expect\w*|predict\w*)\b",
                          re.I)
_KEPT_ANYWHERE_RE = re.compile(
    r"\b(?:roughly|approximately|approx\w*|ballpark|order\s+of|region\s+of|"
    r"neighbou?rhood\s+of|or\s+so|thereabouts?|give\s+or\s+take|nearly|almost|close\s+to|"
    r"up\s+to|as\s+(?:much|many|high|few|little|low)\s+as|at\s+(?:most|least)|"
    r"no\s+(?:more|fewer|less)\s+than|upwards?|in\s+excess|"
    r"north\s+of|south\s+of|shy\s+of|short\s+of|range\w*|or\s+more|or\s+fewer|or\s+less|"
    r"at\s+the\s+(?:most|least|outside)|and\s+(?:under|over|up|below|above|older|younger)|"
    r"plus\s+or\s+minus)\b|-ish\b|\dish\b|[~+≈±]",
    re.I)
# A modal keeps a CEILING ("could ship 30 million" for "as many as 30
# million") but not a point estimate: "could lose coverage" says nothing of
# whether "19 to 37 percent" is exact.
# So does a word for a limit ("limited to 80", "capped at 30%", "a peak 40%
# speedup", "younger than 13"), which in a line about a point estimate is
# as often the sentence's noun ("reaches its peak in 100 steps").
_KEPT_POSSIBLE_RE = re.compile(
    r"\b(?:potential\w*|possibl\w*|perhaps|maybe|probabl\w*|likely|could|might|(?-i:may)|"
    r"reportedly|limit\w*|caps?|capped|capping|ceiling\w*|maxim\w*|max|minim\w*|peak\w*|"
    r"tops?\s+out|topped\s+out|younger|older|high\s+of|low\s+of)\b", re.I)
_KEPT_NEAR_RE = re.compile(
    r"\b(?:about|around|some|over|under|more|less|fewer|below|above|beyond|just|sub|"
    r"exceed\w*|surpass\w*|than|top|tops|topped|within|odd)\b", re.I)


_GROUP_GAP_RE = re.compile(r"\s*(?:-|–|—|to|through|and)\s*", re.I)


def _claim_qualified(claim_text: str, c: Number, kinds: set[str] = frozenset(),
                     estimated: bool = False) -> bool:
    """Does the claim's own wording still qualify the figure c? A qualifier
    belongs to the figure (or range) nearest it, so "costs came to $12,000,
    against a $6 million estimate" qualifies only the $6 million."""
    if not claim_text or claim_text[c.span[0]:c.span[1]] != c.raw:
        return False
    if c.unit == "x" and any(hedge_kind(n.hedge) == "point" and n.unit != "x"
                             for n in figures_in(claim_text)):
        return True     # "about 100 steps, 7 times faster than 700": the ratio inherits it
    groups: list[list[int]] = []
    for n in figures_in(claim_text):
        if groups and _GROUP_GAP_RE.fullmatch(claim_text[groups[-1][1]:n.span[0]]):
            groups[-1][1] = n.span[1]
        else:
            groups.append([n.span[0], n.span[1]])
    mine = next((g for g in groups if g[0] <= c.span[0] < g[1]), [c.span[0], c.span[1]])

    def owns(m: re.Match, reach: int) -> bool:
        def dist(g):
            if m.end() <= g[0]:
                return g[0] - m.end(), 0
            if m.start() >= g[1]:
                return m.start() - g[1], 1      # a tie goes to the figure that follows
            return 0, 0
        return min(groups or [mine], key=dist) == mine and dist(mine)[0] <= reach

    modal = kinds & {"ceiling", "floor", "possible"}
    # "Asana estimates the savings at $6 million" keeps "roughly"; "a $6
    # million estimate" for the source's "roughly $6 million estimate" (b6
    # shipped it) copied the word and dropped the hedge.
    return any(owns(m, len(claim_text)) for m in _KEPT_ANYWHERE_RE.finditer(claim_text)) \
        or (not estimated and any(owns(m, len(claim_text)) for m in _ESTIMATE_RE.finditer(claim_text))) \
        or (bool(modal) and any(owns(m, len(claim_text)) for m in _KEPT_POSSIBLE_RE.finditer(claim_text))) \
        or any(owns(m, 25) for m in _KEPT_NEAR_RE.finditer(claim_text))


def hedge_dropped(claim, occurrences, claim_text: str = "") -> tuple[str, bool] | None:
    """Why the claimed figure drops, or turns around, the hedge that EVERY
    statement of it in the source carries; None if it keeps one, or the
    source states the figure flat anywhere. Returns (detail, blocking).

    `occurrences` are the source's numbers (spans and the full article text,
    so a stat callout counts as the article stating the figure). A source
    hedge counts only when it is surely one: "talked about 5 firms", "over 3
    days" and "supports up to 512GB" are not. A dropped FLOOR ("more than
    15%" said as "15%") is not blocking: the flat claim is weaker than wrong.
    `claim_text` is the line the figure is in: wording there that still
    qualifies it (_claim_qualified) keeps the hedge, so a repair that
    restores one in its own words is not deleted for it."""
    c = _as_number(claim)
    if c is None:
        return None
    lic = [m for m in occurrences if licensed_by(c, m)]
    if not lic or any(not m.hedge or m.loose for m in lic):
        return None
    kinds = {hedge_kind(m.hedge) for m in lic}
    said = sorted({f"{m.hedge} {m.raw}" for m in lic})[:2]
    estimated = any(m.estimated for m in lic)
    if c.approx:
        # the claim's own hedge is not a limit word it adds: "up to 8,000"
        # for "upwards of 8,000" turns the bound around
        cut = claim_text[:c.span[0]].lower().rfind(c.hedge)
        rest = claim_text[:cut] + claim_text[c.span[0]:] if cut >= 0 else claim_text
        if _CEILING_WORDS_RE.search(rest) and _claim_qualified(claim_text, c, kinds, estimated):
            return None
    elif _claim_qualified(claim_text, c, kinds, estimated):
        return None
    if not c.approx:
        return (f"the source says {' and '.join(repr(s) for s in said)}; the sentence drops "
                f"the hedge and says {c.raw!r} flat", kinds != {"floor"})
    mine = hedge_kind(c.hedge)
    if not mine or c.loose:
        return None
    if all(mine not in _KEEPS[k] for k in kinds):
        return (f"the source says {' and '.join(repr(s) for s in said)}; the sentence says "
                f"{c.hedge + ' ' + c.raw!r}, which changes the hedge", True)
    return None


def same_figure(a, b) -> bool:
    """Symmetric: either is the other, or a rounding of it ("roughly 5,000"
    and "4,980"). Accepts Number, a string to parse, or a plain number."""
    return licensed_by(a, b) or licensed_by(b, a)


if __name__ == "__main__":
    def vals(t):
        return [(n.value, n.unit) for n in figures_in(t)]

    assert vals("5,000 labs") == [(5000, "")]
    assert vals("a 32k context") == [(32000, "")]
    assert vals("It raised $5B.") == [(5e9, "USD")]
    assert vals("It raised $5 billion.") == [(5e9, "USD")]
    assert vals("It scored 38.3% on the set.") == [(38.3, "%")]
    assert vals("lifts accuracy by +47.3pp") == [(47.3, "pp")]
    assert vals("p90 drops 255s → 154s") == [(255, "second"), (154, "second")]
    assert vals("music of the 1990s and the 80s") == []
    assert vals("Air India will retire its 747s next year.") == []
    assert vals("the 16GB’s price") == [(16, "GB")]
    assert licensed_by("47.3 points", "+47.3pp") and licensed_by("255 seconds", "p90 latency 255s")
    assert vals("two hundred forty-three hours") == [(243, "hour")]
    assert vals("In 2026, sales rose 5k.") == [(5000, "")], vals("In 2026, sales rose 5k.")
    assert years_in("In 2026, sales rose.")[0].value == 2026
    assert vals("ten to twenty thousand followers") == [(10000, ""), (20000, "")]
    assert vals("$5-10 billion") == [(5e9, "USD"), (10e9, "USD")]
    assert vals("Gemini Robotics 2 includes three models.") == []
    assert vals("GPT-5.6 on B200. torch.compile lifts speed by 30%.") == [(30, "%")]
    assert vals("macOS 26.2 shipped") == []
    assert years_in("twenty twenty-six")[0].value == 2026
    assert vals("seventy-seven units") == [(77, "")]
    assert same_figure("roughly 5,000", "4,980")
    assert not same_figure("248", "243")
    assert licensed_by("almost seventy percent", "68%")
    assert not licensed_by("4,980", "5,000")
    assert licensed_by("three times faster", "3.18x")
    assert vals("up to 3.18 throughput improvement") == [(3.18, "x")]
    assert vals("3 improvements shipped") == [(3, "")]
    assert vals("a 2.5 point improvement") == [(2.5, "")]
    assert all(u != "x" for _, u in vals("Version 2 improvement notes"))
    assert vals("a 12 throughput improvement") == [(12, "")]
    assert vals("a 2.4 speedup") == [(2.4, "x")]
    assert figures_in("varies by as much as 52%")[0].hedge == "as much as"
    assert not licensed_by("more than 5,000", "4,500")
    assert numbers_in("supports up to 512GB")[0].loose
    assert hedge_dropped(figures_in("$5 million")[0], numbers_in("around $5 million"))[1]
    assert hedge_dropped(figures_in("about $5 million")[0], numbers_in("around $5 million")) is None
    assert not hedge_dropped(figures_in("15%")[0], numbers_in("more than 15%"))[1]
    assert not same_figure("$5B", "5 billion parameters")
    assert not same_figure("50%", "$50")
    print("numbers OK")
