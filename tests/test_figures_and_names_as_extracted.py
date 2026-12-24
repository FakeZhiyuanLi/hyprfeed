"""Two ways a true fact was thrown away on the first real night."""

import pytest

from hyperfeed.checks import numbers
from hyperfeed.checks.facts import check_fact
from hyperfeed.records import Fact, Span

SPEED = "On a fanless laptop, Harbor measured up to 102.1 tokens per second."
SIZE = "It's a new 26.4-billion-parameter model that fits into 4.8 GB."


@pytest.mark.parametrize("value, unit, span", [
    ("102.1", "tokens per second", SPEED), ("up to 102.1", "tokens per second", SPEED),
    ("26.4", "billion parameters", SIZE), ("26.4 billion", "parameters", SIZE), ("4.8", "GB", SIZE)])
def test_a_figure_is_the_same_however_its_unit_is_split_off(value, unit, span):
    assert any(numbers.licensed_by(numbers.parse(value, unit), n) for n in numbers.numbers_in(span))


def test_another_figure_or_unit_is_still_another():
    size = numbers.numbers_in(SIZE)
    for value, unit in (("26.4", "million parameters"), ("4.8", "TB"), ("102.4", "tokens per second")):
        assert not any(numbers.licensed_by(numbers.parse(value, unit), n) for n in size)


def test_a_fact_that_uses_both_names_has_not_mixed_them_up():
    spans = {1: Span(1, "Harbor Labs released Tern 3 Flash."),
             2: Span(2, "The model is in the Tern app and in the Tern Work desktop app.")}

    def near_miss(text, *names):
        return check_fact(Fact("f1", text, "claim", [2], names=list(names)), spans).checks["near_miss"]["ok"]
    assert near_miss("Tern 3 Flash is in the Tern app and in the Tern Work desktop app.", "Tern 3 Flash", "Tern Work")
    assert not near_miss("Tern 3 Flash is on the desktop.", "Tern 3 Flash")      # it may be Tern Work that is
