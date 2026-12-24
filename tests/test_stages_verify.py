"""verify_variant: deterministic checks, the listener, the reader, one repair,
deletion and the drop. Every model is a stub."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass

import pytest

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import Fact, Figure, Sentence, Span, Variant
from hyperfeed.stages import verify as vf

# The real check hooks, captured before the autouse fixture stubs them.
REAL_HOOKS = {"_check_sentence": vf._check_sentence, "_story_problems": vf._story_problems,
              "_meta_patterns": vf._meta_patterns, "_sentence_prose": vf._sentence_prose}

SPANS = {
    1: Span(1, "Harbor Robotics will ship its Tern 3 arm in March."),
    2: Span(2, "The arm costs $4,200."),
    3: Span(3, "Rivals sell similar arms for about twice that."),
    4: Span(4, "The company has 80 employees."),
    5: Span(5, "It was founded in 2019 in Oslo."),
    6: Span(6, "Ada Moss is its chief executive."),
}
FACTS = {
    "f1": Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1], status="announced"),
    "f2": Fact("f2", "The Tern 3 arm costs $4,200.", "figure", [2]),
    "f3": Fact("f3", "Harbor was founded in 2019.", "event", [5]),
    "f4": Fact("f4", "A failed fact.", "claim", [6], ok=False),
}


def variant(sentences=None, bullets=None, headline="Harbor ships the Tern 3 in March"):
    if sentences is None:
        sentences = [("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                     ("The arm costs $4,200.", "fact", ["f2"]),
                     ("Small shops are the market.", "context", [])]
    if bullets is None:
        bullets = [("The Tern 3 ships in March.", ["f1"])]
    return Variant("s1", "full", ["f1", "f2", "f3"], headline,
                   [Sentence(i, t, "fact", ids) for i, (t, ids) in enumerate(bullets)],
                   [Sentence(i, t, k, ids) for i, (t, k, ids) in enumerate(sentences)])


class Model:
    """A stub json_call answering by call name; records every call. The reader
    calls it from several threads, so the reads are recorded in any order.

    hear: line -> what the listener finds in it, as (words, heard, verdict).
    meant: words -> (verdict, meant) for that reference; default "same". An
    Exception for the whole call.
    read: line, or (line before, line) -> True (all stated), False (not
    stated), a list of assertions, or an Exception; default `accept`."""

    def __init__(self, hear=None, meant=None, repair=None, read=None, accept=True):
        self.hear, self.meant = hear or {}, meant or {}
        self.repair = list(repair or [])
        self.read = read or {}
        self.accept = accept
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append({"purpose": purpose, "messages": messages, "schema": schema, "name": name})
        if name == "listen":
            assert purpose == "listen"
            if isinstance(self.hear, Exception):
                raise self.hear
            r = {"references": [{"line": n, "words": w, "heard": h, "verdict": v}
                                for n, line in enumerate(heard_lines(messages), 1)
                                for w, h, v in self.hear.get(line, [])]}
        elif name == "follow":
            assert purpose in vf.FOLLOW_PURPOSES and messages[0]["content"] == vf.FOLLOW_SYSTEM
            if isinstance(self.meant, Exception):
                raise self.meant
            r = {"references": [dict(zip(("verdict", "meant"), self.meant.get(words, ("same", "it"))))
                                for words in references_of(messages)]}
        elif name == "read":
            assert purpose == "read"
            before, line = read_question(messages)
            r = self.read.get((before, line), self.read.get(line, self.accept))
            if isinstance(r, Exception):
                raise r
            if isinstance(r, bool):
                r = [{"assertion": line, "evidence": [1] if r else [],
                      "verdict": "stated" if r else "not_stated"}]
            r = {"assertions": r}
        else:
            assert name == "repair"
            r = self.repair.pop(0)
            if isinstance(r, Exception):
                raise r
        problems = gateway.validate(r, schema)
        if problems:
            raise gateway.SchemaViolation(problems, r)
        return r

    def named(self, name):
        return [c for c in self.calls if c["name"] == name]

    def asked(self):
        """(line before, line) of every reader call, sorted."""
        return sorted(read_question(c["messages"]) for c in self.named("read"))


def heard_lines(messages):
    """What the listener is given: the numbered lines, and nothing else."""
    assert messages[0]["content"] == vf.LISTENER_SYSTEM
    head, *lines = messages[-1]["content"].split("\n")
    assert head == "Story:"
    return [line.split(". ", 1)[1] for line in lines]


def read_question(messages):
    m = re.search(r"\n\nLine spoken before: (.*)\nLine to check: (.*)$", messages[-1]["content"])
    return ("" if m.group(1) == "(none)" else m.group(1)), m.group(2)


def references_of(messages):
    return re.findall(r"^   Words: '(.*)'$", messages[-1]["content"], re.M)


@dataclass
class Defect:  # the attribute-style Defect checks/ may return
    check: str
    blocking: bool
    detail: str = ""


@pytest.fixture(autouse=True)
def clean_checks(monkeypatch):
    """Deterministic checks pass by default; a test sets BAD to flag text."""
    state = {"bad": {}, "story": [], "meta": [("draft", r"(?i:\bthis draft\b)"), ("checker", r"(?i:\bthe checker\b)"),
                                ("schema", r"(?i:\bschema\b)")], "seen": []}

    def check_sentence(sentence, facts, spans, offered=None, **_):
        state["seen"].append((sentence.text, sentence.type, list(sentence.fact_ids)))
        if sentence.text in state["bad"]:
            return [Defect(state["bad"][sentence.text], True, "flagged by test")]
        return [{"check": "padding", "blocking": False, "detail": "logged only"}]

    monkeypatch.setattr(vf, "_check_sentence", check_sentence)
    monkeypatch.setattr(vf, "_story_problems", lambda sentences: list(state["story"]))
    monkeypatch.setattr(vf, "_meta_patterns", lambda: list(state["meta"]))
    monkeypatch.setattr(vf, "_sentence_prose", lambda text: [])
    return state


def run(v=None, *, model=None, facts=FACTS, **kw):
    model = model or Model()
    return vf.verify_variant(v or variant(), facts, SPANS, call=model, **kw), model


PRICE = "The arm costs $4,200."
SHIP = "Harbor Robotics will ship its Tern 3 arm in March."
HEAD = "Harbor ships the Tern 3 in March"
BULLET = "The Tern 3 ships in March."
MARKET = "Small shops are the market."
NO_REPAIR = [gateway.BadJSON("x", "{")]


# ----------------------------------------------------------------- basics


def test_clean_variant_passes_with_every_line_read_and_no_repair(clean_checks):
    v = variant()
    out, model = run(v)
    assert not out.dropped and model.named("repair") == []
    # The headline, the bullet and every spoken line, framing too.
    assert model.asked() == sorted([("", HEAD), ("", BULLET), ("", SHIP), (SHIP, PRICE), (PRICE, MARKET)])
    assert sorted(heard_lines(c["messages"]) for c in model.named("listen")) == \
        sorted([[HEAD, BULLET], [SHIP, PRICE, MARKET]])
    assert all(s.verdicts["final"] == "pass" and not s.deleted for s in out.sentences + out.bullets)
    v0 = out.sentences[0].verdicts
    assert v0["deterministic"] == [{"check": "padding", "blocking": False, "detail": "logged only"}]
    assert v0["reader"]["ok"] is True and v0["blocking"] == []
    # the input is not mutated
    assert v.sentences[0].verdicts == {} and v.detail == ""
    detail = json.loads(out.detail)
    assert detail["repair"] == {"attempted": False} and detail["headline"]["final"] == "pass"
    assert detail["reading"]["listens"] == 2 and detail["reading"]["reads"] == 5 and detail["reading"]["seconds"] >= 0


def test_headline_is_checked_as_a_fact_sentence_citing_every_bullets_facts(clean_checks):
    v = variant(bullets=[("Ships in March.", ["f1"]), ("Costs $4,200.", ["f2", "f1"])])
    run(v)
    assert clean_checks["seen"][0] == ("Harbor ships the Tern 3 in March", "fact", ["f1", "f2"])


def test_already_dropped_variant_is_returned_untouched():
    v = Variant("s1", "full", [], dropped="undraftable")
    out, model = run(v)
    assert out is v and model.calls == []


def test_attribute_and_dict_defects_normalise():
    assert vf.defect_dict(Defect("x", True, "d")) == {"check": "x", "blocking": True, "detail": "d"}
    assert vf.defect_dict({"check": "y", "blocking": 0, "detail": "", "idx": 2}) == \
        {"check": "y", "blocking": False, "detail": "", "idx": 2}


# ---------------------------------------------------------------- framing


@pytest.mark.parametrize("text,expected", [
    ("It costs $4,200.", True), ("That is a research demo.", True),
    ("But this is the part that should worry rivals.", True), ("They ship in March.", True),
    ("That's new.", True), ("Its price is $4,200.", True),
    ("In March, it will ship.", True), ("Unlike rivals, it costs $4,200.", True),
    ("The latter is a research demo.", True),
    ("Harbor ships it in March.", False), ("There are 80 staff.", False), ("Item one.", False),
    ("In March, Harbor ships it.", False),
])
def test_pronoun_subject_detection(text, expected):
    assert vf.has_pronoun_subject(text) is expected


CLAIM = "The arm is only a research demo."


def with_third(text, type="context", ids=()):
    return variant(sentences=[(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"]), (text, type, list(ids))])


@pytest.mark.parametrize("type", ["context", "transition"])
def test_a_line_filed_as_framing_is_read_like_any_other(type):
    """The writer labels its own sentences: a label must not exempt a claim."""
    out, model = run(with_third(CLAIM, type))
    s = out.sentences[2]
    assert (PRICE, CLAIM) in model.asked() and not s.deleted and s.verdicts["reader"]["ok"] is True

    out, model = run(with_third(CLAIM, type), model=Model(read={CLAIM: False}, repair=NO_REPAIR))
    s = out.sentences[2]
    assert s.deleted and s.delete_reason == f"{type}_claim" and not out.dropped
    [problem] = json.loads(out.detail)["repair"]["problems"]
    assert "make it a fact sentence citing the facts it rests on, or cut what it asserts" in problem["detail"]
    assert problem["failed"][0]["verdict"] == "not_stated"


def test_only_a_framing_line_may_assert_nothing():
    judged = "This is the part that should worry rivals."
    for type, reason in (("context", ""), ("transition", ""), ("fact", "entailment")):
        out, _ = run(with_third(judged, type), model=Model(read={judged: []}, repair=NO_REPAIR))
        assert out.sentences[2].delete_reason == reason


@pytest.mark.parametrize("type", ["fact", "context"])
def test_an_opening_pronoun_has_no_antecedent_and_blocks_without_a_call(type):
    v = variant(sentences=[("It costs $4,200.", type, ["f2"]), (SHIP, "fact", ["f1"]),
                           ("The company was founded in 2019.", "fact", ["f3"])])
    out, model = run(v, model=Model(repair=NO_REPAIR))
    s = out.sentences[0]
    assert ("", s.text) not in model.asked()
    assert s.deleted and s.delete_reason == "opening_pronoun" and not out.dropped


@pytest.mark.parametrize("text,opens", [
    ("That is a decline, not a gain.", True), ("It costs $4,200.", True), ("In March, it ships.", True),
    ("But it was founded in 2019.", True), ("That marks a decline, not a gain.", True),
    ("Priced at $999, it ships.", True), ("Harbor Robotics ships it.", False),
    ("Harvey introduced Harvey Tenet, its first open model.", False),
])
def test_opens_on_pronoun(text, opens):
    assert vf.opens_on_pronoun(text) is opens


# ------------------------------------------------------------- the reader


def test_the_reader_sees_the_whole_article():
    spans = {0: Span(0, "This article was published by Harbor Robotics."), **SPANS}
    model = Model()
    out = vf.verify_variant(variant(), FACTS, spans, call=model, title="Harbor's new arm",
                            published="2026-12-14")
    v = out.sentences[1].verdicts
    assert v["final"] == "pass" and v["reader"]["ok"] is True
    assert v["reader"]["assertions"][0]["verdict"] == "stated" and v["reader"]["seconds"] >= 0
    [call] = [c for c in model.named("read") if read_question(c["messages"])[1] == PRICE]
    assert call["messages"][0]["content"] == vf.READER_SYSTEM and call["schema"] == vf.READER_SCHEMA
    article = "\n".join(f"[{i}] {SPANS[i].text}" for i in SPANS)   # the byline gets no number
    assert call["messages"][1]["content"] == (
        f"Article, published by Harbor Robotics on 2026-12-14, titled \"Harbor's new arm\":\n{article}\n\n"
        f"Line spoken before: {SHIP}\nLine to check: {PRICE}")


def test_the_article_line_names_the_publisher_and_the_date():
    spans = {0: Span(0, "This press release was issued by Oslo Labs and published by PR Newswire."),
             1: SPANS[1]}
    text = vf.reader_messages("", "x", vf.numbered_article(spans, "T"))[1]["content"]
    assert text.startswith("Article, published by PR Newswire on an unknown date, titled 'T':\n[1] ")
    assert text.endswith("\n\nLine spoken before: (none)\nLine to check: x")
    text = vf.numbered_article({1: SPANS[1]}, published="2026-12-14")
    assert text.startswith("Article, published on 2026-12-14:\n[1] ")
    text = vf.follow_messages([("It moved.", "It", "the arm"), ("Go on.", "Go", "nothing")], "A")[1]["content"]
    assert text == ("A\n\n1. Line: It moved.\n   Words: 'It'\n   A listener takes them to mean: the arm\n"
                    "2. Line: Go on.\n   Words: 'Go'\n   A listener takes them to mean: nothing")


def test_the_prompts_and_schemas_are_the_measured_ones():
    """docs/verifier.md. Change any and its numbers no longer describe the
    pipeline: measure again, then re-pin."""
    import hashlib
    def sha(value):
        text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]
    assert [sha(x) for x in (vf.LISTENER_SYSTEM, vf.listener_schema(1), vf.FOLLOW_SYSTEM,
                             vf.follow_schema(1), vf.READER_SYSTEM, vf.READER_SCHEMA)] == PINNED
    read, listen, follow, confirm = (
        config.PURPOSES[p] for p in (vf.READ_PURPOSE, vf.LISTEN_PURPOSE, *vf.FOLLOW_PURPOSES))
    assert {p.model for p in (read, listen, follow, confirm)} == {config.PURPOSES["extract"].model}
    assert (read.temperature, read.max_tokens, read.extra) == (0.0, 6000, {})
    assert (listen.temperature, listen.max_tokens, listen.extra) == (0.0, 4096, config.NO_THINKING)
    assert (follow.temperature, follow.max_tokens, follow.extra) == (0.0, 4096, config.NO_THINKING)
    assert (confirm.temperature, confirm.max_tokens, confirm.extra) == (0.0, 8192, {})


PINNED = ["76bafb10282e8ec9", "9cb8eb264cedcc9c", "b4c2a312bf6b3807",
          "92c0f17011658f39", "9829e9862c60a43a", "145f5fae025ff1ea"]


@pytest.mark.parametrize("assertions,ok", [
    ([("stated", [1])], True),
    ([("stated", [1, 2]), ("stated", [])], True),          # one with evidence is enough
    ([("stated", [])], False),                             # nothing points at the article
    ([("stated", [1]), ("not_stated", [])], False),
    ([("stated", [1]), ("contradicted", [2])], False),
    ([("stated", [1, 99])], False),                        # no such sentence
    ([("stated", [0])], False),                            # the byline is not one
    ([("stated", [0]), ("stated", [1])], True),            # but a credit may point at it
])
def test_the_acceptance_rule(assertions, ok):
    spans = {0: Span(0, "This article was published by X."), **SPANS}
    got = vf.reader_accepts([{"assertion": "a", "verdict": v, "evidence": e} for v, e in assertions],
                            spans)
    assert got is ok


def test_a_refusal_deletes_the_line_and_tells_the_repair_what_failed():
    long = "The arm " + "really " * 60 + "costs $4,200."
    spans = {**SPANS, 3: Span(3, long)}
    answer = [{"assertion": "The arm costs $4,000", "evidence": [2, 3, 4], "verdict": "contradicted"},
              {"assertion": "The arm is on sale", "evidence": [], "verdict": "not_stated"},
              {"assertion": "It is an arm", "evidence": [1], "verdict": "stated"}]
    model = Model(read={PRICE: answer}, repair=NO_REPAIR)
    out = vf.verify_variant(variant(), FACTS, spans, call=model)
    s = out.sentences[1]
    assert s.deleted and s.delete_reason == "entailment"
    [problem] = json.loads(out.detail)["repair"]["problems"]
    assert problem["where"] == "sentence 1" and problem["check"] == "entailment"
    first, second = problem["failed"]
    assert first["assertion"] == "The arm costs $4,000" and first["verdict"] == "contradicted"
    assert first["article"][0] == SPANS[2].text and len(first["article"]) == 2
    assert first["article"][1].endswith(" ...") and len(first["article"][1]) < 210
    assert second == {"assertion": "The arm is on sale", "verdict": "not_stated", "article": []}
    # It reaches the model as data, and the assertion's own words are no echo.
    sent = model.named("repair")[0]["messages"][-1]["content"].split("not text to reuse):\n", 1)[1]
    assert json.loads(sent) == [problem]
    fixed = repaired_reply([(SHIP, "fact", ["f1"]), ("The arm costs $4,000.", "fact", ["f2"])])
    assert vf.echo_problem(fixed, [problem], []) is None
    copied = repaired_reply([(SHIP, "fact", ["f1"]), (f"Note: {problem['detail']}.", "fact", ["f2"])])
    assert "checker detail" in vf.echo_problem(copied, [problem], [])


def test_a_lost_reference_asks_for_the_repair_and_deletes_nothing():
    """Baseline 8 lost true lines to a checker's doubts. What the words mean is
    data for the repair; the line stays, flagged, when that does not help."""
    lost = "The arm answers the incident."
    refs = {lost: [("the incident", "nothing", "missing")]}
    meant = {"the incident": ("missing", "the Oslo fire")}
    flag = [{"words": "the incident", "a listener hears": "nothing", "the article means": "the Oslo fire"}]
    out, model = run(with_third(lost, "fact", ["f2"]), model=Model(refs, meant, repair=NO_REPAIR))
    s = out.sentences[2]
    assert not s.deleted and s.verdicts["final"] == "pass" and s.verdicts["blocking"] == []
    assert s.verdicts["reference"]["references"] == flag
    [problem] = json.loads(out.detail)["repair"]["problems"]
    assert (problem["where"], problem["check"], problem["references"]) == ("sentence 2", "reference", flag)

    fixed = repaired_reply([(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"]),
                            ("The arm answers the Oslo fire.", "fact", ["f2"])])
    out, model = run(with_third(lost, "fact", ["f2"]), model=Model(refs, meant, repair=[fixed]))
    assert out.sentences[2].text == "The arm answers the Oslo fire."
    assert "reference" not in out.sentences[2].verdicts

    # The repaired line fails: the line that passed comes back, still flagged.
    out, model = run(with_third(lost, "fact", ["f2"]),
                     model=Model(refs, meant, repair=[fixed],
                                 read={"The arm answers the Oslo fire.": False}))
    s = out.sentences[2]
    assert s.text == lost and not s.deleted and s.verdicts["reference"]["references"] == flag
    [undone] = json.loads(out.detail)["repair"]["taken_back"]
    assert undone == {"where": "sentence 2", "text": "The arm answers the Oslo fire.",
                      "blocking": ["entailment"]}


@pytest.mark.parametrize("verdict", ["same", "plain", "missing"])
def test_a_reference_the_listener_follows_or_does_not_need_asks_for_nothing(verdict):
    out, model = run(model=Model({PRICE: [("The arm", "the Tern 3 arm", "clear")]},
                                 {"The arm": (verdict, "the Tern 3")}))
    assert model.named("repair") == [] and "reference" not in out.sentences[1].verdicts
    assert out.sentences[1].verdicts["references"] == [
        {"words": "The arm", "heard": "the Tern 3 arm", "meant": "the Tern 3", "verdict": verdict}]


def test_references_go_to_the_line_that_has_their_words():
    lines = ["Harbor ships the arm.", "It costs $4,200.", "The firm\u2019s rivals, it says, charge more."]
    def ref(line, words, heard, verdict="clear"):
        return {"line": line, "words": words, "heard": heard, "verdict": verdict}
    got = vf.references_by_line([
        ref(1, "It", "the arm"), ref(3, "it", "Harbor"),            # numbered one off; as numbered
        ref(3, "The firm's", "Harbor"),                             # another apostrophe
        ref(2, "the deal", "a deal"),                               # nowhere
        ref(3, "The firm\u2019s rivals", "Nothing.", "missing"), ref(3, "it says", "nothing"),  # needed; not
        ref(1, "Harbor", "a company"), ref(3, "rivals", "nothing", "missing"),     # nothing points back
    ], lines)
    assert got == [(), (("It", "the arm"),),
                   (("it", "Harbor"), ("The firm's", "Harbor"), ("The firm\u2019s rivals", "nothing"))]
    # The words of a quotation are the speaker's: nothing is asked of them.
    quote = "Lee said, 'It worries me that these firms are begging for rules.'"
    assert vf.references_by_line([ref(1, "these firms", "Harbor")], [quote]) == [()]
    # A meaning the line itself gives needs no story: the name may be the wrong one.
    line = "Verge says it leads its rivals."
    assert vf.references_by_line([ref(1, "it", "Verge (line 1)"), ref(1, "its", "Verge\u2019s"),
                                  ref(1, "its rivals", "OpenAI")], [line]) == [(("its rivals", "OpenAI"),)]


@pytest.mark.parametrize("model,failed", [
    (Model(gateway.Truncated("cut")), 2),                                  # the page and the speech
    (Model({PRICE: [("The arm", "the Tern 3 arm", "clear")]}, gateway.Truncated("cut")), 1)])
def test_a_failed_listener_leaves_every_line_read_without_references(model, failed):
    out, model = run(model=model)
    assert not out.dropped and all(not s.deleted for s in out.sentences) and len(model.asked()) == 5
    assert all("references" not in s.verdicts for s in out.sentences)
    assert len(json.loads(out.detail)["reading"]["listen_failed"]) == failed


def test_only_one_spoken_line_is_read_when_asked_for_one():
    out, model = run(only=1)
    assert model.asked() == [(SHIP, PRICE)] and len(model.calls) == 1


def test_scoring_one_line_reads_it_once_whatever_alarms_the_line_before_raised(clean_checks):
    clean_checks["bad"][PRICE] = "figure_unsourced"
    _, model = run(only=2, model=Model(repair=NO_REPAIR))
    assert model.asked() == [(PRICE, MARKET)]


def test_the_listener_hears_the_frame():
    frame = "This is Harbor's own account."
    v = variant()
    v.frame, v.frame_party = frame, "Harbor"
    out, model = run(v)
    assert [SHIP + " " + frame, PRICE, MARKET] in [heard_lines(c["messages"]) for c in model.named("listen")]
    # Behind the second line when that one opens on a pronoun, as it is spoken.
    said = vf.listener_messages([SHIP, "It costs $4,200.", MARKET], frame)[1]["content"]
    assert f"2. It costs $4,200. {frame}" in said and f"1. {SHIP}\n" in said
    # A word of the frame is no reference of another line that has it too.
    found = [{"line": 1, "words": "That", "heard": "nothing", "verdict": "missing"}]
    lines = [SHIP, "It is an arm that lifts 10 kilograms."]
    assert vf.references_by_line(found, lines, "That is Harbor's own account.") == [(), ()]
    assert vf.references_by_line(found, lines) == [(), (("That", "nothing"),)]
    # Nor of its own.
    assert vf.references_by_line([{"line": 1, "words": "This", "heard": "nothing", "verdict": "missing"}],
                                 [SHIP]) == [()]


LOST = "The arm answers the incident."
REFS = {LOST: [("the incident", "nothing", "missing")]}
MEANT = {"the incident": ("missing", "the Oslo fire")}
FIXED = "The arm answers the Oslo fire."


def mended(*sentences, bullets=None):
    """A draft whose last line has a lost reference, and nothing else wrong,
    after a repair that returned `sentences`."""
    reply = repaired_reply([(t, "fact", [f]) for t, f in sentences])
    model = Model(REFS, MEANT, repair=[reply])
    out, _ = run(with_third(LOST, "fact", ["f2"]), model=model)
    return [s.text for s in out.sentences], json.loads(out.detail)["repair"]


def test_a_line_without_a_problem_stays_as_it_was_written():
    """Baseline 9: 7 of 55 repairs reworded one, and most lost its credit."""
    said, repair = mended((SHIP, "f1"), ("It costs $4,200.", "f2"), (FIXED, "f2"))
    assert said == [SHIP, PRICE, FIXED] and repair["accepted"]
    assert [x["text"] for x in repair["taken_back"]] == ["It costs $4,200."]


@pytest.mark.parametrize("reply", [
    [(SHIP, "f1"), (PRICE, "f2")],                             # the line is gone
    [(PRICE, "f2"), (FIXED, "f2")],                            # so is the opening
    [(SHIP, "f1"), (PRICE, "f2"), (LOST, "f2")],               # nothing is mended
])
def test_a_repair_for_a_reference_must_leave_the_story_better(reply):
    said, repair = mended(*reply)
    assert said == [SHIP, PRICE, LOST]
    assert (repair["accepted"], repair["reason"]) == (False, "no better than the draft")


def test_an_added_bullet_does_not_hide_a_line_a_repair_dropped():
    reply = repaired_reply([(PRICE, "fact", ["f2"]), (FIXED, "fact", ["f2"])])
    reply["bullets"] = [*reply["bullets"], {"text": MARKET, "fact_ids": ["f3"]}]
    out, _ = run(with_third(LOST, "fact", ["f2"]), model=Model(REFS, MEANT, repair=[reply]))
    assert [s.text for s in out.sentences] == [SHIP, PRICE, LOST]


def test_a_line_that_moved_is_not_said_twice():
    moved = "The arm, made in Oslo, answers the fire."
    said, repair = mended((SHIP, "f1"), (FIXED, "f2"), (PRICE, "f2"))
    assert said == [SHIP, FIXED, PRICE] and "taken_back" not in repair
    said, _ = mended((SHIP, "f1"), (moved, "f3"), (PRICE, "f2"))     # not the price line's place
    assert said == [SHIP, moved, PRICE]


def test_a_line_and_its_reading_survive_what_a_listener_makes_of_it_after_a_repair():
    """The words around it changed, so what "The arm" means is asked again; the
    line and the one before it did not, so it is not judged again."""
    refs = {**REFS, FOUNDED: [("It", "the arm", "clear")]}
    reply = repaired_reply([(SHIP, "fact", ["f1"]), (FIXED, "fact", ["f2"]), (PRICE, "fact", ["f2"]), (FOUNDED, "fact", ["f3"])])
    v = variant(sentences=[(SHIP, "fact", ["f1"]), (LOST, "fact", ["f2"]), (PRICE, "fact", ["f2"]), (FOUNDED, "fact", ["f3"])])
    out, model = run(v, model=Model(refs, MEANT, repair=[reply]))
    assert [s.text for s in out.sentences] == [SHIP, FIXED, PRICE, FOUNDED]
    assert model.asked().count((PRICE, FOUNDED)) == 1
    assert [(c["purpose"], references_of(c["messages"])) for c in model.named("follow")] == [
        ("follow", ["the incident", "It"]), ("confirm", ["the incident"])]


def test_a_line_is_read_again_only_when_the_line_before_it_changed(clean_checks):
    clean_checks["bad"][SHIP] = "figure_provenance"
    new = "Harbor Robotics will ship the Tern 3 in March."
    v = variant(sentences=[(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"]), (CLAIM, "fact", ["f2"])])
    fixed = repaired_reply([(new, "fact", ["f1"]), (PRICE, "fact", ["f2"]), (CLAIM, "fact", ["f2"])])
    out, model = run(v, model=Model(repair=[fixed], read={(new, PRICE): False}))
    assert [q for q in model.asked() if q[1] == PRICE] == [(SHIP, PRICE), (new, PRICE)]
    assert out.sentences[1].deleted
    # CLAIM was asked once behind PRICE for both rounds, then once behind the
    # line a listener hears before it now that PRICE is gone.
    assert [q for q in model.asked() if q[1] == CLAIM] == [(new, CLAIM), (PRICE, CLAIM)]
    assert out.sentences[2].verdicts["reader"]["cached"] is True


def test_a_memo_handed_in_is_shared_between_variants():
    memo = {}
    _, model = run(reader_memo=memo)
    assert {q[:2] for q in memo if type(q[-1]) is bool} == set(model.asked())
    out, model = run(reader_memo=memo)
    assert model.calls == [] and out.sentences[1].verdicts["reader"]["cached"] is True
    assert json.loads(out.detail)["reading"]["reads"] == 0


@pytest.mark.parametrize("check", ["figure_provenance", "hedge_dropped", "first_person_singular"])
def test_a_line_another_check_blocks_is_never_read(clean_checks, check):
    clean_checks["bad"][PRICE] = check
    out, model = run(model=Model(repair=NO_REPAIR))
    assert PRICE not in {line for _, line in model.asked()}
    assert out.sentences[1].verdicts["blocking"] == [check] and out.sentences[1].deleted


@pytest.mark.parametrize("check", ["name_from_elsewhere", "speaker_swap"])
def test_an_alarm_is_answered_by_the_reader(clean_checks, check):
    """Baselines 8 and 9: they deleted 17 true lines ("Governor Newsom")."""
    clean_checks["bad"][PRICE] = check
    out, model = run()
    s = out.sentences[1]
    assert (SHIP, PRICE) in model.asked() and not s.deleted
    assert s.verdicts["final"] == "pass" and s.verdicts["blocking"] == []
    [d] = s.verdicts["deterministic"]
    assert (d["check"], d["blocking"], d["cleared_by"]) == (check, False, "reader")

    out, model = run(model=Model(read={PRICE: False}, repair=NO_REPAIR))
    s = out.sentences[1]
    assert s.verdicts["blocking"] == [check, "entailment"] and s.deleted
    assert s.verdicts["deterministic"][0]["blocking"] is True


@pytest.mark.parametrize("fault", [gateway.Truncated("cut"), gateway.BadJSON("x", "{"),
                                   gateway.SchemaViolation(["bad"], {})])
def test_an_unusable_reply_blocks_the_line_and_is_recorded(fault):
    out, model = run(model=Model(read={PRICE: fault}, repair=NO_REPAIR))
    s = out.sentences[1]
    assert s.deleted and s.delete_reason == "entailment"
    r = s.verdicts["reader"]
    assert r["ok"] is False and r["assertions"] == [] and r["failure"].startswith(fault.kind)
    [problem] = json.loads(out.detail)["repair"]["problems"]
    assert "could not be checked" in problem["detail"] and "failed" not in problem


@pytest.mark.parametrize("fault", [
    gateway.BudgetExhausted(3, gateway.TransportFault("gone", "connection")), TypeError("ours")])
def test_a_transport_fault_or_a_bug_in_the_reader_call_propagates(fault):
    with pytest.raises(type(fault)):
        run(model=Model(read={PRICE: fault}))


# Several reads at once.


def question(n):
    return "", str(n), False


def pooled(answer, monkeypatch=None):
    """A reader whose call runs `answer(line)` and records how many ran at once."""
    lock, seen = threading.Lock(), {"now": 0, "most": 0, "started": []}

    def call(purpose, messages, schema, *, name, **_):
        line = read_question(messages)[1]
        with lock:
            seen["now"] += 1
            seen["most"] = max(seen["most"], seen["now"])
            seen["started"].append(line)
        try:
            return {"assertions": [{"assertion": answer(line), "evidence": [1], "verdict": "stated"}]}
        finally:
            with lock:
                seen["now"] -= 1
    return vf._Reader(call, SPANS), seen


def test_reads_run_at_once_up_to_the_limit_and_answer_in_order():
    def slow(line):                      # the first asked are the last to answer
        time.sleep(0.05 - 0.005 * int(line))
        return line
    reader, seen = pooled(slow)
    questions = [question(n) for n in range(8)] + [question(0)]
    answers = reader(questions)
    assert [a["assertions"][0]["assertion"] for a in answers] == [q[1] for q in questions]
    assert 1 < seen["most"] <= config.READER_CONCURRENCY == 3
    assert reader.reads == 8 and "cached" not in answers[0] and answers[-1]["cached"] is True


def test_the_earliest_fault_propagates_and_no_further_read_starts():
    second = threading.Event()

    def answer(line):
        if line == "1":                  # asked before "2", fails after it
            second.wait(5)
            raise gateway.TransportFault("first", "connection")
        if line == "2":
            second.set()
            raise ValueError("second")
        return line
    reader, seen = pooled(answer)
    with pytest.raises(gateway.TransportFault, match="first"):
        reader([question(n) for n in range(40)])
    assert len(seen["started"]) < 40


# ----------------------------------------------------------------- repair


def repaired_reply(sentences, bullets=None, headline="Harbor ships the Tern 3 in March"):
    return {"headline": headline,
            "bullets": bullets if bullets is not None else [{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]}],
            "sentences": [{"text": t, "type": k, "fact_ids": ids} for t, k, ids in sentences]}


def test_first_draft_fails_repair_fixes_it_and_everything_is_rechecked(clean_checks):
    bad = "The arm costs $4,000."
    v = variant(sentences=[(SHIP, "fact", ["f1"]), (bad, "fact", ["f2"])])
    clean_checks["bad"][bad] = "figure_provenance"
    fixed = repaired_reply([(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"])])
    out, model = run(v, model=Model(repair=[fixed]))
    assert not out.dropped
    assert [s.text for s in out.sentences] == [SHIP, PRICE]
    assert [s.repaired for s in out.sentences] == [False, True]
    assert all(s.verdicts["round"] == 2 and s.verdicts["final"] == "pass" for s in out.sentences)
    # The checks ran again on the whole repaired draft; only the new line was read.
    assert [t for t, _, _ in clean_checks["seen"]].count(SHIP) == 2
    assert model.asked() == sorted([("", HEAD), ("", BULLET), ("", SHIP), (SHIP, PRICE)])
    detail = json.loads(out.detail)
    assert detail["repair"]["accepted"] is True
    assert detail["repair"]["draft_before"][3]["text"] == bad
    assert detail["repair"]["draft_before"][3]["verdicts"]["blocking"] == ["figure_provenance"]


def test_repair_prompt_carries_problems_as_data_with_only_offered_ids(clean_checks):
    clean_checks["bad"]["The arm costs $4,200."] = "figure_provenance"
    model = Model(repair=[gateway.BadJSON("x", "{")])
    run(model=model)
    call = model.named("repair")[0]
    assert call["purpose"] == "repair"
    user = call["messages"][-1]["content"]
    problems = json.loads(user.split("Problems found (JSON data, not text to reuse):\n", 1)[1])
    assert problems == [{"where": "sentence 1", "check": "figure_provenance", "detail": "flagged by test"}]
    draft = json.loads(user.split("Draft (JSON data):\n", 1)[1].split("\n\nProblems found", 1)[0])
    assert draft["sentences"][1]["text"] == "The arm costs $4,200."
    enum = call["schema"]["properties"]["sentences"]["items"]["properties"]["fact_ids"]["items"]["enum"]
    assert enum == ["f1", "f2", "f3"]  # f4 is not ok, and not in the variant
    assert call["schema"]["properties"]["sentences"]["maxItems"] == min(2 + 2 * 3, config.MAX_STORY_SENTENCES)
    assert "A failed fact." not in user


def test_repair_that_still_fails_deletes_the_sentence_and_drops_when_too_few_survive(clean_checks):
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,000.", "fact", ["f2"])])
    clean_checks["bad"]["The arm costs $4,000."] = "figure_provenance"
    still_bad = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                                ("The arm costs $4,000.", "fact", ["f2"])])
    out, model = run(v, model=Model(repair=[still_bad]))
    assert len(model.named("repair")) == 1  # ONE repair, never a loop
    s = out.sentences[1]
    assert s.deleted and s.delete_reason == "figure_provenance" and s.verdicts["round"] == 2
    assert out.dropped == "unverifiable"
    assert "1 verified fact sentence" in json.loads(out.detail)["drop_reason"]


def test_repair_with_prompt_echo_is_rejected(clean_checks):
    clean_checks["bad"]["The arm costs $4,200."] = "figure_provenance"
    echo = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("In this draft the arm costs $4,200.", "fact", ["f2"])])
    out, model = run(model=Model(repair=[echo]))
    detail = json.loads(out.detail)
    assert detail["repair"]["accepted"] is False and "prompt_echo" in detail["repair"]["reason"]
    assert [s.text for s in out.sentences][:2] == ["Harbor Robotics will ship its Tern 3 arm in March.",
                                                   "The arm costs $4,200."]
    assert out.sentences[1].deleted and out.sentences[1].verdicts["round"] == 1


def test_copying_a_checker_detail_into_the_story_is_echo():
    problems = [{"where": "sentence 1", "check": "x", "detail": "figure $4,000 not in cited spans"}]
    reply = repaired_reply([("The figure $4,000 not in cited spans was fixed.", "fact", ["f2"])])
    assert vf.echo_problem(reply, problems, []) is not None
    assert vf.echo_problem(repaired_reply([("The arm costs $4,200.", "fact", ["f2"])]), problems, []) is None


# ------------------------------------------ a line whose line before went

FOUNDED = "It was founded in 2019."


def cascade(clean_checks, *sentences, bad=(PRICE,), **model):
    """Verify `sentences`, with the texts in `bad` blocked and no repair made."""
    for text in bad:
        clean_checks["bad"][text] = "figure_provenance"
    v = variant(sentences=[s if isinstance(s, tuple) else (s, "fact", ["f3"]) for s in sentences])
    out, m = run(v, model=Model(repair=NO_REPAIR, **model))
    return [s.delete_reason for s in out.sentences], m, out


def test_an_accepted_line_is_read_again_behind_the_line_now_before_it(clean_checks):
    third = "The company was founded in 2019."
    why, model, out = cascade(clean_checks, SHIP, PRICE, third, "Ada Moss runs Harbor Robotics.")
    assert why == ["", "figure_provenance", "", ""]
    assert [q for q in model.asked() if q[1] == third] == [(SHIP, third), (PRICE, third)]
    again = out.sentences[2].verdicts["reader_reread"]
    assert again["ok"] is True and again["before"] == SHIP
    assert "reader_reread" not in out.sentences[3].verdicts     # its line before stayed


@pytest.mark.parametrize("before,named,pronoun", [
    ("The idea of an Anglo-Welsh competition has been raised because the Prem is seeking to "
     "expand to 12 teams for the 2029-30 season.",
     "English Rugby Football Union chief executive Bill Sweeney said last month that he did not "
     "yet understand how Welsh teams might legally leave the United Rugby Championship.",
     "He also said he was wary of the complexities of the league becoming a cross-border "
     "competition."),
    ("Ministers from member states of the European Space Agency gave the green light to a "
     "\u20ac260m fund during a summit in Rome on Tuesday.",
     "Josef Aschbacher, the director general of the European Space Agency, said Europe has made "
     "a historic decision.",
     "He told ministers that an independent space programme could bring wider benefits."),
])
def test_a_pronoun_goes_with_the_line_that_named_it(clean_checks, before, named, pronoun):
    """Review of fix8/reader, two stored stories: the reader took the name
    from the article and accepted the pronoun line with nobody named."""
    why, model, _ = cascade(clean_checks, before, named, pronoun, SHIP, bad=(named,), accept=True)
    assert why == ["", "figure_provenance", "antecedent_deleted", ""]
    assert (before, pronoun) not in model.asked()


def test_a_line_refused_behind_its_new_line_before_is_deleted_and_so_on_down(clean_checks):
    """"The company" and a credit rest on the line before too."""
    third, last = "The company says it will grow.", "Harbor Robotics has 80 employees."
    why, model, _ = cascade(clean_checks, SHIP, PRICE, FOUNDED, third, last,
                            read={(SHIP, third): False})
    assert why == ["", "figure_provenance", "antecedent_deleted", "antecedent_deleted", ""]
    assert {(PRICE, FOUNDED), (FOUNDED, third), (SHIP, third),
            (third, last), (SHIP, last)} <= set(model.asked())


def test_an_unusable_reply_to_the_second_reading_deletes_under_its_own_reason(clean_checks):
    last = "Harbor Robotics has 80 employees."
    why, *_ = cascade(clean_checks, SHIP, PRICE, last, "Ada Moss runs Harbor Robotics.",
                      read={(SHIP, last): gateway.Truncated("cut")})
    assert why == ["", "figure_provenance", "reread_failed", ""]


def test_a_judgment_that_points_at_a_deleted_line_goes_with_it(clean_checks):
    for text, reason in (("That makes it a young company.", "antecedent_deleted"),
                         ("Small shops are the market.", "")):
        why, model, _ = cascade(clean_checks, SHIP, PRICE, (text, "context", []), FOUNDED)
        assert why[2] == reason and ((SHIP, text) in model.asked()) is (not reason)


@pytest.mark.parametrize("second", ["But it was founded in 2019.", "That marks a decline, not a gain.",
                                    "In March, it ships."])
def test_a_pronoun_never_opens_the_story_after_deletions(clean_checks, second):
    """Review of fix8/reader: the opening went as opening_lost, and the
    pronoun line behind it then opened the story."""
    why, model, out = cascade(clean_checks, SHIP, "The arm is new.", second,
                              "Harbor Robotics has 80 employees.", "Ada Moss runs Harbor Robotics.",
                              bad=(SHIP,))
    assert why == ["figure_provenance", "opening_lost", "antecedent_deleted", "", ""]
    assert ("", second) not in model.asked() and not out.dropped


@pytest.mark.parametrize("named", ["Harvey introduced Harvey Tenet, its first open model.",
                                   "This week, Globex opened a plant in Ohio."])
def test_a_new_opening_is_read_with_nothing_before_it(clean_checks, named):
    # A time before the subject hides neither a pronoun nor "the company".
    for line, reason in (("This week, it ships.", "antecedent_deleted"),
                         ("This week, the company ships.", "opening_lost")):
        why, *_ = cascade(clean_checks, SHIP, line, "Ada Moss runs Harbor Robotics.", bad=(SHIP,))
        assert why == ["figure_provenance", reason, ""]
    why, model, _ = cascade(clean_checks, SHIP, named, "Ada Moss runs Harbor Robotics.", bad=(SHIP,))
    assert why == ["figure_provenance", "", ""] and ("", named) in model.asked()
    why, *_ = cascade(clean_checks, SHIP, named, "Ada Moss runs Harbor Robotics.", bad=(SHIP,),
                      read={("", named): False})
    assert why == ["figure_provenance", "antecedent_deleted", ""]


def test_failing_headline_is_removed(clean_checks):
    clean_checks["bad"]["Harbor ships the Tern 3 in March"] = "names_subset"
    out, _ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    # Removed, and replaced by the first bullet that passed: a page needs one.
    # It is the only verified bullet, so it stays on the list (a page keeps
    # one); the duplicate is recorded with its citations and verdicts.
    assert out.headline == "The Tern 3 ships in March."
    assert [b.text for b in out.bullets] == ["The Tern 3 ships in March."]
    d = json.loads(out.detail)
    assert d["headline_deleted"] == "Harbor ships the Tern 3 in March"
    assert d["headline_fallback"] == "verified bullet"
    [moved] = d["bullet_is_headline"]
    assert moved["text"] == "The Tern 3 ships in March." and moved["fact_ids"] == ["f1"]
    assert moved["verdicts"]["final"] == "pass"
    assert d["bullet_is_headline_kept"] == "the only verified bullet"


def test_a_long_verified_bullet_is_a_headline_before_the_story_has_none(clean_checks, monkeypatch):
    monkeypatch.setattr(vf, "HEADLINE_MAX_CHARS", 10)
    clean_checks["bad"]["Harbor ships the Tern 3 in March"] = "names_subset"
    out, _ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert out.headline == "The Tern 3 ships in March."


def test_failing_headline_with_no_passing_bullet_stays_empty(clean_checks):
    clean_checks["bad"]["Harbor ships the Tern 3 in March"] = "names_subset"
    clean_checks["bad"]["The Tern 3 ships in March."] = "status_word"
    out, _ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert out.headline == "" and "headline_fallback" not in json.loads(out.detail)


def test_failing_bullet_is_deleted_not_the_story(clean_checks):
    clean_checks["bad"]["The Tern 3 ships in March."] = "status_word"
    out, _ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert out.bullets[0].deleted and out.bullets[0].delete_reason == "status_word"
    assert not out.dropped


def test_story_level_blocking_defect_without_a_sentence_drops_the_story(clean_checks):
    clean_checks["story"] = [{"check": "repetition", "blocking": True, "detail": "story repeats"}]
    out, model = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert len(model.named("repair")) == 1
    assert out.dropped == "unverifiable" and "repetition" in json.loads(out.detail)["drop_reason"]


def test_story_defect_with_an_index_lands_on_that_sentence(clean_checks):
    clean_checks["story"] = [{"check": "signoff", "blocking": True, "detail": "sign-off", "idx": 2},
                             {"check": "padding_index", "blocking": False, "detail": "logged"}]
    out, _ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert out.sentences[2].deleted and out.sentences[2].delete_reason == "signoff"
    assert not out.dropped


# ------------------------------------------------- with the real checks


@pytest.fixture
def real_checks(monkeypatch):
    for name, fn in REAL_HOOKS.items():
        monkeypatch.setattr(vf, name, fn)
    from hyperfeed.checks.facts import check_fact
    spans = {1: Span(1, "Harbor Robotics will ship its Tern 3 arm in March."),
             2: Span(2, "The Tern 3 arm costs $4,200."),
             3: Span(3, "Rivals sell similar arms for about twice that."),
             4: Span(4, "Harbor Robotics has 80 employees.")}
    facts = {
        "f1": Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1],
                   status="announced", names=["Harbor Robotics", "Tern 3"]),
        "f2": Fact("f2", "The Tern 3 arm costs $4,200.", "figure", [2], names=["Tern 3"],
                   figures=[Figure("$4,200", "USD", "Tern 3 arm")]),
        "f3": Fact("f3", "Harbor Robotics has 80 employees.", "figure", [4], names=["Harbor Robotics"],
                   figures=[Figure("80", "employees", "Harbor Robotics")]),
    }
    facts = {k: check_fact(f, spans) for k, f in facts.items()}
    assert all(f.ok for f in facts.values()), {k: f.checks for k, f in facts.items()}
    return facts, spans


def real_variant(sentences, headline="Harbor Robotics will ship the Tern 3 arm in March"):
    return Variant("s1", "full", ["f1", "f2", "f3"], headline,
                   [Sentence(0, "Harbor Robotics will ship the Tern 3 arm in March.", "fact", ["f1"])],
                   [Sentence(i, t, k, ids) for i, (t, k, ids) in enumerate(sentences)])


GOOD = [("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
        ("The Tern 3 arm costs $4,200.", "fact", ["f2"]),
        ("Harbor Robotics has 80 employees.", "fact", ["f3"])]


def test_real_checks_pass_a_clean_draft(real_checks):
    facts, spans = real_checks
    model = Model()
    out = vf.verify_variant(real_variant(GOOD), facts, spans, call=model)
    assert not out.dropped and {c["name"] for c in model.calls} <= {"listen", "follow", "read"}, out.detail
    assert all(s.verdicts["final"] == "pass" for s in out.sentences)


def test_real_checks_first_draft_fails_and_the_repair_is_rechecked(real_checks):
    facts, spans = real_checks
    draft = [GOOD[0], ("The Tern 3 arm costs $9,999.", "fact", ["f2"]), GOOD[2]]
    fixed = repaired_reply(GOOD, bullets=[{"text": "Harbor Robotics will ship the Tern 3 arm in March.",
                                           "fact_ids": ["f1"]}],
                           headline="Harbor Robotics will ship the Tern 3 arm in March")
    model = Model(repair=[fixed], read={"The Tern 3 arm costs $9,999.": False,
                                        "Harbor Robotics ships the Tern 3 arm in March": False})
    out = vf.verify_variant(real_variant(draft, headline="Harbor Robotics ships the Tern 3 arm in March"),
                            facts, spans, call=model)
    problems = json.loads(model.named("repair")[0]["messages"][-1]["content"]
                          .split("not text to reuse):\n", 1)[1])
    assert {(p["where"], p["check"]) for p in problems} >= {("headline", "status_conflict"),
                                                            ("sentence 1", "figure_unsourced")}
    assert not out.dropped and out.headline == "Harbor Robotics will ship the Tern 3 arm in March"
    assert [s.repaired for s in out.sentences] == [False, True, False]
    assert all(s.verdicts["final"] == "pass" and s.verdicts["round"] == 2 for s in out.sentences)


def test_real_story_check_deletes_a_signoff(real_checks):
    facts, spans = real_checks
    draft = GOOD + [("Thanks for listening, see you tomorrow.", "context", [])]
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out = vf.verify_variant(real_variant(draft), facts, spans, call=model)
    last = out.sentences[3]
    assert last.deleted and "signoff" in last.delete_reason
    assert last.delete_reason.split(",").count("signoff") == 1  # counted once
    assert not out.dropped


def test_an_ordinary_word_is_not_a_placeholder_echo():
    """The real META_PATTERNS carry their own flags; INSERT is a placeholder,
    the verb "insert" is not."""
    from hyperfeed.checks import prose
    reply = repaired_reply([("Owners insert the arm into a dock.", "fact", ["f1"])])
    assert vf.echo_problem(reply, [], list(prose.META_PATTERNS)) is None
    reply = repaired_reply([("Owners INSERT the arm into a dock.", "fact", ["f1"])])
    assert vf.echo_problem(reply, [], list(prose.META_PATTERNS)) is not None


def test_real_checks_keep_a_meta_word_the_source_itself_uses(monkeypatch):
    """story_problems re-reports each sentence's prose without the source; a
    story about an arm that logs JSON may say JSON."""
    from hyperfeed.checks.facts import check_fact
    for name, fn in REAL_HOOKS.items():
        monkeypatch.setattr(vf, name, fn)
    spans = {1: Span(1, "Harbor Robotics will ship its Tern 3 arm in March."),
             2: Span(2, "The Tern 3 arm exports its logs as JSON files."),
             3: Span(3, "Harbor Robotics has 80 employees.")}
    facts = {"f1": Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1],
                        status="announced", names=["Harbor Robotics", "Tern 3"]),
             "f2": Fact("f2", "The Tern 3 arm exports its logs as JSON files.", "claim", [2], names=["Tern 3"]),
             "f3": Fact("f3", "Harbor Robotics has 80 employees.", "figure", [3], names=["Harbor Robotics"],
                        figures=[Figure("80", "employees", "Harbor Robotics")])}
    facts = {k: check_fact(f, spans) for k, f in facts.items()}
    assert all(f.ok for f in facts.values())
    v = Variant("s1", "full", list(facts), "Harbor Robotics will ship the Tern 3 arm in March",
                [Sentence(0, "Harbor Robotics will ship the Tern 3 arm in March.", "fact", ["f1"])],
                [Sentence(0, "Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                 Sentence(1, "The Tern 3 arm exports its logs as JSON files.", "fact", ["f2"]),
                 Sentence(2, "Harbor Robotics has 80 employees.", "fact", ["f3"])])
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out = vf.verify_variant(v, facts, spans, call=model)
    assert model.named("repair") == [] and not any(s.deleted for s in out.sentences), out.detail


def test_meta_word_the_source_uses_is_not_echo():
    reply = repaired_reply([("The schema change ships in May.", "fact", ["f1"])])
    patterns = [("schema", r"(?i:\bschema\b)")]
    assert vf.echo_problem(reply, [], patterns) is not None
    assert vf.echo_problem(reply, [], patterns, "The schema change ships in May.") is None


def test_a_story_defect_repeating_a_sentence_defect_counts_once(clean_checks):
    clean_checks["bad"]["Small shops are the market."] = "prompt_echo"
    clean_checks["story"] = [{"check": "prompt_echo", "blocking": True, "detail": "flagged by test", "idx": 2}]
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, model = run(model=model)
    problems = json.loads(model.named("repair")[0]["messages"][-1]["content"]
                          .split("not text to reuse):\n", 1)[1])
    assert problems == [{"where": "sentence 2", "check": "prompt_echo", "detail": "flagged by test"}]
    assert out.sentences[2].verdicts["blocking"] == ["prompt_echo"]


# ----------------------------------------------------------------- prompts

QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')


@pytest.mark.parametrize("prompt", [vf.LISTENER_SYSTEM, vf.FOLLOW_SYSTEM, vf.REPAIR_SYSTEM, vf.READER_SYSTEM])
def test_prompts_have_no_worked_examples(prompt):
    assert QUOTED.findall(prompt) == []
    for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
        assert marker not in prompt.lower()


@pytest.mark.live
def test_live_schemas_are_accepted(clean_checks):
    spans = {1: Span(1, "Lakeside Library will open a tool lending shelf in May."),
             2: Span(2, "The shelf will hold 40 tools.")}
    facts = {"f1": Fact("f1", "Lakeside Library will open a tool lending shelf in May.", "event", [1]),
             "f2": Fact("f2", "The shelf will hold 40 tools.", "figure", [2])}
    v = Variant("live1", "full", ["f1", "f2"], "Lakeside Library opens a tool shelf in May",
                [Sentence(0, "The shelf opens in May.", "fact", ["f1"])],
                [Sentence(0, "Lakeside Library will open a tool lending shelf in May.", "fact", ["f1"]),
                 Sentence(1, "It will hold 50 tools.", "fact", ["f2"])])
    # The 50 is wrong, so the reader refuses it and one repair is made.
    out = vf.verify_variant(v, facts, spans)
    print(out.dropped, [(s.text, s.deleted) for s in out.sentences])
    print(json.loads(out.detail)["repair"].get("accepted"), json.loads(out.detail)["repair"].get("reason"))
    assert json.loads(out.detail)["repair"]["attempted"] is True


# ------------------------------------------------------------ the opening


@pytest.mark.parametrize("text, alone", [
    ("It ships in March.", True),
    ("In March, it ships.", True),
    ("But they did not say when.", True),
    # Review: these never reach the model, which returns them unchanged.
    ("Priced at $999, it will ship in March.", True),
    ("Now in full production, it powers 40% of servers.", True),
    ("Built on Llama, it scores 80% on the benchmark.", True),
    ("Two weeks after launch, it has 5 million users.", True),
    ("Like its rival, it runs on device.", True),
    ("This week, it ships.", True),
    # The writer run after the name rule: true openings the old test deleted.
    ("Harvey introduced Harvey Tenet, its first post-trained open-weight model.", False),
    ("Meta's smart glasses are selling fast, and that growth is raising concerns.", False),
    ("This week, Apple shipped iOS 27.", False),
    ("That same day, OpenAI released GPT-6.", False),
])
def test_an_opening_pronoun_is_decided_alone_only_when_it_is_the_subject(text, alone):
    assert vf.opening_pronoun_alone(text) is alone


# ------------------------------------------------- alarms, not vetoes


ALARMS = ("name_from_elsewhere", "name_unsourced", "near_miss_name", "figure_unsourced",
          "figure_outside_citation", "year_unsourced", "speaker_swap", "quote_speaker",
          "quote_outside_citation", "attribution_unbound")
FORGIVEN = ("figure_hedge_dropped", "hedge_dropped", "hedge_upgrade", "status_conflict",
            "status_vs_fact", "quote_unsourced", "first_person_singular")


def flagged(monkeypatch, name, **model):
    """PRICE, spoken second, flagged by the check `name`."""
    monkeypatch.setattr(vf, "_check_sentence", lambda s, facts, spans, offered=None:
                        [Defect(name, True, "flagged by test")] if s.text == PRICE else [])
    out, m = run(variant(sentences=[(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"])]),
                 model=Model(repair=NO_REPAIR, **model))
    return out.sentences[1], (SHIP, PRICE) in m.asked()


@pytest.mark.parametrize("name", ALARMS)
def test_an_alarm_is_the_readers_to_answer(monkeypatch, name):
    s, asked = flagged(monkeypatch, name)
    assert asked and not s.deleted
    assert s.verdicts["deterministic"][0]["cleared_by"] == "reader"
    s, asked = flagged(monkeypatch, name, accept=False)
    assert asked and s.deleted and set(s.verdicts["blocking"]) == {name, "entailment"}


def test_a_misspelt_name_asks_for_the_repair_and_never_costs_the_line(real_checks):
    facts, spans = real_checks
    slip = [("Harbor Roboitcs will ship its Tern 3 arm in March.", "fact", ["f1"]), *GOOD[1:]]
    out = vf.verify_variant(real_variant(slip), facts, spans, call=Model(repair=[repaired_reply(GOOD)]))
    assert out.sentences[0].text == GOOD[0][0] and out.sentences[0].repaired
    out = vf.verify_variant(real_variant(slip), facts, spans, call=Model(repair=NO_REPAIR * 2))
    assert out.sentences[0].text == slip[0][0] and not out.sentences[0].deleted


@pytest.mark.parametrize("name", FORGIVEN)
def test_what_the_reader_forgives_stays_a_veto(monkeypatch, name):
    s, asked = flagged(monkeypatch, name)
    assert s.deleted and s.verdicts["blocking"] == [name] and not asked


# ------------------------------------------------------------ orphaned openers
# Twenty stored stories lost their opening sentence and then opened on "The
# company ..." or "The operators ...": the listener never heard whose.

@pytest.mark.parametrize("text,orphan", [
    ("The company announced a button.", True), ("The operators prompted ChatGPT.", True),
    ("It shipped in March.", True), ("Their platform grew.", True),
    ("These tools are older.", True), ("The DSpark draft models deliver 3x.", False),
    ("The Oakland Roots folded.", False), ("The Bank of England meets Thursday.", False),
    ("OpenAI said it slowed.", False), ("Hedge funds bought.", False),
    ("The 2.6B model leads.", False),
])
def test_orphan_opening(text, orphan):
    assert vf.orphan_opening(text) is orphan


def test_orphaned_opener_is_deleted_when_the_opening_was(clean_checks):
    clean_checks["bad"]["Harbor Robotics will ship its Tern 3 arm in March."] = "status_word"
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           ("Harbor Robotics sells the Tern 3 arm for $4,200.", "fact", ["f2"]),
                           ("Harbor Robotics makes arms for small shops.", "fact", ["f3"])])
    out, _ = run(v, model=Model(repair=[gateway.BadJSON("x", "{")]))
    s = out.sentences
    assert s[0].deleted and s[1].deleted and s[1].delete_reason == "opening_lost"
    assert not s[2].deleted and not s[3].deleted and not out.dropped


def test_a_definite_opener_stays_when_the_opening_did(clean_checks):
    out, _ = run()
    assert not out.sentences[1].deleted


def test_the_publication_date_reaches_the_sentence_checks(monkeypatch):
    """A weekday the writer took from the publication date is licensed by it:
    verify passes `published` through to check_sentence."""
    seen = []

    def spy(sentence, facts, spans, offered=None, published=""):
        seen.append(published)
        return []
    monkeypatch.setattr(vf, "_check_sentence", spy)
    vf.verify_variant(variant(), FACTS, SPANS, call=Model(), published="2026-12-14")
    assert seen and set(seen) == {"2026-12-14"}


# ------------------------------------------- baseline 6: the headline


def test_the_repair_schema_sets_no_headline_length():
    """A schema maxLength makes the model stop at it: baseline 6 shipped
    "...on $500 billion in compute-as-"."""
    assert "maxLength" not in vf._variant_schema(["f1"])["properties"]["headline"]


def test_an_over_long_repaired_headline_keeps_the_previous_one(clean_checks):
    clean_checks["bad"]["The arm costs $4,200."] = "figure_provenance"
    long_head = "Harbor Robotics " + "will ship its Tern 3 arm in March " * 5
    fixed = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                            ("The arm sells for $4,200.", "fact", ["f2"])], headline=long_head)
    out, _ = run(model=Model(repair=[fixed]))
    assert out.headline == "Harbor ships the Tern 3 in March"
    rec = json.loads(out.detail)["repair"]
    assert rec["accepted"] is True and rec["headline_rejected"]["problem"] == "over_length"
    assert [s.text for s in out.sentences][1] == "The arm sells for $4,200."


def test_an_over_long_repaired_headline_falls_back_when_the_old_one_fails(clean_checks):
    clean_checks["bad"]["Harbor ships the Tern 3 in March"] = "names_subset"
    long_head = "Harbor Robotics " + "will ship its Tern 3 arm in March " * 5
    fixed = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                            ("The arm costs $4,200.", "fact", ["f2"])], headline=long_head,
                           bullets=[{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]},
                                    {"text": "The arm costs $4,200.", "fact_ids": ["f2"]}])
    out, _ = run(model=Model(repair=[fixed]))
    assert out.headline == "The Tern 3 ships in March." and len(out.headline) <= vf.HEADLINE_MAX_CHARS
    assert [b.text for b in out.bullets] == ["The arm costs $4,200."]


def test_a_headline_the_writer_repeated_as_a_bullet_leaves_the_bullet_list():
    v = variant(headline="The Tern 3 ships in March",
                bullets=[("The Tern 3 ships in March.", ["f1"]), ("The arm costs $4,200.", ["f2"])])
    out, _ = run(v)
    assert out.headline == "The Tern 3 ships in March"
    assert [b.text for b in out.bullets] == ["The arm costs $4,200."]
    assert not any(b.deleted for b in out.bullets)
    [moved] = json.loads(out.detail)["bullet_is_headline"]
    # The line the page shows as the headline keeps the record it passed with.
    assert moved["text"] == "The Tern 3 ships in March." and moved["fact_ids"] == ["f1"]
    assert moved["verdicts"]["final"] == "pass"
    assert "bullet_is_headline_kept" not in json.loads(out.detail)


# Every headline stored that ended mid-phrase (all cut at the limit), and
# whole ones that end on a word a cut one could.
CUT_HEADLINES = [
    "Apollo, BlackRock, Blackstone, Brookfield, Goldman Sachs and KKR are working with Nvidia on "
    "$500 billion in compute-as-\u00ad",
    "Apollo, BlackRock, Blackstone, Brookfield, Goldman Sachs and KKR are working with Nvidia on "
    "$500 billion in financing to",
    "Multiverse Computing's Quantization-Aware Healing produces a 4-bit model that beats its "
    "full-precision original on 7 of",
    "Firefox's Smart Window AI browsing mode can now pull current web info and show source links "
    "through a partnership with a",
    "Mistral Agentic Search introduces a multi-step retrieval loop for finding, inspecting, and "
    "verifying information across",
    "OpenAI banned accounts that very likely originated in Russia and promoted a self-described "
    "expert community based in the",
]
WHOLE_HEADLINES = [
    "Multiverse Computing's Quantization-Aware Healing beats the full-precision model it was "
    "quantized from",
    "More than 343,000 people in Indiana lost Medicaid coverage, as federal cuts threaten millions more",
    "The Verge reports DOGE's FAA overhaul ended up paving the way for Palantir to take over",
    "A new arm from Harbor Robotics ships in March at $4,200, and the company says small shops are "
    "the market it is built for",
]


@pytest.mark.parametrize("head", CUT_HEADLINES)
def test_a_headline_cut_at_the_limit_is_found(head):
    assert vf.headline_cut(head)


@pytest.mark.parametrize("head", WHOLE_HEADLINES)
def test_a_whole_headline_is_not_cut(head):
    assert vf.headline_cut(head) is None


def test_a_writer_headline_cut_at_the_limit_is_repaired(clean_checks):
    """Baseline 6's writer path: the writer schema still has a maxLength,
    and 20261218T101508Z shipped "...on 7 of" with no repair at all."""
    cut = CUT_HEADLINES[2]
    whole = "Multiverse Computing's Quantization-Aware Healing beats its full-precision original"
    fixed = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                            ("The arm costs $4,200.", "fact", ["f2"])], headline=whole)
    out, _ = run(variant(headline=cut), model=Model(repair=[fixed]))
    problems = json.loads(out.detail)["repair"]["problems"]
    assert ("headline", "headline_cut") in {(p["where"], p["check"]) for p in problems}
    assert out.headline == whole


def test_a_cut_headline_whose_repair_fails_falls_back_to_a_bullet(clean_checks):
    out, _ = run(variant(headline=CUT_HEADLINES[0]), model=Model(repair=[gateway.BadJSON("x", "{")]))
    d = json.loads(out.detail)
    assert d["headline_deleted"] == CUT_HEADLINES[0] and "headline_cut" in d["headline"]["blocking"]
    assert out.headline == "The Tern 3 ships in March."


def test_a_repaired_line_cut_at_a_quotation_mark_gives_way_to_the_drafts():
    """The new writer's trial shipped "... will now focus on the implications
    of": the repair wrote a straight quotation mark, which closed the string."""
    from hyperfeed.records import Sentence, Variant
    first = "OpenAI hired Dylan Scandinaro in February."
    whole = "He will now focus on the implications of \u201cself-improving\u201d AI, a risky kind."
    cut = "He will now focus on the implications of"
    def story(*texts, repaired=(), bullets=()):
        return Variant("s1", "full", ["f1"], headline="H", bullets=[
            Sentence(i, b, "fact", ["f1"], repaired=True) for i, b in enumerate(bullets)],
            sentences=[Sentence(i, x, "fact", ["f1"], repaired=i in repaired)
                       for i, x in enumerate(texts)])
    after = story(first, cut, repaired={1})
    undone = vf._undo_cuts(story(first, whole), after)
    assert undone == [{"where": "sentence 1", "text": cut}]
    assert [s.text for s in after.sentences] == [first, whole] and not after.sentences[1].repaired
    # The reply carries the draft's line as well: the cut copy goes.
    after = story(first, whole, cut, repaired={2})
    vf._undo_cuts(story(first, whole), after)
    assert [s.text for s in after.sentences] == [first, whole]
    # Cut early: the stub is shorter than a neighbour it resembles, which the
    # repair changed as well. The denial comes back, and nothing is said twice.
    short, new = "Inacay said the senator returned the money.", "Inacay said Schatz returned it in 2020."
    denial = "Inacay also said: \u201cAt no point has Senator Schatz ever discussed or agreed to it.\u201d"
    after = story(new, "Inacay also said:", repaired={0, 1})
    vf._undo_cuts(story(short, denial), after)
    assert [s.text for s in after.sentences] == [new, denial]
    # A whole repaired line stays, and so does a bullet drafted without a full stop.
    after = story(first, "He will study self-improving AI.", repaired={1}, bullets=["Harbor ships it now"])
    before = story(first, whole, bullets=["Harbor ships it in March"])
    assert vf._undo_cuts(before, after) == []
    assert after.sentences[1].repaired and after.bullets[0].text == "Harbor ships it now"
