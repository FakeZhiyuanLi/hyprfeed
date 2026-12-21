"""write_variant: offered ids, the sentence ceiling, the redraft, the drop."""

from __future__ import annotations

import re

import pytest

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import SENTENCE_TYPES, Fact
from hyperfeed.stages import write as wr

FACTS = [
    Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1], status="announced"),
    Fact("f2", "The Tern 3 arm costs $4,200.", "figure", [2]),
    Fact("f3", "A failed fact.", "claim", [3], ok=False),
    Fact("f4", "Ada Moss said the arm was built for small shops.", "quote", [3],
         quote="built for small shops", speaker="Ada Moss"),
]


def reply(sentences=None, bullets=None, headline="Harbor ships the Tern 3 in March"):
    return {
        "headline": headline,
        "bullets": bullets if bullets is not None else [{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]}],
        "sentences": sentences if sentences is not None else [
            {"text": "Harbor Robotics will ship the Tern 3 arm in March.", "type": "fact", "fact_ids": ["f1"]},
            {"text": "The arm costs $4,200.", "type": "fact", "fact_ids": ["f2", "f2"]},
            {"text": "Small shops are the target.", "type": "context", "fact_ids": []},
        ],
    }


class Stub:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append({"purpose": purpose, "messages": messages, "schema": schema, "name": name})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        problems = gateway.validate(r, schema)
        if problems:  # behave like the gateway: an invalid reply raises
            raise gateway.SchemaViolation(problems, r)
        return r


def cite_enum(schema, part):
    return schema["properties"][part]["items"]["properties"]["fact_ids"]["items"]["enum"]


def test_only_ok_facts_are_offered_and_the_enum_holds_only_their_ids():
    stub = Stub(reply())
    v = wr.write_variant("s1", "full", FACTS, title="Harbor ships Tern 3", call=stub)
    schema = stub.calls[0]["schema"]
    assert cite_enum(schema, "sentences") == ["f1", "f2", "f4"]
    assert cite_enum(schema, "bullets") == ["f1", "f2", "f4"]
    assert v.fact_ids == ["f1", "f2", "f4"]
    user = stub.calls[0]["messages"][-1]["content"]
    assert "A failed fact." not in user and "f3" not in user
    assert stub.calls[0]["purpose"] == "write"


def test_citing_an_unoffered_fact_is_a_schema_violation():
    schema = wr.variant_schema(["f1", "f2"])
    bad = reply(sentences=[{"text": "x.", "type": "fact", "fact_ids": ["f3"]}])
    assert gateway.validate(bad, schema)
    bad = reply(bullets=[{"text": "x.", "fact_ids": []}])
    assert gateway.validate(bad, schema)  # a bullet must cite
    assert gateway.validate(reply(headline="x" * 121), schema)


@pytest.mark.parametrize("n,expected", [(1, 4), (3, 8), (6, 14), (12, 14)])
def test_sentence_ceiling_is_min_two_plus_two_per_fact_and_the_cap(n, expected):
    schema = wr.variant_schema([f"f{i}" for i in range(1, n + 1)])
    sentences = schema["properties"]["sentences"]
    assert sentences["maxItems"] == expected == min(2 + 2 * n, config.MAX_STORY_SENTENCES)
    assert sentences["minItems"] == 1
    assert schema["properties"]["bullets"]["maxItems"] == 3
    assert "minItems" not in schema["properties"]["bullets"]
    assert sentences["items"]["properties"]["type"]["enum"] == list(SENTENCE_TYPES)


def test_reply_becomes_sentences_in_order():
    v = wr.write_variant("s1", "full", FACTS, title="T", call=Stub(reply()))
    assert not v.dropped
    assert v.headline == "Harbor ships the Tern 3 in March"
    assert [s.idx for s in v.sentences] == [0, 1, 2]
    assert [s.type for s in v.sentences] == ["fact", "fact", "context"]
    assert v.sentences[1].fact_ids == ["f2"]  # duplicates collapsed
    assert [(b.idx, b.type, b.fact_ids) for b in v.bullets] == [(0, "fact", ["f1"])]


def test_first_draft_fails_then_the_redraft_is_used():
    bad = reply(sentences=[{"text": "x", "type": "fact", "fact_ids": ["f9"]}])
    stub = Stub(bad, reply())
    v = wr.write_variant("s1", "full", FACTS, title="T", call=stub)
    assert not v.dropped and len(v.sentences) == 3
    assert len(stub.calls) == 2
    # The redraft is asked with the SAME schema, and the fault is named as data.
    assert stub.calls[1]["schema"] == stub.calls[0]["schema"]
    assert "schema_violation" in stub.calls[1]["messages"][-1]["content"]


def test_truncation_twice_drops_as_undraftable():
    stub = Stub(gateway.Truncated("cut"), gateway.BadJSON("bad", "{"))
    v = wr.write_variant("s1", "full", FACTS, title="T", call=stub)
    assert v.dropped == "undraftable"
    assert "truncated" in v.detail and "bad_json" in v.detail
    assert v.sentences == [] and v.fact_ids == ["f1", "f2", "f4"]


def test_transport_faults_propagate():
    stub = Stub(gateway.BudgetExhausted(3, gateway.EmptyResponse("empty")))
    with pytest.raises(gateway.BudgetExhausted):
        wr.write_variant("s1", "full", FACTS, title="T", call=stub)


def test_no_ok_facts_is_thin_without_a_call():
    stub = Stub()
    v = wr.write_variant("s1", "full", [FACTS[2]], title="T", call=stub)
    assert v.dropped == "thin" and stub.calls == []


def test_update_marks_recap_and_allows_at_most_one():
    two_recaps = reply(sentences=[
        {"text": "Harbor said in March it would ship.", "type": "fact", "fact_ids": ["f1", "f2"]}])
    one_recap = reply(sentences=[
        {"text": "The arm now costs $4,200.", "type": "fact", "fact_ids": ["f2"]}],
        bullets=[{"text": "The arm costs $4,200.", "fact_ids": ["f2"]}])
    stub = Stub(two_recaps, one_recap)
    v = wr.write_variant("s1", "update", FACTS, title="T", recap_fact_ids=["f1", "f2"], call=stub)
    assert not v.dropped and len(stub.calls) == 2
    user = stub.calls[0]["messages"][-1]["content"]
    assert "f1 (role detail; event; status announced; recap)" in user and "UPDATE" in user
    assert "recap" in stub.calls[1]["messages"][-1]["content"]

    stub = Stub(two_recaps, two_recaps)
    v = wr.write_variant("s1", "update", FACTS, title="T", recap_fact_ids=["f1", "f2"], call=stub)
    assert v.dropped == "undraftable" and "recap" in v.detail


def test_an_unknown_kind_is_a_caller_bug_not_a_drop():
    stub = Stub()
    with pytest.raises(ValueError):
        wr.write_variant("s1", "updat", FACTS, title="T", call=stub)
    assert stub.calls == []


def test_full_variant_ignores_recap_ids():
    stub = Stub(reply())
    wr.write_variant("s1", "full", FACTS, title="T", recap_fact_ids=["f1"], call=stub)
    user = stub.calls[0]["messages"][-1]["content"]
    assert "recap" not in user and "UPDATE" not in user


QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')


def test_prompts_have_no_worked_examples_and_no_length_target():
    stub = Stub(reply())
    wr.write_variant("s1", "update", FACTS[:2], title="Harbor ships Tern 3", recap_fact_ids=["f1"], call=stub)
    texts = [m["content"] for m in stub.calls[0]["messages"]] + [wr.SYSTEM_PROMPT, wr.UPDATE_RULES]
    for text in texts:
        assert QUOTED.findall(text) == [], QUOTED.findall(text)
        low = text.lower()
        for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
            assert marker not in low
        # Length is never a target: no word counts, durations or minimums.
        assert not re.search(r"\b(words?|seconds?|minutes?|at least)\b", low), text


def test_spoken_text_is_requested_as_an_array():
    schema = wr.variant_schema(["f1"])
    assert schema["properties"]["sentences"]["type"] == "array"
    assert schema["properties"]["sentences"]["items"]["properties"]["text"]["type"] == "string"


@pytest.mark.live
def test_live_write_schema_is_accepted():
    facts = [Fact("f1", "Lakeside Library will open a tool lending shelf in May.", "event", [1],
                  status="announced", names=["Lakeside Library"]),
             Fact("f2", "The shelf will hold 40 tools.", "figure", [2])]
    v = wr.write_variant("live1", "full", facts, title="Library to lend tools")
    print(v.dropped, v.detail, v.headline, [(s.type, s.fact_ids, s.text) for s in v.sentences])
    assert not v.dropped and v.sentences


def test_the_writer_is_told_to_cite_the_fact_that_gives_a_name():
    """Baseline 3: most name deletions were a name borrowed from an uncited fact."""
    low = " ".join(wr.SYSTEM_PROMPT.split()).lower()
    assert "every name in a fact sentence or bullet appears in a fact it cites" in low
    assert "cite that fact as well" in low
    assert "never spell out an acronym" in low



def test_writer_may_not_add_or_move_an_attribution():
    rules = " ".join(wr.RULES.lower().split())
    assert "never add a" in rules and "speaker, a source" in rules
    assert "never move a claim" in rules
    # The tag names who the claim is credited to, not a verb: "says X" came
    # back as "X says" for what the article had X believe or hope.
    f = Fact("f1", "Asana believes it can.", "claim", [1], attribution="Asana")
    assert "credited to Asana" in wr.fact_lines([f], set()) and "says" not in wr.fact_lines([f], set())
