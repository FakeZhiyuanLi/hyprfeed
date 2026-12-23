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
    """The first of span_ids states the fact, the others give its meanings."""
    item = {"text": text, "kind": "event", "span_id": span_ids[0], "status": "announced",
            "names": ["Harbor Robotics", "Tern 3"], "figures": [], "quote": None, "speaker": None,
            "role": "event", "voice": "none", "attribution": "", "limits": [],
            "means": [{"word": "it", "is": "x", "span_id": s} for s in span_ids[1:]]}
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
        if name == "extract_facts" and isinstance(reply, dict) and "article" not in reply:
            reply = {"article": "news", **reply}
        if name == "extract_facts" and isinstance(reply, dict) and "people" not in reply:
            reply = {**reply, "people": []}
        # Every reply a stub hands back must satisfy the schema it was given.
        assert gateway.validate(reply, schema) == [], gateway.validate(reply, schema)
        return reply


@pytest.fixture(autouse=True)
def passthrough_checks(monkeypatch):
    seen = []

    def check(fact, spans, first_party=False):
        seen.append((fact.id, sorted(spans)))
        if "invented" in fact.text:
            fact.ok = False
            fact.checks["figure_provenance"] = {"blocking": True, "detail": "not in spans"}
        return fact

    monkeypatch.setattr(ex, "_check_fact", check)
    return seen


def span_enum(schema):
    return schema["properties"]["facts"]["items"]["properties"]["span_id"]["enum"]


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
    assert gateway.validate({"article": "news", "facts": [fact_item(span_ids=[4])]}, schema)
    assert gateway.validate({"article": "news", "facts": [dict(fact_item(), span_id=[1, 2])]}, schema)
    assert gateway.validate({"article": "news", "facts": [fact_item(span_ids=[3])],
                             "people": []}, schema) == []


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
                  figures=[{"value": "$9,999", "unit": "USD", "name": "arm"}])]},
        {"facts": []})
    got = ex.extract(source(), call=stub)
    assert [f.ok for f in got] == [True, True, False], [f.checks for f in got]
    assert got[2].checks["figures"]["ok"] is False
    assert "not in the cited spans" in stub.calls[1]["messages"][-1]["content"]


def test_a_figure_from_another_sentence_is_kept_once_that_sentence_is_cited(real_checks):
    both = "Harbor Robotics will ship the Tern 3 arm, which costs $4,200, in March."
    stub = Stub({"facts": [fact_item(both, [1])]},
                {"facts": [dict(fact_item(both, [1, 2]), replaces=1)]})
    got = ex.extract(source(), call=stub)
    assert got[0].ok and got[0].span_ids == [1, 2], got[0].checks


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
    assert "customers or its partners" in system and "credited to the publisher" in system
    assert "never names the article or the post as a speaker" in system
    assert "never fold the article's own judgment into a fact credited to someone else" in system
    assert "attributed to the author on the author line" in system
    assert "never add a" in system


# ------------------------------------------------- voice and the redraft

ARS = [Span(1, "Today, Apple announced two new chips: the M6, and the M5 Ultra, now the "
               "most powerful chip in the lineup for most things."),
       Span(2, "Apple claims the M6 is up to 40 percent faster than the M4."),
       Span(3, "The experience changed which projects the company believes are practical.")]


def ars(outlet="Ars Technica"):
    return Source("https://example.test/mac", "Apple leans into local AI", outlet,
                  "2026-12-01", " ".join(s.text for s in ARS), list(ARS))


@pytest.fixture
def real_checks(monkeypatch):
    from hyperfeed.checks import facts as fact_checks
    monkeypatch.setattr(ex, "_check_fact", lambda f, spans, first_party=False:
                        fact_checks.check_fact(f, spans, first_party=first_party))


def test_schema_asks_for_the_article_kind_first_and_a_voice_on_every_fact():
    from hyperfeed.records import ARTICLE_KINDS, VOICES
    schema = ex.facts_schema([1, 2])
    assert list(schema["properties"])[0] == "article"
    assert schema["properties"]["article"]["enum"] == list(ARTICLE_KINDS)
    assert "article" in schema["required"]
    item = schema["properties"]["facts"]["items"]
    assert item["properties"]["voice"]["enum"] == list(VOICES) and "voice" in item["required"]


def test_a_quote_with_no_attribution_is_credited_to_its_speaker():
    stub = Stub({"facts": [fact_item("Ada Moss said the arm was built for small shops.", [3],
                                     kind="quote", quote="built for small shops",
                                     speaker="Ada Moss", voice="quoted")]})
    got = ex.extract(source(), call=stub)
    assert (got[0].voice, got[0].attribution) == ("quoted", "Ada Moss")


def test_a_first_party_figure_left_in_no_voice_is_the_publishers():
    # Baseline 6: "Testing found ... roughly 82% cost reduction" shipped
    # uncredited from OpenAI's own post in all three samples.
    figure = fact_item("The Tern 3 arm costs $4,200.", [2], kind="figure",
                       figures=[{"value": "$4,200", "unit": "USD", "name": "Tern 3"}])
    claim = fact_item("The arm was built for small shops.", [3], kind="claim")
    customer = fact_item("Harbor Robotics will ship the Tern 3 arm in March.")
    own = fact_item("Example.test will ship the Tern 3 arm in March.")
    stub = Stub({"article": "first_party", "facts": [figure, claim, customer, own]})
    got = ex.extract(source(), call=stub)
    # A customer's achievement is the publisher's claim; the publisher's
    # report of its own doing, opening on its name, stays plain.
    assert [(f.voice, f.attribution) for f in got] == [
        ("publisher", "example.test"), ("publisher", "example.test"),
        ("publisher", "example.test"), ("none", "")]
    stub = Stub({"article": "news", "facts": [figure]})
    assert ex.extract(source(), call=stub)[0].voice == "none"


def test_a_misattributed_fact_is_sent_back_once_and_the_correction_keeps_its_id(real_checks):
    # Baseline 6's Mac story: "Apple says the M5 Ultra is now the most
    # powerful chip", where Ars Technica said it.
    wrong = fact_item("Apple says the M5 Ultra is now the most powerful chip in the lineup "
                      "for most things.", [1], kind="claim", names=["Apple", "M5 Ultra"],
                      status="n/a", voice="speech", attribution="Apple")
    right = fact_item("Apple claims the M6 is up to 40 percent faster than the M4.", [2],
                      kind="claim", names=["Apple", "M6", "M4"], status="n/a",
                      voice="speech", attribution="Apple",
                      figures=[{"value": "40 percent", "unit": "%", "name": "M6"}])
    fixed = dict(wrong, text="The M5 Ultra is now the most powerful chip in the lineup for "
                 "most things.", names=["M5 Ultra"], voice="none", attribution="", replaces=1)
    stub = Stub({"facts": [wrong, right]}, {"facts": [fixed]})
    got = ex.extract(ars(), call=stub)
    assert [c["name"] for c in stub.calls] == ["extract_facts", "extract_redraft"]
    redraft = stub.calls[1]
    assert redraft["messages"][-2]["role"] == "assistant"
    assert "1: voice" in redraft["messages"][-1]["content"]
    assert redraft["schema"]["properties"]["facts"]["items"]["properties"]["replaces"]["enum"] == [1]
    assert [f.id for f in got] == ["f1", "f2"]
    assert (got[0].voice, got[0].attribution) == ("none", "")
    assert got[0].checks["voice"]["ok"] and got[0].checks["redraft"]["ok"]
    assert got[1].checks["voice"]["ok"] and "redraft" not in got[1].checks


def test_nothing_to_correct_makes_no_redraft_call(real_checks):
    right = fact_item("Apple claims the M6 is up to 40 percent faster than the M4.", [2],
                      kind="claim", names=["Apple", "M6", "M4"], status="n/a",
                      voice="speech", attribution="Apple",
                      figures=[{"value": "40 percent", "unit": "%", "name": "M6"}])
    stub = Stub({"facts": [right]})
    ex.extract(ars(), call=stub)
    assert len(stub.calls) == 1


def test_an_uncorrected_voice_is_kept_and_an_uncorrected_reference_is_withheld(real_checks):
    wrong = fact_item("Apple says the M5 Ultra is now the most powerful chip in the lineup "
                      "for most things.", [1], kind="claim", names=["Apple", "M5 Ultra"],
                      status="n/a", voice="speech", attribution="Apple")
    orphan = fact_item("That claim was later changed quite quietly.", [3], kind="claim",
                       names=[], status="n/a")
    # The redraft repeats the same mistakes: nothing it returns is kept.
    stub = Stub({"facts": [wrong, orphan]},
                {"facts": [dict(wrong, replaces=1), dict(orphan, replaces=2)]})
    got = ex.extract(ars(), call=stub)
    assert got[0].ok and not got[0].checks["voice"]["ok"]          # advisory: kept
    assert not got[1].ok and not got[1].checks["references"]["ok"]  # blocking: withheld
    assert not got[0].checks["redraft"]["ok"] and not got[1].checks["redraft"]["ok"]


def test_bad_output_on_the_redraft_keeps_the_originals(real_checks):
    wrong = fact_item("Apple says the M5 Ultra is now the most powerful chip in the lineup "
                      "for most things.", [1], kind="claim", names=["Apple", "M5 Ultra"],
                      status="n/a", voice="speech", attribution="Apple")
    stub = Stub({"facts": [wrong]}, gateway.Truncated("cut"))
    got = ex.extract(ars(), call=stub)
    assert got[0].attribution == "Apple" and len(stub.calls) == 2


def test_a_customer_narrated_by_the_publisher_is_not_its_speaker(real_checks):
    # Baseline 6: "Asana says ..." for "the company believes" in OpenAI's
    # own customer story.
    fact = fact_item("Asana believes the projects are practical.", [3], kind="claim",
                     names=["Asana"], status="n/a", voice="speech", attribution="Asana")
    stub = Stub({"article": "first_party", "facts": [fact]},
                {"facts": [dict(fact, voice="publisher", attribution="OpenAI", replaces=1)]})
    got = ex.extract(ars(outlet="OpenAI"), call=stub)
    assert (got[0].voice, got[0].attribution) == ("publisher", "OpenAI")


def test_the_prompt_defines_the_voices_and_the_stakes():
    system = " ".join(ex.SYSTEM_PROMPT.lower().split())
    for v in ("quoted:", "speech:", "publisher:", "none:"):
        assert v in system
    assert "even one named in the same sentence" in system
    assert "stands on its own" in system
    assert "why it is news now" in system



def test_what_a_fact_leans_on_is_worked_out_before_its_text_and_cited():
    """Baseline 9 copied "the incident" and dropped "apparently": told the
    rule alone, the extractor went on doing it. The reply now says what such
    words mean, and what limits the claim, before it writes the text."""
    item = ex.facts_schema([1, 2])["properties"]["facts"]["items"]
    order = list(item["properties"])
    assert item["properties"]["span_id"]["type"] == "integer"     # one sentence, one fact
    assert order.index("means") < order.index("limits") < order.index("text")
    assert {"means", "limits"} <= set(item["required"])
    fact = fact_item("Harbor Robotics says the Tern 3 arm costs $4,200.", span_ids=[2],
                     means=[{"word": "The arm", "is": "the Tern 3 arm", "span_id": 1},
                            {"word": "the company", "is": "Harbor Robotics", "span_id": 1}])
    got = ex.extract(source(), call=Stub({"facts": [fact]}))
    assert got[0].span_ids == [2, 1]        # the sentence that names it is cited too
    assert got[0].checks["read"]["means"][0]["is"] == "the Tern 3 arm"


def test_a_fact_listed_twice_is_one_fact():
    price = fact_item("The Tern 3 arm costs $4,200.", [2])
    got = ex.extract(source(), call=Stub({"facts": [fact_item(), price, fact_item()]}))
    assert [(f.id, f.span_ids) for f in got] == [("f1", [1]), ("f2", [2])]


def test_of_a_fact_listed_twice_the_copy_that_passed_is_kept(real_checks):
    text = "The Tern 3 arm costs $4,200."
    figures = [{"value": "$4,200", "unit": "USD", "name": "Tern 3"}]
    wrong, right = (fact_item(text, [n], kind="figure", status="n/a", names=["Tern 3"], figures=figures)
                    for n in (1, 2))
    got = ex.extract(source(), call=Stub({"facts": [wrong, right]}, {"facts": []}))
    assert [(f.ok, f.span_ids) for f in got] == [(True, [2])]


def test_a_transport_fault_on_the_redraft_keeps_the_first_reply(real_checks):
    wrong = fact_item("Apple says the M5 Ultra is now the most powerful chip in the lineup "
                      "for most things.", [1], kind="claim", names=["Apple", "M5 Ultra"],
                      status="n/a", voice="speech", attribution="Apple")
    ok = fact_item("Apple claims the M6 is up to 40 percent faster than the M4.", [2],
                   kind="claim", names=["Apple", "M6", "M4"], status="n/a",
                   voice="speech", attribution="Apple",
                   figures=[{"value": "40 percent", "unit": "%", "name": "M6"}])
    stub = Stub({"facts": [wrong, ok]}, gateway.TransportFault("connection reset by peer"))
    got = ex.extract(ars(), call=stub)
    assert [f.id for f in got] == ["f1", "f2"] and got[1].ok
    assert "redraft not run (transport" in got[0].checks["redraft"]["detail"]


def test_a_correction_that_drops_a_credit_the_source_shows_is_not_used(real_checks):
    spans = [Span(1, "The piece quotes James Maynard, who has won the Fields Medal, the highest "
                     "prize in mathematics, who said he has been soul-searching.")]
    src = Source("https://example.test/math", "AI and maths", "Quanta", "2026-12-01",
                 spans[0].text, spans)
    right = fact_item("James Maynard said he has been soul-searching.", [1], kind="claim",
                      names=["James Maynard"], status="n/a", voice="speech",
                      attribution="James Maynard")
    gone = dict(right, text="Fields Medal winner James Maynard has been soul-searching.",
                voice="none", attribution="", replaces=1)
    stub = Stub({"facts": [right]}, {"facts": [gone]})
    got = ex.extract(src, call=stub)
    # The voice check misfires on the nested appositive and sends it back.
    assert [c["name"] for c in stub.calls] == ["extract_facts", "extract_redraft"]
    assert (got[0].voice, got[0].attribution) == ("speech", "James Maynard")
    assert got[0].checks["redraft"]["detail"] == "kept after a failed redraft"



def test_the_redraft_ask_has_no_worked_examples_and_no_length_target(real_checks):
    wrong = fact_item("Apple says the M5 Ultra is now the most powerful chip in the lineup "
                      "for most things.", [1], kind="claim", names=["Apple", "M5 Ultra"],
                      status="n/a", voice="speech", attribution="Apple")
    stub = Stub({"facts": [wrong]}, {"facts": []})
    ex.extract(ars(), call=stub)
    ask = stub.calls[1]["messages"][-1]["content"]
    text = ask[:ask.index("[")] + ask[ask.rindex("]") + 1:]     # minus the data
    low = text.lower()
    assert '"' not in text and "\u201c" not in text
    for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
        assert marker not in low
    assert not re.search(r"\b(words?|seconds?|minutes?|at least)\b", low), text
