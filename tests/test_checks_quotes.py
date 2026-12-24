"""hyperfeed.checks.quotes: verbatim means the words, not the typography."""

from __future__ import annotations

import pytest

from hyperfeed.checks.quotes import canonical, explain_miss, quote_in, quote_in_text
from hyperfeed.records import Span

SPANS = [
    Span(1, 'Powell said, “I think it’s part of a package of rules that the Trump '
            'administration is pushing through to make it easier for AI data centers '
            'to be constructed,” in an interview.'),
    Span(2, "She added that states retain"),
    Span(3, "their own authority. “There’s a lot going on,” said Hassan Shahidi."),
    Span(4, "Sophie Schmieg: “Basically with this paper, HAWK is dead” — and the "
            "cost was $100,000."),
    Span(5, "“We are not going to ship it before it’s ready. Safety comes first,” "
            "Altman wrote."),
]


@pytest.mark.parametrize("quote, span_id", [
    ("I think it’s part of a package of rules", 1),
    ("I think it's part of a package of rules", 1),              # straight apostrophe
    ("i think it's part of a package of rules", 1),              # opening capital
    ('"There\'s a lot going on."', 3),                            # trimmed at the comma
    ("There’s a lot going on,", 3),
    ("states retain their own authority", 2),                     # across spans
    ("Basically with this paper, HAWK is dead", 4),
    ("I think it's part of a package of rules ... to make it easier", 1),   # elision
    ("I think it's part of [...] rules", 1),
    ("We are not going to ship it before it's ready. Safety comes first.", 5),  # two sentences
    ("easier for AI data centers to be constructed", 1),
])
def test_quote_is_found(quote, span_id):
    assert quote_in(quote, SPANS) == span_id


@pytest.mark.parametrize("quote", [
    "I think it's part of a series of rules",             # one word changed
    "I think its part of a package of rules",             # apostrophe dropped: a word changed
    "This was a complete fabrication",
    "HAWK is completely dead",
    "We are going to ship it before it's ready",          # negation removed
    "Safety comes first. We are not going to ship it",    # elision out of order
    "states retain authority",
    "",
    "   ",
    "...",
])
def test_quote_is_not_found(quote):
    assert quote_in(quote, SPANS) is None


def test_whole_words_only():
    assert not quote_in_text("ship", "the shipment arrived")
    assert quote_in_text("ship", "they ship today")


def test_case_is_significant_after_the_first_letter():
    assert not quote_in_text("hawk is dead", "HAWK is dead")


def test_spans_as_dict_and_unordered_list():
    assert quote_in("their own authority", {s.id: s for s in SPANS}) == 3
    assert quote_in("states retain their own authority", list(reversed(SPANS))) == 2


def test_canonical():
    assert canonical("  “Rules—and more”, ") == "Rules - and more"
    assert canonical("rules – and more") == canonical("rules—and more")
    assert canonical("it’s here…") == "it's here"
    assert canonical("a\n\n  b") == "a b"


def test_explain_miss_names_the_divergence():
    why = explain_miss("I think it's part of a series of rules", SPANS[0].text)
    assert "[series]" in why
    assert "no part" in explain_miss("Totally invented words", SPANS[0].text)


def test_the_sources_bracketed_insertion_may_be_said_aloud():
    text = "Gawlas said: \u2018It\u2019s my second win here [at Alexandra Palace] in four years.\u2019"
    assert quote_in_text("my second win here at Alexandra Palace in four years", text)
    assert quote_in_text("my second win here [...] in four years", text)
    wrong = "my second win here at Alexandra Palace in five years"
    assert not quote_in_text(wrong, text) and explain_miss(wrong, text).endswith("[five]")
