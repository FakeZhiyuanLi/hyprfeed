"""extract: span-id enums, ids, fact checks, the span budget, the redraft."""

from __future__ import annotations

import re

import pytest

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import FACT_KINDS, STATUS_WORDS, Fact, Source, Span
from hyperfeed.stages import extract as ex

TEXT = ("Harbor Robotics said on Monday it will ship its Tern 3 arm in March. "
        "The arm costs $4,200, the company said. "
        "Chief executive Ada Moss said the arm was built for small shops.")
SPANS = [Span(1, "Harbor Robotics said on Monday it will ship its Tern 3 arm in March."),
         Span(2, "The arm costs $4,200, the company said."),
         Span(3, "Chief executive Ada Moss said the arm was built for small shops.")]


def source(spans=SPANS):
    return Source("https://example.test/tern", "Harbor ships Tern 3", "example.test",
                  "2026-12-01", TEXT, list(spans))


def fact_item(text="Harbor Robotics will ship the Tern 3 arm in March.", span_ids=(1,), **kw):
    item = {"text": text, "kind": "event", "span_ids": list(span_ids), "status": "announced",
            "names": ["Harbor Robotics", "Tern 3"], "figures": [], "quote": None, "speaker": None,
            "role": "event", "attribution": ""}
    item.update(kw)
    return item


class Stub:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append({"purpose": purpose, "messages": messages, "schema": schema, "name": name})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        # Every reply a stub hands back must satisfy the schema it was given.
        assert gateway.validate(reply, schema) == [], gateway.validate(reply, schema)
        return reply


@pytest.fixture(autouse=True)
def passthrough_checks(monkeypatch):
    seen = []

    def check(fact, spans):
        seen.append((fact.id, sorted(spans)))
        if "invented" in fact.text:
            fact.ok = False
            fact.checks["figure_provenance"] = {"blocking": True, "detail": "not in spans"}
        return fact

    monkeypatch.setattr(ex, "_check_fact", check)
    return seen


def span_enum(schema):
    return schema["properties"]["facts"]["items"]["properties"]["span_ids"]["items"]["enum"]


def test_schema_enums_are_the_real_span_ids_and_caps_the_fact_count():
    stub = Stub({"facts": [fact_item(span_ids=[7])]})
    ex.extract(source([Span(4, "a b c."), Span(7, "d e f."), Span(9, "g h i.")]), call=stub)
    schema = stub.calls[0]["schema"]
    assert span_enum(schema) == [4, 7, 9]
    facts = schema["properties"]["facts"]
    assert facts["maxItems"] == config.MAX_FACTS_PER_STORY
    props = facts["items"]["properties"]
    assert props["kind"]["enum"] == list(FACT_KINDS)
    assert props["status"]["enum"] == list(STATUS_WORDS)
    assert stub.calls[0]["purpose"] == "extract"


def test_a_span_id_outside_the_enum_is_a_schema_violation():
    schema = ex.facts_schema([1, 2, 3])
    assert gateway.validate({"facts": [fact_item(span_ids=[4])]}, schema)
    assert gateway.validate({"facts": [fact_item(span_ids=[])]}, schema)
    assert gateway.validate({"facts": [fact_item(span_ids=[3])]}, schema) == []


def test_prompt_shows_numbered_spans():
    stub = Stub({"facts": []})
    ex.extract(source(), call=stub)
    user = stub.calls[0]["messages"][-1]["content"]
    assert "[1] Harbor Robotics said on Monday" in user
    assert "[3] Chief executive Ada Moss" in user


def test_ids_are_sequential_and_follow_prior_facts(passthrough_checks):
    stub = Stub({"facts": [fact_item(), fact_item("The Tern 3 arm costs $4,200.", [2, 2], kind="figure",
                                                  figures=[{"value": "$4,200", "unit": "USD", "name": "Tern 3"}])]})
    got = ex.extract(source(), call=stub)
    assert [f.id for f in got] == ["f1", "f2"]
    assert got[1].span_ids == [2]  # duplicates collapsed
    assert got[1].figures[0].value == "$4,200"
    # the article spans, plus span 0: the byline naming the publisher
    assert [s for _, s in passthrough_checks] == [[0, 1, 2, 3], [0, 1, 2, 3]]

    stub = Stub({"facts": [fact_item()]})
    got = ex.extract(source(), call=stub, prior_facts=[Fact("f3", "x", "event", [1]),
                                                       Fact("f7", "y", "event", [2])])
    assert [f.id for f in got] == ["f8"]


def test_failed_facts_are_returned_for_eval_mining():
    stub = Stub({"facts": [fact_item(), fact_item("An invented price of $9.", [2])]})
    got = ex.extract(source(), call=stub)
    assert [f.ok for f in got] == [True, False]
    assert got[1].checks["figure_provenance"]["blocking"] is True


def test_quote_fields_are_kept_and_empty_quote_is_none():
    stub = Stub({"facts": [fact_item("Ada Moss said the arm was built for small shops.", [3], kind="quote",
                                     quote="built for small shops", speaker="Ada Moss"),
                           fact_item(quote="", speaker="")]})
    got = ex.extract(source(), call=stub)
    assert (got[0].quote, got[0].speaker) == ("built for small shops", "Ada Moss")
    assert (got[1].quote, got[1].speaker) == (None, None)


def test_long_article_is_cut_at_the_budget_and_the_cut_is_recorded(monkeypatch):
    monkeypatch.setattr(ex, "SPAN_TOKEN_BUDGET", 60)
    many = [Span(i, f"Sentence number {i} says something about the arm and its price.")
            for i in range(1, 41)]
    stub = Stub({"facts": [fact_item()]})
    got = ex.extract(source(many), call=stub)
    shown = span_enum(stub.calls[0]["schema"])
    assert 1 < len(shown) < 40 and shown == list(range(1, len(shown) + 1))
    user = stub.calls[0]["messages"][-1]["content"]
    assert f"Only sentences 1 to {shown[-1]} of 40 are shown" in user
    note = got[0].checks["span_budget"]
    assert note["blocking"] is False and note["total_spans"] == 40 and note["shown_through"] == shown[-1]


def test_short_article_has_no_budget_note():
    got = ex.extract(source(), call=Stub({"facts": [fact_item()]}))
    assert "span_budget" not in got[0].checks


def test_first_attempt_bad_json_is_redrafted_once():
    stub = Stub(gateway.BadJSON("nope", "{"), {"facts": [fact_item()]})
    got = ex.extract(source(), call=stub)
    assert len(got) == 1 and len(stub.calls) == 2
    assert "rejected (bad_json)" in stub.calls[1]["messages"][-1]["content"]


def test_two_bad_attempts_raise():
    stub = Stub(gateway.Truncated("cut"), gateway.SchemaViolation(["x"], {}))
    with pytest.raises(gateway.SchemaViolation):
        ex.extract(source(), call=stub)


def test_transport_faults_are_not_retried_here():
    stub = Stub(gateway.BudgetExhausted(3, gateway.EmptyResponse("empty")))
    with pytest.raises(gateway.BudgetExhausted):
        ex.extract(source(), call=stub)
    assert len(stub.calls) == 1


def test_no_spans_no_call():
    stub = Stub()
    assert ex.extract(source([]), call=stub) == []
    assert stub.calls == []


def test_real_fact_checks_fail_an_unsourced_figure(monkeypatch):
    from hyperfeed.checks import facts as fact_checks
    monkeypatch.setattr(ex, "_check_fact", fact_checks.check_fact)
    stub = Stub({"facts": [
        fact_item(),
        fact_item("The arm costs $4,200.", [2], kind="figure", names=[],
                  figures=[{"value": "$4,200", "unit": "USD", "name": "arm"}]),
        fact_item("The arm costs $9,999.", [2], kind="figure", names=[],
                  figures=[{"value": "$9,999", "unit": "USD", "name": "arm"}])]})
    got = ex.extract(source(), call=stub)
    assert [f.ok for f in got] == [True, True, False], [f.checks for f in got]
    assert got[2].checks["figures"]["ok"] is False


QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')


def test_prompt_has_no_worked_examples():
    stub = Stub({"facts": []})
    ex.extract(source(), call=stub)
    system = stub.calls[0]["messages"][0]["content"]
    assert QUOTED.findall(system) == []
    for marker in ("for example", "e.g.", "such as", "for instance"):
        assert marker not in system.lower()


@pytest.mark.live
def test_live_extract_schema_is_accepted():
    from hyperfeed.text import spans as spanizer

    text = ("Lakeside Library said on Tuesday it will open a tool lending shelf in May. "
            "The shelf will hold 40 tools, the library said.")
    src = Source("https://example.test/lib", "Library to lend tools", "example.test",
                 "2026-12-01", text, spanizer.spans(text))
    got = ex.extract(src)
    print([(f.id, f.ok, f.kind, f.status, f.span_ids, f.text) for f in got])
    assert got and all(set(f.span_ids) <= {1, 2} for f in got)


def test_attribution_rules_name_the_publisher_the_author_and_the_customer():
    # Baseline 5: "Asana says" for OpenAI's narration of its Asana customer
    # story, "The Guardian argues" for a signed column, "Google notes" where
    # Ars spoke in its own voice.
    system = " ".join(ex.SYSTEM_PROMPT.lower().split())
    assert "we, us and our are that publisher" in system
    assert "customers or its partners" in system and "attribute the fact to the publisher" in system
    assert "never names the article or the post as a speaker" in system
    assert "never fold the article's own judgment into a fact credited to someone else" in system
    assert "author the article names" in system
    assert "never add a" in system
