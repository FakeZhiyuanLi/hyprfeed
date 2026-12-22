"""hyperfeed.checks.numbers: reading figures, and when two are the same."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from hyperfeed.checks import numbers
from hyperfeed.checks.numbers import figures_in, licensed_by, numbers_in, same_figure, years_in


def vals(text):
    return [(n.value, n.unit) for n in figures_in(text)]


@pytest.mark.parametrize("text, expected", [
    ("5,000 labs applied", [(5000, "")]),
    ("a 32k context window", [(32000, "")]),
    ("a 32k token context", [(32000, "token")]),
    ("a 32,000-token healing corpus", [(32000, "token")]),
    ("It raised $5B.", [(5e9, "USD")]),
    ("It raised $5bn.", [(5e9, "USD")]),
    ("It raised $5 billion.", [(5e9, "USD")]),
    ("It raised five billion dollars.", [(5e9, "USD")]),
    ("It scored 38.3% on the public set.", [(38.3, "%")]),
    ("It scored 38.3 percent.", [(38.3, "%")]),
    ("almost seventy percent of the hours", [(70, "%")]),
    ("two hundred forty-three hours", [(243, "hour")]),
    ("three point one eight times faster", [(3.18, "x")]),
    ("3.18x faster", [(3.18, "x")]),
    ("an 8B model", [(8e9, "")]),
    ("costs $5.25 per token", [(5.25, "USD")]),
    ("seventy-seven units", [(77, "")]),
    ("a million users", [(1e6, "")]),
    ("1.68 seconds", [(1.68, "second")]),
    ("96GB of memory", [(96, "GB")]),
    ("€300 million", [(3e8, "EUR")]),
])
def test_figures_are_read_as_written_and_as_said(text, expected):
    assert vals(text) == expected


def test_a_comma_ends_a_spoken_number():
    assert vals("230 million, 350 million, 1.2 billion and 2.6 billion") == [
        (2.3e8, ""), (3.5e8, ""), (1.2e9, ""), (2.6e9, "")]


@pytest.mark.parametrize("text, expected", [
    ("ten to twenty thousand followers", [(10_000, ""), (20_000, "")]),
    ("$5-10 billion", [(5e9, "USD"), (10e9, "USD")]),
    ("10-20% faster", [(10, "%"), (20, "%")]),
    ("between 3 and 5 million devices", [(3e6, ""), (5e6, "")]),
    ("five to ten million people", [(5e6, ""), (10e6, "")]),
])
def test_a_range_shares_its_scale_and_unit(text, expected):
    assert vals(text) == expected


@pytest.mark.parametrize("text", [
    "Gemini Robotics 2 includes three models.",
    "Gemini Robotics 2 includes\nthree models.",      # wrapped source text
    "macOS 26.2 shipped.",
    "GPT-5.6 beat ARC-AGI-3.",
    "B200. torch.compile is fast.",
    "Windows 11 and iOS 26 updates.",
    "the H100 and the M5 Ultra",
    "5G phones and 3D chips on the 4o model",
    "the 1st and 22nd entries",
    "open 24/7 at 3:30 in v1.2.3",
    "Two things stand out.",                            # counting, not claiming
    "One of the researchers said so.",
    "It cut more than half the hours.",                 # vague
    "Dozens of labs and hundreds of thousands of users.",
])
def test_things_that_are_not_figures(text):
    assert figures_in(text) == []


def test_years_are_years_not_figures():
    assert vals("In 2026, sales doubled.") == []
    assert [y.value for y in years_in("In 2026, sales doubled.")] == [2026]
    assert [y.value for y in years_in("Back in twenty twenty-six.")] == [2026]
    assert [y.value for y in years_in("the 2025-26 season")] == [2025, 26]
    assert [y.value for y in years_in("On December 5, 2025 it shipped.")] == [2025]
    assert [n.kind for n in numbers_in("On December 5, 2025 it shipped.")] == ["date", "year"]


def test_a_year_shaped_number_with_a_unit_is_a_figure():
    assert vals("a 2048 token window") == [(2048, "token")]
    assert vals("It sold 2,026 units.") == [(2026, "")]


def test_twenty_five_is_not_a_year():
    assert vals("twenty five dollars") == [(25, "USD")]


def test_half_a_million_is_not_one_million():
    assert vals("half a million users") == []


def test_spans_point_at_the_text():
    text = "Revenue hit $5 billion in 2026."
    n = figures_in(text)[0]
    assert text[n.span[0]:n.span[1]] == "$5 billion"


def test_approximation_is_recorded():
    assert figures_in("roughly 5,000 people")[0].approx
    assert figures_in("about $5B")[0].approx
    assert not figures_in("5,000 people")[0].approx


# ------------------------------------------------------------------ same_figure

@pytest.mark.parametrize("a, b", [
    ("roughly 5,000", "4,980"),
    ("5,000", "5000"),
    ("5k", "5,000"),
    ("$5B", "$5 billion"),
    ("$5B", "five billion dollars"),
    ("almost seventy percent", "68%"),
    ("three times faster", "3.18x"),
    ("38%", "38.3%"),
    ("$5 billion", "$5.2 billion"),
    ("1.2 billion", "1,200 million"),
])
def test_same_figure(a, b):
    assert same_figure(a, b)
    assert same_figure(b, a)


@pytest.mark.parametrize("a, b", [
    ("248", "243"),                     # a stated number, not a rounding
    ("nine million", "seven million"),
    ("50%", "$50"),                     # different units
    ("$5B", "5 billion parameters"),
    ("5,000", "4,500"),                 # past the drift a rounding may take
    ("ten", "3"),
    ("38.4%", "38.3%"),
])
def test_not_the_same_figure(a, b):
    assert not same_figure(a, b)


def test_licensing_is_directional():
    """A source's round number never licenses a precise claim."""
    assert licensed_by("5,000", "4,980")
    assert not licensed_by("4,980", "5,000")
    assert licensed_by("seventy", "68")
    assert not licensed_by("sixty-eight", "70")


def test_approximation_buys_more_drift():
    assert not licensed_by("2x", "2.4x")          # 17% off, stated flat
    assert licensed_by("about 2x", "2.4x")
    assert not licensed_by("roughly 5,000", "4,400")  # still has to round there


def test_parse_takes_a_unit_hint():
    n = numbers.parse("5,000", "people")
    assert n.value == 5000 and n.unit == ""
    n = numbers.parse("38.3", "%")
    assert n.unit == "%"
    assert numbers.parse("no number here") is None


def test_v1_invented_figure_is_not_licensed_by_anything_nearby():
    source = "The update speeds up local inference by 30% on M5 Macs."
    said = figures_in("That is roughly ten midrange GPUs of speed.")
    assert said and not any(licensed_by(s, m) for s in said for m in numbers_in(source))


def test_the_module_is_pure():
    tree = ast.parse(Path(numbers.__file__).read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree)
                if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, ast.ImportFrom) and n.module}
    assert imported <= {"__future__", "re", "dataclasses", "decimal"}, imported


def test_joined_percentage_points_and_seconds():
    """The agentic-search writer said "47.3 points" and "255 seconds" for a
    source's "+47.3pp" and "255s", and both sentences were deleted because
    the source figures were never parsed."""
    assert [(n.value, n.unit) for n in figures_in("lifts accuracy by +47.3pp for MM 3.5")] == [(47.3, "pp")]
    assert [(n.value, n.unit) for n in figures_in("p90 drops 255s → 154s")] == [
        (255, "second"), (154, "second")]
    assert licensed_by("47.3 points", "+47.3pp")
    assert licensed_by("255 seconds", "p90 latency 255s")
    # Decades and identifiers are not seconds.
    for text in ("music of the 1990s", "in the 80s", "the B200s", "it's 5s's turn",
                 "the iPhone 5s sold out", "Apple iPhone 6s owners"):
        assert all(n.unit != "second" for n in figures_in(text)), text
    # A percentage-point claim still needs a source unit.
    assert not licensed_by("47.3pp", "47.3")
    # Review: a plural model number is not seconds, in either direction.
    for text in ("Air India will retire its 747s next year.", "the older Model 3s",
                 "the 2s and 3s", "binary 1s and 0s"):
        assert all(n.unit != "second" for n in figures_in(text)), text
    assert not licensed_by("747 planes", "Air India will retire its 747s next year.")
    # Review: an apostrophe after any OTHER unit still reads the figure.
    assert [(n.value, n.unit) for n in figures_in("the 16GB’s price")] == [(16, "GB")]
    assert [(n.value, n.unit) for n in figures_in("the 8GB's price")] == [(8, "GB")]
    assert [(n.value, n.unit) for n in figures_in("a ‘10x’ leap")] == [(10, "x")]


@pytest.mark.parametrize("text", [
    "Updated checkpoints cover LFM2.5-230M, LFM2.5-350M and LFM2.5-1.2B-Instruct.",
    "Llama-3.1-8B and Qwen3-235B are open weights.",
    "The H100-80GB card is sold out.",
])
def test_a_size_inside_a_model_name_is_not_a_figure(text):
    """Baseline 4 read "230M" in "LFM2.5-230M" as a figure and bound it to the
    wrong product, deleting two true bullets. A version or size in a name is
    part of the name."""
    assert figures_in(text) == [], [n.raw for n in figures_in(text)]


@pytest.mark.parametrize("text, expected", [
    ("Revenue rose 5-10% this year.", [5, 10]),
    ("Llama-3.1-8B scored 61% on the test.", [61]),
    ("A 2.5-3.5x speedup on GPUs.", [2.5, 3.5]),
])
def test_a_range_or_a_score_beside_a_model_name_is_still_a_figure(text, expected):
    assert [v for v, _ in vals(text)] == expected


@pytest.mark.parametrize("text", [
    "Intel said Panther Lake reached volume production in Q4-2025.",
    "Samsung began mass production of HBM4 in H1-2025.",
])
def test_a_year_after_a_period_label_is_still_a_year(text):
    """Review: "Q4-2025" read as a model name made 2025 a name part, and a
    true "in 2025" was deleted as year_unsourced."""
    assert [n.value for n in years_in(text)] == [2025]


@pytest.mark.parametrize("text, raw", [
    ("Google says gemma-3-27b runs on a single laptop GPU.", "27b"),
    ("The lab fine-tuned qwen3-235b on the new data.", "235b"),
])
def test_a_size_in_a_lowercase_id_stays_a_figure(text, raw):
    """Review: names_in cannot see a lowercase id, so a swapped size in it
    ("gemma-3-27b" for "gemma-3-12b") has only the figure check to stop it."""
    assert raw in [n.raw for n in figures_in(text)]


def test_a_lowercase_size_after_a_capitalised_head_stays_a_figure():
    """Second review: opening a sentence, "Qwen3-32b" is a weak name, so the
    name check would not stop a swapped size; the figure check must."""
    assert "32b" in [n.raw for n in figures_in("Qwen3-32b leads the chart.")]
    assert figures_in("Qwen3-235B leads the chart.") == []



def test_a_bare_number_before_a_singular_improvement_is_a_multiplier():
    """Liquid AI: 'up to 3.18 throughput improvement' licenses '3.18x'."""
    from hyperfeed.checks.numbers import figures_in, licensed_by
    [n] = figures_in("up to 3.18 throughput improvement on a GPU")
    assert (n.value, n.unit) == (3.18, "x")
    assert licensed_by("3.18x", n)
    assert [m.unit for m in figures_in("3 improvements shipped")] == [""]
    assert not licensed_by("38%", figures_in("38 labs applied")[0])


@pytest.mark.parametrize("text", [
    "The model delivered a 2.5 point improvement on MMLU.",
    "Gemini 3 shows a 12 point improvement on GPQA.",
    "Version 2 improvement notes were published.",
    "a 12 throughput improvement",
])
def test_points_and_versions_before_improvement_are_not_multipliers(text):
    from hyperfeed.checks.numbers import figures_in
    assert all(n.unit != "x" for n in figures_in(text)), figures_in(text)


# ------------------------------------------------------------ hedges and bounds
# Baseline 7 planted dropped hedges ("about 90,000" said as "90,000") and
# caught 3 of 24. licensed_by never read a source hedge, and "as much as 52%"
# was not even read as hedged: the old test compared "much as" with "as much".

@pytest.mark.parametrize("text, hedge, bound", [
    ("speedup varies by as much as 52%", "as much as", "upper"),
    ("as many as 30 million glasses", "as many as", "upper"),
    ("at least 5 years", "at least", "lower"),
    ("more than 5,000 labs", "more than", "lower"),
    ("upwards of 8,000 fans", "upwards of", "lower"),
    ("nearly 10%", "nearly", ""),          # near, not a bound: used loosely
    ("almost 1.7 million disruptions", "almost", ""),
    ("close to 2,000 members", "close to", ""),
    ("up to 40 percent faster", "up to", "upper"),
    ("about $12,000", "about", ""),
    ("~$6M", "~", ""),
    ("an estimated 90,000 workers", "an estimated", ""),
    ("roughly a three-fold improvement", "roughly", ""),
    ("16 hours or so", "or so", ""),
    ("5,000+ users", "+", "lower"),
    ("5,000 people or more", "or more", "lower"),
])
def test_hedges_are_read_with_their_direction(text, hedge, bound):
    n = numbers_in(text)[0]
    assert (n.approx, n.hedge, n.bound, n.loose) == (True, hedge, bound, False)


@pytest.mark.parametrize("text", [
    "twice as much as $5",        # a multiple, not a bound
    "5,000 people",
])
def test_no_hedge(text):
    assert not numbers_in(text)[-1].hedge


@pytest.mark.parametrize("text", [
    "rolled out over 3 days",      # a duration
    "the firm took over 2 rivals",  # a particle
    "they talked about 5 firms",    # a topic
    "the Mac Studio supports up to 512GB",  # a capacity
    "it can achieve up to 1.2TB per second",
    "set up to four agents",
    "Silicon Data projected 20% growth",  # a verb of report
])
def test_words_that_may_be_no_hedge_are_loose(text):
    n = numbers_in(text)[0]
    assert n.approx and n.loose and not n.bound


def test_a_hedge_covers_a_range_and_a_bracketed_conversion():
    assert [n.hedge for n in numbers_in("About 19% to 37% of enrollees")] == ["about", "about"]
    assert [n.hedge for n in numbers_in("roughly 25-40 people")] == ["roughly", "roughly"]
    assert [n.hedge for n in numbers_in("contracts worth around €790m (£660m)")] == ["around", "around"]
    # a hedge never crosses a sentence: "about" belongs to the 11 only
    assert [n.hedge for n in numbers_in("fallen by about 11 percent. In the 60 percent")] == ["about", ""]


@pytest.mark.parametrize("claim, source, ok", [
    ("more than 5,000", "4,500", False),   # rounding never crosses a bound
    ("over 50%", "45%", False),
    ("at least 50%", "45%", False),
    ("under 5,000", "5,100", False),
    ("nearly 2,000", "2,040", True),       # "nearly" and "close to" are no bound
    ("close to 2,000", "2,040", True),
    ("more than 5,000", "5,200", True),
    ("up to 50%", "48%", True),
    ("almost seventy percent", "68%", True),
    ("roughly 5,000", "4,980", True),
])
def test_rounding_respects_a_bound(claim, source, ok):
    assert licensed_by(claim, source) is ok


def _drop(claim, source):
    return numbers.hedge_dropped(figures_in(claim)[0], numbers_in(source))


@pytest.mark.parametrize("claim, source", [
    ("$5 million a year", "Navatek got around $5 million a year from this fund."),
    ("represents 90,000 healthcare workers", "which represents about 90,000 healthcare workers"),
    ("varies by 52%", "speedup varies by as much as 52%"),
    ("is 40 percent faster", "Apple claims it's up to 40 percent faster."),
    ("by 10%", "task completion rate by nearly 10%"),
    ("19 to 37 percent", "About 19% to 37% of enrollees"),
    ("worth £660m", "contracts worth around €790m (£660m)"),
    ("about 40 percent faster", "Apple claims it's up to 40 percent faster."),  # a ceiling made typical
    ("more than 10%", "by nearly 10%"),                                         # turned around
    ("up to 8,000 fans", "the Roots drew upwards of 8,000 fans"),
])
def test_a_dropped_or_turned_hedge_is_blocking(claim, source):
    why = _drop(claim, source)
    assert why and why[1], why


def test_a_dropped_floor_is_advisory():
    why = _drop("pass rate 15%", "improving criteria pass rate more than 15%")
    assert why and not why[1]


@pytest.mark.parametrize("claim, source", [
    ("$5 million", "around $5 million, and later a flat $5 million"),   # stated flat too
    ("about $5 million", "around $5 million"),                           # kept
    ("90,000 or so", "about 90,000"),
    ("an estimated 90,000", "about 90,000"),
    ("up to 40 percent", "up to 40 percent"),
    ("nearly 1.7 million", "almost 1.7 million"),
    ("or possibly 30 million", "or perhaps as many as 30 million"),
    ("rolled out in 3 days", "rolled out over 3 days"),                  # loose source
    ("supports 512GB", "supports up to 512GB"),
    ("talked to 5 firms", "they talked about 5 firms"),
    ("a modeled 243 role-hours", "an estimated 243 hours"),
])
def test_a_kept_or_licensed_hedge_is_not_flagged(claim, source):
    assert _drop(claim, source) is None


@pytest.mark.parametrize("claim, source", [
    # a repair restores the hedge in its own words
    ("Plus users are limited to 80 messages every three hours.", "Plus users get up to 80 messages"),
    ("The platform's fees are capped at 30% on each sale.", "fees of up to 30% on each sale"),
    ("Children younger than 13 cannot create an account.", "Children under 13 cannot"),
    ("Users below the age of 13 cannot create an account.", "Children under 13 cannot"),
    ("Asana estimates the savings at $6 million.", "savings of roughly $6 million"),
    ("The plan carries an estimated cost of $6 million.", "will cost roughly $6 million"),
    ("The plan will cost on the order of $6 million.", "will cost roughly $6 million"),
    ("The plan will cost $6 million, roughly.", "will cost roughly $6 million"),
    ("The deal is worth in the region of $2 billion.", "worth about $2 billion"),
    ("The chip offers a peak 40% speedup.", "The chip runs up to 40% faster."),
    ("Between roughly 19 and 37 percent of enrollees", "About 19% to 37% of enrollees"),
    ("The tool distills 25 to 40 updates a week, roughly.", "roughly 25-40 updates a week"),
    ("QAH peaks in about 100 steps, 7 times faster than QAT's 700.",
     "about 100 steps, roughly 7 times faster than QAT's 700"),
])
def test_a_hedge_kept_in_other_words_is_not_flagged(claim, source):
    occ = numbers_in(source)
    assert all(numbers.hedge_dropped(n, occ, claim) is None for n in figures_in(claim)), claim


def test_a_qualifier_belongs_to_the_figure_nearest_it():
    claim = "Costs came to $12,000, against a $6 million estimate."
    occ = numbers_in("about $12,000 and roughly $6 million")
    got = {n.raw: numbers.hedge_dropped(n, occ, claim) for n in figures_in(claim)}
    assert got["$12,000"] and got["$12,000"][1] and got["$6 million"] is None


@pytest.mark.parametrize("source", [
    "The strategy is built around 5 priorities.",
    "The strategy is centered around 5 product lines.",
    "Operating under 5 brands, the company sells in 40 markets.",
])
def test_a_preposition_is_no_hedge_on_the_source(source):
    n = figures_in(source)[0] if figures_in(source) else numbers_in(source)[0]
    assert n.loose and not n.bound


@pytest.mark.parametrize("claim, source", [
    # b6 shipped the first: the source's own "estimate" copied, its "roughly" dropped
    ("compared with a $6 million estimate for the previous staffing plan",
     "compared with Asana's roughly $6 million estimate for the previous staffing plan"),
    ("The plan carries an estimated cost of $6 million.", "estimated to cost roughly $6 million"),
])
def test_an_estimate_word_the_source_already_had_does_not_keep_the_hedge(claim, source):
    why = numbers.hedge_dropped(figures_in(claim)[0], numbers_in(source), claim)
    assert why and why[1], why
