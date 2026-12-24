"""Has the listener been told this fact before?"""

from __future__ import annotations

import re
from typing import Iterable

from hyperfeed.checks import numbers
from hyperfeed.records import Fact

# Update novelty. A fact is NOT new when some prior fact carries the same
# figures (both ways, numbers.same_figure) AND the two share at least this
# fraction of the SMALLER fact's content words. The smaller side, because
# today's article restates yesterday's note with more detail: the live Asana
# run scored "$12,000 compared with Asana's roughly $6 million estimate for
# the previous staffing plan" at 25% of its own words against the prior
# "AI solution cost $12,000 compared to $6 million for staffing" and called
# it news. Content words: lowercase alphanumeric tokens of 3+ characters, not
# stopwords, not bare digits, a trailing plural "s" dropped, cut to a
# 5-character prefix so "applied"/"applications" and "cost"/"costs" match
# (v1: match on a PREFIX, not a stem).
NOVELTY_MIN_SHARED = 0.60
NOVELTY_PREFIX = 5
_NOVELTY_STOP = frozenset("""
the and for with from that this these those its their his her has have had was were
are been being will would can could may might should into onto over under about
after before than then also just more most less such said says say according not
but its it's one two new now per via who whom which what when where while
""".split())
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def content_words(text: str) -> set[str]:
    words = set()
    for tok in _TOKEN_RE.findall((text or "").lower().replace("’", "'")):
        if len(tok) < 3 or tok.isdigit() or tok in _NOVELTY_STOP:
            continue
        if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        words.add(tok[:NOVELTY_PREFIX])
    return words


def same_figures(a: str, b: str) -> bool:
    """Every figure in each text has a same_figure match in the other."""
    fa, fb = numbers.figures_in(a), numbers.figures_in(b)
    return (all(any(numbers.same_figure(x, y) for y in fb) for x in fa)
            and all(any(numbers.same_figure(y, x) for x in fa) for y in fb))


def matching_prior(fact: Fact, prior_facts: Iterable[Fact]) -> str | None:
    """The id of the prior fact this fact repeats, or None when it is new."""
    words = content_words(fact.text)
    for prior in prior_facts:
        if not same_figures(fact.text, prior.text):
            continue
        theirs = content_words(prior.text)
        smaller = min(len(words), len(theirs))
        shared = (len(words & theirs) / smaller) if smaller else float(words == theirs)
        if shared >= NOVELTY_MIN_SHARED:
            return prior.id
    return None


def is_new(fact: Fact, prior_facts: Iterable[Fact]) -> bool:
    return matching_prior(fact, prior_facts) is None
