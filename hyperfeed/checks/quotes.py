"""Verbatim quotes. Pure.

A quote either appears in the source or it does not, and that is a substring
search: never a model's judgment, because a model asked "is this accurate?"
forgives a changed word, and a changed word inside quotation marks attributed
to a named person is the most damaging error a briefing can make.

What IS forgiven, because none of it is a word: typography (publishers write
’ “ ” — and writers type ' " -), whitespace and line wrapping, the quotation
marks themselves, punctuation at the quote's edges (a quote trimmed at a
clause boundary and closed with a period is ordinary journalism), the case
of the FIRST letter (a quote that opens a sentence is capitalised), and
marked elisions ("..." and "[...]"), whose pieces must then appear in order,
and the brackets around the source's own insertion ("here [at the palace]"),
which nobody can say aloud.
v1 lost 22 real quotes to a raw substring check that forgave none of this.

Nothing else is forgiven: one different word and the quote is not in the
source.
"""

from __future__ import annotations

import re
import unicodedata

from hyperfeed.records import Span

_TYPOGRAPHY = str.maketrans({
    "’": "'", "‘": "'", "‛": "'", "′": "'", "`": "'",
    "“": '"', "”": '"', "„": '"', "″": '"', "«": '"', "»": '"',
    "‑": "-", "‐": "-",
    "​": "", "‌": "", "‍": "", "﻿": "", "­": "",
})
# Dashes used as punctuation, with or without spaces around them.
_DASH_RE = re.compile(r"\s*(?:[—–―−]|--)\s*")
_EDGE = " \t\n'\".,;:!?-"
_ELISION_RE = re.compile(r"\s*(?:\.\.\.|\[[^\]]*\])\s*")
_SINGLE_QUOTE_RE = re.compile(r"(?<![A-Za-z0-9])'|'(?![A-Za-z0-9])")
# An elision may drop words, never a negation: "We will ... ship it" from
# "We will not ship it" reverses the speaker. Contractions are seen as
# "n't" after canonical().
_NEGATION_RE = re.compile(r"(?i:\b(?:not|no|never|nor|neither|none|nothing|"
                          r"nobody|without|cannot|unless)\b|n't\b)")
# How many consecutive spans a quote may run across.
MAX_SPANS_PER_QUOTE = 3


def canonical(text: str) -> str:
    """Comparable text: typography to ASCII, dashes to " - ", quotation marks
    removed, whitespace collapsed, edge punctuation stripped."""
    t = unicodedata.normalize("NFKC", text or "")   # nbsp -> space, … -> ...
    t = t.translate(_TYPOGRAPHY)
    t = _DASH_RE.sub(" - ", t)
    t = t.replace('"', "")
    # A single quotation mark is punctuation unless it sits between two
    # letters or digits (it's, students' is stripped alike on both sides).
    t = _SINGLE_QUOTE_RE.sub("", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip(_EDGE)


def _find(hay: str, piece: str, start: int) -> int:
    """Index of `piece` in `hay` at whole-word boundaries, or -1. The first
    letter's case is forgiven."""
    variants = [piece]
    if piece[:1].isalpha():
        variants.append(piece[0].swapcase() + piece[1:])
    best = -1
    for v in variants:
        i = hay.find(v, start)
        while i >= 0:
            before = hay[i - 1] if i > 0 else " "
            after = hay[i + len(v)] if i + len(v) < len(hay) else " "
            if not (before.isalnum() and v[0].isalnum()) and \
                    not (after.isalnum() and v[-1].isalnum()):
                break
            i = hay.find(v, i + 1)
        if i >= 0 and (best < 0 or i < best):
            best = i
    return best


def pieces_of(quote: str) -> list[str]:
    """The quote split at marked elisions, each piece canonical."""
    out = []
    for piece in _ELISION_RE.split(canonical(quote)):
        piece = piece.strip(_EDGE)
        if piece:
            out.append(piece)
    return out


def _unbracketed(text: str) -> str:
    return re.sub(r"\[([^\]]*)\]", r"\1", text or "")


def quote_in_text(quote: str, text: str) -> bool:
    pieces = pieces_of(quote)
    if not pieces:
        return False
    return any(_pieces_in(canonical(t), pieces, 0, first=True)
               for t in dict.fromkeys((text or "", _unbracketed(text))))


def _pieces_in(hay: str, pieces: list[str], pos: int, *, first: bool) -> bool:
    """Do `pieces` appear in order from `pos`, with no negation in an elided
    gap? Tries later occurrences when an earlier one would elide a "not"."""
    if not pieces:
        return True
    piece, rest = pieces[0], pieces[1:]
    i = _find(hay, piece, pos)
    while i >= 0:
        if first or not _NEGATION_RE.search(hay[pos:i]):
            if _pieces_in(hay, rest, i + len(piece), first=False):
                return True
        i = _find(hay, piece, i + 1)
    return False


def _span_list(spans) -> list[Span]:
    if isinstance(spans, dict):
        return [spans[k] for k in sorted(spans)]
    return sorted(spans, key=lambda s: s.id)


def quote_in(quote: str, spans) -> int | None:
    """The id of the span holding `quote` verbatim, or None.

    A quote running across sentences is matched against up to
    MAX_SPANS_PER_QUOTE consecutive spans and reported by the first.
    """
    if not pieces_of(quote):
        return None
    span_list = _span_list(spans)
    for s in span_list:
        if quote_in_text(quote, s.text):
            return s.id
    for width in range(2, MAX_SPANS_PER_QUOTE + 1):
        for i in range(len(span_list) - width + 1):
            run = span_list[i:i + width]
            if any(b.id != a.id + 1 for a, b in zip(run, run[1:])):
                continue
            if quote_in_text(quote, " ".join(s.text for s in run)):
                return run[0].id
    return None


def explain_miss(quote: str, text: str) -> str:
    """Where a quote diverges from `text`, for a defect's detail."""
    if quote_in_text(quote, text):
        return "the quote appears verbatim"
    words = " ".join(pieces_of(quote)).split()
    if not words:
        return "the quote is empty"
    hay = canonical(_unbracketed(text))
    longest = 0
    for n in range(1, len(words) + 1):
        if _find(hay, " ".join(words[:n]), 0) >= 0:
            longest = n
        else:
            break
    if longest == 0:
        return "no part of the quote appears in the source"
    return (f"the quote diverges after {longest} word(s): "
            f"...{' '.join(words[max(0, longest - 4):longest])} [{words[longest]}]")


if __name__ == "__main__":
    spans = [Span(1, 'Powell said, “I think it’s part of a package of rules,” in an interview.'),
             Span(2, "She added that states retain"),
             Span(3, "their own authority. “There’s a lot going on,” said Hassan Shahidi.")]
    assert quote_in("I think it's part of a package of rules", spans) == 1
    assert quote_in("i think it’s part of a package of rules.", spans) == 1
    assert quote_in("There's a lot going on.", spans) == 3
    assert quote_in("states retain their own authority", spans) == 2
    assert quote_in("I think it's part of a series of rules", spans) is None
    assert quote_in("I think ... a package of rules", spans) == 1
    assert quote_in("", spans) is None
    assert canonical("  “Rules—and more”, ") == "Rules - and more"
    assert quote_in("We will ... ship it", [Span(1, "We will not ship it.")]) is None
    assert quote_in("He called it 'a mess'", [Span(1, "He called it “a mess”.")]) == 1
    print("quotes OK")
