"""The eval harness, offline: two synthetic packets through the REAL stages and
checks with the model stubbed. Proves the run files and
summary come out, mutation recall is computed, and diff/promote apply the
promotion rule."""

from __future__ import annotations

import copy
import json
import re

import pytest

from hyperfeed import config
from hyperfeed.eval import harness, labels
from hyperfeed.eval import packets as packet_lib
from hyperfeed.providers import gateway
from hyperfeed.records import Fact, Packet, Source, Span
from hyperfeed.storage import files

SPANS_A = [
    "Harbor Robotics said on Monday it will ship its Tern 3 arm in March.",
    "The arm costs $4,200, the company said.",
    "Rivals sell similar arms for about twice that price.",
    "Chief executive Ada Moss said small workshops had asked for a cheaper arm.",
    "Harbor Robotics employs 140 people in Leeds.",
]
SPANS_B = SPANS_A + ["Harbor Robotics also opened a second factory in Bradford."]

FACTS = {
    "f_ship": {"text": "Harbor Robotics will ship the Tern 3 arm in March.", "kind": "event",
               "span_id": 1, "status": "announced", "names": ["Harbor Robotics"],
               "figures": [], "quote": None, "speaker": None},
    "f_price": {"text": "The Tern 3 arm costs $4,200.", "kind": "figure", "span_id": 2,
                "status": "n/a", "names": [],
                "figures": [{"value": "$4,200", "unit": "USD", "name": "Tern 3"}],
                "quote": None, "speaker": None},
    "f_staff": {"text": "Harbor Robotics employs 140 people in Leeds.", "kind": "figure",
                "span_id": 5, "status": "n/a", "names": ["Harbor Robotics"],
                "figures": [{"value": "140", "unit": "people", "name": "Harbor Robotics"}],
                "quote": None, "speaker": None},
    # Invented figure: fails checks.facts' figure check and is never offered.
    "f_bad": {"text": "The Tern 3 arm costs $9,999.", "kind": "figure", "span_id": 2,
              "status": "n/a", "names": [],
              "figures": [{"value": "$9,999", "unit": "USD", "name": "Tern 3"}],
              "quote": None, "speaker": None},
    "f_factory": {"text": "Harbor Robotics opened a second factory in Bradford.", "kind": "event",
                  "span_id": 6, "status": "n/a", "names": ["Harbor Robotics"],
                  "figures": [], "quote": None, "speaker": None},
}

_WORD = re.compile(r"[a-z0-9$][a-z0-9$,.]*[a-z0-9]|[a-z0-9]")
_SOFT = frozenset("the a an its it is was that this of in on for to and said".split())


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _SOFT}


def supported(premise: str, claim: str) -> bool:
    return _words(claim) <= _words(premise)


class Stubs:
    """The model, the reader included. Every call is recorded through the
    harness's recorder, the way the real gateway does. `unreadable`: lines the
    reader's reply is cut off for."""

    def __init__(self, fail_write: Exception | None = None, unreadable=lambda line: False):
        self.unreadable = unreadable
        self.names: list[str] = []
        self.fail_write = fail_write

    def _record(self, recorder, purpose, name, **extra):
        if recorder is not None:
            recorder({"purpose": purpose, "name": name, "status": "ok", "latency_s": 0.01,
                      "prompt_tokens": 100, "completion_tokens": 20, **extra})

    def call(self, purpose, messages, schema, *, name, recorder=None, **_):
        self.names.append(name)
        self._record(recorder, purpose, name)
        user = messages[1]["content"]
        if name == "extract_facts":
            keys = ["f_ship", "f_price", "f_staff", "f_bad"]
            if "Bradford" in user:
                keys.append("f_factory")
            return {"facts": [FACTS[k] for k in keys]}
        if name.startswith("write_"):
            if self.fail_write is not None:
                raise self.fail_write
            enum = schema["properties"]["sentences"]["items"]["properties"]["fact_ids"]["items"]["enum"]
            text = {m.group(1): m.group(2)
                    for m in re.finditer(r"^(f\d+) \(.*?\): (.*)$", user, re.M)}
            ids = [i for i in enum if i in text]
            return {"headline": text[ids[0]].rstrip(".")[:120],
                    "bullets": [{"text": text[ids[0]], "fact_ids": [ids[0]]}],
                    "sentences": [{"text": text[i], "type": "fact", "fact_ids": [i]} for i in ids]}
        if name == "decontext":
            items = json.loads(user.split("Items:\n", 1)[1])
            return {"items": [{"i": it["i"], "standalone": it["sentence"],
                               "kind": "claim" if any(ch.isdigit() for ch in it["sentence"])
                               or it["sentence"].lower().startswith(("that", "it", "this"))
                               else "judgment"} for it in items]}
        if name in ("repair", "extract_redraft"):
            raise gateway.BadJSON("stub repair declines", "")
        if name == "read":
            article, line = user.rsplit("\nLine to check: ", 1)
            if self.unreadable(line):
                raise gateway.Truncated("finish_reason length")
            ok = supported(article.split("\n\nLine spoken before: ")[0], line)
            return {"assertions": [{"assertion": line, "evidence": [1] if ok else [],
                                    "verdict": "stated" if ok else "not_stated"}]}
        raise AssertionError(f"unexpected call {name}")


def _packet(pid: str, tags: list[str], texts: list[str], prior: list[Fact] = ()) -> Packet:
    text = " ".join(texts)
    src = Source(f"https://example.test/{pid}", "Harbor ships Tern 3", "example.test", "2026-12-01",
                 text, [Span(i, t) for i, t in enumerate(texts, 1)])
    return Packet(pid, tags, src, list(prior), notes="synthetic")


@pytest.fixture
def evaldir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EVAL_DIR", tmp_path / "eval")
    monkeypatch.setattr(config, "CITATION_WINDOW", 1)
    prior = [Fact("p1", "Harbor Robotics will ship its Tern 3 arm in March.", "claim", [])]
    packet_lib.save_packets([
        _packet("pkt-a", ["regular", "tech"], SPANS_A),
        _packet("pkt-b-update", ["regular", "tech", "update"], SPANS_B, prior),
    ])
    return tmp_path / "eval"


def _run(stubs: Stubs, **kw):
    lines: list[str] = []
    run_dir = harness.run(call=stubs.call, forward_calls=None, log=lines.append, **kw)
    return run_dir, lines


# ---------------------------------------------------------------- end to end


def test_run_writes_packet_files_and_summary(evaldir):
    stubs = Stubs()
    run_dir, lines = _run(stubs, with_mutations=True)
    assert run_dir.parent == evaldir / "runs"
    names = sorted(p.name for p in files.list_files(run_dir / "packets", "*.json"))
    assert names == ["pkt-a.json", "pkt-b-update.json"]
    a = files.read_json(run_dir / "packets" / "pkt-a.json")
    for key in ("packet_id", "facts", "spans", "variant", "mutations", "timings", "calls"):
        assert key in a, key
    assert a["packet_id"] == "pkt-a" and len(a["spans"]) == 5
    assert {"extract", "write_full", "verify_full", "mutations"} <= set(a["timings"])
    assert a["calls"] > 0 and a["usage"]["extract"]["attempts"] == 2    # f_bad is sent back
    bad = next(f for f in a["facts"] if "$9,999" in f["text"])
    assert bad["ok"] is False and bad["checks"]["figures"]["ok"] is False
    assert bad["id"] not in a["variant"]["fact_ids"]          # never offered to the writer
    assert a["variant"]["kind"] == "full" and not a["variant"]["dropped"]

    summary = files.read_json(run_dir / "summary.json")
    m = summary["metrics"]
    assert m["packets"] == 2
    assert m["facts"]["extracted"] == 9 and m["facts"]["failing_by_check"]["figures"] == 2
    assert m["variants"]["attempted"] == 3                  # full, full, update
    assert m["variants"]["by_kind"]["update"]["attempted"] == 1
    assert m["variants"]["drop_rate"] is not None
    assert "factcg_histogram" not in m and "verifier" not in m["usage"]
    assert m["usage"]["llm"]["attempts"] == sum(1 for n in stubs.names)
    assert m["usage"]["llm"]["prompt_tokens"] == 100 * len(stubs.names)
    # Every line was read once, and what the reading cost is on record.
    r = m["reader"]
    assert r["asked"] == r["accepted"] + r["refused"] + r["failed"] > 0 and r["refused"] == 0
    assert r["checks"] == stubs.names.count("read") and r["seconds_per_story"] >= 0
    assert r["seconds_max"] >= r["seconds_per_story"]
    assert len(summary["config_hash"]) == 16
    assert summary["config"]["purposes"]["read"]["max_tokens"] == 6000
    assert "verify.READER_SYSTEM" in summary["config"]["prompts"]
    assert "granite" not in m and any(line.startswith("run ") and "reader {" in line for line in lines)
    assert summary["config"]["purposes"]["extract"]["model"] == config.PURPOSES["extract"].model
    assert files.read_json(run_dir / "manifest.json")["config_hash"] == summary["config_hash"]
    # Slim call log: no prompts in the run directory.
    calls = files.read_jsonl(run_dir / "calls.jsonl")
    assert calls and all("request_messages" not in c for c in calls)
    assert any("pkt-a" in line for line in lines) and any("mutations" in line for line in lines)


def test_update_variant_is_offered_only_new_facts(evaldir):
    run_dir, _ = _run(Stubs())
    b = files.read_json(run_dir / "packets" / "pkt-b-update.json")
    kinds = [v["kind"] for v in b["variants"]]
    assert kinds == ["full", "update"]
    by_text = {f["text"]: f["id"] for f in b["facts"]}
    ship = by_text["Harbor Robotics will ship the Tern 3 arm in March."]
    assert b["novelty"][ship] == "p1"
    update = b["variants"][1]
    assert ship not in update["fact_ids"]
    assert by_text["Harbor Robotics opened a second factory in Bradford."] in update["fact_ids"]
    assert b["variant"] == b["variants"][0]
    # The labeller queues claims from BOTH variants (the "variants" list wins).
    added = labels.build_queue(run_dir, limit=100)
    claims = {i["claim"] for i in labels.read_queue()}
    assert added == len(labels.read_queue()) > 0
    assert "Harbor Robotics opened a second factory in Bradford." in claims
    # Identical claim text in both variants is one item; the update variant is still read.
    only_update = {k: v for k, v in b.items() if k != "variant"}
    only_update["variants"] = [update]
    assert {c["story_id"] for c in labels.candidates_from_packet(only_update)} == {"pkt-b-update#update"}
    both = copy.deepcopy(b)                      # "variant" AND "variants": the list wins
    both["variants"][1]["sentences"][0]["text"] = "A claim only the update makes."
    assert "pkt-b-update#update" in {c["story_id"] for c in labels.candidates_from_packet(both)}


def test_mutation_recall_is_computed_per_class_and_catcher(evaldir):
    stubs = Stubs()
    run_dir, _ = _run(stubs, with_mutations=True)
    a = files.read_json(run_dir / "packets" / "pkt-a.json")
    assert a["mutation_control"]["sentences"] >= 2 and a["mutation_control"]["other"] == "pkt-b-update"
    muts = a["mutations"]
    assert len(muts) >= 3 and len({m["cls"] for m in muts}) == len(muts)
    swap = next(m for m in muts if m["cls"] == "figure_swap")
    assert swap["caught"] is True and swap["mutated"] != swap["original"]
    assert "deterministic" in swap["caught_by"]
    m = files.read_json(run_dir / "summary.json")["metrics"]["mutations"]
    fs = m["by_class"]["figure_swap"]
    assert fs["n"] >= 1 and fs["recall"] == round(fs["caught"] / fs["n"], 4)
    assert set(m["by_expected"]) <= {"deterministic", "model"}
    assert m["overall"]["n"] == sum(c["n"] for c in m["by_class"].values())
    assert m["applied"] == sum(len(files.read_json(p)["mutations"])
                               for p in files.list_files(run_dir / "packets", "*.json"))
    # Detection only: no repair call is ever made while scoring mutations.
    calls = files.read_jsonl(run_dir / "calls.jsonl")
    assert not [c for c in calls if c["harness_stage"] == "mutations" and c["name"] == "repair"]
    assert [c for c in calls if c["harness_stage"] == "mutations"]


def test_confounded_mutations_are_left_out_of_recall():
    rec = {"packet_id": "x", "variants": [], "drafted": {},
           "mutation_control": {"sentences": 3, "flagged": {"1": ["entailment"]}},
           "mutations": [
               {"cls": "figure_swap", "expected_catcher": "deterministic", "caught": True,
                "confounded": True, "caught_by": ["deterministic"]},
               {"cls": "figure_swap", "expected_catcher": "deterministic", "caught": False,
                "confounded": False, "caught_by": []},
               {"cls": "status_flip", "expected_catcher": "model", "caught": None,
                "confounded": False, "error": {"stage": "mutation"}},
           ]}
    m = harness.mutation_metrics([rec])
    fs = m["by_class"]["figure_swap"]
    assert (fs["n"], fs["caught"], fs["recall"], fs["confounded"]) == (1, 0, 0.0, 1)
    assert m["by_class"]["status_flip"]["errors"] == 1 and m["by_class"]["status_flip"]["recall"] is None
    assert m["control"]["false_flag_rate"] == round(1 / 3, 4)


# ---------------------------------------------------------- promote / diff


def test_promote_and_diff_apply_the_promotion_rule(evaldir, capsys):
    run_dir, _ = _run(Stubs(), with_mutations=True)
    rid = run_dir.name
    out: list[str] = []
    assert harness.promote(rid, log=out.append) == 0
    golden = files.read_json(evaldir / "golden.json")
    assert golden["run_id"] == rid and golden["config_hash"]
    assert harness.diff(rid, log=out.append) == 0 and "PASS: promotable" in out[-1]

    summary = files.read_json(run_dir / "summary.json")
    worse = copy.deepcopy(summary)
    cls = next(iter(worse["metrics"]["mutations"]["by_class"]))
    worse["metrics"]["mutations"]["by_class"][cls]["recall"] = -1.0
    d = harness.diff_summaries(worse, golden)
    assert any(r.startswith(f"mutations.by_class.{cls}.recall") for r in d["regressions"])

    ok = copy.deepcopy(summary)
    ok["metrics"]["variants"]["drop_rate"] = summary["metrics"]["variants"]["drop_rate"] + 0.05
    assert harness.diff_summaries(ok, golden)["regressions"] == []
    ok["metrics"]["variants"]["drop_rate"] += 0.01
    assert [r for r in harness.diff_summaries(ok, golden)["regressions"] if "drop_rate" in r]

    # A run without mutations cannot show the safety metrics are no worse.
    bare_dir, _ = _run(Stubs())
    d = harness.diff_summaries(files.read_json(bare_dir / "summary.json"), golden)
    assert any("not measured" in r for r in d["regressions"])
    assert harness.diff(bare_dir.name, log=out.append) == 1
    assert harness.promote(bare_dir.name, log=out.append) == 1          # refused
    assert files.read_json(evaldir / "golden.json")["run_id"] == rid
    assert harness.promote(bare_dir.name, force=True, log=out.append) == 0
    assert files.read_json(evaldir / "golden.json")["run_id"] == bare_dir.name
    assert files.read_jsonl(evaldir / "golden-history.jsonl")[0]["golden"]["run_id"] == rid
    assert harness.diff(bare_dir.name, against=rid, log=out.append) == 1


def test_report_and_latest(evaldir, capsys):
    run_dir, _ = _run(Stubs())
    assert harness.resolve_run("latest") == run_dir
    assert harness.main(["report", "latest"]) == 0
    text = capsys.readouterr().out
    assert run_dir.name in text and "drop rate" in text
    assert harness.main(["report", "no-such-run"]) == 2


def test_report_recomputes_an_unfinished_run(evaldir):
    run_dir, _ = _run(Stubs())
    whole = files.read_json(run_dir / "summary.json")
    rebuilt = harness.load_summary(run_dir)
    assert rebuilt["metrics"] == whole["metrics"]          # summary.json present: read as is
    recs = [files.read_json(p) for p in files.list_files(run_dir / "packets", "*.json")]
    assert harness.summarise(sorted(recs, key=lambda r: r["packet_id"]))["facts"] == whole["metrics"]["facts"]


# --------------------------------------------------------------- samples


def test_samples_write_one_file_per_sample_and_report_medians(evaldir):
    run_dir, _ = _run(Stubs(), samples=2, packet_ids=["pkt-a"])
    names = sorted(p.name for p in files.list_files(run_dir / "packets", "*.json"))
    assert names == ["pkt-a.json", "pkt-a.s2.json"]
    summary = files.read_json(run_dir / "summary.json")
    assert summary["samples"] == 2 and len(summary["per_sample"]) == 2
    assert summary["metrics"]["facts"]["extracted"] == 4


# ----------------------------------------------------------- failure paths


def test_a_stage_fault_is_a_drop_not_a_dead_run(evaldir):
    stubs = Stubs(fail_write=gateway.BudgetExhausted(3, gateway.EmptyResponse("nothing")))
    run_dir, _ = _run(stubs, tags=["update"])
    b = files.read_json(run_dir / "packets" / "pkt-b-update.json")
    assert [v["dropped"] for v in b["variants"]] == ["error:budget_exhausted"] * 2
    m = files.read_json(run_dir / "summary.json")["metrics"]
    assert m["variants"]["dropped_by_kind"] == {"error:budget_exhausted": 2}
    assert m["variants"]["drop_rate"] == 1.0 and m["variants"]["drafted"] == 0


def test_a_code_bug_stops_the_run(evaldir):
    with pytest.raises(TypeError):
        _run(Stubs(fail_write=TypeError("wrong call")), packet_ids=["pkt-a"])


def test_unknown_packet_id_is_refused(evaldir):
    with pytest.raises(harness.HarnessError, match="unknown packet"):
        _run(Stubs(), packet_ids=["nope"])


def test_a_mutation_run_asks_the_reader_about_a_line_once(evaldir):
    stubs = Stubs()
    asked = []
    call = stubs.call

    def spy(purpose, messages, schema, *, name, recorder=None, **kw):
        if name == "read":
            asked.append(messages[1]["content"])
        return call(purpose, messages, schema, name=name, recorder=recorder, **kw)
    stubs.call = spy
    run_dir, _ = _run(stubs, with_mutations=True, samples=2)
    assert asked and len(asked) == len(set(asked))     # across variants, samples and mutations
    assert all(t.startswith("Article, published by example.test on 2026-12-01, titled "
                            "'Harbor ships Tern 3':\n[1] ")
               for t in asked)
    r = files.read_json(run_dir / "summary.json")["per_sample"][0]["reader"]
    assert r["asked"] > 0 and r["asked"] == r["accepted"] + r["refused"] + r["failed"]
    assert sum(m["reader"]["checks"] for m in files.read_json(run_dir / "summary.json")["per_sample"]) \
        == len(asked)
    muts = files.read_json(run_dir / "packets" / "pkt-a.json")["mutations"]
    assert muts and all("reader" in m and "granite" not in m for m in muts if not m.get("error"))


def test_scoring_a_mutation_reads_only_the_mutated_line(evaldir):
    """The unchanged line after it has a new line before it, and is not scored."""
    stubs, asked, call = Stubs(), [], Stubs().call

    def spy(purpose, messages, schema, *, name, **kw):
        if name == "read":
            asked.append(tuple(messages[1]["content"].rsplit("\n\nLine spoken before: ", 1)[1]
                               .split("\nLine to check: ")))
        return call(purpose, messages, schema, name=name, **kw)
    stubs.call = spy
    run_dir, _ = _run(stubs, with_mutations=True, packet_ids=["pkt-a"])
    muts = files.read_json(run_dir / "packets" / "pkt-a.json")["mutations"]
    mutated = {m["mutated"] for m in muts}
    assert mutated & {line for _, line in asked}
    assert not [q for q in asked if q[0] in mutated and q[1] not in mutated]


def test_a_failed_reply_is_an_error_not_a_catch(evaldir):
    """Review of fix8/reader: with every reply about a mutated line cut off,
    recall read as if each had been caught."""
    said = {f["text"].rstrip(".") for f in FACTS.values()}
    run_dir, _ = _run(Stubs(unreadable=lambda line: line.rstrip(".") not in said), with_mutations=True)
    muts = [m for p in files.list_files(run_dir / "packets", "*.json") for m in files.read_json(p)["mutations"]]
    failed = [m for m in muts if (m.get("reader") or {}).get("failure")]
    assert failed
    for m in failed:
        if m["caught"] is None:
            assert m["error"]["kind"] == "model_reply_failed" and m["error"]["detail"].startswith("truncated")
        else:                                  # a story-level check caught it as well
            assert m["caught_by"] == ["deterministic"] and m["story_defects"]
    errors = sum(m["caught"] is None for m in muts)
    by_class = harness.mutation_metrics([{"mutations": muts}])["by_class"].values()
    assert errors and sum(c["errors"] for c in by_class) == errors


def test_failed_reply_leaves_only_what_someone_decided():
    failed = {"reader": {"ok": False, "failure": "truncated: x"}}
    assert harness.failed_reply(["name_from_elsewhere", "entailment"], failed) == ([], "truncated: x")
    assert harness.failed_reply(["signoff", "entailment"], failed) == (["signoff"], "truncated: x")
    assert harness.failed_reply(["decontext_failed"], {}) == ([], "no classification")
    assert harness.failed_reply(["entailment"], {"reader": {"ok": False}}) == (["entailment"], "")


# ------------------------------------------------------------- pure parts


@pytest.mark.parametrize("text,new", [
    ("Asana completed the five-year engineering project in just two weeks.", False),
    ("Asana completed the five-year engineering project in three weeks.", True),   # figure changed
    ("Asana said customers can now buy its agent as a separate product.", True),  # words changed
    # Live run 20261216T211759Z: a richer restatement of a prior note is not news.
    ("Asana believes the five-year engineering project took just two weeks with AI "
     "coding agents working in parallel.", False),
])
def test_novelty_rule(text, new):
    prior = [Fact("p1", "Asana used AI to complete a five-year engineering project in just two weeks.",
                  "claim", [])]
    assert harness.is_new(Fact("f1", text, "claim", [1]), prior) is new


def test_novelty_shares_over_the_smaller_fact_and_folds_plurals():
    prior = [Fact("p4", "AI solution cost $12,000 compared to $6 million for staffing.", "claim", [])]
    richer = Fact("f6", "Model and infrastructure costs came to about $12,000, compared with Asana's "
                        "roughly $6 million estimate for the previous staffing plan.", "claim", [1])
    assert harness.matching_prior(richer, prior) == "p4"
    # Same words, different figure: still news.
    assert harness.is_new(Fact("f7", "AI solution cost $15,000 compared to $6 million for staffing.",
                               "claim", [1]), prior)


@pytest.mark.parametrize("verdicts,want", [
    ({}, {}),                                                    # a judgment, or another check blocked it
    ({"reader": {"ok": True}}, {"asked": 1, "accepted": 1}),
    ({"reader": {"ok": True, "cached": True}}, {"asked": 1, "accepted": 1, "memo_reused": 1}),
    ({"reader": {"ok": False}}, {"asked": 1, "refused": 1}),
    ({"reader": {"ok": False, "failure": "truncated: x"}}, {"asked": 1, "failed": 1}),
    ({"reader": {"ok": True},
      "deterministic": [{"check": "name_from_elsewhere", "blocking": False, "cleared_by": "reader"}]},
     {"asked": 1, "accepted": 1, "names_cleared": 1}),
    ({"reader": {"ok": True}, "reader_reread": {"ok": False}},
     {"asked": 1, "accepted": 1, "reread": 1, "reread_refused": 1}),
    ({"reader": {"ok": True}, "reader_reread": {"ok": False, "failure": "truncated: x"}},
     {"asked": 1, "accepted": 1, "reread": 1, "reread_failed": 1}),
    ({"factcg": 0.2, "granite": {"supported": True}}, {}),       # a run made before the reader
])
def test_reader_outcomes(verdicts, want):
    assert {k: n for k, n in harness.reader_outcomes(verdicts).items() if n} == want


def test_an_alarm_the_reader_refused_is_the_models_catch():
    both = ["name_from_elsewhere", "entailment"]
    assert harness.caught_by(both, {"reader": {"ok": False}}) == ["model"]
    assert harness.caught_by(["name_from_elsewhere"], {"reader": None}) == ["deterministic"]
    assert harness.caught_by(both, {"granite": {"supported": False}}) == ["deterministic", "model"]
    assert harness.caught_by(["name_unsourced"], {}) == ["deterministic"]


def test_a_run_made_with_granite_still_reads_and_diffs():
    """Baseline 7, the golden run, carries Granite verdicts and no reader."""
    old = {"packet_id": "a", "sample": 1, "facts": [], "drafted": {"full": True},
           "variants": [{"kind": "full", "dropped": "", "detail": "{}", "bullets": [], "sentences": [
               {"verdicts": {"factcg": 0.2, "granite": {"supported": True, "cached": True}}},
               {"verdicts": {"factcg": 0.3, "granite": "granite_skipped_budget"}}]}],
           "usage": {"verify.granite": {"attempts": 2, "ok": 2, "seconds": 20.0}}}
    assert harness.reader_outcomes(old["variants"][0]["sentences"][0]["verdicts"])["asked"] == 0
    m = harness.summarise([old])
    assert m["granite"] == {"checks": 2, "skipped_budget": 1, "memo_reused": 1}
    assert m["reader"]["asked"] == 0
    assert m["factcg_histogram"]["0.2-0.3"] == 1 and m["usage"]["verifier"]["attempts"] == 2
    stored = {"run_id": "old", "samples": 1, "granite_budget": {"cap": 40},
              "metrics": {k: v for k, v in m.items() if k != "reader"}}
    text = harness.format_report(stored)
    assert "granite {'checks': 2" in text and "budget {'cap': 40}" in text and "reader" not in text
    assert "factcg histogram" in text and "verifier {'attempts': 2" in text
    new = harness.summarise([dict(old, usage={"read": {"attempts": 1, "ok": 1}})])
    d = harness.diff_summaries({"run_id": "new", "metrics": new}, stored)
    assert d["regressions"] == []
    assert "granite.checks: 2 -> None" in d["changes"] and "reader.checks: None -> 1" in d["changes"]


def test_median_tree_counts_missing_ints_as_zero():
    got = harness.median_tree([{"d": {"thin": 2}}, {"d": {}}, {"d": {"thin": 1}}])
    assert got == {"d": {"thin": 1}}
    assert harness.median_tree([{"r": None}, {"r": 0.5}]) == {"r": 0.5}


def test_config_hash_tracks_prompts_and_thresholds(monkeypatch):
    base = harness.config_hash(harness.config_snapshot())
    monkeypatch.setattr(config, "CITATION_WINDOW", 5)
    assert harness.config_hash(harness.config_snapshot()) != base
    monkeypatch.undo()
    from hyperfeed.stages import write
    monkeypatch.setattr(write, "SYSTEM_PROMPT", write.SYSTEM_PROMPT + " ")
    assert harness.config_hash(harness.config_snapshot()) != base


def test_a_deleted_headline_is_restored_for_mutation_scoring():
    from hyperfeed.records import Sentence, Variant
    v = Variant("s", "full", ["f1"], headline="",
                sentences=[Sentence(0, "Gone.", "fact", ["f1"], deleted=True),
                           Sentence(1, "Kept one.", "fact", ["f1"])],
                detail=json.dumps({"headline_deleted": "Old headline"}))
    clean = harness.clean_variant(v)
    assert clean.headline == "Old headline" and [s.idx for s in clean.sentences] == [0]
    v.detail = "{}"
    assert harness.clean_variant(v).headline == "Kept one."


def test_a_failed_control_skips_mutations_without_killing_the_run(evaldir, monkeypatch):
    real = harness._verify

    def verify(variant, facts, spans, ctx, *, call=None, **kw):
        if call is not None:   # the control is the first detection-only verification
            raise gateway.BudgetExhausted(3, gateway.TransportFault("gone", "connection"))
        return real(variant, facts, spans, ctx, call=call, **kw)
    monkeypatch.setattr(harness, "_verify", verify)
    run_dir, _ = _run(Stubs(), with_mutations=True, packet_ids=["pkt-a"])
    a = files.read_json(run_dir / "packets" / "pkt-a.json")
    assert a["mutation_control"]["skipped"] == "control verification failed"
    assert a["mutation_control"]["error"]["kind"] == "budget_exhausted"
    assert a["mutations"] == [] and files.read_json(run_dir / "summary.json")



def test_mutation_floor_reports_and_fails_a_class_that_went_silent():
    from hyperfeed.eval import mutations as mutation_lib
    every = [{"cls": c, "expected_catcher": "model", "caught": True, "confounded": False,
              "caught_by": ["model"]} for c in mutation_lib.MUTATORS]
    recs = [{"packet_id": f"p{i}", "mutation_control": {"sentences": 2, "flagged": {}},
             "mutations": [m for m in every if not (i and m["cls"] == "status_flip")]}
            for i in range(20)]
    recs.append({"packet_id": "none", "mutation_control": {"skipped": "no mutation applied"},
                 "mutations": []})
    recs.append({"packet_id": "dropped", "mutation_control": {"skipped": "full variant dropped (x)"},
                 "mutations": []})
    m = harness.mutation_metrics(recs)
    assert m["floor"]["offered"] == 21                       # the dropped variant was never offered
    assert m["floor"]["planted"]["status_flip"] == 1
    assert m["floor"]["silent"] == ["status_flip"]
    golden = {"metrics": {"mutations": harness.mutation_metrics(recs[:1] * 20)}}
    candidate = {"metrics": {"mutations": m}}
    d = harness.diff_summaries(candidate, golden)
    assert any(r.startswith("mutations.floor.status_flip: silent") for r in d["regressions"]), d
    assert not harness.diff_summaries(golden, golden)["regressions"]
    text = harness.format_report({"metrics": {"mutations": m}})
    assert "SILENT classes" in text and "status_flip (under 10%)" in text


def test_the_report_names_each_silent_class_with_its_own_floor():
    from hyperfeed.eval import mutations as mutation_lib
    planted = {c: 10 for c in mutation_lib.MUTATORS} | {"sourcing_moved": 0}
    floor = harness._floor(planted, 50)
    text = harness.format_report({"metrics": {"mutations": {"applied": 1, "overall": {},
                                                            "floor": floor}}})
    assert "sourcing_moved (under 5%)" in text and "under 10%" not in text


def test_a_class_the_golden_never_planted_does_not_read_as_a_recall_regression():
    def rec(i, classes, missed=()):
        return {"packet_id": f"p{i}", "mutation_control": {"sentences": 2, "flagged": {}},
                "mutations": [{"cls": c, "expected_catcher": "deterministic", "caught": c not in missed,
                               "confounded": False, "caught_by": ["deterministic"]} for c in classes]}
    old = ["figure_swap", "unit_swap"]
    golden = {"metrics": {"mutations": harness.mutation_metrics([rec(i, old) for i in range(10)])}}
    # A new, harder class half missed: overall and by_expected fall only because of it.
    recs = [rec(i, old + ["credit_swap"], missed=("credit_swap",) if i % 2 else ()) for i in range(10)]
    candidate = {"metrics": {"mutations": harness.mutation_metrics(recs)}, "per_sample": [
        {"mutations": harness.mutation_metrics(recs[:5])},
        {"mutations": harness.mutation_metrics(recs[5:])}]}
    assert candidate["metrics"]["mutations"]["overall"]["recall"] < 1.0
    d = harness.diff_summaries(candidate, golden)
    assert not d["regressions"], d["regressions"]
    assert any("credit_swap" in n and "compared without" in n for n in d["notes"]), d["notes"]
    assert any(n.startswith("mutations.by_class.credit_swap.recall: new") for n in d["notes"])
    # An old class that slips still fails overall, by_expected and by_class.
    worse = [rec(i, old + ["credit_swap"], missed=("figure_swap",) if i == 0 else ()) for i in range(10)]
    d = harness.diff_summaries({"metrics": {"mutations": harness.mutation_metrics(worse)}}, golden)
    assert {r.split(":")[0] for r in d["regressions"]} >= {
        "mutations.overall.recall", "mutations.by_expected.deterministic.recall",
        "mutations.by_class.figure_swap.recall"}, d["regressions"]


def test_the_floor_report_names_per_class_floors():
    from hyperfeed.eval import mutations as mutation_lib
    m = harness.mutation_metrics([{"packet_id": "p", "mutation_control": {"sentences": 1, "flagged": {}},
                                   "mutations": [{"cls": c, "expected_catcher": "model", "caught": True,
                                                  "confounded": False, "caught_by": ["model"]}
                                                 for c in mutation_lib.MUTATORS]}])
    assert m["floor"]["class_floors"] == {"sourcing_moved": 0.05}
    assert set(m["floor"]["planted"]) == set(mutation_lib.MUTATORS)
    assert {"credit_swap", "hedge_drop", "sourcing_moved"} <= set(m["floor"]["planted"])
