"""hyperfeed.checks.status: status cues, tense, and contradictions."""

from __future__ import annotations

import pytest

from hyperfeed.checks.status import STATUS_LEXICON, is_future, status_conflict, status_of
from hyperfeed.records import STATUS_WORDS


def test_lexicon_covers_every_status_word():
    assert set(STATUS_LEXICON) == set(STATUS_WORDS)
    for word in STATUS_WORDS:
        if word != "n/a":
            assert STATUS_LEXICON[word], word


@pytest.mark.parametrize("text, expected", [
    ("Apple announced the M5 on Tuesday.", {"announced"}),
    ("Google unveiled Gemini 3.", {"announced"}),
    ("The model is now available to everyone.", {"available"}),
    ("OpenAI released GPT-5.6 today.", {"available"}),
    ("The feature rolls out to Pro users.", {"available"}),
    ("Nvidia shipped the B200 in March.", {"shipped"}),
    ("The chip is in full production.", {"shipped"}),
    ("The EU proposed rules for AI labs.", {"proposed"}),
    ("A draft of the rules circulated.", {"proposed"}),
    ("The bill would require audits.", {"proposed"}),
    ("According to Reuters, the deal closed.", {"reported"}),
    ("Apple is reportedly building a foldable.", {"rumored"}),
    ("Leaked renders show a thinner phone.", {"rumored"}),
    ("The rain fell.", set()),
])
def test_status_of(text, expected):
    assert status_of(text) == expected


@pytest.mark.parametrize("text, absent", [
    ("It will be available next month.", "available"),
    ("It is not yet available in Europe.", "available"),
    ("The company hasn't shipped it.", "shipped"),
    ("Grok leaked user data through prompt injection.", "rumored"),
    ("A data leak exposed emails.", "rumored"),
    ("Bill Gates spoke about the bill of materials.", "proposed"),
    ("Read the press release and the release notes.", "available"),
    ("The company now employs 5,000 people.", "available"),
    ("Its partnerships grew.", "shipped"),
])
def test_status_look_alikes(text, absent):
    assert absent not in status_of(text)


def test_future_availability_reads_as_announced():
    assert status_of("It will be available next month.") == {"announced"}
    assert status_of("Apple ships it next month.") == {"announced"}


@pytest.mark.parametrize("text, expected", [
    # A first-person launch post: baseline 3's "Today, we release QAD Q4_0
    # GGUFs." read as no status at all.
    ("Today, we release QAD Q4_0 GGUFs.", {"available"}),
    ("We're launching it in Europe.", {"available"}),
    ("We are open-sourcing the weights.", {"available"}),
    # A future time BEFORE the verb is still a schedule...
    ("Next month, we release the beta.", {"announced"}),
    ("Later this year we release the 2B model.", {"announced"}),
    ("We will release the weights next month.", {"announced"}),
    # ...but "soon after" is the past.
    ("Soon after it launched, sales took off.", {"available"}),
    # "release" without "we" is still the noun.
    ("The release adds a redesigned Control Center.", set()),
    ("We won't release it.", set()),
])
def test_first_person_release_and_a_time_before_the_verb(text, expected):
    assert status_of(text) == expected


def test_is_future():
    assert is_future("macOS 26.2 is arriving in December.")
    assert is_future("Apple will ship it.")
    assert is_future("It's coming later this year.")
    assert not is_future("Apple shipped macOS 26.2 last December.")
    assert not is_future("The model is available now.")


# ------------------------------------------------------------------ conflicts

SHIPPED = ["Apple shipped macOS 26.2 last December."]


def test_v1_arriving_in_december_is_caught():
    problem = status_conflict("announced", SHIPPED,
                              claimed_text="macOS 26.2 is arriving in December.")
    assert problem and "already out" in problem
    assert status_conflict("", SHIPPED, claimed_text="macOS 26.2 is arriving in December.")


def test_past_tense_claim_about_a_shipped_thing_passes():
    assert status_conflict("shipped", SHIPPED, claimed_text="Apple shipped macOS 26.2.") is None
    assert status_conflict("available", SHIPPED,
                           claimed_text="macOS 26.2 has been out since December.") is None


def test_future_claim_passes_when_the_source_also_talks_about_the_future():
    src = ["The chip shipped last year; a successor will arrive in 2027."]
    assert status_conflict("announced", src,
                           claimed_text="A successor will arrive in 2027.") is None


def test_available_claim_against_a_future_source():
    src = ["The model will be available next month."]
    assert status_conflict("available", src, claimed_text="The model is available now.")
    assert status_conflict("announced", src,
                           claimed_text="The model will be available next month.") is None


def test_available_claim_against_a_mere_announcement_is_not_refuted():
    """An announcement that says nothing about timing does not contradict
    availability; refusing it would veto true sentences."""
    src = ["Apple announced the M5 on Tuesday."]
    assert status_conflict("available", src, claimed_text="The M5 is available.") is None


def test_proposed_rule_reported_as_in_force():
    src = ["The EU proposed rules that would require audits."]
    assert status_conflict("available", src, claimed_text="The rules are now in force and live.") \
        or status_conflict("shipped", src, claimed_text="The EU rules are in use.")


def test_rumor_laundered_into_fact_is_caught():
    src = ["Apple reportedly plans to launch a foldable iPhone next year."]
    assert status_conflict("announced", src,
                           claimed_text="Apple plans to launch a foldable iPhone.")
    assert status_conflict("rumored", src,
                           claimed_text="Apple reportedly plans a foldable iPhone.") is None
    assert status_conflict("reported", src,
                           claimed_text="Reports say Apple plans a foldable.") is None


def test_a_rumor_the_company_then_confirmed_is_not_a_rumor():
    src = ["After months of leaks, Apple announced the foldable on Tuesday."]
    assert status_conflict("announced", src,
                           claimed_text="Apple announced a foldable.") is None


def test_no_status_anywhere_is_no_conflict():
    assert status_conflict("n/a", ["Revenue rose 5%."], claimed_text="Revenue rose 5%.") is None
    assert status_conflict("", [], claimed_text="It will ship.") is None


def test_unknown_status_is_a_problem():
    assert status_conflict("launched", SHIPPED)
