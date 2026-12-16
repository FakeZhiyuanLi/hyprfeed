"""The measured model facts, and the design decisions that rest on them.

Every schema in this pipeline is shaped by limits nobody chose: a nested
string that stops at 256 characters, a nested array that once stopped at 32.
Those facts lived in CLAUDE.md prose, where nothing could read them — so when
`segment` moved from Nemotron to Dots on 2026-08-25 there was no way to ask
whether the design still fitted the model under it.

THE ANSWER WAS THAT IT FITS THE FALLBACK, NOT THE PRIMARY. Dots returned
1,757 characters where Nemotron stops at 256; the sentence-array design would
have looked obsolete and is in fact load-bearing, because Nemotron is what
answers on the days Dots does not. These tests pin that reasoning so the next
model swap cannot quietly invalidate it.

No network: these read the recorded measurements. `test_schema_enforcement.py`
is where the live probing lives.
"""

import config
from stages import segment


def _behaviour(model: str) -> dict:
    assert model in config.MODEL_BEHAVIOUR, (
        f"{model} is configured but never measured — add it to "
        "config.MODEL_BEHAVIOUR with the date, or a schema decision will "
        "rest on an assumption nobody checked")
    return config.MODEL_BEHAVIOUR[model]


def test_every_model_in_use_has_been_measured():
    for purpose in config.MODELS:
        for model, _effort in config.chain_for(purpose):
            _behaviour(model)


def test_a_measurement_carries_the_date_it_was_taken():
    """A free endpoint's behaviour is a property of the day as much as of the
    model — availability swung 4-of-5 to 1-of-12 within one afternoon — so an
    undated measurement is a claim with no shelf life."""
    for model, facts in config.MODEL_BEHAVIOUR.items():
        assert facts.get("measured_on"), model
        assert len(facts["measured_on"]) == 10 and facts["measured_on"][4] == "-"


def test_a_spoken_span_is_an_array_wherever_any_chain_model_caps_strings():
    """THE WEAKEST MODEL IN THE CHAIN SETS THE SCHEMA.

    A span asked for as one string came back capped at 256 characters with
    finish_reason "stop" — no transport fault, no token ceiling hit, an
    unfinished sentence that asserts nothing false and simply stops. The
    primary no longer does this. The fallback still does, and the fallback is
    what writes the episode on a bad day.
    """
    chain = config.chain_for("segment")
    capped = [m for m, _ in chain if _behaviour(m)["nested_string_chars"]]
    if not capped:
        return  # nothing in the chain truncates; the design may be revisited
    passages = segment._STORY_SCHEMA["properties"]["passages"]
    spoken = passages["items"]["properties"]["sentences"]
    assert spoken["type"] == "array", (
        f"{capped} truncate a nested string at "
        f"{_behaviour(capped[0])['nested_string_chars']} characters, so every "
        "spoken span must be asked for as an array of sentences")
    assert spoken["items"]["type"] == "string"


def test_the_rank_batch_stays_under_every_measured_array_cap():
    """RANK_BATCH_SIZE exists because a nested array came back truncated at 32
    with finish_reason "stop" — no fault visible anywhere. The guard caught it
    only because `_rank` refuses to invent a missing score."""
    caps = [_behaviour(m)["nested_array_items"] for m, _ in config.chain_for("rank")]
    caps = [c for c in caps if c]
    if not caps:
        return
    assert config.RANK_BATCH_SIZE < min(caps), (
        f"RANK_BATCH_SIZE={config.RANK_BATCH_SIZE} is not safely under the "
        f"measured cap {min(caps)}; a truncated ranking looks exactly like a "
        "complete one")


def test_a_purpose_only_asks_for_a_reasoning_effort_that_exists():
    """`low` and `medium` spend identical reasoning tokens on both models —
    OpenRouter normalises them — so two settings that look different are one.
    The table records which are actually distinct, so nobody tunes a knob that
    is not connected to anything.
    """
    for purpose in config.MODELS:
        for model, effort in config.chain_for(purpose):
            distinct = _behaviour(model)["reasoning_efforts_distinct"]
            assert isinstance(distinct, tuple) and distinct, model
            assert effort in ("none", "low", "medium", "high"), (purpose, effort)


def test_the_schema_design_would_be_revisited_if_the_chain_stopped_capping():
    """A guard against the opposite mistake: if every model in the chain grows
    out of the 256-character cap, the sentence arrays become ceremony rather
    than protection, and this test is where that gets noticed."""
    chain = config.chain_for("segment")
    caps = [_behaviour(m)["nested_string_chars"] for m, _ in chain]
    assert any(caps), (
        "no model in the segment chain caps nested strings any more — the "
        "sentence-array design can be simplified, and CLAUDE.md's entry on "
        "the 256-character cap should say it is historical")
