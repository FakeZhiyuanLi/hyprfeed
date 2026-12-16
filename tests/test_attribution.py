"""The two defects run6 shipped: a figure on the wrong name, and invented
beat provenance.

run6 is the only complete script this pipeline has produced, and it passed
verification carrying both. Each test below fails against the code as it
stood then.
"""

import json
from pathlib import Path

import pytest

from checks import entities
from stages.legacy import draft

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# The article credits both figures to Gemini Robotics ER 2. "Gemini Robotics
# 2" is the FAMILY of three models, and it appears in the article too — which
# is why a presence check cannot catch this.
SOURCE = (
    "Gemini Robotics 2 includes three models. ER 2 apparently does this much "
    "better, identifying key moments with almost 90 percent accuracy. Google "
    "notes that Gemini Robotics ER 2 can classify video frame completeness "
    "with almost 60 percent accuracy."
)


def test_the_shipped_misattribution_is_refuted():
    reason = entities.misattribution(
        "Gemini Robotics 2 identifies the key moments in a task with almost "
        "90% accuracy.", SOURCE)
    assert reason is not None
    assert "ER 2" in reason


def test_the_shipped_caption_is_refuted():
    """The caption is claim-bearing and carried the same wrong name."""
    reason = entities.misattribution(
        "Gemini Robotics 2 tracks video progress at 90% accuracy.", SOURCE)
    assert reason is not None


def test_a_short_form_resolves_to_the_full_name():
    """The 90% sentence says only "ER 2"; the full name appears elsewhere.

    Without expanding the shorthand the two names share no leading token, the
    near-miss test declines, and the misattribution passes.
    """
    assert entities.misattribution(
        "Gemini Robotics 2 hits 90% accuracy.", SOURCE) is not None


def test_the_correct_name_passes():
    assert entities.misattribution(
        "Gemini Robotics ER 2 identifies key moments with almost 90% "
        "accuracy.", SOURCE) is None


def test_a_version_number_is_not_a_measurement():
    """Counting the "2" of "Gemini Robotics 2" as a figure made the
    family-name sentence look like it carried the claim's number, so the
    claim matched there and the real 90% sentence was never consulted."""
    assert entities.figures_in("Gemini Robotics 2 includes three models") == set()
    assert entities.figures_in("almost 90 percent accuracy") == {"90"}


def test_an_unnamed_paraphrase_is_left_to_the_checker():
    """Deterministic checks earn their veto by being right every time, so the
    ambiguous case is declined rather than guessed."""
    assert entities.misattribution("The robot arm hits 90% accuracy.", SOURCE) is None


def test_a_claim_with_no_figure_is_not_an_attribution():
    assert entities.misattribution(
        "Gemini Robotics 2 is a family of models.", SOURCE) is None


# --- beat provenance -------------------------------------------------------

_SLOTS_NO_ANCHOR = {
    "lede": "Gemini Robotics 2 can process live video feeds.",
    "so_what": "The goal is a generalist robot.",
    "numbers": ["ER 2 identifies key moments with almost 90 percent accuracy."],
    "scale_anchor": None,
    "quote": None,
    "tension": "Only one of the three models is publicly available.",
}


def test_a_beat_may_not_claim_an_empty_slot():
    beats = [{"slot": "scale_anchor", "kind": "hook",
              "sentence": "One robot model, two ways to read video."}]
    problems = draft.slot_problems(beats, _SLOTS_NO_ANCHOR)
    assert len(problems) == 1
    assert "scale_anchor" in problems[0]


def test_beats_from_populated_slots_pass():
    beats = [{"slot": "lede", "kind": "hook", "sentence": "a"},
             {"slot": "number", "kind": "proof", "sentence": "b"},
             {"slot": "tension", "kind": "catch", "sentence": "c"}]
    assert draft.slot_problems(beats, _SLOTS_NO_ANCHOR) == []


def test_every_run6_beat_is_flagged():
    """All five shipped beats claimed scale_anchor, which was null.

    Read from COMMITTED fixtures, not from runs/. That directory is gitignored
    and gets cleared, and this test used to skip when it went — turning the
    only regression check against a real shipped defect into a silent no-op
    exactly when someone tidied up.
    """
    slots = json.loads((FIXTURES / "run6_report.json").read_text())["slots"]
    beats = json.loads((FIXTURES / "run6_script.json").read_text())["beats"]
    assert len(draft.slot_problems(beats, slots)) == len(beats)


def test_the_run6_misattribution_is_caught_against_its_real_source():
    """The same fixture, judged against the article it actually came from.

    The SOURCE constant above is a reduction; this is the 5,307 characters the
    model really saw, in which "Gemini Robotics 2" appears as the family name
    — so a presence check passes and only the figure-to-name binding catches
    it.
    """
    report = json.loads((FIXTURES / "run6_report.json").read_text())
    script = json.loads((FIXTURES / "run6_script.json").read_text())
    refuted = [c for c in script["claims"]
               if c["type"] == "factual"
               and entities.misattribution(c["claim"], report["source_text"])]
    assert len(refuted) == 3, (
        "three claims shipped SUPPORTED carrying the wrong model name")
