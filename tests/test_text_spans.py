"""The span splitter: quote boundaries, nicknames, and linear time."""

from __future__ import annotations

import time

from hyperfeed.text.spans import split


def test_a_nickname_inside_a_name_does_not_split_the_sentence():
    assert split("Creators including Matti Haapoja and Sam “Kold” Kolder have posted videos.") == [
        "Creators including Matti Haapoja and Sam “Kold” Kolder have posted videos."]
    # An earlier quoted term in the same paragraph must not change that.
    assert split("He called it “fast” and Sam “Kold” Kolder agreed.") == [
        "He called it “fast” and Sam “Kold” Kolder agreed."]


def test_a_quote_that_ends_a_sentence_still_splits():
    assert split("Sophie Schmieg: \"HAWK is dead\" The cost was $100,000.") == [
        "Sophie Schmieg: \"HAWK is dead\"", "The cost was $100,000."]
    assert split("Asked about it, Cook replied “Shipped” The M5 will arrive in 2027.") == [
        "Asked about it, Cook replied “Shipped”", "The M5 will arrive in 2027."]
    assert split("Nadella said “Copilot is now available” Analysts said “it will slip” Shares fell.") == [
        "Nadella said “Copilot is now available”", "Analysts said “it will slip”", "Shares fell."]


def test_splitting_is_linear_on_long_paragraphs_with_stray_quotes():
    sentence = "The model ran fast on every benchmark the lab could find this quarter. "
    for text in ("“" + sentence * 400, "\"" + sentence * 400 + "\" and more",
                 "He called it \"great\" and left. " + sentence * 400 + "She said \"no\" and left."):
        start = time.perf_counter()
        split(text)
        assert time.perf_counter() - start < 0.5
