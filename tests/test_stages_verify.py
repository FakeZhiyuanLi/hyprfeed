"""verify_variant: deterministic checks, decontext, FactCG + Granite, one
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

    def __init__(self, decontext=None, repair=None, retry=None, causal=None):
        self.decontext = decontext or {}
        self.retry = retry or {}
        self.repair = list(repair or [])
        # causal_link: sentence -> "stated" | "not_stated" (default stated),
        # or an Exception raised for the whole call.
        self.causal = causal or {}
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


class Granite:
    def __init__(self, verdicts=None, default=True):
        self.verdicts = verdicts or {}
        self.default = default
        self.calls = []

    def __call__(self, document, claim):
        self.calls.append((document, claim))
        return {"supported": self.verdicts.get(claim, self.default), "raw": "yes", "seconds": 0.1}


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


def run(v=None, *, model=None, factcg=None, granite=None, budget=None, facts=FACTS):
    model = model or Model()
    factcg = factcg or FactCG()
    granite = granite or Granite()
    budget = budget if budget is not None else vf.GraniteBudget()
    out = vf.verify_variant(v or variant(), facts, SPANS, call=model, factcg=factcg,
                            granite=granite, granite_budget=budget)
    return out, model, factcg, granite, budget


# ----------------------------------------------------------------- basics


def test_clean_variant_passes_with_one_classification_call_and_no_repair(clean_checks):
    v = variant()
    out, model, factcg, granite, _ = run(v)
    assert not out.dropped
    assert granite.calls == [] and model.named("repair") == []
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
    assert v0["entailment"] == "supported" and v0["factcg"] == 0.9 and v0["granite"] is None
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
    _, _, factcg, _, _ = run()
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
    out, model, factcg, _, _ = run(v, model=model)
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
    out, model, factcg, granite, _ = run(v, model=model, factcg=factcg)
    s = out.sentences[2]
    assert not s.deleted and s.verdicts["final"] == "pass", s.verdicts
    assert s.verdicts["entailment"] == "supported" and s.verdicts["premise_spans"]
    assert model.named("repair") == []
    # Scored against retrieved SOURCE sentences, never against the facts.
    [(premise, scored)] = [(p, c) for p, c in factcg.pairs if c == claim]
    assert premise == " ".join(SPANS[i].text for i in s.verdicts["premise_spans"])
    assert granite.calls == []   # Granite adds nothing at this bar: not spent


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
                  repair=[gateway.BadJSON("x", "{")])
    factcg = FactCG({"The Tern 3 arm costs $4,200.": 0.95, "It costs $4,000.": 0.05})
    granite = Granite({"It costs $4,000.": False})
    out, model, factcg, granite, _ = run(v, model=model, factcg=factcg, granite=granite)
    s = out.sentences[1]
    # The rewrite changed more than the subject: rejected, retried (the stub
    # repeats itself), then the faithful fallback. The corrected figure is
    # never scored.
    assert s.verdicts["decontext_rejected"][0]["problem"] == "changed_predicate"
    assert s.verdicts["decontext_rejected"][0]["changed"] == ["4,000"]
    assert s.verdicts["decontext_fallback"] == "previous_prepended"
    assert "The Tern 3 arm costs $4,200." not in {c for _, c in factcg.pairs}
    assert s.verdicts["factcg"] == 0.05 and s.verdicts["factcg_claim"] == "It costs $4,000."
    assert granite.calls[-1][1] == "It costs $4,000."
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
    out, model, factcg, _, _ = run(variant(sentences=PRONOUN_STORY), model=model,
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
    out, model, factcg, _, _ = run(variant(sentences=PRONOUN_STORY), model=model,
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
                  repair=[gateway.BadJSON("x", "{")])
    out, _, _, granite, _ = run(variant(sentences=PRONOUN_STORY), model=model,
                                factcg=FactCG({combined: 0.9, "It costs $4,200.": 0.1}),
                                granite=Granite({"It costs $4,200.": False}))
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
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg,
                            granite=Granite({combined: False}), granite_budget=vf.GraniteBudget())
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
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg,
                            granite=Granite({resolved: False}), granite_budget=vf.GraniteBudget())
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
                            factcg=FactCG(), granite=Granite(), granite_budget=vf.GraniteBudget())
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
                            factcg=factcg, granite=Granite(), granite_budget=vf.GraniteBudget())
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
                            factcg=factcg, granite=Granite(), granite_budget=vf.GraniteBudget())
    s = out.sentences[2]
    assert s.verdicts["decontext"] == resolved
    assert s.verdicts["decontext_kind"] == "judgment"
    assert resolved not in [c for _, c in factcg.pairs] and not s.deleted

    model = Model(decontext={DECLINE: (DECLINE, "claim")}, retry={DECLINE: (resolved, "judgment")},
                  repair=[gateway.BadJSON("x", "{")])
    out = vf.verify_variant(stanford("context", ()), STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=FactCG({resolved: 0.3}), granite=Granite(),
                            granite_budget=vf.GraniteBudget())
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
    out, model, factcg, _, _ = run(v, model=model, factcg=FactCG({carried: 0.02}))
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
    out = vf.verify_variant(v, STANFORD_FACTS, STANFORD_SPANS, call=model,
                            factcg=FactCG({marks: 0.77, combined: 0.1}),
                            granite=Granite({combined: False}), granite_budget=vf.GraniteBudget())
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
    out, model, factcg, _, _ = run(v, model=model)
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
    out, model, factcg, _, _ = run(v, model=model)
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


# ------------------------------------------------------------- Granite


def test_granite_overrules_a_factcg_fail_and_flags_the_disagreement():
    factcg = FactCG({"The arm costs $4,200.": 0.2})
    out, _, _, granite, budget = run(factcg=factcg, granite=Granite(default=True))
    v = out.sentences[1].verdicts
    assert v["factcg"] == 0.2 and v["granite"]["supported"] is True
    assert v["entailment"] == "supported" and v["disagreement"] is True
    assert len(granite.calls) == 1 and budget.used == 1
    assert granite.calls[0] == (SPANS[1].text + " " + SPANS[2].text + " " + SPANS[3].text,
                                "The arm costs $4,200.")


def test_factcg_fail_and_granite_agrees_is_unsupported():
    factcg = FactCG({"The arm costs $4,200.": 0.1})
    granite = Granite({"The arm costs $4,200.": False})
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, *_ = run(factcg=factcg, granite=granite, model=model)
    v = out.sentences[1].verdicts
    assert v["entailment"] == "unsupported" and "disagreement" not in v
    assert out.sentences[1].deleted and out.sentences[1].delete_reason == "entailment"


def test_granite_fails_a_borderline_pass():
    lo, hi = config.FACTCG_BORDERLINE
    score = round((max(lo, config.FACTCG_SUPPORTED) + hi) / 2, 3)
    assert score >= config.FACTCG_SUPPORTED and lo <= score <= hi
    factcg = FactCG({"The arm costs $4,200.": score})
    granite = Granite({"The arm costs $4,200.": False})
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, _, _, granite, _ = run(factcg=factcg, granite=granite, model=model)
    assert out.sentences[1].verdicts["entailment"] == "unsupported"
    assert [c for _, c in granite.calls] == ["The arm costs $4,200."]


def test_confident_pass_skips_granite():
    out, _, _, granite, budget = run(factcg=FactCG(default=0.95))
    assert granite.calls == [] and budget.used == 0


def test_spent_budget_lets_factcg_stand_and_says_so():
    factcg = FactCG({"The arm costs $4,200.": 0.1, "Harbor Robotics will ship its Tern 3 arm in March.": 0.55})
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, _, _, granite, budget = run(factcg=factcg, model=model, budget=vf.GraniteBudget(0))
    assert granite.calls == [] and budget.remaining == 0
    fail, border = out.sentences[1].verdicts, out.sentences[0].verdicts
    assert fail["granite"] == "granite_skipped_budget" and fail["entailment"] == "unsupported"
    assert border["granite"] == "granite_skipped_budget" and border["entailment"] == "supported"


def test_budget_runs_out_mid_story():
    factcg = FactCG(default=0.2)
    budget = vf.GraniteBudget(2)
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, _, _, granite, _ = run(factcg=factcg, granite=Granite(default=True), budget=budget, model=model)
    assert len(granite.calls) == 2 and budget.remaining == 0
    states = [vf_state(s) for s in [out.bullets[0]] + out.sentences[:2]]
    assert states == ["granite", "skipped", "skipped"]  # the headline took the other check


def vf_state(s):
    g = s.verdicts.get("granite")
    return "granite" if isinstance(g, dict) else ("skipped" if g == "granite_skipped_budget" else "none")


def test_an_unchanged_sentence_does_not_spend_granite_twice_across_the_repair(clean_checks):
    clean_checks["bad"]["The arm costs $4,000."] = "figure_provenance"
    border = "Harbor Robotics will ship its Tern 3 arm in March."
    v = variant(sentences=[(border, "fact", ["f1"]), ("The arm costs $4,000.", "fact", ["f2"])])
    fixed = repaired_reply([(border, "fact", ["f1"]), ("The arm costs $4,200.", "fact", ["f2"])])
    factcg = FactCG({border: 0.55})
    out, _, _, granite, budget = run(v, model=Model(repair=[fixed]), factcg=factcg)
    assert [c for _, c in granite.calls] == [border] and budget.used == 1
    assert out.sentences[0].verdicts["round"] == 2
    assert out.sentences[0].verdicts["granite"]["cached"] is True


def test_budget_defaults_to_the_nightly_cap():
    assert vf.GraniteBudget().remaining == config.GRANITE_NIGHTLY_CAP


def test_deterministic_failure_does_not_spend_granite(clean_checks):
    clean_checks["bad"]["The arm costs $4,200."] = "figure_provenance"
    factcg = FactCG({"The arm costs $4,200.": 0.1})
    model = Model(repair=[gateway.BadJSON("x", "{")])
    out, _, _, granite, budget = run(factcg=factcg, model=model)
    assert granite.calls == [] and budget.used == 0
    assert out.sentences[1].verdicts["blocking"] == ["figure_provenance", "entailment"]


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
    out, model, factcg, _, _ = run(v, model=model)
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
    out = vf.verify_variant(real_variant(GOOD), facts, spans, call=model, factcg=FactCG(),
                            granite=Granite(), granite_budget=vf.GraniteBudget())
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
                            facts, spans, call=model, factcg=FactCG(), granite=Granite(),
                            granite_budget=vf.GraniteBudget())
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
    out = vf.verify_variant(real_variant(draft), facts, spans, call=model, factcg=FactCG(),
                            granite=Granite(), granite_budget=vf.GraniteBudget())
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
    out = vf.verify_variant(v, facts, spans, call=model, factcg=FactCG(), granite=Granite(),
                            granite_budget=vf.GraniteBudget())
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
                                    vf.CAUSAL_SYSTEM])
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
    # Stub verifiers: the 50 is wrong, so one repair call is made for real.
    factcg = lambda pairs: [0.1 if "50" in c else 0.9 for _, c in pairs]  # noqa: E731
    out = vf.verify_variant(v, facts, spans, factcg=factcg, granite=lambda d, c: {"supported": False},
                            granite_budget=vf.GraniteBudget(0))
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
    out, model, factcg, *_ = run(v, factcg=factcg, granite=Granite(default=False))
    h = json.loads(out.detail)["headline"]
    assert out.headline == head and h["final"] == "pass", h
    assert h["cited_as"] == "opening sentence" and h["bullets_citation"]["fact_ids"] == ["f2"]


def test_a_headline_neither_citation_supports_is_deleted():
    v = variant(headline="Harbor Robotics has shipped the Tern 3 arm",
                bullets=[("The arm costs $4,200.", ["f2"])],
                sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"])])
    head = "Harbor Robotics has shipped the Tern 3 arm"
    model = Model(repair=[gateway.BadJSON("x", "{")])
    factcg = ScoreByPremise({("Rivals sell", head): 0.1, (None, head): 0.2})
    out, *_ = run(v, model=model, factcg=factcg, granite=Granite(default=False))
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
                            factcg=FactCG(default=0.9), granite=Granite(),
                            granite_budget=vf.GraniteBudget())
    d = json.loads(out.detail)
    assert "headline_deleted" in d and "status_conflict" in d["headline"]["blocking"], d["headline"]


def test_the_second_headline_citation_spends_no_granite_once_the_first_settled_it():
    """Review: the opening citation spent the nightly Granite budget on a
    headline its bullets' citation had already passed."""
    head = "Harbor Robotics will ship its Tern 3 arm in March"
    v = variant(headline=head, bullets=[("The arm costs $4,200.", ["f2"])],
                sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                           ("The arm costs $4,200.", "fact", ["f2"])])
    factcg = ScoreByPremise({("Rivals sell", head): 0.9, (None, head): 0.1})
    budget = vf.GraniteBudget(5)
    out, model, factcg, granite, budget = run(v, factcg=factcg, budget=budget)
    assert json.loads(out.detail)["headline"]["final"] == "pass"
    assert [c for c in granite.calls if c[1] == head] == [] and budget.remaining == 5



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
    vf.verify_variant(variant(), FACTS, SPANS, call=Model(), factcg=FactCG(), granite=Granite(),
                      granite_budget=vf.GraniteBudget(), published="2026-12-14")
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
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg,
                            granite=Granite({combined: False}), granite_budget=vf.GraniteBudget())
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
    out = vf.verify_variant(stanford(), STANFORD_FACTS, STANFORD_SPANS, call=model, factcg=factcg,
                            granite=Granite({faithful: False}), granite_budget=vf.GraniteBudget())
    s = out.sentences[2]
    assert s.verdicts["decontext"] == faithful and "decontext_fallback" not in s.verdicts
    assert s.deleted and s.delete_reason == "entailment"


def test_the_retry_prompt_names_changed_predicate():
    assert "changed_predicate" in vf.DECONTEXT_RETRY_SYSTEM


# ------------------------ baseline 6: Granite may not rescue a swapped credit


SWAPPED = "Ada Moss says the arm costs $4,200."


def credit_variant(text=SWAPPED):
    return variant(sentences=[("Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                              (text, "fact", ["f2"])])


def test_granite_cannot_overrule_factcg_on_a_swapped_credit():
    """Baseline 6: "Mark Rubinstein reckons..." (Blackstone's estimate) and
    the Oakland Roots entity swap failed FactCG and Granite passed them.
    Span 2 credits nobody with the price; the sentence credits Ada Moss."""
    factcg = FactCG({SWAPPED: 0.2})
    granite = Granite(default=True)
    out, _, _, granite, budget = run(credit_variant(), factcg=factcg, granite=granite,
                                     model=Model(repair=[gateway.BadJSON("x", "{")]))
    s = out.sentences[1]
    assert s.verdicts["credit_swap"] and "Ada Moss" in s.verdicts["credit_swap"][0]
    assert s.verdicts["granite"] is None and s.verdicts["entailment"] == "unsupported"
    assert all(c != SWAPPED for _, c in granite.calls)
    assert s.deleted and s.delete_reason == "entailment"
    problems = json.loads(out.detail)["repair"]["problems"]
    assert any("Ada Moss" in p["detail"] for p in problems if p["where"] == "sentence 1")


def test_a_swapped_credit_that_factcg_passes_is_untouched():
    factcg = FactCG({SWAPPED: 0.9})
    out, _, _, granite, _ = run(credit_variant(), factcg=factcg)
    s = out.sentences[1]
    assert "credit_swap" not in s.verdicts and not s.deleted


def test_a_swapped_credit_in_the_borderline_band_still_goes_to_granite():
    lo, hi = config.FACTCG_BORDERLINE
    score = round((max(lo, config.FACTCG_SUPPORTED) + hi) / 2, 3)
    factcg = FactCG({SWAPPED: score})
    out, _, _, granite, _ = run(credit_variant(), factcg=factcg, granite=Granite(default=True))
    s = out.sentences[1]
    assert "credit_swap" not in s.verdicts and s.verdicts["granite"]["supported"] is True
    assert not s.deleted


def test_a_true_credit_keeps_its_granite_rescue():
    text = "The arm costs $4,200."   # credits nobody: nothing to swap
    factcg = FactCG({text: 0.2})
    out, *_ = run(credit_variant(text), factcg=factcg, granite=Granite(default=True))
    s = out.sentences[1]
    assert "credit_swap" not in s.verdicts and s.verdicts["entailment"] == "supported"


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


# ------------------------------------------------- fix7/premise: speaker context
# The second look: a line failing on entailment ALONE is scored once more with
# the byline (and who "we" is) in front of its premise, and both models must
# pass it. Nothing else changes.

PUB_SPANS = {
    0: Span(0, "This article was published by Harbor Robotics."),
    1: Span(1, "Harbor Robotics ships its Tern 3 arm in March."),
    2: Span(2, "The Tern 3 is an arm that we built with Oslo Labs for small shops."),
    3: Span(3, "It was becoming a bottleneck for our customers."),
    4: Span(4, "\u201cWe love it,\u201d said Ada Moss of Oslo Labs."),
}
PUB_FACTS = {
    "f1": Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1]),
    "f2": Fact("f2", "Harbor Robotics built the Tern 3 with Oslo Labs for small shops.", "event", [2]),
    "f3": Fact("f3", "The old arm was becoming a bottleneck for customers.", "claim", [3]),
}
BUILT = "Harbor Robotics built the Tern 3 with Oslo Labs for small shops."
BYLINE = "This article was published by Harbor Robotics."


def pub_run(sentence, fact_ids, *, factcg, granite=None, model=None, budget=None,
            spans=None, facts=None):
    v = Variant("s1", "full", ["f1", "f2", "f3"], "Harbor ships the Tern 3 in March",
                [Sentence(0, "The Tern 3 ships in March.", "fact", ["f1"])],
                [Sentence(0, "Harbor Robotics ships the Tern 3 arm in March.", "fact", ["f1"]),
                 Sentence(1, sentence, "fact", fact_ids)])
    granite = granite or Granite()
    model = model or Model(repair=[gateway.BadJSON("x", "{")])
    budget = budget if budget is not None else vf.GraniteBudget()
    out = vf.verify_variant(v, facts or PUB_FACTS, spans or PUB_SPANS, call=model, factcg=factcg,
                            granite=granite, granite_budget=budget)
    return out.sentences[1], factcg, granite, model, budget


def test_publisher_context_says_who_we_is_only_outside_quotes():
    head = vf.publisher_context([BUILT], [1, 2, 3], PUB_SPANS)
    assert head.startswith(BYLINE) and "we, us and our mean Harbor Robotics" in head
    # A quoted we is the speaker's, not the publisher's.
    assert vf.publisher_context(["Oslo Labs loves it."], [4], PUB_SPANS) == ""
    # A line crediting the publisher by name gets the byline alone.
    assert vf.publisher_context(["Harbor Robotics says it ships in March."], [1], PUB_SPANS) == BYLINE
    assert vf.publisher_context(["The arm ships in March."], [1], PUB_SPANS) == ""
    # Already in the premise, or no byline: nothing to add.
    assert vf.publisher_context([BUILT], [0, 2], PUB_SPANS) == ""
    assert vf.publisher_context([BUILT], [2], {k: s for k, s in PUB_SPANS.items() if k}) == ""


def test_dropped_hedges_reads_the_sentence_the_claim_rests_on():
    texts = [PUB_SPANS[2].text, PUB_SPANS[3].text]
    assert vf.dropped_hedges("The old arm had become a bottleneck for customers.", texts) == ["becoming"]
    assert vf.dropped_hedges("The old arm was becoming a bottleneck for customers.", texts) == []
    # A hedge in a neighbouring sentence the claim does not rest on is not its hedge.
    assert vf.dropped_hedges(BUILT, texts) == []


def test_dropped_hedges_reads_every_sentence_a_fused_claim_rests_on():
    """Stored run 20261221T133451Z: the removal sentence matches best, and
    the blocker comes from the next sentence, which says was becoming."""
    texts = ["Codex helped Asana's engineers remove Enzyme, an outdated testing system.",
             "Their old testing tool, Enzyme, had fallen out of active maintenance and was "
             "becoming a blocker to modernizing Asana's frontend stack."]
    fused = ("Codex helped Asana's engineers remove Enzyme, an outdated testing system that had "
             "become a blocker to modernizing the frontend stack, according to OpenAI.")
    assert vf.dropped_hedges(fused, texts) == ["becoming"]
    assert vf.dropped_hedges(fused.replace("had become", "was becoming"), texts) == []


def test_a_true_publisher_voice_line_is_kept_by_the_second_look(clean_checks):
    """Baseline 7 deleted Harvey's own "a Kimi K3 base that we post-trained",
    written with Harvey for we: FactCG 0.36, Granite no, both on a premise
    that never says who we is."""
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.81, (None, BUILT): 0.36})
    s, factcg, granite, _, _ = pub_run(BUILT, ["f2"], factcg=factcg,
                                       granite=Granite(default=False))
    assert s.verdicts["final"] == "fail"  # Granite says no on the bare premise and in context
    factcg2 = ScoreByPremise({("we, us and our mean", BUILT): 0.81, (None, BUILT): 0.36})

    class ContextGranite(Granite):
        def __call__(self, document, claim):
            self.calls.append((document, claim))
            return {"supported": document.startswith(BYLINE), "raw": "", "seconds": 0.1}

    s, _, granite, _, budget = pub_run(BUILT, ["f2"], factcg=factcg2, granite=ContextGranite())
    assert s.verdicts["final"] == "pass" and not s.deleted
    assert s.verdicts["entailment"] == "supported"
    rec = s.verdicts["speaker_context"]
    assert rec["context"].startswith(BYLINE) and rec["factcg"] == 0.81
    assert rec["granite"]["supported"] is True
    # The context is only ever in front of the premise: the claim is unchanged.
    assert [c for _, c in granite.calls] == [BUILT, BUILT]


def test_the_second_look_needs_granite_even_when_factcg_is_high(clean_checks):
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.95, (None, BUILT): 0.2})
    s, _, granite, _, _ = pub_run(BUILT, ["f2"], factcg=factcg, granite=Granite(default=False))
    assert s.deleted and s.verdicts["speaker_context"]["granite"]["supported"] is False
    assert s.verdicts["blocking"] == ["entailment"]


def test_the_second_look_cannot_change_a_passing_line(clean_checks):
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.1, (None, BUILT): 0.9})
    s, factcg, granite, _, _ = pub_run(BUILT, ["f2"], factcg=factcg)
    assert s.verdicts["final"] == "pass" and "speaker_context" not in s.verdicts
    assert not any("we, us and our mean" in p for p, _ in factcg.pairs)


def test_the_second_look_skips_a_line_that_drops_a_source_hedge(clean_checks):
    hard = "The old arm had become a bottleneck for customers."
    factcg = ScoreByPremise({(None, hard): 0.3}, default=0.9)
    s, factcg, *_ = pub_run(hard, ["f3"], factcg=factcg, granite=Granite(default=False))
    assert s.deleted and "becoming" in s.verdicts["speaker_context"]["skipped"]
    assert not any(p.startswith(BYLINE) for p, c in factcg.pairs if c == hard)


@pytest.mark.parametrize("plan", [
    "we plan to build", "we will build", "we hope to build", "we intend to build",
    "we expect to build", "we want to build", "we aim to build", "we are going to build",
    "we\u2019ll build", "we would build", "we seek to build", "we are set to build",
    "we are preparing to build", "Harbor plans to build", "Harbor expects to build",
])
def test_a_plan_said_as_done_is_a_dropped_hedge(plan):
    """Review of fix7/premise: only third-person forms were listed, and the
    byline lifted "Harvey post-trained" for "we plan to post-train", "we
    will", "we hope to" and "we intend to" over both models' bars."""
    texts = [f"The Tern 3 is an arm that {plan} with Oslo Labs for small shops."]
    assert vf.dropped_hedges(BUILT, texts) != []
    # A claim that keeps any plan or forecast word keeps the tense.
    for kept in ("Harbor Robotics plans to build the Tern 3 with Oslo Labs for small shops.",
                 "Harbor Robotics will build the Tern 3 with Oslo Labs for small shops."):
        assert vf.dropped_hedges(kept, texts) == []


def test_a_plan_in_a_sentence_the_claim_also_rests_on_skips_the_second_look():
    """The cost of the guard, on purpose: a plan in any sentence the claim
    shares enough words with counts, though the claim may not take its verb
    from there. A wrong skip only leaves a line deleted, as before the second
    look existed; a wrong pass ships a plan as a done deed."""
    texts = ["Harbor Robotics will ship its Tern 3 arm in March.", PUB_SPANS[2].text]
    assert vf.dropped_hedges(BUILT, texts) == ["will"]


def test_a_proposed_fact_said_as_done_skips_the_second_look():
    facts = {"f2": Fact("f2", BUILT, "event", [2], status="proposed"),
             "f3": Fact("f3", "x", "claim", [3], status="rumored")}
    assert vf.unhedged_status([BUILT], ["f2"], facts) == ["proposed"]
    assert vf.unhedged_status(["Harbor Robotics will build the Tern 3."], ["f2"], facts) == []
    assert vf.unhedged_status(["The arm reportedly ships."], ["f3"], facts) == []
    assert vf.unhedged_status(["The arm ships."], ["f3"], facts) == ["rumored"]
    assert vf.unhedged_status([BUILT], ["f1"], PUB_FACTS) == []


class BylineGranite(Granite):
    """Says yes only to a premise that opens with the byline: the second look."""

    def __call__(self, document, claim):
        self.calls.append((document, claim))
        return {"supported": document.startswith(BYLINE), "raw": "", "seconds": 0.1}


def test_the_plan_tests_would_pass_without_the_guard(clean_checks):
    """Control for the two tests below: the same scores keep a done deed."""
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.9, (None, BUILT): 0.25})
    s, *_ = pub_run(BUILT, ["f2"], factcg=factcg, granite=BylineGranite())
    assert s.verdicts["final"] == "pass" and s.verdicts["speaker_context"]["factcg"] == 0.9


@pytest.mark.parametrize("plan", ["we plan to build", "we will build", "we hope to build"])
def test_the_second_look_keeps_no_plan_said_as_done(clean_checks, plan):
    spans = dict(PUB_SPANS)
    spans[2] = Span(2, f"The Tern 3 is an arm that {plan} with Oslo Labs for small shops.")
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.9, (None, BUILT): 0.25})
    s, factcg, granite, *_ = pub_run(BUILT, ["f2"], factcg=factcg, spans=spans,
                                     granite=BylineGranite())
    assert s.deleted and "drops a source hedge" in s.verdicts["speaker_context"]["skipped"]
    assert not any(p.startswith(BYLINE) for p, c in factcg.pairs if c == BUILT)


def test_the_second_look_skips_a_proposed_fact_said_as_done(clean_checks):
    facts = dict(PUB_FACTS)
    facts["f2"] = Fact("f2", BUILT, "event", [2], status="proposed")
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.9, (None, BUILT): 0.25})
    s, factcg, *_ = pub_run(BUILT, ["f2"], factcg=factcg, facts=facts, granite=BylineGranite())
    assert s.deleted and "marked proposed" in s.verdicts["speaker_context"]["skipped"]


def test_the_second_look_skips_a_line_with_another_blocking_defect(clean_checks):
    clean_checks["bad"][BUILT] = "near_miss_name"
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.95, (None, BUILT): 0.2})
    s, factcg, *_ = pub_run(BUILT, ["f2"], factcg=factcg, granite=Granite(default=False))
    assert s.deleted and "speaker_context" not in s.verdicts
    assert not any(p.startswith(BYLINE) for p, c in factcg.pairs if c == BUILT)


def test_the_second_look_skips_a_credit_swap(clean_checks, monkeypatch):
    monkeypatch.setattr(vf, "_credit_swap", lambda sentence, facts, spans: ["credits Ada Moss"])
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.95, (None, BUILT): 0.2})
    s, factcg, granite, *_ = pub_run(BUILT, ["f2"], factcg=factcg)
    assert s.deleted and "speaker_context" not in s.verdicts and granite.calls == []


def test_the_second_look_spends_budget_and_fails_closed_without_it(clean_checks):
    factcg = ScoreByPremise({("we, us and our mean", BUILT): 0.95, (None, BUILT): 0.2})
    s, _, granite, _, budget = pub_run(BUILT, ["f2"], factcg=factcg, budget=vf.GraniteBudget(1),
                                       granite=Granite(default=False))
    # The one check went to the first look (FactCG failed); none is left for the second.
    assert s.deleted and s.verdicts["speaker_context"]["granite"] == "granite_skipped_budget"
    assert budget.remaining == 0


def test_the_preceding_line_is_never_put_in_the_premise(clean_checks):
    """Measured and refused: the line before, as text, as its cited
    sentences, or scored together with this one, put 13 to 25 of 36
    labelled-false deletions at or over FactCG's bar (2 without it)."""
    factcg = ScoreByPremise({(None, BUILT): 0.2})
    pub_run(BUILT, ["f2"], factcg=factcg, granite=Granite(default=False))
    before = "Harbor Robotics ships the Tern 3 arm in March."
    assert not any(before in p for p, c in factcg.pairs if c == BUILT)
    assert any(p.startswith(BYLINE) for p, c in factcg.pairs if c == BUILT)  # the second look ran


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


def causal_run(sentence, model, spans=TRUMP_SPANS, factcg=None, granite=None):
    facts = {"f1": Fact("f1", "Democrats flip Senate seats in six states.", "event", [1]),
             "f2": Fact("f2", "The elections leave Democrats with their largest House majority.",
                        "event", [2])}
    v = Variant("s1", "full", ["f1", "f2"], "Democrats win both chambers",
                [Sentence(0, sentence, "fact", ["f1", "f2"])],
                [Sentence(0, "Democrats flipped Senate seats in six states.", "fact", ["f1"]),
                 Sentence(1, sentence, "fact", ["f1", "f2"])])
    return vf.verify_variant(v, facts, spans, call=model, factcg=factcg or FactCG(),
                             granite=granite or Granite(), granite_budget=vf.GraniteBudget())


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
    out = causal_run(TRUMP, Model(causal={TRUMP: "not_stated"}, repair=[gateway.BadJSON("x", "{")]),
                     factcg=FactCG({TRUMP: 0.1}), granite=Granite(default=False))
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
