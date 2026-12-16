"""Ranking more candidates than one call will score.

Asked to score 40 candidates the ranker returned exactly 32, twice, with
finish_reason "stop" and 3,221 output tokens against a 32,768 ceiling. It is
not truncation — the endpoint caps a nested ARRAY at 32 elements the same way
it caps a nested string at 256 characters. The guard caught it (it refuses to
guess a missing score rather than dropping the candidate), so the run failed
loudly instead of quietly ranking two thirds of the day.

Scoring happens in batches small enough to come back whole.
"""

import pytest

import config
from stages import pick


def _candidates(n):
    return [{"title": f"Story {i}", "summary": f"Summary {i}",
             "signal_score": 0.0} for i in range(n)]


class _Niche:
    title = "Tech"
    ranking_guidance = "guidance"


def test_a_large_pool_is_scored_in_several_calls(monkeypatch):
    batches = []

    def fake(purpose, prompt, schema, **kw):
        count = prompt.count("\n[")  # one line per candidate offered
        batches.append(count)
        return {"scores": [{"index": i, "score": 7.0, "reason": "r"}
                           for i in range(count)]}

    monkeypatch.setattr(pick.llm, "json_call", fake)
    ranked = pick._rank(_candidates(40), None, _Niche())
    assert len(ranked) == 40, "every candidate comes back scored"
    assert len(batches) > 1, "40 in one call is what failed"
    assert max(batches) <= config.RANK_BATCH_SIZE


def test_the_batch_size_stays_under_the_observed_cap():
    # 32 is where the endpoint stopped. Sitting right on it invites the same
    # failure on a day with a slightly longer prompt.
    assert config.RANK_BATCH_SIZE < 32


def test_scores_land_on_the_right_candidates(monkeypatch):
    """Each batch numbers its candidates from zero. If the offset is lost,
    batch two's scores are written onto batch one's stories and the ranking
    is quietly wrong rather than loudly broken."""
    def fake(purpose, prompt, schema, **kw):
        count = prompt.count("\n[")
        # score = the candidate's title number, so a mix-up is visible
        titles = [line for line in prompt.splitlines() if line.startswith("[")]
        scores = []
        for i, line in enumerate(titles):
            number = int(line.split("Story ")[1].split("\n")[0].strip())
            scores.append({"index": i, "score": float(number % 10), "reason": "r"})
        return {"scores": scores}

    monkeypatch.setattr(pick.llm, "json_call", fake)
    ranked = pick._rank(_candidates(40), None, _Niche())
    for cand in ranked:
        expected = float(int(cand["title"].split()[1]) % 10)
        assert cand["model_score"] == expected, \
            f"{cand['title']} got {cand['model_score']}, expected {expected}"


def test_a_batch_that_omits_a_candidate_still_fails_loudly(monkeypatch):
    def fake(purpose, prompt, schema, **kw):
        count = prompt.count("\n[")
        return {"scores": [{"index": i, "score": 7.0, "reason": "r"}
                           for i in range(count - 1)]}

    monkeypatch.setattr(pick.llm, "json_call", fake)
    with pytest.raises(RuntimeError) as e:
        pick._rank(_candidates(40), None, _Niche())
    assert "omitted" in str(e.value)
