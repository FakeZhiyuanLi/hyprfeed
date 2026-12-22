"""verify_variant: deterministic checks, decontext, FactCG, the reader, one
repair, deletion and the drop. Every model and verifier is a stub."""

from __future__ import annotations

import json
import re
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
    """A stub json_call answering by call name; records every call.

    decontext maps a sentence to (standalone, kind); a sentence it does not
    name comes back unchanged as a judgment. retry does the same for the
    decontext_retry call; a sentence it does not name gets its decontext
    answer again (a model that repeats itself)."""

    def __init__(self, decontext=None, repair=None, retry=None, causal=None, read=None,
                 accept=True):
        self.decontext = decontext or {}
        self.retry = retry or {}
        self.repair = list(repair or [])
        # causal_link: sentence -> "stated" | "not_stated" (default stated),
        # or an Exception raised for the whole call.
        self.causal = causal or {}
        # read: line, or (line before, line) -> True (all stated), False (not
        # stated), a list of assertions, or an Exception; default `accept`.
        self.read = read or {}
        self.accept = accept
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append({"purpose": purpose, "messages": messages, "schema": schema, "name": name})
        if name in ("decontext", "decontext_retry"):
            items = json.loads(messages[-1]["content"].split("Items:\n", 1)[1])
            table = self.decontext
            if name == "decontext_retry":
                if isinstance(self.retry, Exception):
                    raise self.retry
                table = dict(self.decontext, **self.retry)
            if isinstance(table, Exception):
                raise table
            out = []
            for item in items:
                answer = table.get(item["sentence"], (item["sentence"], "judgment"))
                if answer is not None:  # None: leave this item out of the reply
                    out.append({"i": item["i"], "standalone": answer[0], "kind": answer[1]})
            r = {"items": out}
        elif name == "causal_link":
            if isinstance(self.causal, Exception):
                raise self.causal
            items = json.loads(messages[-1]["content"].split("Items:\n", 1)[1])
            r = {"items": [{"i": it["i"], "cause": "c", "effect": "e", "evidence": "",
                            "link": self.causal.get(it["sentence"], "stated")} for it in items]}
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
        """(line before, line) of every reader call."""
        return [read_question(c["messages"]) for c in self.named("read")]


def read_question(messages):
    m = re.search(r"\n\nLine spoken before: (.*)\nLine to check: (.*)$", messages[-1]["content"])
    return ("" if m.group(1) == "(none)" else m.group(1)), m.group(2)


class FactCG:
    """Scores by claim: a dict claim -> score, default `default`."""

    def __init__(self, scores=None, default=0.9):
        self.scores = scores or {}
        self.default = default
        self.pairs = []

    def __call__(self, pairs):
        self.pairs += list(pairs)
        return [self.scores.get(claim, self.default) for _, claim in pairs]


class ScoreByPremise(FactCG):
    """Scores by (marker, claim): the first marker found in the premise wins;
    the marker None matches any premise."""

    def __call__(self, pairs):
        self.pairs += list(pairs)
        out = []
        for premise, claim in pairs:
            hit = [sc for (marker, c), sc in self.scores.items()
                   if c == claim and (marker is None or marker in premise)]
            out.append(hit[0] if hit else self.default)
        return out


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

    def check_sentence(sentence, facts, spans, offered=None):
        state["seen"].append((sentence.text, sentence.type, list(sentence.fact_ids)))
        if sentence.text in state["bad"]:
            return [Defect(state["bad"][sentence.text], True, "flagged by test")]
        return [{"check": "padding", "blocking": False, "detail": "logged only"}]

    monkeypatch.setattr(vf, "_check_sentence", check_sentence)
    monkeypatch.setattr(vf, "_story_problems", lambda sentences: list(state["story"]))
    monkeypatch.setattr(vf, "_meta_patterns", lambda: list(state["meta"]))
    monkeypatch.setattr(vf, "_sentence_prose", lambda text: [])
    return state


def run(v=None, *, model=None, factcg=None, facts=FACTS, **kw):
    model = model or Model()
    factcg = factcg or FactCG()
    out = vf.verify_variant(v or variant(), facts, SPANS, call=model, factcg=factcg, **kw)
    return out, model, factcg


# ----------------------------------------------------------------- basics


def test_clean_variant_passes_with_one_classification_call_and_no_repair(clean_checks):
    v = variant()
    out, model, factcg = run(v)
    assert not out.dropped
    assert model.asked() == [] and model.named("repair") == []
    # The one context sentence is classified; the fact sentences are not sent.
    [call] = model.named("decontext")
    items = json.loads(call["messages"][-1]["content"].split("Items:\n", 1)[1])
    assert [i["sentence"] for i in items] == ["Small shops are the market."]
    assert out.sentences[2].verdicts["decontext_kind"] == "judgment"
    assert all(s.verdicts["final"] == "pass" and not s.deleted for s in out.sentences + out.bullets)
    # headline + bullet + two fact sentences are entailment-checked; context is not
    assert len(factcg.pairs) == 4
    assert out.sentences[2].verdicts.get("factcg") is None
    v0 = out.sentences[0].verdicts
    assert v0["deterministic"] == [{"check": "padding", "blocking": False, "detail": "logged only"}]
    assert v0["entailment"] == "supported" and v0["factcg"] == 0.9 and v0["reader"] is None
    # the input is not mutated
    assert v.sentences[0].verdicts == {} and v.detail == ""
    detail = json.loads(out.detail)
    assert detail["repair"] == {"attempted": False} and detail["headline"]["final"] == "pass"


def test_headline_is_checked_as_a_fact_sentence_citing_every_bullets_facts(clean_checks):
    v = variant(bullets=[("Ships in March.", ["f1"]), ("Costs $4,200.", ["f2", "f1"])])
    run(v)
    assert clean_checks["seen"][0] == ("Harbor ships the Tern 3 in March", "fact", ["f1", "f2"])


def test_premise_is_cited_spans_plus_window_in_source_order():
    assert vf.premise(["f3", "f1"], FACTS, SPANS, window=1) == " ".join(
        SPANS[i].text for i in (1, 2, 4, 5, 6))
    assert vf.premise(["f2"], FACTS, SPANS, window=0) == SPANS[2].text
    assert vf.premise(["f9"], FACTS, SPANS) == ""


def test_factcg_premise_comes_from_source_spans_never_the_fact_sheet():
    _, _, factcg = run()
    for premise_text, _ in factcg.pairs:
        assert "The Tern 3 arm costs $4,200." not in premise_text  # f2's own wording
    assert factcg.pairs[2] == (" ".join(SPANS[i].text for i in (1, 2)), SPANS[1].text)


def test_already_dropped_variant_is_returned_untouched():
    v = Variant("s1", "full", [], dropped="undraftable")
    out, model, *_ = run(v)
    assert out is v and model.calls == []


def test_attribute_and_dict_defects_normalise():
    assert vf.defect_dict(Defect("x", True, "d")) == {"check": "x", "blocking": True, "detail": "d"}
    assert vf.defect_dict({"check": "y", "blocking": 0, "detail": "", "idx": 2}) == \
        {"check": "y", "blocking": False, "detail": "", "idx": 2}


# --------------------------------------------------------------- decontext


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


def test_pronoun_sentence_is_checked_as_its_standalone_rewrite_and_spoken_unchanged():
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("It costs $4,200.", "fact", ["f2"])])
    model = Model(decontext={"It costs $4,200.": ("The Tern 3 arm costs $4,200.", "claim")})
    out, model, factcg = run(v, model=model)
    assert len(model.named("decontext")) == 1
    call = model.named("decontext")[0]
    assert call["purpose"] == "repair"
    items = json.loads(call["messages"][-1]["content"].split("Items:\n", 1)[1])
    assert items == [{"i": 0, "previous": "Harbor Robotics will ship its Tern 3 arm in March.",
                      "sentence": "It costs $4,200."}]
    assert out.sentences[1].text == "It costs $4,200."
    assert out.sentences[1].verdicts["decontext"] == "The Tern 3 arm costs $4,200."
    assert ("The Tern 3 arm costs $4,200." in [c for _, c in factcg.pairs])
    assert "It costs $4,200." not in [c for _, c in factcg.pairs]
    assert not out.dropped


def test_pronoun_judgment_in_context_stays_judgment_but_a_resolved_claim_blocks():
    judged = variant(sentences=[
        ("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
        ("The arm costs $4,200.", "fact", ["f2"]),
        ("This is the part that should worry rivals.", "context", [])])
    model = Model(decontext={"This is the part that should worry rivals.":
                             ("The $4,200 price should worry rivals.", "judgment")})
    out, model, *_ = run(judged, model=model)
    assert out.sentences[2].verdicts["final"] == "pass" and not out.sentences[2].deleted
    assert model.named("repair") == []

    trap = variant(sentences=[
        ("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
        ("The arm costs $4,200.", "fact", ["f2"]),
        ("That is a research demo.", "context", [])])
    model = Model(decontext={"That is a research demo.": ("The Tern 3 arm is a research demo.", "claim")},
                  repair=[gateway.SchemaViolation(["x"], {})])
    out, model, *_ = run(trap, model=model,
                         factcg=FactCG({"The Tern 3 arm is a research demo.": 0.6}))
    s = out.sentences[2]
    assert s.verdicts["blocking"] == ["context_claim"] and s.deleted
    assert s.delete_reason == "context_claim"
    assert not out.dropped  # two fact sentences survive


def test_failed_decontext_blocks_the_pronoun_sentence(clean_checks):
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           ("It was founded in 2019.", "fact", ["f3"])])
    model = Model(decontext=gateway.BadJSON("x", "{"), repair=[gateway.Truncated("cut")])
    out, *_ = run(v, model=model)
    s = out.sentences[2]
    assert s.verdicts["decontext"] is None and "decontext_failed" in s.verdicts["blocking"]
    assert s.deleted


def test_a_claim_filed_as_a_transition_is_still_caught():
    """The writer labels its own sentences: a label must not exempt a claim."""
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           ("That is a research demo.", "transition", []),
                           ("Next comes the price.", "transition", [])])
    model = Model(decontext={"That is a research demo.": ("The Tern 3 arm is a research demo.", "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    out, model, *_ = run(v, model=model,
                         factcg=FactCG({"The Tern 3 arm is a research demo.": 0.6}))
    assert out.sentences[2].deleted and out.sentences[2].delete_reason == "transition_claim"
    assert not out.sentences[3].deleted  # a real transition is a judgment
    assert not out.dropped


def test_a_context_claim_without_a_pronoun_is_caught():
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           ("The arm is only a research demo.", "context", [])])
    model = Model(decontext={"The arm is only a research demo.": ("The arm is only a research demo.", "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    out, *_ = run(v, model=model, factcg=FactCG({"The arm is only a research demo.": 0.84}))
    assert out.sentences[2].deleted and out.sentences[2].delete_reason == "context_claim"
    detail = out.sentences[2].verdicts
    assert detail["entailment"] == "unsupported" and detail["factcg"] == 0.84


def test_a_context_claim_the_source_supports_is_kept():
    """51 of 58 context and transition sentences deleted as claims across four
    runs were true: a claim that cites nothing is checked against retrieved
    source sentences, at a higher bar than a cited one, and kept when it passes."""
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           ("Harbor Robotics is entering the robot arm market.", "context", [])])
    claim = "Harbor Robotics is entering the robot arm market."
    model = Model(decontext={claim: (claim, "claim")})
    factcg = FactCG({claim: 0.9})
    out, model, factcg = run(v, model=model, factcg=factcg)
    s = out.sentences[2]
    assert not s.deleted and s.verdicts["final"] == "pass", s.verdicts
    assert s.verdicts["entailment"] == "supported" and s.verdicts["premise_spans"]
    assert model.named("repair") == []
    # Scored against retrieved SOURCE sentences, never against the facts.
    [(premise, scored)] = [(p, c) for p, c in factcg.pairs if c == claim]
    assert premise == " ".join(SPANS[i].text for i in s.verdicts["premise_spans"])
    assert model.asked() == []   # this path has its own bar: the reader is not asked


def test_an_uncited_claim_below_the_bar_tells_the_repair_what_to_do():
    claim = "Harbor Robotics is entering the robot arm market."
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           (claim, "context", [])])
    model = Model(decontext={claim: (claim, "claim")}, repair=[gateway.BadJSON("x", "{")])
    out, model, *_ = run(v, model=model, factcg=FactCG({claim: 0.7}))
    [call] = model.named("repair")
    problems = call["messages"][-1]["content"]
    assert "Make it a fact sentence citing the facts it rests on, or cut what it asserts" in problems
    assert out.sentences[2].deleted


def test_retrieved_premise_ids():
    spans = {i: Span(i, t) for i, t in enumerate([
        "Harbor Robotics makes industrial arms.", "It was founded in Oslo.", "Weather was mild.",
        "Shares rose.", "The Tern 3 arm ships in March.", "Its price is $4,200.",
        "Analysts expect the arm market to grow.", "Unrelated sports news."], start=1)}
    ids = vf.retrieved_premise_ids("The Tern 3 arm market is growing.", spans, top_k=2, lede=1)
    assert ids == [1, 5, 7]                  # the lede, then the two best, in order
    assert vf.retrieved_premise_ids("The Tern 3 arm market is growing.", spans,
                                    top_k=2, lede=1) == ids          # deterministic
    assert vf.retrieved_premise_ids("", spans) == []
    assert vf.retrieved_premise_ids("Zebra quokka.", spans, top_k=2, lede=0) == []
    # Never more words than the cap: a premise over FactCG's window is refused.
    long = {1: Span(1, "arm " * 2000), 2: Span(2, "The arm market grows.")}
    assert vf.retrieved_premise_ids("The arm market grows.", long, max_words=100) == [2]


def test_a_context_sentence_the_classifier_leaves_out_fails_closed():
    model = Model(decontext={"Small shops are the market.": None}, repair=[gateway.BadJSON("x", "{")])
    out, *_ = run(model=model)
    assert out.sentences[2].deleted and out.sentences[2].delete_reason == "decontext_failed"


def test_an_opening_pronoun_has_no_antecedent_and_blocks_without_a_call():
    v = variant(sentences=[("It costs $4,200.", "fact", ["f2"]),
                           ("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The company was founded in 2019.", "fact", ["f3"])])
    out, model, *_ = run(v, model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert model.named("decontext") == []  # nothing to resolve it against
    s = out.sentences[0]
    assert s.verdicts["decontext"] is None and s.deleted and s.delete_reason == "opening_pronoun"
    assert not out.dropped


def test_a_rewrite_that_corrects_the_spoken_claim_cannot_launder_it():
    """The checks treat $4,000 as licensed by $4,200 (rounding), so FactCG is
    the only backstop for this figure, and it must judge what is SPOKEN."""
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("It costs $4,000.", "fact", ["f2"])])
    model = Model(decontext={"It costs $4,000.": ("The Tern 3 arm costs $4,200.", "claim")},
                  repair=[gateway.BadJSON("x", "{")], read={"It costs $4,000.": False})
    factcg = FactCG({"The Tern 3 arm costs $4,200.": 0.95, "It costs $4,000.": 0.05})
    out, model, factcg = run(v, model=model, factcg=factcg)
    s = out.sentences[1]
    # The rewrite changed more than the subject: rejected, retried (the stub
    # repeats itself), then the faithful fallback. The corrected figure is
    # never scored.
    assert s.verdicts["decontext_rejected"][0]["problem"] == "changed_predicate"
    assert s.verdicts["decontext_rejected"][0]["changed"] == ["4,000"]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert "The Tern 3 arm costs $4,200." not in {c for _, c in factcg.pairs}
    assert s.verdicts["factcg"] == 0.05 and s.verdicts["factcg_claim"] == "It costs $4,000."
    assert model.asked() == [("Harbor Robotics will ship its Tern 3 arm in March.", "It costs $4,000.")]
    assert s.deleted and s.delete_reason == "entailment"


def test_a_rewrite_that_only_replaces_the_subject_is_not_drift():
    assert vf.decontext_drift("It costs $4,200.", "The Tern 3 arm costs $4,200.") == []
    assert vf.decontext_drift("Its price is $4,200.", "The Tern 3 arm's price is $4,200.") == []
    assert vf.decontext_drift("They're shipping in March.", "Harbor and Acme are shipping in March.") == []
    assert vf.decontext_drift("It ships next month.", "The arm ships in March.") == ["month", "next"]


# ------------------------------------------- decontext retry and fallback


def items_of(call):
    return json.loads(call["messages"][-1]["content"].split("Items:\n", 1)[1])


PRONOUN_STORY = [("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                 ("It costs $4,200.", "fact", ["f2"])]


@pytest.mark.parametrize("spoken,standalone,earlier,expected", [
    # Baseline 5: "She" (Nandy) resolved to names nobody in the story said.
    ("She warned the BBC would die.", "Kiir warned the BBC would die.",
     ["Nandy told the Commons there would be a national media licence."], ["Kiir"]),
    ("She warned the BBC would die.", "Kemi Badinos warned the BBC would die.",
     ["Nandy told the Commons there would be a national media licence."], ["Kemi Badinos"]),
    # The source naming her is not enough: the story has not said her yet.
    ("She left.", "Ada Moss left.", ["Harbor Robotics was founded in 2019."], ["Ada Moss"]),
    ("She warned the BBC would die.", "Nandy warned the BBC would die.",
     ["Culture Secretary Lisa Nandy set out the plan.", "The fee is 150 pounds."], []),
    ("She warned the BBC would die.", "Lisa Nandy warned the BBC would die.",
     ["Culture Secretary Lisa Nandy set out the plan."], []),
    # Adjacent capitals the extractor runs together, each token said before.
    ("That partnership cuts tokens by 58 percent.",
     "The Harvey-Engram partnership cuts tokens by 58 percent.",
     ["Harvey partnered with Engram to train a model."], []),
    ("Those GPU numbers were measured on one H100.",
     "The DSpark GPU numbers were measured on one H100.",
     ["The DSpark draft models run faster on a GPU."], []),
    ("These checkpoints were trained with QAD.", "The GGUF checkpoints were trained with QAD.",
     ["Hugging Face released QAD Q4_0 GGUFs."], []),
    ("It costs $4,200.", "The Tern 3 arm costs $4,200.", [PRONOUN_STORY[0][0]], []),
])
def test_unsourced_names(spoken, standalone, earlier, expected):
    assert vf.unsourced_names(spoken, standalone, earlier) == expected


@pytest.mark.parametrize("text,opens", [
    ("That is a decline, not a gain.", True), ("It costs $4,200.", True),
    ("That means the teacher is smaller.", True), ("In March, it ships.", True),
    ("This week, Apple shipped the arm.", False), ("That film, Cully Hill Boys, debuted.", False),
    ("The 10 percent growth is a decline, not a gain.", False),
    ("Harvey introduced Harvey Tenet, its first open model.", False),
])
def test_opens_on_pronoun(text, opens):
    assert vf._opens_on_pronoun(text) is opens


@pytest.mark.parametrize("spoken,standalone,kept", [
    # The review's rewordings of the Stanford line: a lexical verb and a
    # comma read as a determiner phrase to _opens_on_pronoun.
    ("This marks a decline, not a gain.", "This marks a decline, not a gain.", True),
    ("That means a decline, not a gain.", "That means a decline, not a gain.", True),
    ("That represents a decline, not a gain.", "That represents a decline, not a gain.", True),
    ("But that marks a decline, not a gain.", "But that marks a decline, not a gain.", True),
    # The known cost: a determiner phrase left alone is retried too.
    ("This week, Apple shipped the arm.", "This week, Apple shipped the arm.", True),
    # Resolved, or never a pronoun opening.
    ("That marks a decline, not a gain.", "The 10 percent growth marks a decline, not a gain.", False),
    ("In March, it ships.", "In March, the Tern 3 arm ships.", False),
    ("Harvey introduced Harvey Tenet, its first open model.",
     "Harvey introduced Harvey Tenet, its first open model.", False),
])
def test_kept_opening_pronoun(spoken, standalone, kept):
    assert vf._kept_opening_pronoun(spoken, standalone) is kept


def test_rewrite_problem():
    before = ["Employment in the least exposed jobs grew by 10 percent."]
    assert vf.rewrite_problem("That is a decline, not a gain.", "That is a decline, not a gain.",
                              before) == {"problem": "unresolved"}
    assert vf.rewrite_problem("That is a decline, not a gain.",
                              "The 10 percent growth is a decline, not a gain.", before) is None
    # No line before: nothing to resolve against (an opening pronoun is
    # blocked before the model is asked).
    assert vf.rewrite_problem("That is a decline.", "That is a decline.", []) is None
    # A named subject with a pronoun in an appositive is not unresolved.
    assert vf.rewrite_problem("Harvey introduced Harvey Tenet, its first open model.",
                              "Harvey introduced Harvey Tenet, its first open model.", before) is None
    assert vf.rewrite_problem("She left.", "Kiir left.", before) == {
        "problem": "unsourced_names", "unsourced_names": ["Kiir"]}
    assert vf.rewrite_problem("That marks a decline, not a gain.",
                              "That marks a decline, not a gain.", before) == {"problem": "unresolved"}


def test_a_clean_rewrite_needs_no_retry():
    model = Model(decontext={"It costs $4,200.": ("The Tern 3 arm costs $4,200.", "claim")})
    out, model, *_ = run(variant(sentences=PRONOUN_STORY), model=model)
    assert model.named("decontext_retry") == []
    assert "decontext_rejected" not in out.sentences[1].verdicts


def test_a_hallucinated_subject_is_retried_with_the_problem_as_data():
    model = Model(decontext={"It costs $4,200.": ("The Kestrel arm costs $4,200.", "claim")},
                  retry={"It costs $4,200.": ("The Tern 3 arm costs $4,200.", "claim")})
    out, model, factcg = run(variant(sentences=PRONOUN_STORY), model=model,
                                   factcg=FactCG({"The Kestrel arm costs $4,200.": 0.05}))
    [call] = model.named("decontext_retry")
    assert call["purpose"] == vf.DECONTEXT_PURPOSE and call["messages"][0]["content"] == vf.DECONTEXT_RETRY_SYSTEM
    [item] = items_of(call)
    assert item["sentence"] == "It costs $4,200." and item["problem"] == "unsourced_names"
    assert item["unsourced_names"] == ["Kestrel"] and item["rejected"] == "The Kestrel arm costs $4,200."
    assert item["earlier"] == [PRONOUN_STORY[0][0]] and item["previous"] == PRONOUN_STORY[0][0]
    s = out.sentences[1]
    assert s.verdicts["decontext"] == "The Tern 3 arm costs $4,200."
    assert s.verdicts["decontext_rejected"][0]["unsourced_names"] == ["Kestrel"]
    assert "decontext_fallback" not in s.verdicts
    claims = [c for _, c in factcg.pairs]
    assert "The Tern 3 arm costs $4,200." in claims and "The Kestrel arm costs $4,200." not in claims
    assert not s.deleted


def test_a_hallucinated_subject_the_retry_repeats_is_scored_with_the_line_before():
    """Baseline 5 deleted three true "She ..." sentences on a subject the
    decontext model invented. The invented subject must never be scored."""
    model = Model(decontext={"It costs $4,200.": ("The Kestrel arm costs $4,200.", "claim")})
    out, model, factcg = run(variant(sentences=PRONOUN_STORY), model=model,
                                   factcg=FactCG({"The Kestrel arm costs $4,200.": 0.05}))
    assert len(model.named("decontext_retry")) == 1
    s = out.sentences[1]
    assert s.verdicts["decontext"] is None and s.verdicts["decontext_fallback"] == "previous_prepended"
    assert [r["standalone"] for r in s.verdicts["decontext_rejected"]] == [
        "The Kestrel arm costs $4,200.", "The Kestrel arm costs $4,200."]
    combined = f"{PRONOUN_STORY[0][0]} It costs $4,200."
    scored = {c: p for p, c in factcg.pairs}
    assert "The Kestrel arm costs $4,200." not in scored
    # Both lines' facts make the premise; the spoken line is scored alone too.
    assert SPANS[1].text in scored[combined] and SPANS[2].text in scored[combined]
    assert "It costs $4,200." in scored
    assert not s.deleted and s.verdicts["final"] == "pass"


def test_the_fallback_keeps_the_lower_score():
    combined = f"{PRONOUN_STORY[0][0]} It costs $4,200."
    model = Model(decontext={"It costs $4,200.": ("The Kestrel arm costs $4,200.", "claim")},
                  repair=[gateway.BadJSON("x", "{")], read={"It costs $4,200.": False})
    out, *_ = run(variant(sentences=PRONOUN_STORY), model=model,
                  factcg=FactCG({combined: 0.9, "It costs $4,200.": 0.1}))
    s = out.sentences[1]
    assert s.verdicts["factcg"] == 0.1 and s.verdicts["factcg_claim"] == "It costs $4,200."
    assert s.deleted and s.delete_reason == "entailment"


def test_a_failed_retry_call_falls_back_instead_of_blocking():
    model = Model(decontext={"It costs $4,200.": ("The Kestrel arm costs $4,200.", "claim")},
                  retry=gateway.BadJSON("x", "{"))
    out, *_ = run(variant(sentences=PRONOUN_STORY), model=model)
    s = out.sentences[1]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert s.verdicts["decontext_rejected"][-1]["problem"] == "retry_failed"
    assert "decontext_failed" not in s.verdicts["blocking"] and not s.deleted


STANFORD_SPANS = {
    1: Span(1, "Employment for young workers in the jobs most exposed to AI had fallen by about 11 percent."),
    2: Span(2, "Over the same period, employment for young workers in the least exposed jobs "
               "grew by 10 percent."),
}
STANFORD_FACTS = {"f1": Fact("f1", "Young workers' employment fell 11 percent in the most "
                             "AI-exposed jobs and grew 10 percent in the least exposed.", "figure", [1, 2])}
GREW = "Employment for young workers in the least exposed jobs grew by 10 percent."
DECLINE = "That is a decline, not a gain."


def stanford(third_type="fact", third_ids=("f1",)):
    return Variant("s1", "full", ["f1"], "Young workers lose ground in AI-exposed jobs", [],
                   [Sentence(0, "Employment for young workers in the jobs most exposed to AI fell "
                                "by about 11 percent.", "fact", ["f1"]),
                    Sentence(1, GREW, "fact", ["f1"]),
                    Sentence(2, DECLINE, third_type, list(third_ids))])


def test_an_unresolved_pronoun_is_retried_then_scored_with_the_line_before():
    """The Stanford mutation: decontext returned the line unchanged as
    judgment, the bare line was scored against the fact's OTHER half
    ("fallen"), and FactCG passed it at 0.77."""
    model = Model(repair=[gateway.BadJSON("x", "{")])   # unchanged, twice
    combined = f"{GREW} {DECLINE}"
    factcg = FactCG({DECLINE: 0.77, combined: 0.08})
    model.read[DECLINE] = False
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg)
    [call] = model.named("decontext_retry")
    [item] = items_of(call)
    assert item["sentence"] == DECLINE and item["problem"] == "unresolved"
    assert item["previous"] == GREW
    s = out.sentences[2]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert s.verdicts["factcg"] == 0.08 and s.verdicts["factcg_claim"] == combined
    assert s.deleted and s.delete_reason == "entailment"


def test_an_unresolved_pronoun_the_retry_resolves_uses_the_rewrite():
    resolved = "The 10 percent employment growth is a decline, not a gain."
    model = Model(retry={DECLINE: (resolved, "claim")}, repair=[gateway.BadJSON("x", "{")])
    factcg = FactCG({DECLINE: 0.77, resolved: 0.05})
    model.read[DECLINE] = False
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg)
    s = out.sentences[2]
    assert s.verdicts["decontext"] == resolved and "decontext_fallback" not in s.verdicts
    assert s.deleted and s.delete_reason == "entailment"


def test_an_unresolved_judgment_filed_as_context_is_recorded_not_deleted():
    """This is the part that should worry rivals. A whole-situation pronoun
    the model leaves alone as judgment: the rejected rewrites are recorded,
    and it is never scored or deleted (CLAUDE.md: judgment must survive
    resolution)."""
    model = Model()
    out = vf.verify_variant(stanford("context", ()), STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=FactCG())
    assert len(model.named("decontext_retry")) == 1
    s = out.sentences[2]
    assert [r["problem"] for r in s.verdicts["decontext_rejected"]] == ["unresolved", "unresolved"]
    assert s.verdicts["decontext_kind"] == "judgment"
    assert s.verdicts.get("factcg") is None and not s.deleted and s.verdicts["final"] == "pass"


def test_an_unresolved_claim_filed_as_context_is_scored_with_the_line_before():
    model = Model(decontext={DECLINE: (DECLINE, "claim")}, repair=[gateway.BadJSON("x", "{")])
    combined = f"{GREW} {DECLINE}"
    factcg = FactCG({combined: 0.3, DECLINE: 0.9})
    out = vf.verify_variant(stanford("context", ()), STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=factcg)
    s = out.sentences[2]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert {c for _, c in factcg.pairs} >= {combined, DECLINE}
    assert s.verdicts["factcg_claim"] == combined
    assert s.deleted and s.delete_reason == "context_claim"


def test_the_retry_fixes_the_subject_and_never_the_kind():
    """Baseline 5 replay: the retry resolved a true context line and called
    it a claim where the first reply had said judgment, and the 0.85 bar for
    uncited claims deleted it. The kind stays the first reply's both ways."""
    resolved = "The 10 percent growth is a decline, not a gain."
    model = Model(retry={DECLINE: (resolved, "claim")})
    factcg = FactCG({resolved: 0.3})
    out = vf.verify_variant(stanford("context", ()), STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=factcg)
    s = out.sentences[2]
    assert s.verdicts["decontext"] == resolved
    assert s.verdicts["decontext_kind"] == "judgment"
    assert resolved not in [c for _, c in factcg.pairs] and not s.deleted

    model = Model(decontext={DECLINE: (DECLINE, "claim")}, retry={DECLINE: (resolved, "judgment")},
                  repair=[gateway.BadJSON("x", "{")])
    out = vf.verify_variant(stanford("context", ()), STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=FactCG({resolved: 0.3}))
    s = out.sentences[2]
    assert s.verdicts["decontext_kind"] == "claim" and s.deleted
    assert s.delete_reason == "context_claim"


def test_the_fallback_does_not_lend_a_sentence_citing_nothing_its_neighbours_premise():
    v = variant(sentences=[PRONOUN_STORY[0], ("It has a sibling.", "fact", [])])
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, _, factcg, *_ = run(v, model=model)
    s = out.sentences[1]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert s.verdicts["entailment"] == "unsupported" and s.verdicts["factcg"] is None
    assert s.deleted


def test_an_opening_pronoun_still_fails_closed_without_a_retry():
    v = variant(sentences=[("It costs $4,200.", "fact", ["f2"])] + PRONOUN_STORY[:1])
    out, model, *_ = run(v, model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert model.named("decontext") == [] and model.named("decontext_retry") == []
    assert out.sentences[0].delete_reason == "opening_pronoun"


def test_a_rewrite_carrying_an_earlier_line_is_rejected():
    """A live retry returned the line before followed by the sentence, and
    FactCG scored both against the sentence's own facts: a true line went."""
    unclear = "It is unclear how many attempts it took, and Harbor will not say."
    carried = f"{PRONOUN_STORY[0][0]} {unclear}"
    assert vf.carried_lines(unclear, carried, [PRONOUN_STORY[0][0]]) == [PRONOUN_STORY[0][0]]
    assert vf.rewrite_problem(unclear, carried, [PRONOUN_STORY[0][0]]) == {"problem": "carried_line"}
    # A subject is a noun phrase, never a whole line; initials are not stops.
    assert vf.carried_lines("He ran it.", "Gorman ran A. Smith & Co. Productions.",
                            ["Gorman joined A. Smith & Co. Productions in 2019."]) == []
    v = variant(sentences=[PRONOUN_STORY[0], (unclear, "fact", ["f2"])])
    model = Model(decontext={unclear: (unclear, "claim")}, retry={unclear: (carried, "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    out, model, factcg = run(v, model=model, factcg=FactCG({carried: 0.02}))
    s = out.sentences[1]
    assert [r["problem"] for r in s.verdicts["decontext_rejected"]] == ["unresolved", "carried_line"]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    # Scored as the fallback: against BOTH lines' facts.
    assert all(SPANS[1].text in p and SPANS[2].text in p for p, c in factcg.pairs if c == carried)
    assert s.verdicts["factcg"] == 0.02   # this stub scores by claim alone


def test_a_lexical_verb_pronoun_line_is_retried_and_caught():
    """The review's rewording: "That marks" is a determiner phrase to
    _opens_on_pronoun, so it was scored bare and passed at 0.77."""
    marks = "That marks a decline, not a gain."
    v = stanford()
    v.sentences[2] = Sentence(2, marks, "fact", ["f1"])
    model = Model(repair=[gateway.BadJSON("x", "{")])   # unchanged, twice
    combined = f"{GREW} {marks}"
    model.read[marks] = False
    out = vf.verify_variant(v, STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=FactCG({marks: 0.77, combined: 0.1}))
    [item] = items_of(model.named("decontext_retry")[0])
    assert item["sentence"] == marks and item["problem"] == "unresolved"
    s = out.sentences[2]
    assert s.verdicts["factcg_claim"] == combined and s.deleted


def test_the_fallback_skips_a_judgment_line_for_the_nearest_fact_line():
    """Review: a true fact line behind "Every new graduate should pay close
    attention..." scored 0.958 alone and 0.152 with the judgment prepended."""
    judgment = "Every buyer should watch what comes next."
    v = variant(sentences=[PRONOUN_STORY[0], (judgment, "context", []), PRONOUN_STORY[1]])
    model = Model(decontext={"It costs $4,200.": ("The Kestrel arm costs $4,200.", "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    out, model, factcg = run(v, model=model)
    s = out.sentences[2]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    combined = f"{PRONOUN_STORY[0][0]} It costs $4,200."
    claims = {c for _, c in factcg.pairs}
    assert combined in claims and f"{judgment} It costs $4,200." not in claims
    assert s.verdicts["premise_spans"] == [1, 2, 3]
    assert not s.deleted


def test_with_no_fact_line_before_the_fallback_scores_the_spoken_line():
    lead = "Here is a story about robot arms."
    v = variant(sentences=[(lead, "transition", []), PRONOUN_STORY[1], PRONOUN_STORY[0]])
    model = Model(decontext={"It costs $4,200.": ("The Kestrel arm costs $4,200.", "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    out, model, factcg = run(v, model=model)
    assert len(model.named("decontext_retry")) == 1
    s = out.sentences[1]
    assert s.verdicts["decontext_fallback"] == "spoken"
    assert [c for _, c in factcg.pairs if "It costs" in c] == ["It costs $4,200."]


def test_an_accepted_retry_shows_where_the_source_names_its_subject():
    """Review: the retry resolved "They found..." to "Stanford University
    economists found...", a subject from lines back that the cited window
    never names, and a true line fell from 0.958 to 0.215."""
    founded = "It was founded in 2019."
    v = variant(sentences=[PRONOUN_STORY[0], ("The arm costs $4,200.", "fact", ["f2"]),
                           (founded, "fact", ["f3"])])
    model = Model(decontext={founded: ("Kestrel was founded in 2019.", "claim")},
                  retry={founded: ("Harbor Robotics was founded in 2019.", "claim")})
    out, *_ = run(v, model=model)
    s = out.sentences[2]
    assert s.verdicts["decontext"] == "Harbor Robotics was founded in 2019."
    assert s.verdicts["premise_spans"] == [1, 4, 5, 6]
    # A first reply that needed no retry keeps the cited window alone.
    model = Model(decontext={founded: ("Harbor Robotics was founded in 2019.", "claim")})
    out, *_ = run(v, model=model)
    assert out.sentences[2].verdicts["premise_spans"] == [4, 5, 6]


def test_introduced_name_span_ids():
    assert vf.introduced_name_span_ids("It was founded in 2019.", "Harbor Robotics was founded in 2019.",
                                       SPANS) == {1}
    # Tried token by token when the source never writes the whole name.
    assert vf.introduced_name_span_ids("They found it.", "Harbor Robotics engineers found it.",
                                       {7: Span(7, "Nothing here."), 8: Span(8, "Harbor said so.")}) == {8}
    assert vf.introduced_name_span_ids("It ships.", "It ships.", SPANS) == set()


def test_the_retry_prompt_is_in_the_eval_config_hash(monkeypatch):
    from hyperfeed.eval import harness
    before = harness.config_hash(harness.config_snapshot())
    monkeypatch.setattr(vf, "DECONTEXT_RETRY_SYSTEM", vf.DECONTEXT_RETRY_SYSTEM + "\nchanged\n")
    assert harness.config_hash(harness.config_snapshot()) != before


def test_a_first_call_failure_still_blocks_and_is_not_retried():
    model = Model(decontext=gateway.BadJSON("x", "{"), repair=[gateway.Truncated("cut")])
    out, model, *_ = run(variant(sentences=PRONOUN_STORY), model=model)
    assert model.named("decontext_retry") == []
    assert out.sentences[1].delete_reason == "decontext_failed"


# ------------------------------------------------------------- the reader

PRICE = "The arm costs $4,200."
SHIP = "Harbor Robotics will ship its Tern 3 arm in March."
NO_REPAIR = [gateway.BadJSON("x", "{")]


def borderline_pass():
    lo, hi = config.FACTCG_BORDERLINE
    score = round((max(lo, config.FACTCG_SUPPORTED) + hi) / 2, 3)
    assert score >= config.FACTCG_SUPPORTED and lo <= score <= hi
    return score


def test_the_reader_sees_the_whole_article_and_overrules_a_factcg_fail():
    spans = {0: Span(0, "This article was published by Harbor Robotics."), **SPANS}
    model = Model()
    out = vf.verify_variant(variant(), FACTS, spans, call=model, factcg=FactCG({PRICE: 0.2}),
                            title="Harbor's new arm")
    v = out.sentences[1].verdicts
    assert v["factcg"] == 0.2 and v["entailment"] == "supported" and v["disagreement"] is True
    assert v["final"] == "pass" and v["reader"]["ok"] is True
    assert v["reader"]["assertions"][0]["verdict"] == "stated" and v["reader"]["seconds"] >= 0
    [call] = model.named("read")
    assert call["messages"][0]["content"] == vf.READER_SYSTEM and call["schema"] == vf.READER_SCHEMA
    article = "\n".join(f"[{i}] {SPANS[i].text}" for i in SPANS)   # the byline gets no number
    assert call["messages"][1]["content"] == (
        f"Article, published by Harbor Robotics, titled \"Harbor's new arm\":\n{article}\n\n"
        f"Line spoken before: {SHIP}\nLine to check: {PRICE}")


def test_a_press_release_byline_gives_its_publisher():
    spans = {0: Span(0, "This press release was issued by Oslo Labs and published by PR Newswire."),
             1: SPANS[1]}
    text = vf.reader_messages("", "x", spans, "T")[1]["content"]
    assert text.startswith("Article, published by PR Newswire, titled 'T':\n[1] ")
    assert vf.reader_messages("", "x", {1: SPANS[1]})[1]["content"].startswith("Article:\n[1] ")


def test_the_reader_prompt_and_schema_are_the_measured_ones():
    """~/data/hyperfeed-eval/second-reader/judge2.py, arm q2. Change either and
    its numbers no longer describe the pipeline: measure again, then re-pin."""
    import hashlib
    def sha(text):
        return hashlib.sha256(text.encode()).hexdigest()[:16]
    assert sha(vf.READER_SYSTEM) == "7b043276f27388a6"
    assert sha(json.dumps(vf.READER_SCHEMA, sort_keys=True)) == "630226cbfc8cc712"
    purpose = config.PURPOSES[vf.READ_PURPOSE]
    assert purpose.model == config.PURPOSES["extract"].model
    assert (purpose.temperature, purpose.max_tokens, purpose.extra) == (0.0, 6000, {})


@pytest.mark.parametrize("assertions,ok", [
    ([("stated", [1])], True),
    ([("stated", [1, 2]), ("stated", [])], True),          # one with evidence is enough
    ([("stated", [])], False),                             # nothing points at the article
    ([("stated", [1]), ("not_stated", [])], False),
    ([("stated", [1]), ("contradicted", [2])], False),
    ([("stated", [1, 99])], False),                        # no such sentence
    ([("stated", [0])], False),                            # the byline is not one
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
    out = vf.verify_variant(variant(), FACTS, spans, call=model, factcg=FactCG({PRICE: 0.1}))
    s = out.sentences[1]
    assert s.verdicts["entailment"] == "unsupported" and "disagreement" not in s.verdicts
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


def test_the_reader_fails_a_borderline_pass_and_a_confident_one_is_not_asked():
    model = Model(repair=NO_REPAIR, read={PRICE: False})
    out, model, _ = run(factcg=FactCG({PRICE: borderline_pass()}), model=model)
    v = out.sentences[1].verdicts
    assert v["entailment"] == "unsupported" and v["disagreement"] is True and out.sentences[1].deleted
    assert model.asked() == [(SHIP, PRICE)]
    _, model, _ = run(factcg=FactCG(default=0.95))
    assert model.asked() == []


def test_bullets_and_the_headline_are_read_alone():
    v = variant()
    _, model, _ = run(v, factcg=FactCG(default=0.2))
    assert model.asked() == [("", v.headline), ("", v.bullets[0].text), ("", SHIP), (SHIP, PRICE)]


def test_an_unchanged_line_is_not_asked_twice_across_the_repair(clean_checks):
    clean_checks["bad"]["The arm costs $4,000."] = "figure_provenance"
    v = variant(sentences=[(SHIP, "fact", ["f1"]), ("The arm costs $4,000.", "fact", ["f2"])])
    fixed = repaired_reply([(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"])])
    out, model, _ = run(v, model=Model(repair=[fixed]), factcg=FactCG({SHIP: 0.55}))
    assert model.asked() == [("", SHIP)]
    assert out.sentences[0].verdicts["round"] == 2
    assert out.sentences[0].verdicts["reader"]["cached"] is True


def test_a_line_is_asked_again_when_the_line_before_it_changed(clean_checks):
    clean_checks["bad"][SHIP] = "figure_provenance"
    new = "Harbor Robotics will ship the Tern 3 in March."
    v = variant(sentences=[(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"])])
    fixed = repaired_reply([(new, "fact", ["f1"]), (PRICE, "fact", ["f2"])])
    model = Model(repair=[fixed], read={(new, PRICE): False})
    out, model, _ = run(v, model=model, factcg=FactCG({PRICE: 0.2}))
    assert model.asked() == [(SHIP, PRICE), (new, PRICE)] and out.sentences[1].deleted


def test_a_memo_handed_in_is_shared_between_variants():
    memo = {}
    for _ in range(2):
        out, model, _ = run(factcg=FactCG({PRICE: 0.2}), reader_memo=memo)
    assert model.asked() == [] and list(memo) == [(SHIP, PRICE)]
    assert out.sentences[1].verdicts["reader"]["cached"] is True


@pytest.mark.parametrize("check", ["figure_provenance", "name_unsourced", "status_conflict"])
def test_a_line_another_check_blocks_is_never_sent(clean_checks, check):
    clean_checks["bad"][PRICE] = check
    out, model, _ = run(factcg=FactCG({PRICE: 0.1}), model=Model(repair=NO_REPAIR))
    assert model.asked() == []
    assert out.sentences[1].verdicts["blocking"] == [check, "entailment"]


@pytest.mark.parametrize("score", [0.95, 0.1])
def test_a_name_from_elsewhere_is_an_alarm_the_reader_answers(clean_checks, score):
    """Wrong on all 16 lines it deleted in baseline 8 ("Governor Newsom")."""
    clean_checks["bad"][PRICE] = "name_from_elsewhere"
    out, model, _ = run(factcg=FactCG({PRICE: score}))
    s = out.sentences[1]
    assert model.asked() == [(SHIP, PRICE)] and not s.deleted
    assert s.verdicts["final"] == "pass" and s.verdicts["blocking"] == []
    [d] = s.verdicts["deterministic"]
    assert (d["check"], d["blocking"], d["cleared_by"]) == ("name_from_elsewhere", False, "reader")

    out, model, _ = run(factcg=FactCG({PRICE: score}), model=Model(read={PRICE: False}, repair=NO_REPAIR))
    s = out.sentences[1]
    assert s.verdicts["blocking"] == ["name_from_elsewhere", "entailment"]
    assert s.verdicts["entailment"] == "unsupported" and s.deleted
    assert s.verdicts["deterministic"][0]["blocking"] is True


@pytest.mark.parametrize("check", vf._NO_RESCUE_CHECKS)
def test_a_line_that_must_not_be_rescued_is_not_sent(monkeypatch, check):
    monkeypatch.setattr(vf, "_spoken_defects", lambda s, facts, headline=False: (
        [Defect(check, False, "advisory only")] if s.text == PRICE else []))
    out, model, _ = run(factcg=FactCG({PRICE: 0.4}), model=Model(repair=NO_REPAIR * 2))
    s = out.sentences[1]
    assert model.asked() == [] and s.deleted and s.verdicts["no_rescue"] == ["advisory only"]
    # Borderline and passing: nothing to rescue, so the reader may still refuse it.
    out, model, _ = run(factcg=FactCG({PRICE: borderline_pass()}), model=Model(repair=NO_REPAIR))
    assert model.asked() == [(SHIP, PRICE)] and not out.sentences[1].deleted


@pytest.mark.parametrize("fault", [gateway.Truncated("cut"), gateway.BadJSON("x", "{"),
                                   gateway.SchemaViolation(["bad"], {})])
def test_an_unusable_reply_blocks_the_line_and_is_recorded(fault):
    model = Model(read={PRICE: fault}, repair=NO_REPAIR)
    out, model, _ = run(factcg=FactCG({PRICE: borderline_pass()}), model=model)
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
        run(factcg=FactCG({PRICE: 0.2}), model=Model(read={PRICE: fault}))


# An accepted line was read with the line before it.

SUM = "Harbor Robotics credits that to its new motor."


def reread_story():
    return variant(sentences=[(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"]), (SUM, "fact", ["f3"]),
                              ("Harbor Robotics was founded in 2019.", "fact", ["f3"])])


def test_a_line_whose_line_before_was_deleted_is_read_again(clean_checks):
    clean_checks["bad"][PRICE] = "figure_provenance"
    factcg = FactCG({SUM: 0.2})
    out, model, _ = run(reread_story(), factcg=factcg, model=Model(repair=NO_REPAIR))
    s = out.sentences[2]
    assert model.asked() == [(PRICE, SUM), (SHIP, SUM)] and not s.deleted
    assert s.verdicts["reader_reread"]["ok"] is True and s.verdicts["reader_reread"]["before"] == SHIP

    model = Model(repair=NO_REPAIR, read={(SHIP, SUM): False})
    out, *_ = run(reread_story(), factcg=factcg, model=model)
    assert out.sentences[2].deleted and out.sentences[2].delete_reason == "antecedent_deleted"
    assert not out.sentences[3].deleted   # FactCG passed it on its own

    # A line FactCG passed is not the reader's, and nothing was deleted here.
    clean_checks["bad"].clear()
    _, model, _ = run(reread_story(), factcg=factcg)
    assert model.asked() == [(PRICE, SUM)]


def test_a_rewrite_only_the_spoken_line_was_read_for_is_not_trusted(clean_checks):
    """The reader passes "He ...", FactCG failed the rewrite that names the
    wrong man, and the line that said who he is goes: the rewrite must not
    be spoken, or be the reason to keep the line, on the reader's yes."""
    first = "Ada Moss and Bo Lind run Harbor Robotics."
    second = "Bo Lind founded it in Oslo."
    he = "He left in May."
    wrong = "Bo Lind left in May."
    clean_checks["bad"][second] = "figure_provenance"
    v = variant(sentences=[(first, "fact", ["f1"]), (second, "fact", ["f2"]), (he, "fact", ["f3"]),
                           (SHIP, "fact", ["f1"])])
    model = Model(decontext={he: (wrong, "claim")}, read={(first, wrong): False}, repair=NO_REPAIR)
    out, model, _ = run(v, model=model, factcg=FactCG({wrong: 0.1}))
    assert (second, he) in model.asked() and out.sentences[2].deleted
    assert out.sentences[2].delete_reason == "antecedent_deleted"


def test_empty_premise_is_unsupported_without_a_verifier_call():
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           ("It has a sibling.", "fact", [])])
    model = Model(decontext={"It has a sibling.": ("The arm has a sibling.", "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    out, _, factcg, *_ = run(v, model=model)
    s = out.sentences[2]
    assert s.verdicts["entailment"] == "unsupported" and s.verdicts["factcg"] is None
    assert "The arm has a sibling." not in [c for _, c in factcg.pairs]
    assert s.deleted


def test_factcg_returning_the_wrong_count_raises():
    with pytest.raises(RuntimeError):
        run(factcg=lambda pairs: [0.9])


# ----------------------------------------------------------------- repair


def repaired_reply(sentences, bullets=None, headline="Harbor ships the Tern 3 in March"):
    return {"headline": headline,
            "bullets": bullets if bullets is not None else [{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]}],
            "sentences": [{"text": t, "type": k, "fact_ids": ids} for t, k, ids in sentences]}


def test_first_draft_fails_repair_fixes_it_and_everything_is_rechecked(clean_checks):
    bad = "The arm costs $4,000."
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           (bad, "fact", ["f2"])])
    clean_checks["bad"][bad] = "figure_provenance"
    fixed = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                            ("The arm costs $4,200.", "fact", ["f2"])])
    model = Model(repair=[fixed])
    out, model, factcg = run(v, model=model)
    assert not out.dropped
    assert [s.text for s in out.sentences] == ["Harbor Robotics will ship its Tern 3 arm in March.",
                                               "The arm costs $4,200."]
    assert [s.repaired for s in out.sentences] == [False, True]
    assert all(s.verdicts["round"] == 2 and s.verdicts["final"] == "pass" for s in out.sentences)
    # Steps 1-3 re-ran on the repaired draft (round 2 rechecked every sentence).
    assert [t for t, _, _ in clean_checks["seen"]].count("Harbor Robotics will ship its Tern 3 arm in March.") == 2
    assert len(factcg.pairs) == 4 + 4  # headline, bullet, two sentences; twice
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
    out, model, *_ = run(v, model=Model(repair=[still_bad]))
    assert len(model.named("repair")) == 1  # ONE repair, never a loop
    s = out.sentences[1]
    assert s.deleted and s.delete_reason == "figure_provenance" and s.verdicts["round"] == 2
    assert out.dropped == "unverifiable"
    assert "1 verified fact sentence" in json.loads(out.detail)["drop_reason"]


def test_repair_with_prompt_echo_is_rejected(clean_checks):
    clean_checks["bad"]["The arm costs $4,200."] = "figure_provenance"
    echo = repaired_reply([("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("In this draft the arm costs $4,200.", "fact", ["f2"])])
    out, model, factcg, *_ = run(model=Model(repair=[echo]))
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


def test_deleting_an_antecedent_deletes_the_pronoun_sentence_after_it(clean_checks):
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,000.", "fact", ["f2"]),
                           ("It was founded in 2019.", "fact", ["f3"]),
                           ("That makes it a young company.", "context", []),
                           ("The company has 80 employees.", "fact", ["f3"])])
    clean_checks["bad"]["The arm costs $4,000."] = "figure_provenance"
    # A descriptive subject is never spoken in the pronoun's place.
    model = Model(decontext={"It was founded in 2019.": ("The arm maker was founded in 2019.",
                                                         "claim"),
                             "That makes it a young company.": ("Harbor is a young company.", "judgment")},
                  repair=[gateway.Truncated("cut")])
    out, *_ = run(v, model=model)
    assert [(s.deleted, s.delete_reason) for s in out.sentences] == [
        (False, ""), (True, "figure_provenance"), (True, "antecedent_deleted"),
        (True, "antecedent_deleted"), (False, "")]
    assert not out.dropped


# A kept line that names Harbor Robotics without making it the subject.
_PARK = "Ada Park says Harbor Robotics will ship its Tern 3 arm in March."


def _cascade(clean_checks, third, standalone, *, bad_rewrite=False, first=None):
    v = variant(sentences=[(first or "Harbor Robotics will ship its Tern 3 arm in March.", "fact",
                            ["f1"]),
                           ("The arm costs $4,000.", "fact", ["f2"]),
                           (third, "fact", ["f3"])])
    clean_checks["bad"]["The arm costs $4,000."] = "figure_provenance"
    if bad_rewrite:
        clean_checks["bad"][standalone] = "name_from_elsewhere"
    model = Model(decontext={third: (standalone, "claim")}, repair=[gateway.Truncated("cut")])
    out, *_ = run(v, model=model)
    return out.sentences[2]


def test_a_passed_rewrite_naming_an_earlier_subject_is_spoken_instead(clean_checks):
    """Baseline 7 cut Aschbacher's "He said every year of delay ..." when the
    line before went, though its rewrite "Aschbacher said ..." had passed."""
    s = _cascade(clean_checks, "It was founded in 2019.", "Harbor Robotics was founded in 2019.",
                 first=_PARK)
    assert not s.deleted and s.text == "Harbor Robotics was founded in 2019."
    assert s.verdicts["antecedent_deleted_but"]["spoken"] == "It was founded in 2019."


@pytest.mark.parametrize("third, standalone, kw", [
    # The rewrite fails a deterministic check as a spoken line.
    ("It was founded in 2019.", "Harbor Robotics was founded in 2019.", {"bad_rewrite": True}),
    # A pronoun left in the line still points past the deleted one.
    ("He said it is hard to control.", "Harbor Robotics said it is hard to control.", {}),
    # A name no kept line has given the listener.
    ("He was founded in 2019.", "Bo Smith was founded in 2019.", {}),
])
def test_a_rewrite_is_not_spoken_unless_it_stands_alone(clean_checks, third, standalone, kw):
    s = _cascade(clean_checks, third, standalone, first=_PARK, **kw)
    assert s.deleted and s.delete_reason == "antecedent_deleted"


def test_a_pronoun_that_still_lands_on_the_kept_line_before_is_kept(clean_checks):
    """Harvey's "It also incorporates ..." after a deleted line: the rewrite
    names Harvey Tenet, the subject of the kept line before it."""
    s = _cascade(clean_checks, "It also has a gripper.", "Harvey Tenet also has a gripper.",
                 first="According to Harvey, Harvey Tenet ships in March.")
    assert not s.deleted and s.text == "It also has a gripper."
    assert s.verdicts["antecedent_deleted_but"] == {"resolved_by": 0}


def test_an_expletive_it_has_nothing_to_resolve(clean_checks):
    s = _cascade(clean_checks, "It is unclear how many arms will ship.",
                 "It is unclear how many arms will ship.")
    assert not s.deleted and s.verdicts["antecedent_deleted_but"] == {"expletive": True}


@pytest.mark.parametrize("third", [
    "It is likely to cost less than $1,000.",
    "It is unlikely to ship before 2027.",
    "It was easy to set up in testing.",
    "It is hard to repair without special tools.",
    "It was difficult to tell apart from a human.",
    "It is possible to run entirely offline.",
])
def test_an_it_before_an_infinitive_refers_to_the_deleted_line(clean_checks, third):
    """Review of fix7/vetoes: "It is hard to repair" is the deleted line's
    gripper, and the rewrite said so; kept, it would be spoken about the
    arm in the line before."""
    s = _cascade(clean_checks, third, third.replace("It ", "The arm's gripper ", 1))
    assert s.deleted and s.delete_reason == "antecedent_deleted", s


def test_an_it_the_rewrite_resolved_is_not_expletive(clean_checks):
    s = _cascade(clean_checks, "It is unclear whether it will ship.",
                 "Whether the arm's gripper will ship is unclear.")
    assert s.deleted and s.delete_reason == "antecedent_deleted", s


def test_failing_headline_is_removed(clean_checks):
    clean_checks["bad"]["Harbor ships the Tern 3 in March"] = "names_subset"
    out, *_ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    # Removed, and replaced by the first bullet that passed: a page needs one.
    # It is the only verified bullet, so it stays on the list (a page keeps
    # one); the duplicate is recorded with its citations and verdicts.
    assert out.headline == "The Tern 3 ships in March."
    assert [b.text for b in out.bullets] == ["The Tern 3 ships in March."]
    d = json.loads(out.detail)
    assert d["headline_deleted"] == "Harbor ships the Tern 3 in March"
    assert d["headline_fallback"] == "first verified bullet"
    [moved] = d["bullet_is_headline"]
    assert moved["text"] == "The Tern 3 ships in March." and moved["fact_ids"] == ["f1"]
    assert moved["verdicts"]["final"] == "pass"
    assert d["bullet_is_headline_kept"] == "the only verified bullet"


def test_failing_headline_with_no_passing_bullet_stays_empty(clean_checks):
    clean_checks["bad"]["Harbor ships the Tern 3 in March"] = "names_subset"
    clean_checks["bad"]["The Tern 3 ships in March."] = "status_word"
    out, *_ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert out.headline == "" and "headline_fallback" not in json.loads(out.detail)


def test_failing_bullet_is_deleted_not_the_story(clean_checks):
    clean_checks["bad"]["The Tern 3 ships in March."] = "status_word"
    out, *_ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert out.bullets[0].deleted and out.bullets[0].delete_reason == "status_word"
    assert not out.dropped


def test_story_level_blocking_defect_without_a_sentence_drops_the_story(clean_checks):
    clean_checks["story"] = [{"check": "repetition", "blocking": True, "detail": "story repeats"}]
    out, model, *_ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
    assert len(model.named("repair")) == 1
    assert out.dropped == "unverifiable" and "repetition" in json.loads(out.detail)["drop_reason"]


def test_story_defect_with_an_index_lands_on_that_sentence(clean_checks):
    clean_checks["story"] = [{"check": "signoff", "blocking": True, "detail": "sign-off", "idx": 2},
                             {"check": "padding_index", "blocking": False, "detail": "logged"}]
    out, *_ = run(model=Model(repair=[gateway.BadJSON("x", "{")]))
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
    out = vf.verify_variant(real_variant(GOOD), facts, spans, call=model, factcg=FactCG())
    assert not out.dropped and model.calls == [], out.detail
    assert all(s.verdicts["final"] == "pass" for s in out.sentences)


def test_real_checks_first_draft_fails_and_the_repair_is_rechecked(real_checks):
    facts, spans = real_checks
    draft = [GOOD[0], ("The Tern 3 arm costs $9,999.", "fact", ["f2"]), GOOD[2]]
    fixed = repaired_reply(GOOD, bullets=[{"text": "Harbor Robotics will ship the Tern 3 arm in March.",
                                           "fact_ids": ["f1"]}],
                           headline="Harbor Robotics will ship the Tern 3 arm in March")
    model = Model(repair=[fixed])
    out = vf.verify_variant(real_variant(draft, headline="Harbor Robotics ships the Tern 3 arm in March"),
                            facts, spans, call=model, factcg=FactCG())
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
    out = vf.verify_variant(real_variant(draft), facts, spans, call=model, factcg=FactCG())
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
    out = vf.verify_variant(v, facts, spans, call=model, factcg=FactCG())
    assert model.calls == [] and not any(s.deleted for s in out.sentences), out.detail


def test_meta_word_the_source_uses_is_not_echo():
    reply = repaired_reply([("The schema change ships in May.", "fact", ["f1"])])
    patterns = [("schema", r"(?i:\bschema\b)")]
    assert vf.echo_problem(reply, [], patterns) is not None
    assert vf.echo_problem(reply, [], patterns, "The schema change ships in May.") is None


def test_a_story_defect_repeating_a_sentence_defect_counts_once(clean_checks):
    clean_checks["bad"]["Small shops are the market."] = "prompt_echo"
    clean_checks["story"] = [{"check": "prompt_echo", "blocking": True, "detail": "flagged by test", "idx": 2}]
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, model, *_ = run(model=model)
    problems = json.loads(model.named("repair")[0]["messages"][-1]["content"]
                          .split("not text to reuse):\n", 1)[1])
    assert problems == [{"where": "sentence 2", "check": "prompt_echo", "detail": "flagged by test"}]
    assert out.sentences[2].verdicts["blocking"] == ["prompt_echo"]


# ----------------------------------------------------------------- prompts

QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')


@pytest.mark.parametrize("prompt", [vf.DECONTEXT_SYSTEM, vf.DECONTEXT_RETRY_SYSTEM, vf.REPAIR_SYSTEM,
                                    vf.CAUSAL_SYSTEM, vf.READER_SYSTEM])
def test_prompts_have_no_worked_examples(prompt):
    assert QUOTED.findall(prompt) == []
    for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
        assert marker not in prompt.lower()


def test_the_retry_prompt_sets_no_length_target():
    added = vf.DECONTEXT_RETRY_SYSTEM[len(vf.DECONTEXT_SYSTEM):].lower()
    assert vf.DECONTEXT_RETRY_SYSTEM.startswith(vf.DECONTEXT_SYSTEM)
    assert not re.search(r"\b(?:words?|seconds?|minutes?)\b|at least", added)


@pytest.mark.live
def test_live_decontext_and_repair_schemas_are_accepted(clean_checks):
    spans = {1: Span(1, "Lakeside Library will open a tool lending shelf in May."),
             2: Span(2, "The shelf will hold 40 tools.")}
    facts = {"f1": Fact("f1", "Lakeside Library will open a tool lending shelf in May.", "event", [1]),
             "f2": Fact("f2", "The shelf will hold 40 tools.", "figure", [2])}
    v = Variant("live1", "full", ["f1", "f2"], "Lakeside Library opens a tool shelf in May",
                [Sentence(0, "The shelf opens in May.", "fact", ["f1"])],
                [Sentence(0, "Lakeside Library will open a tool lending shelf in May.", "fact", ["f1"]),
                 Sentence(1, "It will hold 50 tools.", "fact", ["f2"])])
    # Stub FactCG: the 50 is wrong, so the reader and one repair are called for real.
    factcg = lambda pairs: [0.1 if "50" in c else 0.9 for _, c in pairs]  # noqa: E731
    out = vf.verify_variant(v, facts, spans, factcg=factcg)
    print(out.dropped, [(s.text, s.deleted, s.verdicts.get("decontext")) for s in out.sentences])
    print(json.loads(out.detail)["repair"].get("accepted"), json.loads(out.detail)["repair"].get("reason"))
    assert json.loads(out.detail)["repair"]["attempted"] is True


# ------------------------------------------------------------ premise anchors
# The first full M1 baseline deleted "Harvey Tenet achieves state-of-the-art
# performance on LAB Contracts" at FactCG 0.04: the cited span says "It
# achieves ...", and the span naming Harvey Tenet sat paragraphs earlier.

ANCHOR_SPANS = {
    1: Span(1, "Harvey introduced Harvey Tenet, its first open-weight model."),
    2: Span(2, "The firm trained it with outside researchers."),
    3: Span(3, "Training took four months."),
    4: Span(4, "The data came from public filings."),
    5: Span(5, "It achieves the top score on LAB Contracts."),
    6: Span(6, "Pricing was not disclosed."),
}
ANCHOR_FACTS = {
    "f1": Fact("f1", "Harvey Tenet achieves the top score on LAB Contracts.", "claim", [5],
               names=["Harvey Tenet", "LAB Contracts"]),
    "f2": Fact("f2", "It achieves the top score on LAB Contracts.", "claim", [5]),
}


def test_premise_adds_the_span_that_first_names_a_carried_subject():
    claim = "Harvey Tenet achieves the top score on LAB Contracts."
    assert vf.premise_ids(["f1"], ANCHOR_FACTS, ANCHOR_SPANS, window=1, claims=[claim]) == [1, 4, 5, 6]
    assert vf.premise(["f1"], ANCHOR_FACTS, ANCHOR_SPANS, window=1, claims=[claim]).startswith(
        ANCHOR_SPANS[1].text + " " + ANCHOR_SPANS[4].text)


def test_premise_adds_no_anchor_for_a_name_no_cited_fact_carries():
    # A borrowed name: check_sentence blocks it, and the premise must not
    # hand the verifier the context that would make it look supported.
    claim = "Harvey Tenet achieves the top score on LAB Contracts."
    assert vf.premise_ids(["f2"], ANCHOR_FACTS, ANCHOR_SPANS, window=1, claims=[claim]) == [4, 5, 6]


def test_premise_without_claims_is_the_window_alone():
    assert vf.premise_ids(["f1"], ANCHOR_FACTS, ANCHOR_SPANS, window=1) == [4, 5, 6]
    assert vf.premise_ids(["f9"], ANCHOR_FACTS, ANCHOR_SPANS, claims=["Harvey Tenet."]) == []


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


def test_an_uncited_claim_whose_rewrite_drifted_is_scored_as_spoken_too():
    """Review: the context path scored only the rewrite, so "leaving" shipped
    on a rewrite that said "entering". The lower score stands, as for facts."""
    spoken = "Harbor Robotics is leaving the robot arm market."
    rewrite = "Harbor Robotics is entering the robot arm market."
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           (spoken, "context", [])])
    model = Model(decontext={spoken: (rewrite, "claim")}, repair=[gateway.BadJSON("x", "{")])
    factcg = FactCG({rewrite: 0.95, spoken: 0.05})
    out, model, factcg, *_ = run(v, model=model, factcg=factcg)
    s = out.sentences[2]
    assert s.deleted and s.delete_reason == "context_claim", s.verdicts
    # Now rejected before scoring (changed_predicate), and the fallback
    # scores what is spoken: the "entering" rewrite is never scored.
    assert s.verdicts["decontext_rejected"][0]["problem"] == "changed_predicate"
    assert s.verdicts["factcg"] == 0.05
    assert spoken in {c for _, c in factcg.pairs} and rewrite not in {c for _, c in factcg.pairs}


def test_a_status_error_filed_as_context_needs_the_source_to_support_it():
    """Review: a context sentence skips the deterministic status check, so a
    'has shipped' about an announced product rests on FactCG at 0.85."""
    claim = "Harbor Robotics has shipped the Tern 3 arm."
    v = variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"]),
                           (claim, "context", [])])
    model = Model(decontext={claim: (claim, "claim")}, repair=[gateway.BadJSON("x", "{")])
    out, *_ = run(v, model=model, factcg=FactCG({claim: 0.3}))
    assert out.sentences[2].deleted and out.sentences[2].delete_reason == "context_claim"


def test_a_headline_restating_the_opening_sentence_passes_on_its_facts():
    """A headline is checked against its bullets' facts, but it usually
    restates the opening sentence, which no bullet may cite: 53 of 60 headlines
    blocked across five runs were true. It now also passes on the opening
    sentence's facts alone (each premise kept narrow)."""
    v = variant(headline="Harbor Robotics will ship its Tern 3 arm in March",
                bullets=[("The arm costs $4,200.", ["f2"])],
                sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"])])
    head = "Harbor Robotics will ship its Tern 3 arm in March"
    # The bullets' premise (span 2 +/- 1) holds span 3; the opening's (span 1 +/- 1) does not.
    factcg = ScoreByPremise({("Rivals sell", head): 0.1, (None, head): 0.9})
    out, model, factcg = run(v, factcg=factcg, model=Model(accept=False))
    h = json.loads(out.detail)["headline"]
    assert out.headline == head and h["final"] == "pass", h
    assert h["cited_as"] == "opening sentence" and h["bullets_citation"]["fact_ids"] == ["f2"]
    assert model.asked() == []   # one citation passes outright: nothing to ask


def test_a_headline_neither_citation_supports_is_deleted():
    v = variant(headline="Harbor Robotics has shipped the Tern 3 arm",
                bullets=[("The arm costs $4,200.", ["f2"])],
                sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"])])
    head = "Harbor Robotics has shipped the Tern 3 arm"
    model = Model(repair=[gateway.BadJSON("x", "{")], accept=False)
    factcg = ScoreByPremise({("Rivals sell", head): 0.1, (None, head): 0.2})
    out, *_ = run(v, model=model, factcg=factcg)
    assert model.asked() == [("", head)]   # the reader answers for the line, once
    d = json.loads(out.detail)
    assert "headline_deleted" in d and out.headline != d["headline_deleted"]
    assert d["headline"]["opening_citation"]["fact_ids"] == ["f1"]


def test_a_content_veto_on_the_bullets_citation_is_not_rescued(real_checks):
    """Review: the opening fact's premise left out "will ship in March", so a
    false "has shipped" headline passed on it although the bullets' citation
    caught the status conflict deterministically."""
    spans = {1: Span(1, "Harbor Robotics finished testing its Tern 3 arm this week."),
             2: Span(2, "Engineers ran it for 500 hours."),
             3: Span(3, "The team is based in Oslo."),
             4: Span(4, "Harbor Robotics will ship the Tern 3 arm in March."),
             5: Span(5, "It has 80 employees.")}
    from hyperfeed.checks.facts import check_fact
    facts = {"f1": check_fact(Fact("f1", "Harbor Robotics finished testing its Tern 3 arm this week.",
                                   "event", [1]), spans),
             "f2": check_fact(Fact("f2", "Harbor Robotics will ship the Tern 3 arm in March.",
                                   "event", [4], status="announced"), spans)}
    head = "Harbor Robotics has shipped the Tern 3 arm"
    v = Variant("s1", "full", ["f1", "f2"], head,
                [Sentence(0, "Harbor Robotics will ship the Tern 3 arm in March.", "fact", ["f2"])],
                [Sentence(0, "Harbor Robotics finished testing its Tern 3 arm this week.", "fact", ["f1"]),
                 Sentence(1, "Harbor Robotics will ship the Tern 3 arm in March.", "fact", ["f2"])])
    out = vf.verify_variant(v, facts, spans, call=Model(repair=[gateway.BadJSON("x", "{")]),
                            factcg=FactCG(default=0.9))
    d = json.loads(out.detail)
    assert "headline_deleted" in d and "status_conflict" in d["headline"]["blocking"], d["headline"]


@pytest.mark.parametrize("bullets,opening,asked,final", [
    (0.9, 0.1, 0, "pass"),     # settled by the bullets' citation
    (0.1, 0.9, 0, "pass"),     # settled by the opening's
    (0.6, 0.9, 0, "pass"),
    (0.6, 0.1, 1, "refused"),  # neither passes outright: the reader's answer is final
    (0.1, 0.6, 1, "refused"),
])
def test_a_headline_is_read_only_when_neither_citation_settles_it(bullets, opening, asked, final):
    head = "Harbor Robotics will ship its Tern 3 arm in March"
    v = variant(headline=head, bullets=[("The arm costs $4,200.", ["f2"])],
                sentences=[(SHIP, "fact", ["f1"]), (PRICE, "fact", ["f2"])])
    factcg = ScoreByPremise({("Rivals sell", head): bullets, (None, head): opening})
    for accept in (True, False):
        out, model, _ = run(v, factcg=factcg, model=Model(accept=accept, repair=NO_REPAIR))
        assert len(model.asked()) == asked
        want = "pass" if accept or final == "pass" else "fail"
        assert json.loads(out.detail)["headline"]["final"] == want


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
    out, *_ = run(v, model=Model(repair=[gateway.BadJSON("x", "{")]))
    s = out.sentences
    assert s[0].deleted and s[1].deleted and s[1].delete_reason == "opening_lost"
    assert not s[2].deleted and not s[3].deleted and not out.dropped


def test_a_definite_opener_stays_when_the_opening_did(clean_checks):
    out, *_ = run()
    assert not out.sentences[1].deleted


def test_the_publication_date_reaches_the_sentence_checks(monkeypatch):
    """A weekday the writer took from the publication date is licensed by it:
    verify passes `published` through to check_sentence."""
    seen = []

    def spy(sentence, facts, spans, offered=None, published=""):
        seen.append(published)
        return []
    monkeypatch.setattr(vf, "_check_sentence", spy)
    vf.verify_variant(variant(), FACTS, SPANS, call=Model(), factcg=FactCG(), published="2026-12-14")
    assert seen and set(seen) == {"2026-12-14"}


# ------------------------------- baseline 6: a rewrite substitutes the subject


@pytest.mark.parametrize("spoken, standalone, changed", [
    ("It costs $4,200.", "The Tern 3 arm costs $4,200.", []),
    ("Its price is $4,200.", "The Tern 3 arm's price is $4,200.", []),
    ("That's a decline.", "The drop from 87% to 53.6% is a decline.", []),
    ("But it ships in March.", "The Tern 3 arm ships in March.", []),
    ("It said its revenue rose.", "Harbor said Harbor's revenue rose.", []),
    ("That work has then been moved into existing teams.",
     "Responsibility for the preparedness team's work has then been moved into existing teams.", []),
    ("It costs $4,200.", "It costs $4,200.", []),
    # A demonstrative phrase whose head the rewrite keeps, the predicate untouched.
    ("That gap was 13 percent.", "The gap in employment for workers aged 22 to 25 was 13 percent.", []),
    ("That suggests the tools are old.", "The similarities suggest the tools are old.", []),
    ("Those evaluations show how its models perform.",
     "The new evaluations show how OpenAI's models perform.", []),
    # A head the rewrite drops cannot be told from a verb: "That rose" may
    # be a flipped predicate. Retried (a faithful resolution, at worst the fallback).
    ("That rose 5 percent.", "Revenue fell 5 percent.", ["that", "rose"]),
    # A fronted phrase moved whole, the rest a substitution.
    ("In interviews with the FBI in 2024, he asserted he funded that campaign.",
     "Martin Kao, in interviews with the FBI in 2024, asserted he funded Brian Schatz's campaign.", []),
    ("Each week, her workflow distills 25 updates.",
     "Rachita Jain's workflow distills 25 updates each week.", []),
    ("In 2024, it rose 5 percent.", "Revenue, in 2024, fell 5 percent.", None),
    ("That data is later added to a URL.", "The user's name, location and chat history is later "
     "added to a URL.", ["that", "data"]),
    # Baseline 6's pronoun_contradiction miss: every word kept, predicate flipped.
    ("That is a decline, not a gain.", "A 105% increase is a gain, not a decline.",
     ["decline", "gain"]),
    # The CNBC control: a determiner phrase that is not a pronoun, resolved
    # to a wrong named technology.
    ("Since the FAA started using the technology in September, it said 784 flights were rerouted.",
     "Since the FAA started using Automatic Dependent Surveillance-Broadcast technology in "
     "September, the FAA said 784 flights were rerouted.",
     ["+automatic", "+dependent", "+surveillance", "+broadcast"]),
    ("It costs $4,000.", "The Tern 3 arm costs $4,200.", ["4,000"]),
    ("It costs $4,200.", "It costs $4,200 in Europe.", ["+in", "+europe"]),
    # A reorder: rejected (a retry, then at worst the faithful fallback).
    ("Those models are Sol, Terra and Luna.", "Sol, Terra and Luna are the DSpark models.", None),
    # A demonstrative subject whose predicate the rewrite reverses: every
    # word kept, the order not (the review's probes).
    ("That beat Google's Pixel in every test.", "Google's Pixel beat the iPhone 17 in every test.",
     None),
    ("In March, that outsold the iPhone by 2 million units.",
     "In March, the iPhone outsold the Pixel 10 by 2 million units.", None),
    ("This trails Google's Pixel on battery life.",
     "Google's Pixel trails the iPhone 17 on battery life.", None),
    ("That cost Apple $2 billion.", "Apple cost the Pixel 10 $2 billion.", None),
    ("Those costs outpaced sales.", "Sales outpaced those costs.", None),
    # The same noun phrase kept in order stays accepted.
    ("That gap widened in 2025.", "The gap in employment for workers aged 22 to 25 widened in 2025.",
     []),
])
def test_changed_beyond_subject(spoken, standalone, changed):
    got = vf.changed_beyond_subject(spoken, standalone)
    assert (got == changed) if changed is not None else got


def test_a_flipped_predicate_is_retried_then_scored_as_spoken():
    """Baseline 6, v1-gpu-management-pt2 s3: the rewrite swapped the
    predicate and kept every word, FactCG scored it 0.65 and it shipped."""
    flipped = "A 10 percent employment growth is a gain, not a decline."
    model = Model(decontext={DECLINE: (flipped, "claim")}, repair=[gateway.BadJSON("x", "{")])
    combined = f"{GREW} {DECLINE}"
    factcg = FactCG({flipped: 0.65, DECLINE: 0.77, combined: 0.04})
    model.read[DECLINE] = False
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg)
    [call] = model.named("decontext_retry")
    [item] = items_of(call)
    assert item["problem"] == "changed_predicate" and item["rejected"] == flipped
    assert item["changed"] == ["decline", "gain"]
    s = out.sentences[2]
    assert s.verdicts["decontext_rejected"][0]["problem"] == "changed_predicate"
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert flipped not in {c for _, c in factcg.pairs}
    assert s.verdicts["factcg"] == 0.04 and s.deleted and s.delete_reason == "entailment"


def test_a_retry_that_only_substitutes_the_subject_is_used():
    flipped = "A 10 percent employment growth is a gain, not a decline."
    faithful = "The 10 percent employment growth is a decline, not a gain."
    model = Model(decontext={DECLINE: (flipped, "claim")}, retry={DECLINE: (faithful, "claim")},
                  repair=[gateway.BadJSON("x", "{")])
    factcg = FactCG({faithful: 0.03})
    model.read[DECLINE] = False
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg)
    s = out.sentences[2]
    assert s.verdicts["decontext"] == faithful and "decontext_fallback" not in s.verdicts
    assert s.deleted and s.delete_reason == "entailment"


def test_the_retry_prompt_names_changed_predicate():
    assert "changed_predicate" in vf.DECONTEXT_RETRY_SYSTEM


# ------------------------------------ a swapped credit is recorded and read

SWAPPED = "Ada Moss says the arm costs $4,200."


def credit_variant(text=SWAPPED):
    return variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                              (text, "fact", ["f2"])])


@pytest.mark.parametrize("ok", [True, False])
def test_a_swapped_credit_factcg_failed_is_recorded_and_read(ok):
    """Baseline 6: Granite passed "Mark Rubinstein reckons..." (Blackstone's
    estimate), so such a line was barred from it. The reader judges credits.
    Span 2 credits nobody with the price; the sentence credits Ada Moss."""
    out, model, _ = run(credit_variant(), factcg=FactCG({SWAPPED: 0.2}),
                        model=Model(accept=ok, repair=NO_REPAIR))
    s = out.sentences[1]
    assert "Ada Moss" in s.verdicts["credit_swap"][0] and model.asked() == [(SHIP, SWAPPED)]
    assert s.deleted is not ok and s.verdicts["reader"]["ok"] is ok
    if not ok:
        [problem] = json.loads(out.detail)["repair"]["problems"]
        assert "Ada Moss" in problem["detail"]


def test_a_swapped_credit_that_factcg_passes_is_untouched():
    out, model, _ = run(credit_variant(), factcg=FactCG({SWAPPED: 0.9}))
    s = out.sentences[1]
    assert "credit_swap" not in s.verdicts and not s.deleted and model.asked() == []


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
    out, *_ = run(model=Model(repair=[fixed]))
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
    out, *_ = run(model=Model(repair=[fixed]))
    assert out.headline == "The Tern 3 ships in March." and len(out.headline) <= vf.HEADLINE_MAX_CHARS
    assert [b.text for b in out.bullets] == ["The arm costs $4,200."]


def test_a_headline_the_writer_repeated_as_a_bullet_leaves_the_bullet_list():
    v = variant(headline="The Tern 3 ships in March",
                bullets=[("The Tern 3 ships in March.", ["f1"]), ("The arm costs $4,200.", ["f2"])])
    out, *_ = run(v)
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
    out, *_ = run(variant(headline=cut), model=Model(repair=[fixed]))
    problems = json.loads(out.detail)["repair"]["problems"]
    assert ("headline", "headline_cut") in {(p["where"], p["check"]) for p in problems}
    assert out.headline == whole


def test_a_cut_headline_whose_repair_fails_falls_back_to_a_bullet(clean_checks):
    out, *_ = run(variant(headline=CUT_HEADLINES[0]), model=Model(repair=[gateway.BadJSON("x", "{")]))
    d = json.loads(out.detail)
    assert d["headline_deleted"] == CUT_HEADLINES[0] and "headline_cut" in d["headline"]["blocking"]
    assert out.headline == "The Tern 3 ships in March."


# ------------------------------------------------- fix7/premise: causal links

TRUMP = ("Democrats flipped Senate seats in six states, leaving them with their largest House "
         "majority in more than three decades.")
TRUMP_SPANS = {
    1: Span(1, "Republicans lose control of the House and Senate, as Democrats flip Senate seats "
               "in Texas, Iowa, Kansas, North Carolina, South Carolina and Ohio."),
    2: Span(2, "The elections leave Democrats with their largest majority in the House in more "
               "than three decades."),
}


@pytest.mark.parametrize("text,connective", [
    (TRUMP, "leaving"),
    ("Earlier estimates put the tools at 126,000 years old, so the new analysis moves them back.", "so"),
    ("The incident that led to the slowdown prompted a review.", "led to"),
    ("The launch slipped because the chip was late.", "because"),
    ("The fee became a civil matter, which means a fine.", "which means"),
    ("Because the chip was late, the launch slipped.", "because"),
    ("Because of the late chip, the launch slipped.", "because of"),
    ("As a result of the late chip, the launch slipped.", "as a result of"),
])
def test_causal_links_are_found(text, connective):
    assert [c for c, _, _ in vf.causal_links(text)] == [connective]


@pytest.mark.parametrize("text", [
    "The company is building the arm so that small shops can afford it.",
    "So far the arm has shipped in Oslo.",
    "Before leaving office, the mayor signed the bill.",
    "The so-called Tern 3 arm ships in March.",
    "Harbor has sold so many arms that it is hiring.",
    # The cause of an opening "As a result" or "So" is the line before.
    "As a result, the launch slipped.",
    "So the launch slipped.",
    "Because the chip was late.",
])
def test_non_causal_uses_are_not_links(text):
    assert vf.causal_links(text) == []


def test_a_link_the_source_does_not_carry_is_routed():
    assert [c for c, _, _ in vf.unstated_causal_links(TRUMP, TRUMP_SPANS)] == ["leaving"]


def test_one_shared_word_is_not_a_stated_link():
    """Review of fix7/premise: "Ohio" and "Democrats" both sit in the
    seat-flipping sentence, and the House majority comes from the next one."""
    line = ("Democrats flipped Senate seats in Texas, Iowa and Ohio, leaving Democrats with their "
            "largest House majority in decades.")
    assert [c for c, _, _ in vf.unstated_causal_links(line, TRUMP_SPANS)] == ["leaving"]


def test_an_opening_because_is_routed_unless_the_source_says_it():
    line = "Because Democrats flipped Senate seats in six states, they hold their largest House majority."
    assert [c for c, _, _ in vf.unstated_causal_links(line, TRUMP_SPANS)] == ["because"]
    spans = {1: Span(1, "The launch slipped because the chip was late.")}
    assert vf.unstated_causal_links("Because the chip was late, the launch slipped.", spans) == []


def test_a_link_inside_one_source_sentence_is_not_routed():
    spans = {1: Span(1, "The launch slipped because the chip was late.")}
    assert vf.unstated_causal_links("The launch slipped because the chip arrived late.", spans) == []


def test_a_link_the_source_makes_across_sentences_is_not_routed():
    """The Decoder transcript: "...a proving language called Lean... So it
    does appear to hold." The article's own So is its link."""
    spans = {1: Span(1, "In math, there is a proving language called Lean."),
             2: Span(2, "You run the proofs through it."),
             3: Span(3, "So it does appear to hold.")}
    line = "The proofs have been published in Lean, a proving language, so it does appear to hold."
    assert vf.unstated_causal_links(line, spans) == []
    # The same two sentences with no linking word are routed.
    spans[3] = Span(3, "It does appear to hold.")
    assert vf.unstated_causal_links(line, spans) != []


def causal_run(sentence, model, spans=TRUMP_SPANS, factcg=None):
    facts = {"f1": Fact("f1", "Democrats flip Senate seats in six states.", "event", [1]),
             "f2": Fact("f2", "The elections leave Democrats with their largest House majority.",
                        "event", [2])}
    v = Variant("s1", "full", ["f1", "f2"], "Democrats win both chambers",
                [Sentence(0, sentence, "fact", ["f1", "f2"])],
                [Sentence(0, "Democrats flipped Senate seats in six states.", "fact", ["f1"]),
                 Sentence(1, sentence, "fact", ["f1", "f2"])])
    return vf.verify_variant(v, facts, spans, call=model, factcg=factcg or FactCG())


def test_an_unstated_causal_link_is_blocking_and_repaired_or_deleted(clean_checks):
    model = Model(causal={TRUMP: "not_stated"}, repair=[gateway.BadJSON("x", "{")])
    out = causal_run(TRUMP, model)
    s = out.sentences[1]
    assert s.deleted and s.verdicts["blocking"] == ["causal_link"]
    assert s.verdicts["causal_link"]["link"] == "not_stated"
    assert out.bullets[0].deleted  # the bullet says the same
    problems = json.loads(out.detail)["repair"]["problems"]
    assert {p["check"] for p in problems} == {"causal_link"}
    [call] = model.named("causal_link")  # one batched call for the round
    items = json.loads(call["messages"][-1]["content"].split("Items:\n", 1)[1])
    assert {it["sentence"] for it in items} == {TRUMP} and len(items) == 1
    assert items[0]["connective"] == "leaving" and "elections leave" in items[0]["article"]


def test_a_stated_causal_link_passes(clean_checks):
    out = causal_run(TRUMP, Model(causal={TRUMP: "stated"}))
    assert out.sentences[1].verdicts["final"] == "pass"
    assert out.sentences[1].verdicts["causal_link"]["link"] == "stated"


def test_a_failed_causal_call_fails_closed(clean_checks):
    model = Model(causal=gateway.BadJSON("x", "{"), repair=[gateway.BadJSON("x", "{")])
    out = causal_run(TRUMP, model)
    s = out.sentences[1]
    assert s.deleted and s.verdicts["blocking"] == ["causal_link"]
    assert s.verdicts["causal_link"]["link"] is None and s.verdicts["causal_link"]["failure"]
    problems = json.loads(out.detail)["repair"]["problems"]
    assert any("could not be checked" in p["detail"] for p in problems)


def test_a_line_already_failing_is_not_asked_about_its_link(clean_checks):
    out = causal_run(TRUMP, Model(causal={TRUMP: "not_stated"}, repair=[gateway.BadJSON("x", "{")],
                                  accept=False), factcg=FactCG({TRUMP: 0.1}))
    assert "causal_link" not in out.sentences[1].verdicts
    assert out.sentences[1].verdicts["blocking"] == ["entailment"]


def test_the_causal_answer_is_not_asked_twice_across_rounds(clean_checks):
    other = "Democrats flipped Senate seats in six states."
    bad_other = repaired_reply([(other, "fact", ["f1"]), (TRUMP, "fact", ["f1", "f2"])])
    clean_checks["bad"][other] = "figure_unsourced"   # forces a repair round
    model = Model(causal={TRUMP: "stated"}, repair=[bad_other])
    causal_run(TRUMP, model)
    asked = [json.loads(c["messages"][-1]["content"].split("Items:\n", 1)[1])
             for c in model.named("causal_link")]
    assert sum(len(a) for a in asked) == 1
