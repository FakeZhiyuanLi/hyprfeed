"""checks.credit: who a sentence credits. The two checks built on it are
tested in test_sourcing.py."""

from __future__ import annotations

from hyperfeed.checks import credit


def test_credit_bound():
    assert credit.credit_bound("Mark Rubinstein reckons the market will grow.") == [
        ("Mark Rubinstein", "reckon")]
    assert credit.credit_bound("The market will grow, according to Blackstone.") == [
        ("Blackstone", None)]
    assert credit.credit_bound("Blackstone's analysts said the market will grow.") == []
    assert credit.credit_bound("LinkedIn announced a button.") == []
    # A think tank thinks nothing.
    assert credit.credit_bound("A campaign posed as an Israeli think tank.") == []


def test_us_the_country_is_not_first_person_speech():
    assert credit._first_person("We will ship it.") and credit._first_person("I think so.")
    assert not credit._first_person("World War I ended.") and not credit._first_person("The US grew.")
