"""The three questions, and that no headline goes unanswered."""

from __future__ import annotations

import pytest

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import Fact
from hyperfeed.stages import rank as r


def heads(n):
    return [{"n": 100 + k, "title": f"Headline {k}", "outlet": "X", "summary": ""} for k in range(1, n + 1)]


class Say:
    def __init__(self, *replies):
        self.replies, self.asked = list(replies), []

    def __call__(self, purpose, messages, schema, *, name):
        self.asked.append(messages)
        got = self.replies.pop(0)
        if isinstance(got, Exception):
            raise got
        return {"rows": got}


def test_every_headline_is_scored_in_batches(monkeypatch):
    monkeypatch.setattr(config, "SIFT_BATCH", 2)
    say = Say([{"n": 2, "score": 1}, {"n": 1, "score": 3}], [{"n": 1, "score": 2}])
    assert r.sift("chips", heads(3), call=say) == {101: 3, 102: 1, 103: 2}
    assert "chips" in say.asked[0][1]["content"] and "Headline 3" not in say.asked[0][1]["content"]


def test_a_reply_that_skips_a_headline_is_asked_again_then_refused():
    short = [{"n": 1, "score": 3}, {"n": 1, "score": 3}]
    say = Say(short, [{"n": 1, "score": 3}, {"n": 2, "score": 0}])
    assert r.sift("chips", heads(2), call=say) == {101: 3, 102: 0}
    assert "no row for [2]" in say.asked[1][-1]["content"]
    with pytest.raises(gateway.SchemaViolation):
        r.sift("chips", heads(2), call=Say(short, short))
    with pytest.raises(gateway.Truncated):
        r.sift("chips", heads(2), call=Say(gateway.Truncated("x"), gateway.Truncated("x")))


def test_reports_of_one_event_are_joined_and_matched_to_what_was_told():
    rows = [{"n": 1, "same_as": 1, "told": ""}, {"n": 2, "same_as": 1, "told": "AB"},
            {"n": 3, "same_as": 2, "told": ""}, {"n": 4, "same_as": 5, "told": ""},
            {"n": 5, "same_as": 5, "told": ""}]
    told = [{"id": 7, "headline": "Seven"}, {"id": 8, "headline": "Eight"}]
    assert r.group(heads(5), told, call=Say(rows)) == [
        {"items": [101, 102, 103], "told": 8}, {"items": [104], "told": None}, {"items": [105], "told": None}]
    assert r.group([], told, call=Say()) == []


def test_a_fact_is_told_a_detail_or_a_development():
    facts = [Fact(f"f{k}", f"Fact {k}.", "claim", [1]) for k in (8, 9)]
    say = Say([{"n": 2, "adds": "x", "what": "development"}, {"n": 1, "adds": "nothing", "what": "told"}])
    assert r.since(facts, [Fact("f1", "Told before.", "claim", [1])], call=say) == {"f8": "told", "f9": "development"}
    assert "- Told before." in say.asked[0][1]["content"] and "[2] Fact 9." in say.asked[0][1]["content"]
    assert r.since([], [], call=Say()) == {}


def test_events_come_back_best_first_and_the_reader_is_described():
    say = Say([{"n": 2, "worth": 1, "reason": "b"}, {"n": 1, "worth": 3, "reason": "a"}])
    got = r.rank("chips", [heads(2), heads(1)], liked=["More of this"], call=say)
    assert [(x["story"], x["worth"]) for x in got] == [(0, 3), (1, 1)]
    prompt = say.asked[0][1]["content"]
    assert "More of this" in prompt and "less like these" not in prompt
    assert r.rank("chips", [], call=Say()) == []
