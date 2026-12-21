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
