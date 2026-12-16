"""Figure provenance. PURE FUNCTIONS — no network, no model, no filesystem.

Does a number said aloud come from THIS story's notes?

Entailment checking was removed by decision, and what it used to catch is
written down: two fabricated quotes, a paused-development claim the article
did not make, a vulnerability dated to the wrong exploit. Nothing replaced it,
so a plausible sentence now reaches the audio unopposed.

TradingAgents reached the same problem from the other end — "the market
analyst is an LLM that can confabulate exact numbers" — and answered it
without a second model: compute a ground-truth snapshot in Python and make
that the authority for every exact numeric claim. `report.json` already IS
that snapshot here. This module is the half that was missing: the comparison.

A FIGURE IS THE ONE CLAIM THAT CAN BE CHECKED THIS WAY. Framing cannot —
judgment is not entailed by a fact list, which is why per-sentence entailment
made a voice structurally impossible. A number either appears in the
reporting or it does not, and that question is arithmetic.

WHAT THIS DELIBERATELY DOES NOT DO. It declines far more often than it fires,
because a deterministic veto earns its authority by being right every time and
this one reads SPEECH: numbers arrive spelled out ("two hundred forty-three"),
rounded ("over three times faster" from 3.18x), approximated ("almost seventy
percent") and paraphrased ("more than half" for 68%). Every one of those is
good writing. So vague quantifiers are not figures, small counting words are
not figures, a rounding of a real figure is licensed, and a story whose notes
carry no number at all is left alone rather than have every number in it
reported. The failure it exists for is the invented one — "nine million"
where the reporting says seven.
"""

from __future__ import annotations

import re

# Spoken cardinals. Ordinals are absent on purpose: "the twenty-second" is a
# date being read, not a quantity being claimed.
_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000,
           "billion": 1_000_000_000, "trillion": 1_000_000_000_000}

_NUMBER_WORDS = set(_UNITS) | set(_TENS) | set(_SCALES) | {"point", "and"}

# A QUANTITY WITHOUT A NUMBER. "It cut more than half the hours" is a
# paraphrase of 68%, not a second claim, and reading `half` as 0.5 would
# refute a true sentence. Anything here is prose, never a figure.
_VAGUE = frozenset("""
half quarter third double triple twice thrice few several many most some
dozens hundreds thousands millions billions couple handful
""".split())

# "over seven million" is the same claim as "seven million" — the writer is
# rounding out loud, which the notes' own "over 7 million" already does.
_APPROXIMATORS = frozenset("""
about around roughly nearly almost approximately over under above below
more less least up to than
""".split())

# BELOW THIS, A BARE WORD IS COUNTING THE BRIEFING, NOT THE WORLD. "Two things
# stand out", "one of the researchers". Ten is the boundary because a reported
# quantity that small nearly always arrives with a unit or a scale word, and
# those are judged separately.
_COUNTING_WORD_CEILING = 10

_DIGITS_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_TOKEN_RE = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*|\d[\d,]*(?:\.\d+)?")
# Punctuation closes a number. Matched on the RAW token, before cleaning,
# because cleaning is what threw the boundary away.
_ENDS_RUN_RE = re.compile(r"[,;:.!?)\"']$")


def _year_value(tokens: list[str]) -> float | None:
    """A year said the way people say it: "twenty twenty-six" is 2026.

    Not a sum. Read as one it came to 46, and every story mentioning a year
    was flagged for carrying a figure its notes did not have.

    TWO SEPARATE TOKENS, and that is the whole rule. Applied to the flattened
    words it also caught "seventy-seven", which is ONE token holding two words
    and became 7007 — turning a figure that was in the notes into an invented
    one and flagging a correct story. A year is written as two words with a
    space; a compound number is written with a hyphen. The spelling is the
    only thing that separates them, so the check reads the spelling.
    """
    if len(tokens) != 2 or "-" in tokens[0]:
        return None
    first, second = tokens
    parts = [first, *second.split("-")]
    if any(p in _SCALES or p == "point" for p in parts):
        return None
    century = _TENS.get(first, _UNITS.get(first))
    if century is None or not 10 <= century <= 99:
        return None
    rest = _spoken_value(second.split("-"))
    if rest is None or not 0 <= rest <= 99:
        return None
    return float(century * 100 + int(rest))


# "32k" IS 32,000. Reporting abbreviates scale where speech spells it out —
# the notes said "32k token context length" and the script said "32,000-token",
# so the figure was sourced and the check could not see it. Matched on the raw
# text because the tokeniser splits "32k" into two tokens and loses the
# adjacency that makes the suffix mean anything.
_ABBREVIATED_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|bn|b|tn|t)\b",
                             re.IGNORECASE)
_ABBREVIATIONS = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000,
                  "bn": 1_000_000_000, "t": 1_000_000_000_000,
                  "tn": 1_000_000_000_000}

# A RANGE SHARES ITS SCALE. "ten to twenty thousand followers" is 10,000 to
# 20,000 — the scale word sits once, at the end, and belongs to both bounds.
# Read literally the lower bound is ten, which no reporting will ever license.
# BUILT FROM THE NUMBER WORDS, not from "any word". A general pattern captured
# "pulling ten" as the lower bound of "pulling ten to twenty thousand", which
# parses to nothing, so the rewrite silently declined and the bug survived the
# fix. A bound is a number or it is not part of the range.
_BOUND = ("(?:" + "|".join(sorted(set(_UNITS) | set(_TENS), key=len, reverse=True))
          + r"|\d[\d,]*(?:\.\d+)?)")
_RANGE_RE = re.compile(
    rf"\b({_BOUND}(?:[- ]{_BOUND})*)\s+(?:to|through)\s+"
    rf"({_BOUND}(?:[- ]{_BOUND})*)\s+"
    r"(thousand|million|billion|trillion)\b", re.IGNORECASE)


def _expand_ranges(text: str) -> str:
    """Give a range's lower bound the scale word its upper bound carries."""
    def repeat(match):
        low, high, scale = match.group(1), match.group(2), match.group(3)
        if _spoken_value(_clean(low).split("-")) is None:
            return match.group(0)
        return f"{low} {scale} to {high} {scale}"
    return _RANGE_RE.sub(repeat, text or "")


def _clean(token: str) -> str:
    return token.lower().strip(".,;:!?\"'()%")


def _digits(token: str) -> float | None:
    if not _DIGITS_RE.fullmatch(token):
        return None
    try:
        return float(token.replace(",", ""))
    except ValueError:
        return None


def _spoken_value(words: list[str]) -> float | None:
    """The value of a run of number words, or None if it is not one.

    "point" switches to reading digits one at a time, which is how a decimal
    is actually said: "three point one eight" is 3.18, never a sum.
    """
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
                if tail in _UNITS:
                    fraction += str(_UNITS[tail])
                else:
                    break
            if not fraction or not seen:
                return None
            return float(f"{int(total + current)}.{fraction}")
        if word in _UNITS:
            current += _UNITS[word]
            seen = True
        elif word in _TENS:
            current += _TENS[word]
            seen = True
        elif word in _SCALES:
            if not seen:          # "a million" — no count to scale
                return None
            scale = _SCALES[word]
            if scale == 100:
                current *= scale
            else:
                total += current * scale
                current = 0
            seen = True
        else:
            return None
    return float(total + current) if seen else None


def value_of(text: str) -> float | None:
    """The number this text says, spelled out or in digits."""
    tokens = [_clean(t) for t in _TOKEN_RE.findall(text or "")]
    tokens = [t for t in tokens if t]
    if not tokens:
        return None
    if len(tokens) == 1:
        direct = _digits(tokens[0])
        if direct is not None:
            return direct
    words: list[str] = []
    for token in tokens:
        words.extend(token.split("-"))
    return _spoken_value(words)


def _runs(text: str) -> list[tuple[float, str]]:
    """Every figure in `text`, as (value, the words that carried it).

    A run is the longest stretch of number words, so "two hundred forty-three"
    is ONE figure and not three.
    """
    tokens = _TOKEN_RE.findall(text or "")
    found: list[tuple[float, str]] = []
    i = 0
    while i < len(tokens):
        cleaned = _clean(tokens[i])
        digit = _digits(cleaned)
        if digit is not None:
            found.append((digit, tokens[i]))
            i += 1
            continue
        parts = cleaned.split("-")
        if cleaned in ("and", "point") or not parts \
                or not all(p in _NUMBER_WORDS for p in parts):
            i += 1
            continue
        run = [tokens[i]]
        j = i + 1
        # A RUN ENDS WHERE THE SENTENCE PUNCTUATES IT. "230 million, 350
        # million, 1.2 billion and 2.6 billion" is FOUR figures; read as one
        # greedy run it became a single 24-word number that matched nothing
        # and flagged a correct story in eight separate runs. A comma ends a
        # number, and so does "and" — both join figures, they never join the
        # words inside one.
        while j < len(tokens) and not _ENDS_RUN_RE.search(run[-1]):
            nxt = _clean(tokens[j]).split("-")
            if nxt and all(p in _NUMBER_WORDS for p in nxt) and nxt != ["and"]:
                run.append(tokens[j])
                j += 1
                continue
            break
        words: list[str] = []
        for token in run:
            words.extend(_clean(token).split("-"))
        while words and words[-1] == "and":
            words.pop()
            run = run[:-1]
        value = _year_value([_clean(t) for t in run])
        if value is None:
            value = _spoken_value(words)
        if value is not None:
            found.append((value, " ".join(run)))
        i = max(j, i + 1)
    return found


def _values_in(text: str) -> set[float]:
    """Values in `text`, counting a scale word that FOLLOWS a digit.

    `entities.figures_in` reads "7 million" as the number 7, which is right
    for its own question and wrong for this one: the writer will say seven
    million, and a fingerprint holding only 7 would refuse it. Both go in —
    generosity here costs nothing, and a false veto costs a story.
    """
    values: set[float] = set()
    tokens = _TOKEN_RE.findall(text or "")
    for i, token in enumerate(tokens):
        digit = _digits(_clean(token))
        if digit is None:
            continue
        values.add(digit)
        if i + 1 < len(tokens):
            scale = _SCALES.get(_clean(tokens[i + 1]))
            if scale:
                values.add(digit * scale)
    for value, _said in _runs(text):
        values.add(value)
    for digits, suffix in _ABBREVIATED_RE.findall(text or ""):
        try:
            values.add(float(digits.replace(",", "")) * _ABBREVIATIONS[suffix.lower()])
        except (ValueError, KeyError):
            continue
    return values


def licensed_values(slots: dict, *extra: str) -> set[float]:
    """Every number this story's reporting actually contains.

    THE HEADLINE COUNTS AS REPORTING, and is passed in as `extra`. Stampli's
    story was flagged for saying "sixty-eight" when its slots hold 243, 77 and
    166 — but its own headline reads "cuts launch hours by 68%", so the figure
    was sourced and the check simply had not been shown where. A version
    number arrives the same way: "LFM2.5" puts 2.5 in the title, and CLAUDE.md
    already records that a version number is part of a NAME, not a
    measurement.
    """
    slots = slots or {}
    quote = slots.get("quote") or {}
    anchor = slots.get("scale_anchor") or {}
    sources = [
        slots.get("lede"), slots.get("so_what"), slots.get("tension"),
        quote.get("text"), anchor.get("statement"),
        *(slots.get("numbers") or []), *extra,
    ]
    values: set[float] = set()
    for text in sources:
        if text:
            values |= _values_in(str(text))
    return values


def _decimals(value: float) -> int:
    text = repr(float(value))
    if "e" in text or "." not in text:
        return 0
    return len(text.split(".", 1)[1].rstrip("0"))


def _granularity(value: float) -> int:
    """The place this number is rounded to: seventy is round to the ten, 248
    is round to the one.

    THIS IS WHAT SEPARATES A ROUNDING FROM A WRONG NUMBER, and a percentage
    tolerance cannot. "Almost seventy" against a noted 68 is 2.9% away;
    "two hundred forty-eight" against a noted 243 is 2.1% away — nearer, and
    the second is the invented figure this check exists to catch. The
    difference is not the distance, it is that 70 is a number someone rounded
    to and 248 is a number someone stated.
    """
    if value != int(value):
        return 1
    n = abs(int(value))
    if n == 0:
        return 1
    place = 1
    while place < 10 ** 12 and n % (place * 10) == 0:
        place *= 10
    return place


def _is_licensed(value: float, licensed: set[float]) -> bool:
    if value in licensed:
        return True
    # A ROUNDING OF A REAL FIGURE IS THE REAL FIGURE. "over three times
    # faster" is how 3.18x is said out loud, and refusing it would make the
    # story undraftable across every redraft.
    places = _decimals(value)
    place = _granularity(value)
    for known in licensed:
        if round(known, places) == value:
            return True
        # ...and the other way, at the roundness the writer actually used:
        # a noted 68 licenses "seventy", and licenses nothing more precise.
        if place > 1 and round(known / place) * place == value:
            return True
    return False


def unsourced(body: str, slots: dict, *extra: str) -> list[dict]:
    """Figures said in `body` that this story's reporting does not contain.

    `extra` is any further source text the figure may legitimately come
    from — the headline, in practice.

    Returns dicts of {value, said}; empty when everything is sourced — and
    empty, deliberately, when the reporting carries no figure at all, because
    a story with nothing to check against is not evidence that its numbers
    were invented.
    """
    licensed = licensed_values(slots, *extra)
    if not licensed:
        return []

    problems = []
    for value, said in _runs(_expand_ranges(body or "")):
        words = set()
        for part in said.split():
            words.update(_clean(part).split("-"))
        if words & _VAGUE:
            continue
        spelled_out = not _DIGITS_RE.fullmatch(_clean(said))
        # A bare small number, spelled out and unscaled, is counting rather
        # than claiming: "two things stand out", "one of the researchers".
        if spelled_out and value < _COUNTING_WORD_CEILING \
                and not (words & set(_SCALES)):
            continue
        if _is_licensed(value, licensed):
            continue
        problems.append({"value": value, "said": said})
    return problems


if __name__ == "__main__":  # pragma: no cover - standalone exercise
    demo = {"lede": "Meta sold over 7 million AI glasses in 2025.",
            "so_what": None, "tension": None,
            "numbers": ["243 hours without AI", "68% cut", "3.18x faster"],
            "quote": None, "scale_anchor": None}
    print("licensed:", sorted(licensed_values(demo)))
    for line in ("Meta sold seven million glasses.",
                 "It runs over three times faster.",
                 "It cut more than half the hours.",
                 "Meta sold nine million glasses."):
        print(f"  {line!r} -> {unsourced(line, demo)}")
