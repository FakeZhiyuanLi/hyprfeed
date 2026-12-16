"""The style call that replaced the rhythm gates, and its fail-open contract.

The judgment tests are marked `live`: whether "The public set only." reads as
a fragment is exactly the question no local assertion can answer, which is why
the thresholds were removed. They run with -m live.

The fail-open tests are deterministic and run always — that contract is the
part that must never regress, because a taste check silently gaining a veto is
how a factually correct script gets destroyed for sounding clunky.
"""

import pytest

import config
from storage import runs
from checks import sentences
from checks import style
from stages.legacy import check as check_stage


@pytest.fixture
def scratch_run():
    """A real Run in a throwaway root. llm.json_call writes a transcript into
    the run directory, so None will not do — passing it raised inside the
    transcript writer, the fail-open reported "passed", and the judgment
    tests silently asserted against a verdict no model produced."""
    with runs.temporary_root():
        yield runs.Run.new()


# --- fail-open contract (deterministic) ------------------------------------

def test_a_transport_error_is_treated_as_a_pass(monkeypatch):
    """A transport failure must not lose a script that already passed every
    correctness check."""
    def explode(*a, **k):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(style.llm, "json_call", explode)
    verdict = style.review("Some script text.", None)
    assert verdict["passed"] is True
    assert verdict["problems"] == []
    assert "error" in verdict


def test_a_verdict_with_no_quoted_span_is_a_pass(monkeypatch):
    """passed=false with nothing quoted gives the redraft no constraint, so
    it cannot be acted on. Treat it as a pass rather than burning an attempt."""
    monkeypatch.setattr(style.llm, "json_call",
                        lambda *a, **k: {"passed": False, "ends_on_a_landing": True,
                                         "problems": []})
    assert style.review("Some script text.", None)["passed"] is True


def test_a_bug_in_the_call_is_not_swallowed(monkeypatch):
    """Fail open on transport, NOT on programming errors. An AttributeError
    from a malformed call once masqueraded as a clean style verdict."""
    def bug(*a, **k):
        raise AttributeError("'NoneType' object has no attribute 'write_llm_log'")

    monkeypatch.setattr(style.llm, "json_call", bug)
    with pytest.raises(AttributeError):
        style.review("Some script text.", None)


def test_an_empty_script_passes_without_a_call(monkeypatch):
    def explode(*a, **k):
        raise AssertionError("no model call for an empty script")

    monkeypatch.setattr(style.llm, "json_call", explode)
    assert style.review("   ", None)["passed"] is True


def test_a_script_that_stops_mid_thought_is_flagged(monkeypatch):
    monkeypatch.setattr(style.llm, "json_call",
                        lambda *a, **k: {"passed": True,
                                         "ends_on_a_landing": False,
                                         "problems": []})
    verdict = style.review("It rose. Then it fell. And", None)
    assert verdict["passed"] is False
    assert any("mid-thought" in p["issue"] for p in verdict["problems"])


def test_style_failing_twice_ships_the_script_with_a_warning(monkeypatch):
    """THE CENTRAL CONTRACT. Style gets one retry; a second failure records
    the complaint and the run PROCEEDS. A clunky script that ships beats a
    clean one that does not exist."""
    flagged = {"passed": False, "ends_on_a_landing": True,
               "problems": [{"span": "The public set only.",
                             "issue": "fragment, adds no fact"}]}
    monkeypatch.setattr(style, "review", lambda *a, **k: dict(flagged))
    monkeypatch.setattr(check_stage, "style_checks", style)

    original = {"script_text": "A. B. The public set only.", "beats": []}
    redrafted = {"script_text": "A. B. It landed.", "beats": []}
    monkeypatch.setattr(check_stage.draft, "generate",
                        lambda *a, **k: dict(redrafted))
    monkeypatch.setattr(check_stage, "check_once",
                        lambda *a, **k: {"refuted": [], "claims": [],
                                         "supported": [], "counts_by_type": {},
                                         "python_checked": 0, "model_checked": 0})

    shipped, record = check_stage._settle_style(
        original, {"slots": {}}, None, [], attempt=1)

    # Ships, does not raise, and says what is still wrong.
    assert shipped["script_text"] == redrafted["script_text"]
    assert record["retried"] is True
    assert record["passed"] is False
    assert record["problems"], "the unresolved complaint must be recorded"


def test_a_style_redraft_that_breaks_the_facts_is_discarded(monkeypatch):
    """Style must not become a route around claim checking."""
    flagged = {"passed": False, "ends_on_a_landing": True,
               "problems": [{"span": "x", "issue": "padded"}]}
    monkeypatch.setattr(style, "review", lambda *a, **k: dict(flagged))
    monkeypatch.setattr(check_stage, "style_checks", style)
    monkeypatch.setattr(check_stage.draft, "generate",
                        lambda *a, **k: {"script_text": "invented fact", "beats": []})
    monkeypatch.setattr(check_stage, "check_once",
                        lambda *a, **k: {"refuted": [{"claim": "invented"}],
                                         "claims": [], "supported": [],
                                         "counts_by_type": {},
                                         "python_checked": 0, "model_checked": 0})

    original = {"script_text": "the original, factually clean", "beats": []}
    shipped, record = check_stage._settle_style(
        original, {"slots": {}}, None, [], attempt=1)
    assert shipped["script_text"] == original["script_text"]
    assert record["retry_outcome"] == "redraft refuted"


def test_a_style_redraft_rejected_by_a_prose_gate_keeps_the_original(monkeypatch):
    flagged = {"passed": False, "ends_on_a_landing": True,
               "problems": [{"span": "x", "issue": "padded"}]}
    monkeypatch.setattr(style, "review", lambda *a, **k: dict(flagged))
    monkeypatch.setattr(check_stage, "style_checks", style)

    def rejected(*a, **k):
        raise check_stage.draft.DraftRejected("Passthrough:", "  - copied")

    monkeypatch.setattr(check_stage.draft, "generate", rejected)
    original = {"script_text": "the original", "beats": []}
    shipped, record = check_stage._settle_style(
        original, {"slots": {}}, None, [], attempt=1)
    assert shipped["script_text"] == original["script_text"]
    assert record["retry_outcome"] == "redraft rejected"


def test_constraints_carry_the_quoted_span_to_the_redraft():
    problems = [{"span": "The public set only.", "issue": "fragment, adds no fact"}]
    assert style.as_constraints(problems) == \
        ['"The public set only." — fragment, adds no fact']


# --- the judgment itself (needs a model) -----------------------------------

@pytest.mark.live
def test_the_manufactured_fragment_is_flagged(live_client, scratch_run):
    """The exact sentence the stdev threshold commissioned in run1."""
    script = ("A settings tweak tripled a model's score on the same benchmark. "
              "Two API changes later: 38.3%. With the official harness, it only "
              "managed 13.3%. But the full ARC-AGI-3 benchmark was not the one "
              "being tested. The public set only.")
    verdict = style.review(script, scratch_run, label="test-fragment")
    assert not verdict["passed"], "the fragment should be noticed"
    spans = " ".join(p["span"].lower() for p in verdict["problems"])
    assert "public set only" in spans or "not the one being tested" in spans


@pytest.mark.live
def test_uniform_eighteen_word_sentences_are_flagged(live_client, scratch_run):
    """What the stdev threshold was for. A reader should catch it without one."""
    script = (
        "The company released a new model this week that performs better than "
        "the previous version did. The benchmark scores went up across every "
        "category that the researchers decided to measure here. The price for "
        "developers stayed exactly the same as it was before this particular "
        "release happened.")
    verdict = style.review(script, scratch_run, label="test-uniform")
    assert not verdict["passed"], "uniform pacing should be noticed"


@pytest.mark.live
def test_a_short_long_short_long_script_is_not_flagged(live_client, scratch_run):
    """The false positive that motivated the whole removal. The mean-based
    rule rejected [6, 13, 4, 10] — a wide spread with a very short line, which
    reads fine. A reader should say so.

    The exact counts are not padded to hit [6, 13, 4, 10]: writing to a
    length target is the failure mode under test, and a script contorted to
    satisfy one would be flagged for the contortion rather than the shape.
    What matters is a genuinely uneven script that reads well.
    """
    script = ("Washington just put $5 billion into AI research. "
              "The money skips universities and goes straight to individual "
              "researchers and private companies. "
              "5,000 labs applied. "
              "278 of them walked away with a grant.")
    lengths = [len(s.split()) for s in sentences.split(script)]
    assert min(lengths) <= 4 and max(lengths) >= 12, \
        f"fixture is no longer an uneven script: {lengths}"
    verdict = style.review(script, scratch_run, label="test-good-rhythm")
    assert verdict["passed"], f"false positive: {verdict['problems']}"
