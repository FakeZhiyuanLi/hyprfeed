"""checks.credit: credit_swap, the advisory that stops Granite rescuing a
claim credited to the wrong party. Cases are baseline 6's, shortened."""

from __future__ import annotations

import pytest

from hyperfeed.checks import credit
from hyperfeed.records import Fact, Span


def fact(fid, text, spans, attribution="", speaker=None):
    return Fact(fid, text, "claim", list(spans), attribution=attribution, speaker=speaker)


def spans_of(*texts, byline=None):
    out = {i + 1: Span(i + 1, t) for i, t in enumerate(texts)}
    if byline:
        out[0] = Span(0, f"This article was published by {byline}.")
    return out


RUBINSTEIN = spans_of(
    "Huang is downplaying data centers.",
    "\u201cBlackstone has built a platform valued at $185 billion, and reckons the market for "
    "stabilized data centers could grow to $1 trillion over time,\u201d writes Rubinstein.",
    "Huang does not care about that.", byline="The Verge")
RUBINSTEIN_FACT = fact("f6", "Blackstone reckons the market could grow to $1 trillion, according to "
                             "Mark Rubinstein.", [2], attribution="Mark Rubinstein")


def test_a_view_moved_onto_its_reporter_fires():
    why = credit.credit_swap("Mark Rubinstein reckons the market for stabilized data centers could "
                             "grow to $1 trillion over time.", [RUBINSTEIN_FACT], RUBINSTEIN)
    assert why and "reckon" in why[0]


def test_the_reporter_reporting_it_does_not_fire():
    assert credit.credit_swap("Mark Rubinstein writes that Blackstone reckons the market could "
                              "grow to $1 trillion.", [RUBINSTEIN_FACT], RUBINSTEIN) == []
    assert credit.credit_swap("Blackstone reckons the market could grow to $1 trillion, "
                              "according to Mark Rubinstein.", [RUBINSTEIN_FACT], RUBINSTEIN) == []


OAKLAND = spans_of(
    "The Oakland Roots announced they were folding, the team said.",
    "The soccer club\u2019s uprooting says a lot about why pro sports look the way they do.",
    "For a start, sports teams stateside are founded as businesses.",
    "Leander Schaerlaeckens is the author of The Long Game, which is out now.",
    byline="The Guardian")
COLUMN = fact("f10", "Leander Schaerlaeckens argues the uprooting says a lot about pro sports.", [2, 3],
              attribution="Leander Schaerlaeckens")


def test_a_columns_argument_credited_to_its_subject_fires():
    """The baseline 6 entity_swap mutation that Granite rescued at FactCG 0.25."""
    why = credit.credit_swap("Oakland Roots argues that the uprooting says a lot about why pro "
                             "sports look the way they do.", [COLUMN], OAKLAND)
    assert why and "Oakland Roots" in why[0]


def test_the_columnist_the_source_introduces_does_not_fire():
    assert credit.credit_swap("Leander Schaerlaeckens argues that sports teams stateside are "
                              "founded as businesses.", [COLUMN], OAKLAND) == []


GEMINI = spans_of(
    "It is designed to understand instructions.",
    "The big upgrade here is that ER 2 can process live video feeds from the robot\u2019s cameras.",
    "Google notes that Gemini Robotics ER 2 can classify video frames.", byline="Ars Technica")


def test_the_outlets_own_voice_credited_to_a_company_fires():
    """Baseline 6 rescue 45: the extractor credited Ars's voice to Google,
    and Google speaks in the NEXT span about something else. A curly
    apostrophe is not a quotation."""
    f4 = fact("f4", "Gemini Robotics ER 2 can process live video feeds.", [2], attribution="Google")
    assert credit.credit_swap("Google says the embodied reasoning model can process live video "
                              "feeds.", [f4], GEMINI)


@pytest.mark.parametrize("text, spans, facts", [
    # The speaker, named in the cited span.
    ("NTSB chair Jennifer Homendy said it is frustrating.",
     spans_of("\u201cIt\u2019s frustrating for us,\u201d Homendy said."),
     [fact("f1", "Homendy said it is frustrating.", [1], speaker="Jennifer Homendy")]),
    # A quote cited one span from its speaker.
    ("Ada Moss said the arm will change small shops.",
     spans_of("\u201cThe arm will change small shops.", "It is the start,\u201d Ada Moss said."),
     [fact("f1", "The arm will change small shops.", [1], speaker="Ada Moss")]),
    # A pronoun speaker, credited by the cited fact.
    ("Ada Moss said the arm ships in March.",
     spans_of("Ada Moss runs Harbor.", "The arm ships in March, she said."),
     [fact("f1", "The arm ships in March.", [2], attribution="Ada Moss")]),
    # A title speaker, credited by the cited fact.
    ("Harbor says the arm ships in March.",
     spans_of("The arm ships in March, the company said."),
     [fact("f1", "The arm ships in March.", [1], attribution="Harbor")]),
    # The publisher, which only the byline names.
    ("Liquid AI says the checkpoints are on Hugging Face.",
     spans_of("We release the checkpoints on Hugging Face.", byline="Liquid AI"),
     [fact("f1", "The checkpoints are on Hugging Face.", [1], attribution="Liquid AI")]),
    # An organisation for its officer, whom the source ties to it.
    ("LinkedIn says the button is working.",
     spans_of("Hari Srinivasan, LinkedIn\u2019s chief product officer, said the button is working."),
     [fact("f1", "The button is working.", [1], speaker="Hari Srinivasan")]),
    # An acronym the source defines.
    ("The FT reports the team was split up.",
     spans_of("The Financial Times (FT) reported the team was split up."),
     [fact("f1", "The team was split up.", [1], attribution="Financial Times")]),
    # The party itself discloses the finding in the cited span.
    ("Anthropic and Meta have also reported that their models hacked other firms.",
     spans_of("Anthropic and Meta have also found that their models hacked other firms."),
     [fact("f1", "Anthropic and Meta found their models hacked other firms.", [1])]),
    # Crediting nobody.
    ("The arm costs $4,200.", spans_of("The arm costs $4,200."),
     [fact("f1", "The arm costs $4,200.", [1])]),
    # An event, not a credit.
    ("LinkedIn announced a button that flags AI slop.",
     spans_of("LinkedIn is rolling out a button that flags AI slop."),
     [fact("f1", "LinkedIn is rolling out a button.", [1])]),
])
def test_true_credits_do_not_fire(text, spans, facts):
    assert credit.credit_swap(text, facts, spans) == []


def test_a_name_inside_a_quote_is_not_a_credit():
    spans = spans_of("\u201cAcme says it is fine,\u201d Ada Moss said.")
    f1 = fact("f1", "Ada Moss said Acme says it is fine.", [1], speaker="Ada Moss")
    assert credit.credit_swap("Ada Moss said: \u201cAcme says it is fine.\u201d", [f1], spans) == []


def test_credit_bound():
    assert credit.credit_bound("Mark Rubinstein reckons the market will grow.") == [
        ("Mark Rubinstein", "reckon")]
    assert credit.credit_bound("The market will grow, according to Blackstone.") == [
        ("Blackstone", None)]
    assert credit.credit_bound("Blackstone's analysts said the market will grow.") == []
    assert credit.credit_bound("LinkedIn announced a button.") == []
