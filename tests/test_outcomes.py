"""Refusing to publish is not the same as breaking.

Both used to surface in Prefect as a red `Failed`, so "no episode today" and
"a NameError in the fetch path" were indistinguishable without opening the
run. A refusal is EXPECTED and will recur: a thin news day, a claim the
articles do not support, nothing new since yesterday. A fault is a bug.

Both still stop the run — CLAUDE.md is explicit that a run with no audio must
look like an error, and this does not soften that. It only says WHICH kind.
"""

import pytest

import outcomes
from stages import segment


def test_a_refusal_is_not_confused_with_a_bug():
    assert issubclass(outcomes.EpisodeRefused, Exception)
    assert not issubclass(RuntimeError, outcomes.EpisodeRefused)


def test_every_refusal_names_itself_for_the_dashboard():
    for kind in (outcomes.NoCandidates, outcomes.NothingFresh,
                 outcomes.ThinNewsDay, outcomes.Undraftable):
        assert issubclass(kind, outcomes.EpisodeRefused)
        assert kind.reason, f"{kind.__name__} needs a short reason"


def test_a_rejected_segment_is_a_refusal_not_a_fault():
    # The writer failing every attempt means no episode; it does not mean the
    # pipeline is broken.
    assert issubclass(segment.SegmentRejected, outcomes.EpisodeRefused)


def test_the_dashboard_label_is_short_enough_to_read():
    for kind in outcomes.ALL_REFUSALS:
        assert len(kind.reason) <= 40, f"{kind.__name__}: {kind.reason!r}"


def test_a_refusal_carries_its_own_explanation():
    e = outcomes.ThinNewsDay("only 1 story scored at least 6.0")
    assert "1 story" in str(e)
    assert e.reason == "thin news day"


# --- the orchestrator's half ------------------------------------------------

def test_the_flow_turns_a_refusal_into_a_named_terminal_state():
    from prefect.states import Failed
    name = "".join(w.capitalize() for w in outcomes.ThinNewsDay.reason.split())
    state = Failed(name=name, message="no episode (thin news day): x")
    assert state.name == "ThinNewsDay"
    assert state.is_failed(), "a refusal must still stop the run, loudly"


def test_the_domain_never_imports_prefect_to_do_this():
    # IMPORTS, not the word: the docstring names Prefect on purpose, because
    # explaining where the state name surfaces is the point of the module.
    import ast
    import pathlib
    tree = ast.parse(pathlib.Path("outcomes.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "prefect" not in imported, \
        "outcomes.py is domain: flows/ maps it onto Prefect, not the reverse"


# --- the report stage's half ------------------------------------------------

def test_too_few_surviving_stories_is_a_thin_news_day_not_an_attribute_error():
    """`report.collect` took its per-story results in a parameter named
    `outcomes`, which shadowed the imported `outcomes` MODULE for the whole
    function. The refusal path then read `ThinNewsDay` off the parameter — a
    list — so the one branch that exists to refuse loudly raised
    AttributeError instead, and a thin news day surfaced as a bug.
    """
    from stages import report

    stories = [{"title": "one", "url": "https://example.invalid/1"},
               {"title": "two", "url": "https://example.invalid/2"}]
    results = [{"story": stories[0]}, RuntimeError("paywalled")]

    with pytest.raises(outcomes.ThinNewsDay) as caught:
        report.collect(stories, results, run=None)
    assert "paywalled" in str(caught.value), \
        "the refusal must name what was dropped"


# --- verification was removed by decision ----------------------------------

def test_the_pipeline_no_longer_verifies_claims():
    """The verify stage is gone, not disabled.

    Removed deliberately after 250 claims across eleven runs produced an
    ~1% refusal rate in recent runs. What it caught before removal, recorded
    here because it is what is now unguarded: two fabricated quotes attributed
    to named people, "OpenAI has paused development" where the article said
    slowed some development, and a coding tool described as a scheduler.
    """
    import pathlib
    assert not pathlib.Path("stages/verify.py").exists()
    registry = pathlib.Path("run.py").read_text()
    assert '"verify"' not in registry, "verify must not be a runnable stage"
    flow = pathlib.Path("flows/daily.py").read_text()
    assert "verify_task" not in flow


def test_narration_is_never_blocked_by_a_missing_verdict():
    # `claims_verified` is False on every segment now. If narrate treated that
    # as a failure, removing the checker would have silently stopped every
    # episode instead of shipping unverified ones.
    from stages import narrate
    source = __import__("pathlib").Path("stages/narrate.py").read_text()
    assert "NARRATING UNVERIFIED COPY" in source, \
        "shipping unverified copy must announce itself every run"
    assert hasattr(narrate, "narratable")
