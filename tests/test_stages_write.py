"""write_variant: offered ids, the sentence ceiling, the redraft, the drop."""

from __future__ import annotations

import re

import pytest

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import SENTENCE_TYPES, Fact, Source, Span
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
    # The headline ceiling is checked after the reply, never by the schema.
    assert gateway.validate(reply(headline="x" * 121), schema) == []
    assert wr.headline_problem("x" * 121) and not wr.headline_problem("x" * 120)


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
        {"text": "Harbor said in March it would ship.", "type": "fact", "fact_ids": ["f1", "f2"]},
        {"text": "Ada Moss said it was built for small shops.", "type": "fact", "fact_ids": ["f4"]}])
    one_recap = reply(sentences=[
        {"text": "The arm now costs $4,200.", "type": "fact", "fact_ids": ["f2"]},
        {"text": "Ada Moss said it was built for small shops.", "type": "fact", "fact_ids": ["f4"]}],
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



def test_repair_prompts_have_no_worked_examples_and_no_length_target():
    # The page and credit repairs are prompts too (review of 344af89).
    for text in (wr.PAGE_REPAIR, wr.CREDIT_REPAIR):
        assert QUOTED.findall(text) == [], QUOTED.findall(text)
        low = text.lower()
        for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
            assert marker not in low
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


def test_a_fact_tag_says_credited_to_and_never_says():
    # The tag names who the claim is credited to, not a verb: "says X" came
    # back as "X says" for what the article had X believe or hope.
    f = Fact("f1", "Asana believes it can.", "claim", [1], attribution="Asana")
    assert "credited to Asana" in wr.fact_lines([f], set()) and "says" not in wr.fact_lines([f], set())


# ------------------------------------------------------------- the page

CREDITED = [
    Fact("f1", "Kiro now offers the GPT-5.6 models.", "event", [1], status="available"),
    Fact("f2", "Testing found GPT-5.6 Terra completed tasks at roughly 82% lower cost.",
         "figure", [2], voice="publisher", attribution="OpenAI"),
]


def page(headline="Kiro now offers the GPT-5.6 models",
         bullet="Testing found GPT-5.6 Terra cut costs by roughly 82%."):
    return reply(headline=headline,
                 bullets=[{"text": bullet, "fact_ids": ["f2"]}],
                 sentences=[{"text": "Kiro now offers the GPT-5.6 models.", "type": "fact",
                             "fact_ids": ["f1"]},
                            {"text": "OpenAI says its testing found GPT-5.6 Terra completed "
                                     "tasks at roughly 82% lower cost.", "type": "fact",
                             "fact_ids": ["f2"]}])


def test_the_headline_has_no_length_in_the_schema():
    # A maxLength made the decoder stop mid-word: "...$500 billion in compute-as-".
    assert "maxLength" not in wr.variant_schema(["f1"])["properties"]["headline"]


def test_a_long_headline_is_repaired_in_place_and_the_story_is_kept():
    long_ = "Harbor Robotics will ship the Tern 3 arm in March " + "and more " * 12
    fixed = {"headline": "Harbor ships the Tern 3 in March",
             "bullets": [{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]}]}
    stub = Stub(reply(headline=long_.strip()), fixed)
    v = wr.write_variant("s1", "full", FACTS, title="Harbor ships Tern 3", call=stub)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_page"]
    assert v.headline == "Harbor ships the Tern 3 in March"
    assert [s.text for s in v.sentences][0] == "Harbor Robotics will ship the Tern 3 arm in March."
    assert "headline is" in stub.calls[1]["messages"][-1]["content"]
    assert "sentences" not in stub.calls[1]["schema"]["properties"]


def test_a_headline_still_long_after_the_repair_ships_whole_never_cut():
    long_ = ("Harbor Robotics will ship the Tern 3 arm in March " + "and more " * 12).strip()
    stub = Stub(reply(headline=long_), {"headline": long_ + " still", "bullets": []})
    v = wr.write_variant("s1", "full", FACTS, title="Harbor ships Tern 3", call=stub)
    assert v.headline == long_ and not v.dropped
    assert v.detail.startswith("page: the headline is")


def test_a_bullet_stating_a_credited_claim_must_name_whose_it_is():
    # Baseline 6, Kiro: "Testing found ... roughly 82% cost reduction" on the
    # page with no credit while the spoken line said "OpenAI says".
    fixed = {"headline": "Kiro now offers the GPT-5.6 models",
             "bullets": [{"text": "OpenAI says its testing found GPT-5.6 Terra cut costs by "
                                  "roughly 82%.", "fact_ids": ["f2"]}]}
    stub = Stub(page(), fixed)
    v = wr.write_variant("s1", "full", CREDITED, title="GPT-5.6 in Kiro", call=stub)
    assert "bullet 1 states f2 without naming OpenAI" in stub.calls[1]["messages"][-1]["content"]
    assert v.bullets[0].text.startswith("OpenAI says") and not v.detail


def test_a_page_that_credits_its_claims_needs_no_repair():
    stub = Stub(page(bullet="OpenAI's testing found GPT-5.6 Terra cut costs by roughly 82%."))
    wr.write_variant("s1", "full", CREDITED, title="GPT-5.6 in Kiro", call=stub)
    assert len(stub.calls) == 1


def test_a_headline_stating_a_credited_figure_must_name_whose_it_is():
    assert wr.credit_problems("GPT-5.6 Terra cuts costs by roughly 82%", [],
                              {f.id: f for f in CREDITED})
    assert not wr.credit_problems("OpenAI says GPT-5.6 Terra cuts costs by roughly 82%", [],
                                  {f.id: f for f in CREDITED})
    # An uncredited fact needs no credit.
    plain = [Fact("f2", "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "figure", [2])]
    assert not wr.credit_problems("GPT-5.6 Terra cuts costs by roughly 82%", [],
                                  {f.id: f for f in plain})


def test_a_repair_that_does_not_help_is_not_used():
    stub = Stub(page(), {"headline": "x", "bullets": [{"text": "Costs fell roughly 82%.",
                                                       "fact_ids": ["f2"]}]})
    v = wr.write_variant("s1", "full", CREDITED, title="GPT-5.6 in Kiro", call=stub)
    assert v.headline == "Kiro now offers the GPT-5.6 models"
    assert v.detail.startswith("page: bullet 1 states f2")


def test_bad_output_on_the_page_repair_keeps_the_draft():
    stub = Stub(page(), gateway.Truncated("cut"))
    v = wr.write_variant("s1", "full", CREDITED, title="GPT-5.6 in Kiro", call=stub)
    assert not v.dropped and v.bullets[0].text.startswith("Testing found")


def test_fact_tags_carry_the_voice():
    lines = wr.fact_lines(CREDITED + [FACTS[3]], set())
    assert "f2 (role detail; figure; status n/a; voice publisher, credited to OpenAI)" in lines
    assert "voice quoted, credited to Ada Moss" in lines
    assert "f1 (role detail; event; status available):" in lines


def test_a_run_of_uncredited_vendor_claims_is_credited_in_place():
    # Trial 2, QAH: eight spoken lines of Multiverse Computing's own results
    # stated as fact. fix7/frame: a credit reaches the lines that go straight
    # on in the same voice, and a line in another voice ends that run.
    facts = [Fact("f1", "Kiro now offers the GPT-5.6 models.", "event", [1], status="available"),
             Fact("f2", "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "figure", [2],
                  voice="publisher", attribution="OpenAI"),
             Fact("f3", "GPT-5.6 delivers more useful work from every token.", "claim", [3],
                  voice="publisher", attribution="OpenAI")]
    sentences = [{"text": "Kiro now offers the GPT-5.6 models.", "type": "fact", "fact_ids": ["f1"]},
                 {"text": "OpenAI says GPT-5.6 Terra completed tasks at roughly 82% lower cost.",
                  "type": "fact", "fact_ids": ["f2"]},
                 {"text": "GPT-5.6 delivers more useful work from every token.", "type": "fact",
                  "fact_ids": ["f3"]},
                 {"text": "Kiro now offers the GPT-5.6 models to everyone.", "type": "fact",
                  "fact_ids": ["f1"]},
                 {"text": "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "type": "fact",
                  "fact_ids": ["f2"]}]
    draft = reply(headline="Kiro now offers the GPT-5.6 models", bullets=[], sentences=sentences)
    fixed = {"sentences": [{"index": 4, "text": "OpenAI says Terra did it at roughly 82% lower cost."}]}
    stub = Stub(draft, fixed)
    v = wr.write_variant("s1", "full", facts, title="GPT-5.6 in Kiro", call=stub)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_credit"]
    enum = stub.calls[1]["schema"]["properties"]["sentences"]["items"]["properties"]["index"]["enum"]
    assert enum == [4], "sentence 2 goes on in OpenAI's voice; sentence 3 ends that run"
    assert v.sentences[4].text.startswith("OpenAI says") and v.sentences[2].text.startswith("GPT")
    assert not v.detail


def test_a_credit_rewrite_that_names_no_one_is_not_used():
    facts = [Fact("f2", "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "figure", [2],
                  voice="publisher", attribution="OpenAI")]
    draft = reply(headline="GPT-5.6 Terra is cheaper", bullets=[], sentences=[
        {"text": "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "type": "fact",
         "fact_ids": ["f2"]}])
    stub = Stub(draft, {"headline": "OpenAI says GPT-5.6 Terra is cheaper", "bullets": []},
                {"sentences": [{"index": 0, "text": "Terra was cheaper."}]})
    v = wr.write_variant("s1", "full", facts, title="GPT-5.6 in Kiro", call=stub)
    assert v.sentences[0].text.startswith("GPT-5.6 Terra completed")
    assert "sentence 0 states f2 as fact" in v.detail


def test_a_party_inside_a_product_name_is_not_a_credit():
    # Trial 3: "Asana completed ... using OpenAI Codex" passed as naming OpenAI.
    assert not wr.names_party("Asana finished the work using OpenAI Codex.", "OpenAI")
    assert wr.names_party("OpenAI says Asana finished the work.", "OpenAI")
    assert wr.names_party("According to OpenAI's post, Asana finished.", "OpenAI")
    assert wr.names_party("The ONS said prices rose.", "Office for National Statistics")


def test_a_noun_or_participle_is_not_a_credit():
    facts = {"f1": Fact("f1", "Asana finished work it had expected to take five years.", "claim",
                        [1], voice="publisher", attribution="OpenAI")}
    assert wr.credit_problems("Asana finished work it had expected to take five years", [], facts)
    assert wr.credit_problems("", [("Costs beat Asana's estimate.", ["f1"])], facts)


def test_a_credit_to_the_wrong_party_does_not_satisfy_credit_carry():
    # Trial 4: the page repair wrote "Asana says ..." over OpenAI's narration.
    facts = {"f9": Fact("f9", "The experience changed which projects Asana believes are practical.",
                        "claim", [18], voice="publisher", attribution="OpenAI")}
    assert wr.credit_problems("", [("Asana says the experience changed which projects are "
                                    "practical.", ["f9"])], facts)
    assert not wr.credit_problems("", [("OpenAI says the experience changed which projects "
                                        "Asana believes are practical.", ["f9"])], facts)
    # Trial 5: a believer named with an adverb is still not the party.
    assert wr.credit_problems("", [("Asana now believes different projects are practical.",
                                    ["f9"])], facts)
    # Read alone, "the company" names no one; nor does an outlet's credit.
    assert wr.credit_problems("", [("The company says the experience changed things.",
                                    ["f9"])], facts)
    assert wr.credit_problems("", [("The Verge says the experience changed which projects "
                                    "are practical.", ["f9"])], facts)



def test_a_referring_credit_in_speech_counts_only_after_the_party_is_named():
    facts = {"f2": Fact("f2", "Asana finished five years of work in two weeks.", "claim", [2],
                        voice="publisher", attribution="OpenAI")}
    after = [("OpenAI published a customer story.", "fact", []),
             ("The company says Asana finished five years of work in two weeks.", "fact", ["f2"])]
    assert wr.spoken_credit_problems(after, facts) == {}
    alone = [("Kiro now offers the models.", "fact", []),
             ("The company says Asana finished five years of work in two weeks.", "fact", ["f2"])]
    assert 1 in wr.spoken_credit_problems(alone, facts)
    later = [("OpenAI published a customer story.", "fact", []),
             ("Kiro now offers the models.", "fact", []),
             ("The company says Asana finished five years of work in two weeks.", "fact", ["f2"])]
    assert wr.spoken_credit_problems(later, facts) == {}
    # A title or an acronym the facts use is not another party.
    ft = {"f4": Fact("f4", "The FT reports the team was split up.", "claim", [1],
                     voice="speech", attribution="FT")}
    assert not wr.credit_problems("", [("The Financial Times says the team was split up.",
                                        ["f4"])], ft)
    faa = {"f9": Fact("f9", "Bryan Bedford said the system must be updated.", "claim", [1],
                      voice="speech", attribution="Bryan Bedford")}
    assert not wr.credit_problems("", [("The FAA Administrator told a House committee the "
                                        "system must be updated.", ["f9"])], faa)
    ttp = {"f7": Fact("f7", "Katie Paul, director of the Tech Transparency Project, says every "
                            "ad it saw sexualizes women.", "claim", [1], voice="speech",
                      attribution="Katie Paul")}
    assert not wr.credit_problems("", [("The Tech Transparency Project says every ad it saw "
                                        "sexualizes women.", ["f7"])], ttp)
    shop = {"f7": Fact("f7", "Javed Shafi hopes nobody tries to destroy the artwork.", "claim",
                       [1], voice="speech", attribution="Javed Shafi")}
    assert not wr.credit_problems("", [("The shop owner says he hopes nobody tries to destroy "
                                        "the artwork.", ["f7"])], shop)
    verge = [("The Verge says Asana finished five years of work in two weeks.", "fact", ["f2"])]
    assert 0 in wr.spoken_credit_problems(verge, facts)


def test_a_transport_fault_on_a_repair_keeps_the_draft():
    long_ = ("Harbor Robotics will ship the Tern 3 arm in March " + "and more " * 12).strip()
    stub = Stub(reply(headline=long_), gateway.TransportFault("connection reset by peer"))
    v = wr.write_variant("s1", "full", FACTS, title="Harbor ships Tern 3", call=stub)
    assert not v.dropped and v.headline == long_
    assert "page repair not run (transport" in v.detail
    facts = [Fact("f2", "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "figure", [2],
                  voice="publisher", attribution="OpenAI")]
    draft = reply(headline="OpenAI says Terra is cheaper", bullets=[], sentences=[
        {"text": "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "type": "fact",
         "fact_ids": ["f2"]}])
    stub = Stub(draft, gateway.TransportFault("connection reset by peer"))
    v = wr.write_variant("s1", "full", facts, title="GPT-5.6 in Kiro", call=stub)
    assert not v.dropped and "credit repair not run (transport" in v.detail
    with pytest.raises(gateway.ConfigError):
        wr.write_variant("s1", "full", facts, title="GPT-5.6 in Kiro",
                         call=Stub(draft, gateway.ConfigError("no model")))


def test_a_page_repair_that_deletes_a_bullet_is_not_used():
    facts = [Fact("f1", "Kiro now offers the GPT-5.6 models.", "event", [1], status="available"),
             Fact("f2", "GPT-5.6 Terra completed tasks at roughly 82% lower cost.", "figure", [2],
                  voice="publisher", attribution="OpenAI")]
    draft = reply(headline="Kiro now offers the GPT-5.6 models",
                  bullets=[{"text": "GPT-5.6 Terra cut costs by roughly 82%.", "fact_ids": ["f2"]},
                           {"text": "Kiro now offers the GPT-5.6 models.", "fact_ids": ["f1"]}],
                  sentences=[{"text": "Kiro now offers the GPT-5.6 models.", "type": "fact",
                              "fact_ids": ["f1"]},
                             {"text": "OpenAI says GPT-5.6 Terra completed tasks at roughly 82% "
                                      "lower cost.", "type": "fact", "fact_ids": ["f2"]}])
    stub = Stub(draft, {"headline": "Kiro now offers the GPT-5.6 models", "bullets": []})
    v = wr.write_variant("s1", "full", facts, title="GPT-5.6 in Kiro", call=stub)
    assert [b.text for b in v.bullets] == ["GPT-5.6 Terra cut costs by roughly 82%.",
                                           "Kiro now offers the GPT-5.6 models."]



def test_a_sentence_that_is_not_one_earns_the_redraft():
    # Trial 5, Mac: one spoken "sentence" reading "type", citing eight facts.
    bad = reply(sentences=[{"text": "type", "type": "fact", "fact_ids": ["f1"]}])
    stub = Stub(bad, reply())
    v = wr.write_variant("s1", "full", FACTS, title="Harbor ships Tern 3", call=stub)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_full"]
    assert "not a spoken sentence" in stub.calls[1]["messages"][-1]["content"]
    assert not v.dropped and v.sentences[0].text != "type"


# ------------------------------------------------------------- the brief

ARTICLE = Source("https://harbor.example/tern", "Harbor ships Tern 3", "Harbor News", "", "",
                 spans=[Span(1, "Harbor Robotics will ship the Tern 3 arm in March."),
                        Span(2, "Small shops had asked for a cheaper arm.")], genre="news")


def test_every_writer_call_carries_the_article_and_this_storys_ceiling():
    # The page repair too: a headline of 121 characters or more earns one.
    stub = Stub(reply(headline="Harbor " * 20), {"headline": "Harbor ships the Tern 3 in March",
                                                 "bullets": reply()["bullets"]})
    wr.write_variant("s1", "full", FACTS, title="T", call=stub, source=ARTICLE)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_page"]
    for c in stub.calls:
        system, user = (m["content"] for m in c["messages"])
        assert user.startswith("Article:\n[1] Harbor Robotics")
        assert "[2] Small shops had asked for a cheaper arm." in user
        # Three checked facts: the ceiling told is the one the schema enforces.
        assert "room for 8 sentences" in system and "{ceiling}" not in system
    assert stub.calls[0]["schema"]["properties"]["sentences"]["maxItems"] == 8


def test_the_brief_says_what_the_listener_already_knows():
    for kind, knows, other in (("full", "knows nothing about this story", "earlier edition"),
                               ("update", "has heard this story in an earlier", "knows nothing")):
        stub = Stub(reply())
        wr.write_variant("s1", kind, FACTS, title="T", call=stub)
        system = " ".join(stub.calls[0]["messages"][0]["content"].split())
        assert knows in system and other not in system and "{" not in system


def test_a_credit_rewrite_cut_at_a_quotation_mark_is_not_used():
    draft = reply(sentences=reply()["sentences"][:1] + [
        {"text": "The arm is the safest machine on any shop floor.", "type": "fact", "fact_ids": ["f4"]}])
    for text, kept in (("Ada Moss said the arm is", draft["sentences"][1]["text"]),
                       ("Ada Moss said it is the safest on any shop floor.",) * 2):
        stub = Stub(draft, {"sentences": [{"index": 1, "text": text}]})
        v = wr.write_variant("s1", "full", FACTS, title="T", call=stub)
        assert stub.calls[1]["name"] == "write_credit" and v.sentences[1].text == kept


def test_the_brief_keeps_the_rules_no_check_can_enforce():
    low = " ".join(wr.SYSTEM_PROMPT.lower().split())
    for rule in ("rests on the facts you cite", "a claim that no fact carries is left out",
                 "with their hedges and limits", "planned is not done",
                 "say whose it is when that voice starts, and again when the speaker changes",
                 "cite every fact that a name or figure in the line comes from",
                 "credit no one the cited fact does not credit",
                 "an accusation names who makes it in its own sentence and comes with the answer",
                 "fact for any line that cites a fact or carries a name, a figure or a quotation",
                 "add no judgment, cause or significance of your own",
                 "the programme speaks it right after your first sentence"):
        assert rule in low, rule


def test_a_draft_too_thin_to_survive_verification_earns_the_redraft():
    # The trial's Meta glasses story: one sentence, dropped as unverifiable.
    one = reply(sentences=reply()["sentences"][:1])
    stub = Stub(one, reply())
    v = wr.write_variant("s1", "full", FACTS, title="T", call=stub)
    assert "only 1 of its sentences" in stub.calls[1]["messages"][-1]["content"]
    assert not v.dropped and len(v.sentences) == 3
    # A story with one checked fact cannot be asked for two.
    v = wr.write_variant("s1", "full", FACTS[:1], title="T", call=Stub(one))
    assert not v.dropped and len(v.sentences) == 1
