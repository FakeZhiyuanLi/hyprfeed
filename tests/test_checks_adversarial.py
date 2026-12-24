"""Adversarial review of hyperfeed.checks: each test is a defect that was
reproduced against the first build, or a look-alike its fix must not catch.

Correctness checks fail CLOSED, so most of these are holes where a wrong
claim passed: an invented unit, an elision that drops "not", a quote handed
to the wrong speaker, a name borrowed from elsewhere in the article.
"""

from __future__ import annotations

import pytest

from hyperfeed.checks import names, numbers, prose, quotes, status
from hyperfeed.checks.facts import check_fact
from hyperfeed.checks.sentences import check_sentence
from hyperfeed.records import Fact, Figure, Sentence, Span


# ------------------------------------------------------------------ numbers

@pytest.mark.parametrize("claim, source", [
    ("$5 billion", "5 billion users"),     # an invented currency
    ("38%", "38 labs"),                    # an invented percentage
    ("3x", "3 labs"),                      # an invented multiple
    ("5 percentage points", "5 labs"),
])
def test_a_claim_may_not_add_a_meaning_changing_unit(claim, source):
    assert not numbers.licensed_by(claim, source)


@pytest.mark.parametrize("claim, source", [
    ("5 billion", "$5 billion"),           # dropping a unit is less specific, not wrong
    ("32,000 tokens", "a 32k context"),    # count-like units stay permissive
    ("$5B", "$5 billion"),
    ("38 percent", "38.0%"),
])
def test_unit_look_alikes_still_license(claim, source):
    assert numbers.licensed_by(claim, source)


def test_same_figure_stays_symmetric_for_a_dropped_unit():
    assert numbers.same_figure("$5B", "5 billion")


@pytest.mark.parametrize("text", [
    "That is roughly nine midrange GPUs.",
    "It needs about three racks.",
    "Nearly five teams signed up.",
])
def test_an_approximate_small_count_is_a_figure(text):
    """v1's "roughly ten midrange GPUs" was caught only because ten is the
    counting ceiling; "roughly nine" slipped through as a counting word."""
    assert [n.value for n in numbers.figures_in(text)]


@pytest.mark.parametrize("text", [
    "Two things stand out.",
    "One of the researchers left.",
    "Three companies signed.",
])
def test_plain_counting_words_stay_counts(text):
    assert numbers.figures_in(text) == []


@pytest.mark.parametrize("text, value, unit", [
    ("a two-hour battery", 2, "hour"),
    ("a twenty-four-hour outage", 24, "hour"),
    ("a five-year deal", 5, "year"),
])
def test_spelled_hyphenated_unit_compounds_are_read(text, value, unit):
    assert [(n.value, n.unit) for n in numbers.figures_in(text)] == [(value, unit)]


def test_a_hyphenated_unit_compound_licenses_the_spaced_form():
    assert any(numbers.licensed_by(c, s) for c in numbers.figures_in("two hours")
               for s in numbers.figures_in("a two-hour battery"))


def test_a_three_year_old_is_not_a_duration():
    assert numbers.figures_in("a three-year-old model") == []


# ------------------------------------------------------------------ quotes

def test_an_elision_may_not_drop_a_negation():
    spans = [Span(1, "“We will not ship it this year,” said Tim Cook.")]
    assert quotes.quote_in("We will ... ship it this year", spans) is None
    assert quotes.quote_in("We will [...] ship it this year", spans) is None
    assert quotes.quote_in("We are ... guilty", [Span(1, "We are not, and never were, guilty.")]) is None


def test_an_elision_that_drops_no_negation_still_matches():
    spans = [Span(1, "“We will, after a long delay, ship it this year,” said Tim Cook.")]
    assert quotes.quote_in("We will ... ship it this year", spans) == 1


def test_an_elision_finds_a_later_occurrence_without_negation():
    text = "We will not ship it. Later: we will, at last, ship it."
    assert quotes.quote_in_text("we will ... ship it", text)


def test_single_quotation_marks_match_double():
    spans = [Span(1, "He called it “a mess” on Tuesday.")]
    assert quotes.quote_in("He called it 'a mess'", spans) == 1
    assert quotes.quote_in("He called it ‘a mess’", spans) == 1


def test_apostrophes_survive_canonical():
    assert quotes.quote_in("it's the students' work", [Span(1, "“It’s the students’ work.”")]) == 1
    assert quotes.quote_in("its the students work", [Span(1, "“It’s the students’ work.”")]) is None


# ------------------------------------------------------------------ status

@pytest.mark.parametrize("claim", [
    "macOS 26.2 launches in December.",
    "macOS 26.2 ships in December.",
    "Apple releases macOS 26.2 this December.",
    "macOS 26.2 debuts in early December.",
])
def test_a_scheduled_present_tense_is_future(claim):
    """v1's "arriving in December" with a different verb: the present tense
    plus a coming month says it has not happened yet."""
    assert status.is_future(claim)
    assert status.status_conflict("", ["Apple shipped macOS 26.2 last December."],
                                  claimed_text=claim)


@pytest.mark.parametrize("claim", [
    "Apple launched macOS 26.2 in December.",
    "macOS 26.2 shipped last December.",
    "Apple ships updates every month.",
])
def test_past_or_habitual_release_is_not_future(claim):
    assert status.status_conflict("", ["Apple shipped macOS 26.2 last December."],
                                  claimed_text=claim) is None


# ------------------------------------------------------------------ prose

@pytest.mark.parametrize("text", [
    "I think this matters.",
    "Frankly, I suspect the price will fall.",
    "I'm watching this closely.",
    "My take: it is a big deal.",
    "Give me a moment on this one.",
])
def test_first_person_singular_narrator_is_blocking(text):
    assert ("first_person_singular", True) in {(d.check, d.blocking)
                                               for d in prose.sentence_problems(text)}


@pytest.mark.parametrize("text", [
    "World War I reshaped the map.",
    "The Phase I trial was small.",
    "The chip doubles I/O bandwidth.",
    'Huang said "I think it ships in March."',
    "Apple's Me Too campaign ran in May.",
])
def test_first_person_singular_look_alikes(text):
    assert "first_person_singular" not in {d.check for d in prose.sentence_problems(text)}


@pytest.mark.parametrize("text", [
    "According to the article, it shipped.",
    "The article says it shipped.",
    "Per the source, prices rose.",
    "The source text does not say when.",
])
def test_references_to_the_input_are_blocking(text):
    assert ("the_notes", True) in {(d.check, d.blocking) for d in prose.sentence_problems(text)}


@pytest.mark.parametrize("text", [
    "According to the report, prices rose.",
    "According to Reuters, it shipped.",
    "An article in the Times says it shipped.",
    "The open-source model ships today.",
])
def test_reference_look_alikes(text):
    assert "the_notes" not in {d.check for d in prose.sentence_problems(text)}


@pytest.mark.parametrize("text", [
    "That's it for this morning's briefing.",
    "That's all for today's episode.",
    "Stay curious.",
    "Stay informed, and see you tomorrow.",
])
def test_more_signoffs(text):
    assert prose.is_signoff(text)


@pytest.mark.parametrize("text", [
    "Stay away from the beta build.",
    "That's it for the old pricing model.",
])
def test_signoff_look_alikes(text):
    assert not prose.is_signoff(text)


# ------------------------------------------------------------------ facts

SPANS = {s.id: s for s in [
    Span(1, "Microsoft unveiled a new security team on Monday."),
    Span(2, "Filler sentence one."),
    Span(3, "Filler sentence two."),
    Span(4, "Google said its Gemini model was trained in 2025."),
    Span(5, "Google's Gemini model scored 90 percent on the test."),
    Span(6, "“We are not done,” said Sundar Pichai, Google's chief executive."),
    Span(7, "Sam Bankman-Fried was not involved."),
]}


@pytest.mark.parametrize("speaker", ["Sam Altman", "Microsoft chief executive", "Satya Nadella"])
def test_a_quote_speaker_must_be_the_one_named(speaker):
    """A shared first name ("Sam" in a neighbouring span) or a shared title
    ("chief executive") is not the speaker."""
    f = check_fact(Fact("q", "Someone said they are not done.", "quote", [6],
                        quote="We are not done", speaker=speaker), dict(SPANS))
    assert not f.checks["quote"]["ok"], f.checks["quote"]


@pytest.mark.parametrize("speaker", ["Sundar Pichai", "Pichai",
                                     "Sundar Pichai, Google's chief executive",
                                     "Google CEO Sundar Pichai"])
def test_the_real_speaker_passes(speaker):
    f = check_fact(Fact("q", "Pichai said they are not done.", "quote", [6],
                        quote="We are not done", speaker=speaker), dict(SPANS))
    assert f.checks["quote"]["ok"], f.checks["quote"]


def test_a_pronoun_is_not_a_speaker():
    spans = {1: Span(1, "“We are not done,” he said.")}
    f = check_fact(Fact("q", "He said they are not done.", "quote", [1],
                        quote="We are not done", speaker="he"), spans)
    assert not f.checks["quote"]["ok"]


def test_a_year_listed_as_a_figure_is_found():
    f = check_fact(Fact("f", "Google trained Gemini in 2025.", "event", [4],
                        figures=[Figure("2025")]), dict(SPANS))
    assert f.checks["figures"]["ok"], f.checks["figures"]
    f = check_fact(Fact("f", "Google trained Gemini in 2024.", "event", [4],
                        figures=[Figure("2024")]), dict(SPANS))
    assert not f.checks["figures"]["ok"]


# ------------------------------------------------------------------ sentences

def _facts():
    raw = [Fact("f5", "Google's Gemini model scored 90% on the test.", "figure", [5],
                names=["Google", "Gemini"], figures=[Figure("90%", "%", "Gemini")]),
           Fact("fq", "Sundar Pichai said Google is not done.", "quote", [6],
                quote="We are not done", speaker="Sundar Pichai"),
           Fact("fm", "Google's chief said Microsoft is not a factor.", "claim", [5],
                names=["Microsoft"])]
    return {f.id: check_fact(f, dict(SPANS)) for f in raw}


FACTS = _facts()


def found(text, fact_ids, facts=None, type_="fact"):
    return {(d.check, d.blocking) for d in
            check_sentence(Sentence(0, text, type_, list(fact_ids)), facts or FACTS, SPANS)}


def test_a_name_borrowed_from_elsewhere_in_the_article_is_blocking():
    """The figure is Google's; Microsoft is named five spans away. No near
    miss and no binding sees it: only the citation does."""
    d = found("Microsoft's Gemini model scored 90% on the test.", ["f5"])
    assert ("name_from_elsewhere", True) in d


def test_a_name_a_cited_fact_carries_stays_advisory():
    """An extractor resolves "the company" from an earlier paragraph; the
    fact check already recorded that (names_unsourced)."""
    d = found("Microsoft is not a factor, Google's chief said of the 90% score.", ["fm", "f5"])
    assert ("name_from_elsewhere", False) in d
    assert ("name_from_elsewhere", True) not in d


def test_an_unchecked_fact_is_not_trusted():
    raw = Fact("fx", "Google's Gemini model scored 90% on the test.", "figure", [5])
    d = found("Google's Gemini model scored 90% on the test.", ["fx"], facts={"fx": raw})
    assert ("unchecked_fact", True) in d


def test_a_year_absent_from_the_whole_source_is_blocking():
    assert ("year_unsourced", True) in found("Google's Gemini model scored 90% in 2019.", ["f5"])


def test_a_year_elsewhere_in_the_source_is_advisory():
    d = found("Google's Gemini model, trained in 2025, scored 90% on the test.", ["f5"])
    assert ("year_unsourced", True) not in d


def test_an_approximate_invented_count_is_blocking():
    assert ("figure_unsourced", True) in found(
        "Google's Gemini model scored 90% across roughly nine tests.", ["f5"])


def test_a_quote_given_to_another_named_speaker_is_blocking():
    d = found("Sam Bankman-Fried said: “We are not done.”", ["fq"])
    assert ("quote_speaker", True) in d


def test_a_quote_with_its_speaker_or_a_pronoun_passes():
    assert ("quote_speaker", True) not in found("Pichai said: “We are not done.”", ["fq"])
    assert ("quote_speaker", True) not in found("He said: “We are not done.”", ["fq"])


def test_words_changed_inside_straight_single_marks_are_blocking():
    """Baseline 10: Kimmel's "these companies are begging" aired as 'OpenAI is
    begging'; the check read double and curly marks only."""
    assert ("quote_unsourced", True) in found("Pichai said, 'We are nearly done with this.'", ["fq"])
    assert ("quote_unsourced", True) not in found("Pichai said, 'We are not done.'", ["fq"])


def test_a_name_that_is_no_speaker_beside_a_pronoun_is_no_wrong_speaker():
    """"He said the G20 was 'a very Trumpy affair ...'" was read as crediting G20."""
    assert ("quote_speaker", True) not in found("He told Google, 'We are not done.'", ["fq"])
    assert ("quote_speaker", True) in found("Sam Bankman-Fried said, 'We are not done.'", ["fq"])


def test_an_apostrophe_opens_no_quotation():
    from hyperfeed.checks.sentences import quoted_in
    for text in ("The workers' pay and the bosses' pay both rose last year.",
                 "It ran from the '90s until the workers' strike.",
                 "They held out 'til the last of the miners' leaders left.",
                 "He called it a 'sovereignty index' and Smith's 'own small joke'."):
        assert quoted_in(text) == [], text
    assert quoted_in("He said, 'It's the workers who won't pay for it.' She left.") == \
        ["It's the workers who won't pay for it."]


def test_an_elided_negation_in_a_sentence_quote_is_blocking():
    d = found("Pichai said: “We are ... done.”", ["fq"])
    assert ("quote_unsourced", True) in d


def test_a_scheduled_present_is_ambiguous_and_fails_closed_both_ways():
    """"ships in March" is headline English for a coming release AND a
    historical present for a done one; a briefing must say which."""
    assert status.status_conflict("", ["Harbor will ship the arm in March."],
                                  claimed_text="Harbor ships the arm in March.")
    assert status.status_conflict("", ["Harbor will ship the arm in March."],
                                  claimed_text="Harbor will ship the arm in March.") is None


def test_a_fact_status_disambiguates_a_scheduled_present():
    assert status.status_conflict("announced", ["Harbor will ship the arm in March."],
                                  claimed_text="Harbor ships the arm in March.") is None
    assert status.status_conflict("shipped", ["Apple shipped macOS 26.2 in December."],
                                  claimed_text="Apple ships macOS 26.2 in December.") is None


@pytest.mark.parametrize("text", [
    "The me-too product flopped.",
    "My Little Pony sales rose.",
    "According to the source code, it leaks.",
    "Per the source of the leak, it ships.",
    "Mine workers struck in May.",
])
def test_narrator_and_input_reference_look_alikes(text):
    checks = {d.check for d in prose.sentence_problems(text)}
    assert not checks & {"first_person_singular", "the_notes"}, checks
