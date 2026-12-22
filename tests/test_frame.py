"""fix7/frame: how a spoken story credits its sources.

A story names its source when the source starts speaking and again only
when the speaker changes; a story whose source is one party's own account
(a vendor post, a customer story, a press release, a column) says so once,
in a frame spoken before the first sentence. Baseline 7 opened all ten lines
of asana-update with OpenAI says (listenability 2.67 -> 2.42). Also here:
times relative to the article's day, surnames credited before the full
name, and an allegation aired without the response the facts carry."""

from __future__ import annotations

import json
import re

import pytest

from hyperfeed.checks import spoken
from hyperfeed.checks.facts import check_fact
from hyperfeed.providers import gateway
from hyperfeed.records import Fact, Sentence, Source, Span, Variant, variant_from, to_dict
from hyperfeed.stages import verify as vf
from hyperfeed.stages import write as wr

ASANA = Source("https://openai.com/index/asana", "Asana cleared five years of work with Codex",
               "OpenAI", "", "", genre="customer_story")
NEWS = Source("https://www.propublica.org/article/x", "Schatz and Kao", "ProPublica", "", "",
              genre="news")


# ------------------------------------------------------------- the frame

def test_the_frame_party_comes_from_the_packet():
    assert spoken.frame_party(ASANA) == "OpenAI"
    assert spoken.frame_party(Source("u", "t", "Liquid AI", "", "", genre="vendor_post")) == "Liquid AI"
    assert spoken.frame_party(Source("u", "t", "ScienceDaily", "", "", genre="press_release",
                                     origin="Field Museum")) == "Field Museum"
    assert spoken.frame_party(Source("u", "t", "The Guardian", "", "", genre="opinion",
                                     author="Leander Schaerlaeckens")) == "Leander Schaerlaeckens"
    assert spoken.frame_party(Source("u", "t", "CalMatters", "", "", genre="opinion")) \
        == "the CalMatters opinion column"
    # News reporting on others, and an interview, take no frame.
    assert spoken.frame_party(NEWS) == ""
    assert spoken.frame_party(Source("u", "t", "The Verge", "", "", genre="interview")) == ""
    assert spoken.frame_party(None) == ""


@pytest.mark.parametrize("frame,ok", [
    ("This is OpenAI's own account, from a customer story about Asana.", True),
    ("What follows comes from a case study OpenAI published.", True),
    ("OpenAI says so.", False),                                        # no kind of piece
    ("This is Asana's own customer story.", False),                    # not the frame's party
    ("This is OpenAI's own post about 40 projects.", False),           # a figure
    ("This is OpenAI's customer story about Replit.", False),          # a name no fact gives
    ("OpenAI published a customer story. It says this.", False),      # two sentences
    ("In a customer story it published, OpenAI says", False),          # not a sentence
    ("This is OpenAI's own account of how Asana saved millions.", False),  # a claim of its own
])
def test_a_frame_is_checked_against_the_packet(frame, ok):
    got = spoken.frame_problems(frame, "OpenAI", "customer_story", ["Asana used Codex."])
    assert (got == []) is ok, got


def test_a_column_frame_names_the_columnist_and_the_column():
    assert spoken.frame_problems("This is an opinion column Leander Schaerlaeckens wrote for "
                                 "the Guardian.", "Leander Schaerlaeckens", "opinion",
                                 ["the Guardian"]) == []
    assert spoken.frame_problems("This is a Guardian news story.", "Leander Schaerlaeckens",
                                 "opinion", ["the Guardian"])


@pytest.mark.parametrize("party,genre", [("OpenAI", "customer_story"), ("Liquid AI", "vendor_post"),
                                         ("Field Museum", "press_release"),
                                         ("Leander Schaerlaeckens", "opinion"),
                                         ("the CalMatters opinion column", "opinion")])
def test_the_fallback_frame_passes_its_own_check(party, genre):
    frame = spoken.fallback_frame(party, genre)
    assert spoken.frame_problems(frame, party, genre, []) == [], frame


def test_compose_and_decompose():
    said = spoken.compose(FRAME, "The team removed Enzyme in two weeks.")
    assert said == FRAME + " The team removed Enzyme in two weeks."
    assert spoken.decompose(FRAME, said) == "The team removed Enzyme in two weeks."
    assert spoken.decompose(FRAME, "Asana removed Enzyme.") is None


@pytest.mark.parametrize("line,out", [
    ("OpenAI says Asana removed Enzyme.", "Asana removed Enzyme."),
    ("OpenAI says that Asana removed Enzyme.", "Asana removed Enzyme."),
    ("According to OpenAI, Asana removed Enzyme.", "Asana removed Enzyme."),
    ("Asana removed Enzyme, OpenAI says.", "Asana removed Enzyme."),
    ("Asana removed Enzyme, according to OpenAI.", "Asana removed Enzyme."),
    ("In two weeks, OpenAI says, Asana removed Enzyme.", "In two weeks, OpenAI says, Asana removed Enzyme."),
    ("In two weeks, OpenAI says Asana removed Enzyme.", "In two weeks, Asana removed Enzyme."),
    # The credit supplies a referent: keep it.
    ("OpenAI says it removed Enzyme.", "OpenAI says it removed Enzyme."),
    ("OpenAI says the company removed Enzyme.", "OpenAI says the company removed Enzyme."),
    # "that" was the subject, not the complementizer; and a credit that is
    # more than the party's name is not touched.
    ("Stampli says that was done in a week.", "Stampli says that was done in a week."),
    ("It ran, according to OpenAI (see the notes).", "It ran, according to OpenAI (see the notes)."),
    # Someone else's credit is not the frame's to take.
    ("Asana says it removed Enzyme.", "Asana says it removed Enzyme."),
    ("Ada Moss said the team moved fast.", "Ada Moss said the team moved fast."),
])
def test_a_credit_to_the_frame_party_is_left_to_the_frame(line, out):
    party = "Stampli" if line.startswith("Stampli") else "OpenAI"
    assert spoken.strip_frame_credit(line, party) == out


def test_the_frame_round_trips_in_a_stored_variant():
    v = Variant("s1", "full", ["f1"], frame="In its own post, OpenAI says", frame_party="OpenAI")
    assert variant_from(to_dict(v)) == v
    old = to_dict(Variant("s1", "full", ["f1"]))
    del old["frame"], old["frame_party"]
    assert variant_from(old).frame == ""


# ------------------------------------------------------------ deictic

@pytest.mark.parametrize("text,found", [
    ("Rates rise tomorrow, she said.", ["tomorrow"]),
    ("The club folded the week before last.", ["the week before last"]),
    ("Ads expand to 31 markets next week.", ["next week"]),
    ("Today, Apple announced a chip.", ["today"]),
    ("He told USA Today about it.", []),
    ("She appeared on The Tonight Show.", []),
    ("The plant opened last year.", []),
    ("Days earlier, the board met.", []),
])
def test_deictic_times(text, found):
    assert spoken.deictic_times(text) == found


def test_a_deictic_time_blocks_and_today_is_advisory():
    hard = vf._deictic_defects("The Bank decides on rates this week.")
    assert [(d.check, d.blocking) for d in hard] == [("deictic_time", True)]
    # "today" also means nowadays ("the recipe most teams use today").
    soft = vf._deictic_defects("The recipe most teams use today is QAT.")
    assert [(d.check, d.blocking) for d in soft] == [("deictic_time", False)]


# ------------------------------------------------------------- surnames

HART = Fact("f1", "Robert Hart thinks the paperwork runs to several hundred pages.", "claim",
            [1], voice="speech", attribution="Robert Hart")


def test_a_surname_credited_before_the_full_name_is_flagged():
    got = spoken.unintroduced_surnames(["Hart thinks the paperwork runs to pages."], [HART])
    assert list(got) == [0] and "Robert Hart" in got[0]
    assert spoken.unintroduced_surnames(
        ["Robert Hart, an AI reporter, says it is big.", "Hart thinks it runs to pages."],
        [HART]) == {}
    # ", said Zhao" and "according to Kao" are surname credits too.
    zhao = Fact("f2", "Yuchao Zhao said it was new.", "claim", [2], voice="speech",
                attribution="Yuchao Zhao")
    assert spoken.unintroduced_surnames(["Hard times force change, Zhao said."], [zhao])
    # A one-word organisation is not a surname.
    assert spoken.unintroduced_surnames(["OpenAI says it ran the tests."], [HART]) == {}


def test_missing_response():
    a = Fact("f1", "Kao alleged Schatz secured funding.", "claim", [1], role="allegation")
    r = Fact("f2", "Winer rejected the allegations.", "claim", [2], role="response")
    assert spoken.missing_response([["f1"]], [a, r]) == ["f2"]
    assert spoken.missing_response([["f1"], ["f2"]], [a, r]) == []
    assert spoken.missing_response([["f2"]], [a, r]) == []          # no allegation aired
    assert spoken.missing_response([["f1"]], [a]) == []             # no response to give
    r.ok = False
    assert spoken.missing_response([["f1"]], [a, r]) == []          # a failed fact is not offered


# ------------------------------------------------------------- the writer

class Stub:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append({"messages": messages, "schema": schema, "name": name})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        problems = gateway.validate(r, schema)
        if problems:
            raise gateway.SchemaViolation(problems, r)
        return r


OPENAI = [Fact(f"f{i}", t, "claim", [i], voice="publisher", attribution="OpenAI")
          for i, t in enumerate(["Asana removed Enzyme in two weeks with Codex.",
                                 "The work cost about $12,000.",
                                 "An engineer checked progress twice a day.",
                                 "Simpler instructions worked better."], 1)]


def draft(sentences, frame=None, headline="Asana removed Enzyme in two weeks, OpenAI says",
          bullets=()):
    r = {"headline": headline, "bullets": list(bullets),
         "sentences": [{"text": t, "type": "fact", "fact_ids": ids} for t, ids in sentences]}
    if frame is not None:
        r["source_frame"] = frame
    return r


FRAME = "This is OpenAI's own account, from a customer story about Asana."


def test_a_framed_story_needs_no_credit_per_line():
    lines = [("OpenAI says Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"]),
             ("An engineer checked progress twice a day, OpenAI says.", ["f3"]),
             ("Simpler instructions worked better.", ["f4"])]
    stub = Stub(draft(lines, FRAME, bullets=[]))
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=stub, source=ASANA)
    assert [c["name"] for c in stub.calls] == ["write_full"], v.detail
    assert v.frame == FRAME and v.frame_party == "OpenAI"
    # The frame says OpenAI's credit once: no line repeats it.
    assert [s.text for s in v.sentences] == ["Asana removed Enzyme in two weeks with Codex.",
                                             "The work cost about $12,000.",
                                             "An engineer checked progress twice a day.",
                                             "Simpler instructions worked better."]
    assert "2 spoken credit(s) to OpenAI left to the frame" in v.detail
    prompt = stub.calls[0]["messages"][1]["content"]
    assert "give the story a source_frame crediting OpenAI" in prompt
    # The facts of the frame party's account are not tagged as credited per line.
    assert "OpenAI's own account, which the source_frame credits" in prompt
    assert "credited to OpenAI" not in prompt


def test_a_sentence_that_only_introduces_the_source_is_dropped():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"])]
    r = draft(lines, FRAME, bullets=[])
    r["sentences"].insert(0, {"text": "This is an account from OpenAI about a customer.",
                              "type": "context", "fact_ids": []})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=Stub(r), source=ASANA)
    assert [s.text for s in v.sentences] == [t for t, _ in lines]
    assert "only introduced the source" in v.detail


def test_the_same_story_without_a_frame_still_needs_its_credits():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"])]
    got = wr.spoken_credit_problems([(t, "fact", ids) for t, ids in lines],
                                    {f.id: f for f in OPENAI})
    assert sorted(got) == [0, 1]
    assert wr.spoken_credit_problems([(t, "fact", ids) for t, ids in lines],
                                     {f.id: f for f in OPENAI}, frame_party="OpenAI") == {}


def test_a_missing_frame_is_repaired_once_and_then_built_from_the_packet():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"])]
    good = Stub(draft(lines), {"source_frame": FRAME})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=good, source=ASANA)
    assert [c["name"] for c in good.calls] == ["write_full", "write_credit"]
    assert "source_frame" in good.calls[1]["schema"]["properties"]
    assert v.frame == FRAME
    bad = Stub(draft(lines), {"source_frame": "Asana says"})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=bad, source=ASANA)
    assert v.frame == spoken.fallback_frame("OpenAI", "customer_story")
    assert "built from the packet" in v.detail


def test_news_takes_no_frame_and_a_frame_given_is_dropped():
    facts = [Fact("f1", "Kao told FBI agents he gave thousands.", "claim", [1], voice="speech",
                  attribution="Martin Kao")]
    stub = Stub(draft([("Martin Kao told FBI agents he gave thousands.", ["f1"])],
                      "In a news story, ProPublica says", headline="Kao told the FBI he gave"))
    v = wr.write_variant("s1", "full", facts, title=NEWS.title, call=stub, source=NEWS)
    assert v.frame == "" and v.frame_party == ""
    assert "takes no source_frame" in stub.calls[0]["messages"][1]["content"]


KAO = {"f1": Fact("f1", "Martin Kao told FBI agents he gave Schatz thousands.", "claim", [1],
                  voice="speech", attribution="Martin Kao"),
       "f2": Fact("f2", "Kao said Navatek paid for banners.", "claim", [2], voice="speech",
                  attribution="Martin Kao"),
       "f3": Fact("f3", "Kao said Schatz secured funding for Navatek in exchange.", "claim", [3],
                  voice="speech", attribution="Martin Kao", role="allegation"),
       "f4": Fact("f4", "The election was held in 2014.", "event", [4])}


def test_a_speaker_is_credited_when_they_start_and_again_when_the_speaker_changes():
    run = [("Martin Kao told FBI agents he gave Schatz thousands.", "fact", ["f1"]),
           ("Navatek paid for banners.", "fact", ["f2"])]
    assert wr.spoken_credit_problems(run, KAO) == {}
    # Anything in another voice ends the run: Kao is credited again.
    broken = [run[0], ("The election was held in 2014.", "fact", ["f4"]), run[1]]
    assert list(wr.spoken_credit_problems(broken, KAO)) == [2]


def test_an_allegation_is_never_carried():
    run = [("Martin Kao told FBI agents he gave Schatz thousands.", "fact", ["f1"]),
           ("Schatz secured funding for Navatek in exchange.", "fact", ["f3"])]
    got = wr.spoken_credit_problems(run, KAO)
    assert list(got) == [1] and "allegation" in got[1]
    ok = [run[0], ("He says Schatz secured funding for Navatek in exchange.", "fact", ["f3"])]
    assert wr.spoken_credit_problems(ok, KAO) == {}


def test_a_deictic_line_and_an_unintroduced_surname_are_repaired_in_place():
    facts = [HART, Fact("f2", "The vote is on Thursday.", "event", [2])]
    lines = [("Hart thinks the paperwork runs to several hundred pages.", ["f1"]),
             ("The vote is tomorrow.", ["f2"])]
    fixed = {"sentences": [{"index": 0, "text": "Robert Hart thinks the paperwork runs to "
                                                "several hundred pages."},
                           {"index": 1, "text": "The vote is on Thursday."}]}
    stub = Stub(draft(lines, headline="Hart weighs in"), fixed)
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_credit"]
    assert [s.text for s in v.sentences] == [x["text"] for x in fixed["sentences"]]
    assert not v.detail


def test_a_rewrite_that_does_not_fix_its_line_is_not_used():
    facts = [Fact("f2", "The vote is on Thursday.", "event", [2])]
    stub = Stub(draft([("The vote is tomorrow.", ["f2"])], headline="Vote due"),
                {"sentences": [{"index": 0, "text": "The vote is tomorrow morning."}]})
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert v.sentences[0].text == "The vote is tomorrow." and "tomorrow" in v.detail


def test_an_allegation_aired_without_its_response_gets_the_response_added():
    facts = [Fact("f1", "Martin Kao told FBI agents Schatz secured funding in exchange.", "claim",
                  [1], voice="speech", attribution="Martin Kao", role="allegation"),
             Fact("f2", "Andy Winer rejected the allegations of wrongdoing.", "claim", [2],
                  voice="speech", attribution="Andy Winer", role="response"),
             Fact("f3", "Navatek won $30 million in contracts.", "figure", [3])]
    lines = [("Martin Kao told FBI agents Schatz secured funding in exchange.", ["f1"]),
             ("Navatek won $30 million in contracts.", ["f3"])]
    added = {"added": [{"after": 0, "text": "Andy Winer, the chief of staff, rejected the "
                                            "allegations of wrongdoing.", "fact_ids": ["f2"]}]}
    stub = Stub(draft(lines, headline="Kao alleges, Winer denies"), added)
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_credit"]
    assert stub.calls[1]["schema"]["properties"]["added"]["items"]["properties"]["fact_ids"][
        "items"]["enum"] == ["f2"]
    assert [s.fact_ids for s in v.sentences] == [["f1"], ["f2"], ["f3"]]
    assert "added the response (f2) as sentence 1" in v.detail
    # An added line that cites no response is not used, and the gap is recorded.
    stub = Stub(draft(lines, headline="Navatek won $30 million in contracts"), {"added": []})
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert len(v.sentences) == 2 and "gives no response" in v.detail


def test_the_writer_prompts_state_the_principle_without_examples_or_targets():
    rules = " ".join(wr.RULES.lower().split())
    assert "credit a source when it starts speaking, and again only when the speaker changes" \
        in rules
    assert "never leave it out two sentences running" not in rules
    assert "source_frame" in rules and "an allegation against someone is credited in its own" \
        in rules
    QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')
    for text in (wr.RULES, wr.CREDIT_REPAIR, spoken.source_line(ASANA), spoken.source_line(NEWS),
                 vf.REPAIR_SYSTEM):
        low = text.lower()
        assert QUOTED.findall(text) == []
        for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
            assert marker not in low
        assert not re.search(r"\b(words?|seconds?|minutes?|at least)\b", low), text


# ------------------------------------------------------------- the verifier

@pytest.fixture
def asana():
    spans = {0: Span(0, "This article was published by OpenAI."),
             1: Span(1, "Asana removed Enzyme in two weeks with Codex."),
             2: Span(2, "Asana's migration cost about $12,000."),
             3: Span(3, "The experience changed which projects the company believes are "
                        "practical to take on."),
             4: Span(4, "\u201cWe moved fast,\u201d said Ada Moss, Asana's head of engineering.")}
    facts = {
        "f1": Fact("f1", "Asana removed Enzyme in two weeks with Codex.", "event", [1],
                   voice="publisher", attribution="OpenAI", names=["Asana", "Enzyme", "Codex"]),
        "f2": Fact("f2", "Asana's migration cost about $12,000.", "figure", [2],
                   voice="publisher", attribution="OpenAI", names=["Asana"]),
        "f3": Fact("f3", "The experience changed which projects Asana believes are practical "
                         "to take on.", "claim", [3], voice="publisher", attribution="OpenAI",
                   names=["Asana"]),
        "f4": Fact("f4", "Ada Moss said the team moved fast.", "claim", [4], voice="speech",
                   attribution="Ada Moss", names=["Ada Moss", "Asana"]),
    }
    facts = {k: check_fact(f, spans) for k, f in facts.items()}
    assert all(f.ok for f in facts.values()), {k: f.checks for k, f in facts.items()}
    return facts, spans


class Model:
    def __init__(self, repair=()):
        self.repair = list(repair)
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append(name)
        if name.startswith("decontext"):
            items = json.loads(messages[-1]["content"].split("Items:\n", 1)[1])
            return {"items": [{"i": it["i"], "standalone": it["sentence"], "kind": "judgment"}
                              for it in items]}
        r = self.repair.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def scorer(scores=None, default=0.9):
    return lambda pairs: [(scores or {}).get(c, default) for _, c in pairs]


def granite(d, c):
    return {"supported": c not in REFUTED}


REFUTED: set[str] = set()


def framed(sentences, frame=FRAME):
    return Variant("s1", "full", ["f1", "f2", "f3", "f4"], "Asana removed Enzyme, OpenAI says",
                   [], [Sentence(i, t, "fact", ids) for i, (t, ids) in enumerate(sentences)],
                   frame=frame, frame_party="OpenAI")


def verify(v, facts, spans, *, scores=None, repair=()):
    return vf.verify_variant(v, facts, spans, call=Model(repair), factcg=scorer(scores),
                             granite=granite, granite_budget=vf.GraniteBudget())


def test_the_frame_is_spoken_before_the_first_surviving_line(asana):
    facts, spans = asana
    v = framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                ("Asana's migration cost about $12,000.", ["f2"])])
    out = verify(v, facts, spans)
    assert out.sentences[0].text == FRAME + " Asana removed Enzyme in two weeks with Codex."
    assert out.sentences[0].verdicts["framed"]["text"].startswith("Asana removed")
    assert json.loads(out.detail)["frame"]["sentence"] == 0
    # Re-verified (the mutation harness does), it is not framed twice, even
    # with a line inserted before the framed one.
    again = verify(out, facts, spans)
    assert again.sentences[0].text == out.sentences[0].text
    moved = framed([("Asana's migration cost about $12,000.", ["f2"]),
                    (out.sentences[0].text, ["f1"])])
    again = verify(moved, facts, spans)
    assert [s.text.count(FRAME) for s in again.sentences] == [1, 0]
    # A deleted opening does not take the frame with it.
    first = "Asana removed Enzyme in two weeks with Codex."
    REFUTED.add(first)
    try:
        out = verify(v, facts, spans, scores={first: 0.01}, repair=[gateway.BadJSON("x", "{")])
    finally:
        REFUTED.clear()
    assert out.sentences[0].deleted and out.sentences[1].text == FRAME + " Asana's migration cost about $12,000."


def test_under_the_frame_a_publisher_line_may_say_who_believes_it(asana):
    """Read bare, "Asana believes" over OpenAI's narration is the swap the
    publisher-voice rule exists for; with OpenAI's credit in force (the
    frame) it is the customer's view inside that credit, as fix6 reads
    "OpenAI says ... Asana believes"."""
    facts, spans = asana
    line = "The experience changed which projects Asana believes are practical to take on."
    bare = vf._check_sentence(Sentence(0, line, "fact", ["f3"]), facts, spans, None)
    assert any(d.check == "speaker_swap" and d.blocking for d in bare)
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         (line, ["f3"])]), facts, spans)
    assert not out.sentences[1].deleted, out.sentences[1].verdicts


def test_a_speaker_change_under_the_frame_names_the_new_speaker(asana):
    facts, spans = asana
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         ("The team moved fast.", ["f4"]),
                         ("Ada Moss said the team moved fast.", ["f4"])]), facts, spans)
    flagged = [s.idx for s in out.sentences
               if any(d["check"] == "frame_speaker_unnamed" for d in s.verdicts["deterministic"])]
    assert flagged == [1]
    assert not any(s.deleted for s in out.sentences)          # advisory


def test_a_swapped_speaker_is_still_caught_under_the_frame(asana):
    """The frame is read as a sentence of its own, so a name after it keeps
    its binding: a frame in front never clears a swap."""
    facts, spans = asana
    spans = {**spans, 5: Span(5, "Bo Lind, Asana's CTO, said the rollout was smooth.")}
    s = Sentence(0, "Bo Lind said the team moved fast.", "fact", ["f4"])
    bare = vf._check_sentence(s, facts, spans, None)
    framed_ = vf._frame_defects(s, facts, spans, "OpenAI")
    assert [d.check for d in bare if d.check == "speaker_swap"] \
        == [d.check for d in framed_ if d.check == "speaker_swap"] == ["speaker_swap"]


def test_a_deictic_line_is_repaired_once_then_deleted(asana):
    facts, spans = asana
    v = framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                ("Asana's migration cost about $12,000 last week.", ["f2"])])
    out = verify(v, facts, spans, repair=[gateway.BadJSON("x", "{")])
    assert out.sentences[1].deleted and "deictic_time" in out.sentences[1].delete_reason


def test_a_surname_left_unintroduced_is_recorded_not_deleted(asana):
    facts, spans = asana
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         ("Moss said the team moved fast.", ["f4"])]), facts, spans)
    assert not out.sentences[1].deleted
    assert json.loads(out.detail)["surname_unintroduced"][0]["idx"] == 1
