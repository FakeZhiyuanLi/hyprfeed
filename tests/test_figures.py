"""Figure provenance: does a spoken number come from this story's notes?

Entailment checking was removed, so nothing stands between a plausible
sentence and the audio. TradingAgents hit the same risk from the other side —
"the market analyst is an LLM that can confabulate exact numbers" — and
answered it with a deterministic ground-truth snapshot rather than a second
model. `report.json` already IS that snapshot here; this is the check that
uses it.

MOST OF THESE TESTS ARE ABOUT NOT FIRING. A deterministic veto earns its
authority by being right every time, and a briefing says numbers the way a
person says them out loud — spelled out, rounded, approximated — so every one
of those has to pass or the check is worse than nothing.
"""

from checks import figures


SLOTS = {
    "lede": "Meta sold over 7 million AI glasses in 2025.",
    "so_what": "Production could reach 30 million a year by 2026.",
    "tension": "The recording light is easily covered.",
    "numbers": ["7 million AI glasses sold in 2025",
                "243 hours of production work without AI",
                "68% cut in launch hours",
                "3.18x faster inference"],
    "quote": {"text": "It is harder to avoid recordings.", "name": "A Researcher"},
    "scale_anchor": None,
}


# --- reading numbers out of speech ------------------------------------------

def test_a_number_spelled_out_is_read_as_its_value():
    """Narration says numbers the way a person says them, so the check has to
    hear them that way: "two hundred forty-three" IS 243."""
    assert figures.value_of("two hundred forty-three") == 243
    assert figures.value_of("seven million") == 7_000_000
    assert figures.value_of("sixty-eight") == 68


def test_a_decimal_said_aloud_is_read_as_a_decimal():
    assert figures.value_of("three point one eight") == 3.18
    assert figures.value_of("three point two") == 3.2


def test_digits_are_read_too():
    assert figures.value_of("243") == 243
    assert figures.value_of("3.18") == 3.18
    assert figures.value_of("1,072") == 1072


# --- what the notes license -------------------------------------------------

def test_a_scale_word_in_the_notes_licenses_both_forms():
    """"7 million" in the notes licenses BOTH "seven million" and a bare
    "seven": the writer may say either and the notes mean the same thing."""
    licensed = figures.licensed_values(SLOTS)
    assert 7_000_000 in licensed
    assert 7 in licensed


def test_every_slot_that_carries_a_number_is_read():
    licensed = figures.licensed_values(SLOTS)
    for expected in (243, 68, 3.18, 2025, 30_000_000):
        assert expected in licensed, expected


# --- the check itself: it must NOT fire on good writing ---------------------

def test_a_figure_taken_from_the_notes_passes():
    body = ("Meta sold seven million AI glasses last year. "
            "Production could reach thirty million a year.")
    assert figures.unsourced(body, SLOTS) == []


def test_a_rounded_figure_passes():
    """"over three times faster" from a 3.18x note is how a person says it.
    Rejecting the rounding would make the story undraftable."""
    assert figures.unsourced("It runs over three times faster.", SLOTS) == []


def test_an_approximated_figure_passes():
    assert figures.unsourced("Almost seventy percent of the hours went.", SLOTS) == []


def test_a_vague_quantifier_is_not_a_figure():
    """"more than half" is a paraphrase of 68%, not a claim of a number."""
    assert figures.unsourced("It cut more than half the hours.", SLOTS) == []
    assert figures.unsourced("A few researchers disagreed.", SLOTS) == []


def test_small_counting_words_are_not_figures():
    """"Two things stand out" counts the briefing, not the world."""
    assert figures.unsourced("Two things stand out here.", SLOTS) == []
    assert figures.unsourced("One of the researchers said so.", SLOTS) == []


def test_a_year_that_is_in_the_notes_passes():
    assert figures.unsourced("Back in 2025, they shipped it.", SLOTS) == []


# --- the check itself: it MUST fire on an invented number -------------------

def test_a_figure_that_is_in_no_slot_is_reported():
    """The failure this exists for: a number that sounds right and is not in
    the reporting. Nothing else in the pipeline would catch it."""
    problems = figures.unsourced("Meta sold nine million glasses.", SLOTS)
    assert len(problems) == 1, problems
    assert "nine million" in problems[0]["said"]
    assert problems[0]["value"] == 9_000_000


def test_a_digit_figure_that_is_in_no_slot_is_reported():
    problems = figures.unsourced("The cut was 91% of the hours.", SLOTS)
    assert len(problems) == 1, problems
    assert problems[0]["value"] == 91


def test_a_near_miss_on_a_real_figure_is_reported():
    """248 is not 243, and the difference is the whole claim."""
    problems = figures.unsourced("It took two hundred forty-eight hours.", SLOTS)
    assert len(problems) == 1, problems
    assert problems[0]["value"] == 248


def test_the_complaint_quotes_the_words_it_objects_to():
    problems = figures.unsourced("Meta sold nine million glasses.", SLOTS)
    assert problems[0]["said"], "the retry has to be told which words to fix"


# --- declining rather than guessing -----------------------------------------

def test_a_story_with_no_notes_figures_reports_nothing():
    """A story whose notes carry no number cannot source one — but reporting
    every figure in it would be a veto with no evidence behind it, so the
    check declines rather than guessing."""
    bare = {"lede": "They changed the policy.", "so_what": None,
            "tension": None, "numbers": [], "quote": None, "scale_anchor": None}
    assert figures.unsourced("They changed it for nine million people.", bare) == []


def test_the_check_is_pure():
    """No network, no model, no filesystem — the only kind of check that
    cannot be talked out of its verdict."""
    import inspect
    source = inspect.getsource(figures)
    for forbidden in ("import requests", "from providers", "llm.", "open("):
        assert forbidden not in source, forbidden


# --- what run55 taught it ----------------------------------------------------
# The first live run flagged two figures and both were sourced. Reporting and
# speech write the same number differently, and each difference is a false
# veto until the check learns it.

def test_an_abbreviated_scale_in_the_notes_licenses_the_spoken_form():
    """The notes said "32k token context length"; the script said
    "32,000-token". Same figure, and the check refused it."""
    slots = {"lede": "They healed the model.", "so_what": None, "tension": None,
             "numbers": ["32k token context length for healing corpus"],
             "quote": None, "scale_anchor": None}
    assert figures.unsourced("They used a 32,000-token healing corpus.", slots) == []


def test_a_range_shares_its_scale_word():
    """The notes said "10,000-20,000 followers"; the script said "ten to
    twenty thousand". The scale word sits once, at the end, and belongs to
    both bounds — read literally the lower bound is ten."""
    slots = {"lede": "Channels amplified it.", "so_what": None, "tension": None,
             "numbers": ["Telegram channels: 10,000-20,000 followers each"],
             "quote": None, "scale_anchor": None}
    body = "They pushed it through channels pulling ten to twenty thousand followers each."
    assert figures.unsourced(body, slots) == []


def test_expanding_a_range_leaves_ordinary_prose_alone():
    assert figures._expand_ranges("he went to the shop") == "he went to the shop"
    assert "thousand to" in figures._expand_ranges("ten to twenty thousand people")


def test_an_invented_figure_still_fires_after_all_that_forgiveness():
    """Every rule above widens what passes. The check is worthless if the
    widening swallows the failure it exists for."""
    slots = {"lede": "Meta sold 7 million glasses.", "so_what": None,
             "tension": None, "numbers": ["7 million sold", "32k context"],
             "quote": None, "scale_anchor": None}
    assert figures.unsourced("Meta sold nine million glasses.", slots)
