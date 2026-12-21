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
    # A think tank thinks nothing.
    assert credit.credit_bound("A campaign posed as an Israeli think tank.") == []


# ------------------------------------------------- review of the first cut

ASANA = spans_of(
    "The experience changed which long-running software projects the company believes are "
    "practical to take on.",
    "With this migration complete, Asana can test agents on other migrations.", byline="OpenAI")


def test_a_nominal_subject_the_fact_resolves_does_not_fire():
    """Six stored rescues of one true line lost to the first cut: the span
    says the company believes, the fact text says which company."""
    f9 = fact("f9", "The experience changed which long-running software projects Asana believes "
                    "are practical to take on.", [1], attribution="OpenAI")
    assert credit.credit_swap("OpenAI says the experience changed which long-running software "
                              "projects Asana believes are practical to take on.", [f9], ASANA) == []
    # A different verb is not resolved: Asana did not SAY it, OpenAI wrote it.
    assert credit.credit_swap("Asana says the experience changed which long-running software "
                              "projects it believes are practical to take on.", [f9], ASANA)


@pytest.mark.parametrize("text, spans, facts", [
    # A company credited with guidance its executive gives for it.
    ("Nvidia expects revenue of about $65 billion next quarter.",
     spans_of("Jensen Huang said the company expects revenue of about $65 billion next quarter."),
     [fact("f1", "Nvidia expects revenue of about $65 billion.", [1], attribution="Nvidia")]),
    ("Jefferies expects Apple to ship 80 million phones.",
     spans_of("Jefferies analyst Edison Lee expects Apple to ship 80 million phones."),
     [fact("f1", "Apple will ship 80 million phones.", [1], attribution="Jefferies")]),
    ("Goldman Sachs expects the Fed to cut rates twice.",
     spans_of("Economists at Goldman Sachs led by Jan Hatzius expect the Fed to cut rates twice."),
     [fact("f1", "The Fed will cut rates twice.", [1], attribution="Goldman Sachs")]),
    # A first name and a surname of one full name the source writes.
    ("Daney estimates that manual analysis took 40% of his time.",
     spans_of("Will Daney leads sales analytics.", "Will estimates that manual analysis took 40% "
                                                   "of his time."),
     [fact("f1", "Manual analysis took 40% of his time.", [2], attribution="Will Daney")]),
    # A win, not a claim.
    ("Christian Perez claimed a shock 3-1 victory over Sebastian Bialecki.",
     spans_of("The session saw Christian Perez claim a shock 3-1 victory over Sebastian Bialecki."),
     [fact("f1", "Christian Perez won 3-1.", [1])]),
    # A speaker introduced by a verb outside the shared list, one span away.
    ("Kimmel said the G20 was a very Trumpy affair.",
     spans_of("Kimmel quipped.", "\u201cThis G20 was a very Trumpy affair.\u201d"),
     [fact("f1", "Kimmel said the G20 was a very Trumpy affair.", [2], speaker="Kimmel")]),
    # A surname in the cited span for the full name the fact credits.
    ("James Maynard warned that the challenge is the AI of four years from now.",
     spans_of("You have a quote from Maynard here saying \u201cthe challenge is the AI of four "
              "years from now.\u201d"),
     [fact("f1", "The challenge is the AI of four years from now.", [1], speaker="James Maynard")]),
    # The same body under another name.
    ("The Pentagon says the strike killed 12 fighters.",
     spans_of("A Defense Department spokesperson said the strike killed 12 fighters."),
     [fact("f1", "The strike killed 12 fighters.", [1], attribution="Defense Department")]),
    ("The European Commission says the fine is 500 million euros.",
     spans_of("The fine is 500 million euros, EU competition chief Teresa Ribera said."),
     [fact("f1", "The fine is 500 million euros.", [1], attribution="European Commission")]),
    # "according to the P".
    ("The Financial Times reported that the team was disbanded.",
     spans_of("According to the Financial Times , the team was disbanded."),
     [fact("f1", "The Financial Times reported the team was disbanded.", [1])]),
    # A first-person span the fact text credits.
    ("Gorman says he worked on more than 50 projects.",
     spans_of("I got to be part of more than 50 projects."),
     [fact("f1", "Gorman says he worked on more than 50 projects.", [1])]),
])
def test_true_credits_from_the_review_do_not_fire(text, spans, facts):
    assert credit.credit_swap(text, facts, spans) == []


def test_us_the_country_is_not_first_person_speech():
    """The extractor credited the outlet's own voice to Google; "US" in the
    cited span made it read as reported speech."""
    spans = spans_of("Google unveiled the model on Tuesday.",
                     "Data centers in the US will use 9% of the power by 2030.", byline="Ars Technica")
    f1 = fact("f1", "Data centers will use 9% of the power.", [2], attribution="Google")
    assert credit.credit_swap("Google says data centers will use 9% of the power by 2030.", [f1], spans)
    assert credit._first_person("We will ship it.") and credit._first_person("I think so.")
    assert not credit._first_person("World War I ended.") and not credit._first_person("The US grew.")


def test_a_quote_that_names_its_own_speaker_borrows_no_neighbour():
    spans = spans_of("Jensen Huang said Rubin ships next year.",
                     "\u201cDemand is insane,\u201d said Colette Kress, the CFO.")
    f1 = fact("f1", "Demand is insane.", [2], speaker="Colette Kress")
    assert credit.credit_swap("Jensen Huang says demand is insane.", [f1], spans)
    assert credit.credit_swap("Colette Kress says demand is insane.", [f1], spans) == []


def test_saying_what_the_reporter_gives_as_anothers_view_fires():
    why = credit.credit_swap("Mark Rubinstein says the market for stabilized data centers could "
                             "grow to $1 trillion.", [RUBINSTEIN_FACT], RUBINSTEIN)
    assert why and "Blackstone" in why[0]
