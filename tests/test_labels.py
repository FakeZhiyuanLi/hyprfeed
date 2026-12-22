"""Labelling queue, answers, calibration and the labeller page. Offline: every
test points config.EVAL_DIR at tmp_path and drives the HTTP handler with no
socket."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from hyperfeed import config
from hyperfeed.eval import labels
from hyperfeed.storage import files
from services.labeller import server


@pytest.fixture(autouse=True)
def eval_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EVAL_DIR", tmp_path / "eval")
    monkeypatch.setattr(config, "CITATION_WINDOW", 1)
    monkeypatch.setattr(config, "FACTCG_SUPPORTED", 0.5)
    monkeypatch.setattr(config, "FACTCG_BORDERLINE", (0.35, 0.65))
    return tmp_path / "eval"


def sentence(idx, text, fact_ids, *, type="fact", score=None, granite=None, final=None, deleted=False):
    verdicts = {}
    if score is not None:
        verdicts["factcg"] = {"score": score}
    if granite is not None:
        verdicts["granite"] = granite
    if final is not None:
        verdicts["final"] = final
    return {"idx": idx, "text": text, "type": type, "fact_ids": fact_ids, "verdicts": verdicts,
            "repaired": False, "deleted": deleted, "delete_reason": ""}


def packet(pid, sentences, bullets=(), n_spans=8):
    return {
        "packet_id": pid,
        "spans": [{"id": i, "text": f"{pid} source sentence {i}."} for i in range(1, n_spans + 1)],
        "facts": [{"id": f"f{i}", "text": f"fact {i}", "kind": "event", "span_ids": [i]}
                  for i in range(1, n_spans + 1)],
        "variant": {"story_id": pid, "kind": "full", "fact_ids": [], "headline": f"{pid} headline",
                    "bullets": list(bullets), "sentences": list(sentences), "dropped": "", "detail": ""},
    }


def write_run(tmp_path: Path, packets: list[dict], name="run1") -> Path:
    run = tmp_path / "runs" / name
    for p in packets:
        files.write_json(run / "packets" / f"{p['packet_id']}.json", p)
    return run


# ------------------------------------------------------------------ queue

def test_build_queue_items_carry_windowed_source_evidence(tmp_path):
    p = packet("p1", [
        sentence(0, "Acme shipped the X1.", ["f3"], score=0.9, granite={"supported": True}, final="supported"),
        sentence(1, "That matters a lot.", ["f3"], type="context"),
        sentence(2, "Deleted claim.", ["f4"], deleted=True),
        sentence(3, "It costs $5.", ["f8"], score=0.2),
        sentence(4, "No citation.", []),
    ], bullets=[sentence(0, "Acme X1 is out.", ["f3", "f5"], score=0.7)])
    p["variant"]["sentences"][0]["verdicts"]["decontext"] = "Acme shipped the Acme X1."
    added = labels.build_queue(write_run(tmp_path, [p]))
    assert added == 3
    queue = {i["claim"]: i for i in labels.read_queue()}
    assert set(queue) == {"Acme shipped the X1.", "It costs $5.", "Acme X1 is out."}
    a = queue["Acme shipped the X1."]
    assert a["item_id"] == labels.item_id_for("p1", "Acme shipped the X1.")
    assert a["cited_ids"] == [3]
    assert [(e["id"], e["cited"]) for e in a["evidence"]] == [(2, False), (3, True), (4, False)]
    assert a["evidence"][1]["text"] == "p1 source sentence 3."
    assert a["decontext"] == "Acme shipped the Acme X1."
    assert a["model"] == {"factcg": 0.9, "granite": {"supported": True}, "reader": None,
                          "final": "supported"}
    assert a["previous"] == "p1 headline" and a["run"] == "run1"
    # The last span has no successor; the window clips instead of inventing one.
    assert [e["id"] for e in queue["It costs $5."]["evidence"]] == [7, 8]
    assert queue["It costs $5."]["previous"] == "That matters a lot."
    assert [e["id"] for e in queue["Acme X1 is out."]["evidence"]] == [2, 3, 4, 5, 6]


def test_an_item_shows_what_the_reader_decided_and_rested_on():
    line = sentence(0, "Acme shipped the X1.", ["f3"], score=0.2, final="pass")
    line["verdicts"]["reader"] = {"ok": True, "seconds": 8.0, "assertions": [
        {"assertion": "Acme shipped the X1", "evidence": [7, 99], "verdict": "stated"}]}
    [item] = labels.candidates_from_packet(packet("p1", [line]))
    assert item["model"]["reader"]["ok"] is True and item["model"]["granite"] is None
    assert [e["id"] for e in item["evidence"]] == [2, 3, 4, 7]   # it read the whole article
    assert labels.is_hard(item)


def test_deleted_claims_are_queued_separately_with_full_weight(tmp_path):
    p = packet("p1", [
        sentence(0, "Kept one.", ["f2"], score=0.9),
        sentence(1, "It was deleted.", ["f4"], score=0.1, deleted=True),
        sentence(2, "Gone context.", ["f4"], type="context", deleted=True),
        sentence(3, "Also deleted.", ["f6"], score=0.3, deleted=True),
        sentence(4, "Kept two.", ["f7"], score=0.8),
    ])
    p["variant"]["sentences"][1]["delete_reason"] = "entailment"
    assert [i["claim"] for i in labels.candidates_from_packet(p)] == ["Kept one.", "Kept two."]
    gone = {i["claim"]: i for i in labels.candidates_from_packet(p, deleted=True)}
    assert set(gone) == {"It was deleted.", "Also deleted."}
    # A deleted line was never heard: the context is the last line that survived.
    assert gone["Also deleted."]["previous"] == "Kept one."
    assert gone["It was deleted."]["deleted"] and gone["It was deleted."]["delete_reason"] == "entailment"
    run = write_run(tmp_path, [p])
    assert labels.build_queue(run) == 2
    assert all(not i["deleted"] for i in labels.read_queue())
    assert labels.add_deleted(run) == 2
    assert labels.add_deleted(run) == 0                 # already queued
    added = [i for i in labels.read_queue() if i["deleted"]]
    assert {(i["stratum"], i["weight"]) for i in added} == {("deleted", 1.0)}


def test_an_item_shows_the_claim_factcg_actually_scored():
    # decontext_fallback scores "<earlier fact line> <claim>"; a labeller shown
    # only the claim would judge something the score was not computed on.
    p = packet("p1", [sentence(0, "Kept one.", ["f2"], score=0.9),
                      sentence(1, "It was kept.", ["f3"], score=0.9)])
    p["variant"]["sentences"][1]["verdicts"].update(
        decontext=None, decontext_fallback="previous_prepended", factcg_claim="Kept one. It was kept.")
    a, b = labels.candidates_from_packet(p)
    assert a["scored_claim"] is None and a["decontext_fallback"] is None
    assert b["scored_claim"] == "Kept one. It was kept." and b["decontext_fallback"] == "previous_prepended"


def test_a_claim_with_incomplete_evidence_is_left_out():
    # Showing part of a claim's evidence invites an "unsupported" label for a
    # claim whose support simply was not shown; it would skew the threshold.
    p = packet("p1", [
        sentence(0, "Cites a fact the packet lacks.", ["f2", "f99"], score=0.9),
        sentence(1, "Cites a span the source lacks.", ["f1"], score=0.9),
        sentence(2, "Cites a spanless fact.", ["f3"], score=0.9),
        sentence(3, "Fully cited.", ["f4", "f5"], score=0.9),
    ], n_spans=6)
    p["facts"][0]["span_ids"] = [1, 42]
    p["facts"][2]["span_ids"] = []
    assert [i["claim"] for i in labels.candidates_from_packet(p)] == ["Fully cited."]


def test_build_queue_skips_queued_and_labelled_items(tmp_path):
    run = write_run(tmp_path, [packet("p1", [sentence(i, f"Claim {i}.", [f"f{i + 1}"], score=0.9)
                                             for i in range(5)])])
    assert labels.build_queue(run, limit=2) == 2
    first = labels.next_item()
    labels.record(first["item_id"], "supported")
    assert labels.build_queue(run, limit=200) == 3
    ids = [i["item_id"] for i in labels.read_queue()]
    assert len(ids) == len(set(ids)) == 5
    assert labels.build_queue(run) == 0


def test_build_queue_is_deterministic_for_a_seed(tmp_path):
    sents = [sentence(i, f"Claim {i}.", [f"f{i % 8 + 1}"], score=i / 40) for i in range(40)]
    run = write_run(tmp_path, [packet("p1", sents)])
    a = labels.select(sum((labels.candidates_from_packet(files.read_json(p))
                           for p in files.list_files(run / "packets", "*.json")), []), 10, seed=3)
    b = labels.select(sum((labels.candidates_from_packet(files.read_json(p))
                           for p in files.list_files(run / "packets", "*.json")), []), 10, seed=3)
    assert [i["item_id"] for i in a] == [i["item_id"] for i in b]


def _pool(n_easy, n_border, n_disagree):
    items = []
    for i in range(n_easy):
        items.append({"item_id": f"e{i:03}", "model": {"factcg": 0.95, "granite": None, "final": "supported"}})
    for i in range(n_border):
        items.append({"item_id": f"b{i:03}", "model": {"factcg": 0.5, "granite": None, "final": None}})
    for i in range(n_disagree):
        items.append({"item_id": f"d{i:03}", "model": {"factcg": 0.9, "granite": {"risk": True}, "final": None}})
    return items


def test_stratification_oversamples_hard_items():
    pool = _pool(400, 10, 10)          # hard items are 20 of 420, under 5%
    chosen = labels.select(pool, 50, seed=0)
    hard = [c for c in chosen if c["stratum"] == "hard"]
    assert len(chosen) == 50 and len(hard) == 20          # round(50 * 0.4)
    assert all(c["item_id"][0] in "bd" for c in hard)
    assert {c["stratum"] for c in chosen if c["item_id"][0] == "e"} == {"easy"}
    # Inverse-probability weights: 20 of 20 hard taken, 30 of 400 easy.
    assert {c["weight"] for c in hard} == {1.0}
    assert {c["weight"] for c in chosen if c["stratum"] == "easy"} == {round(400 / 30, 6)}
    # Shuffled: the hard items are not all at the front of the queue.
    assert {c["stratum"] for c in chosen[:20]} == {"hard", "easy"}


def test_stratification_fills_from_the_other_pool_when_one_runs_short():
    assert len(labels.select(_pool(5, 30, 0), 20)) == 20                    # easy short: hard fills
    assert sum(c["stratum"] == "easy" for c in labels.select(_pool(5, 30, 0), 20)) == 5
    assert sum(c["stratum"] == "hard" for c in labels.select(_pool(100, 2, 0), 20)) == 2
    assert len(labels.select(_pool(3, 2, 0), 200)) == 5                     # limit caps at the pool


def test_hard_means_borderline_or_disagreeing():
    assert labels.is_borderline(0.35) and labels.is_borderline(0.65) and not labels.is_borderline(0.66)
    assert not labels.is_borderline(None)
    assert labels.is_disagreement({"factcg": 0.9, "granite": None, "final": "unsupported"})
    assert labels.is_disagreement({"factcg": 0.1, "granite": {"supported": True}, "final": None})
    assert not labels.is_disagreement({"factcg": 0.9, "granite": {"verdict": "supported"}, "final": "supported"})
    assert labels.is_disagreement({"factcg": 0.1, "reader": {"ok": True}, "final": None})
    assert not labels.is_disagreement({"factcg": 0.1, "reader": {"ok": False}, "final": "fail"})
    assert not labels.is_disagreement({"factcg": None, "granite": None, "final": "judgment"})


# ------------------------------------------------------------------ answers

def _queue(n=3):
    for i in range(n):
        files.append_jsonl(labels.queue_path(), {
            "item_id": f"i{i}", "packet_id": "p", "claim": f"Claim {i}.", "previous": "", "decontext": None,
            "evidence": [{"id": 1, "text": f"Evidence {i}.", "cited": True}], "cited_ids": [1],
            "model": {"factcg": 0.1 * (i + 1), "granite": None, "final": None}, "stratum": "easy", "weight": 1.0})


def test_latest_label_wins_and_the_file_is_append_only():
    _queue(3)
    assert labels.next_item()["item_id"] == "i0"
    labels.record("i0", "supported")
    labels.record("i1", "skip")
    assert labels.next_item()["item_id"] == "i2"       # a skip counts as answered
    labels.record("i0", "unsupported", "  wrong figure  ")
    assert len(labels.read_labels()) == 3
    latest = labels.latest_labels()
    assert latest["i0"]["label"] == "unsupported" and latest["i0"]["note"] == "wrong figure"
    assert labels.progress() == {"total": 3, "labelled": 2, "remaining": 1,
                                 "supported": 0, "unsupported": 1, "judgment": 0, "skip": 1}
    assert labels.export_pairs() == [("Claim 0.", "Evidence 0.", "unsupported")]
    labels.record("i2", "judgment")
    assert labels.next_item() is None
    assert len(labels.export_pairs(include=labels.LABELS)) == 3


def test_a_model_labeller_is_recorded_and_an_owner_answer_overrides_it():
    _queue(2)
    labels.record("i0", "supported", "fine", by="claude-opus-5-5")
    labels.record("i1", "unsupported", by="claude-opus-5-5")
    assert labels.latest_labels()["i0"]["by"] == "claude-opus-5-5"
    report = labels.calibrate()
    assert report["labelled_by"] == {"claude-opus-5-5": 2}
    assert any("stand-in for the owner" in w for w in report["warnings"])
    labels.record("i1", "supported")                   # the page answers as the owner
    assert labels.latest_labels()["i1"]["by"] == "owner"
    assert labels.calibrate()["labelled_by"] == {"claude-opus-5-5": 1, "owner": 1}
    with pytest.raises(ValueError):
        labels.record("i0", "supported", by="  ")


def test_agreement_compares_the_owner_with_a_side_file(eval_dir):
    _queue(3)
    side = eval_dir / "labels" / "side.jsonl"
    for iid, label in (("i0", "supported"), ("i1", "unsupported"), ("i2", "supported")):
        files.append_jsonl(side, {"item_id": iid, "label": label, "note": "", "by": "model"})
    labels.record("i0", "supported")
    labels.record("i1", "supported", "fine")
    labels.record("i2", "supported", by="model")        # not the owner's: ignored
    report = labels.agreement(side)
    assert (report["compared"], report["agree"], report["rate"]) == (2, 1, 0.5)
    assert report["waiting"] == ["i2"]
    assert report["pairs"] == {"supported/supported": 1, "supported/unsupported": 1}
    [d] = report["disagreements"]
    assert (d["item_id"], d["owner"], d["other"], d["note"]) == ("i1", "supported", "unsupported", "fine")


def test_record_refuses_unknown_labels_and_items():
    _queue(1)
    with pytest.raises(labels.BadLabel):
        labels.record("i0", "maybe")
    with pytest.raises(labels.UnknownItem):
        labels.record("nope", "supported")
    assert labels.read_labels() == []
    # Still the builtin families, for callers that only know those.
    assert issubclass(labels.BadLabel, ValueError) and issubclass(labels.UnknownItem, KeyError)


# ------------------------------------------------------------------ calibration

def test_threshold_row_math():
    pts = [(0.9, "supported", 1.0), (0.4, "supported", 1.0), (0.3, "unsupported", 1.0),
           (0.2, "unsupported", 1.0), (0.7, "unsupported", 1.0)]
    r = labels.threshold_row(pts, 0.5)
    # dropped: 0.4 (supported, a false drop), 0.3 and 0.2 (caught); 0.7 is a miss.
    assert r["accuracy"] == 0.6 and r["false_drop"] == 0.5 and r["miss"] == round(1 / 3, 4)
    assert r["precision"] == round(2 / 3, 4) and r["recall"] == round(2 / 3, 4)
    assert r["f1"] == round(2 / 3, 4)
    empty = labels.threshold_row([], 0.5)
    assert empty["accuracy"] is None and empty["f1"] is None


def test_weights_count_in_the_rates():
    pts = [(0.9, "supported", 9.0), (0.4, "supported", 1.0)]
    assert labels.threshold_row(pts, 0.5)["false_drop"] == 0.1


def test_calibrate_picks_best_f1_within_false_drop_cap():
    # Supported scores 0.62..0.98; unsupported 0.05..0.43 with one stubborn 0.69.
    sup = [0.62 + 0.02 * i for i in range(19)]
    uns = [0.05 + 0.02 * i for i in range(20)] + [0.69]
    for i, s in enumerate(sup + uns):
        files.append_jsonl(labels.queue_path(), {
            "item_id": f"i{i}", "claim": f"c{i}", "evidence": [], "weight": 1.0,
            "model": {"factcg": s, "granite": None, "final": "supported" if s >= 0.5 else "unsupported"}})
        labels.record(f"i{i}", "supported" if i < len(sup) else "unsupported")
    files.append_jsonl(labels.queue_path(), {"item_id": "j", "claim": "j", "evidence": [],
                                             "model": {"factcg": 0.1, "granite": None, "final": None}})
    labels.record("j", "judgment")
    out = labels.calibrate()
    assert out["labels"]["judgment"] == 1 and out["n_supported"] == 19 and out["n_unsupported"] == 21
    best = out["best"]
    # 0.45..0.6 tie on F1 with no false drops; the tie goes to the lowest.
    assert best["threshold"] == 0.45 and best["false_drop"] == 0.0
    assert best["miss"] == round(1 / 21, 4) and best["f1"] == round(2 * 20 / 21 / (1 + 20 / 21), 4)
    # 0.7 catches the stubborn one but drops 0.62..0.68 (4 of 19, over the 15% cap).
    row70 = next(r for r in out["rows"] if r["threshold"] == 0.7)
    assert row70["miss"] == 0.0 and row70["false_drop"] > labels.MAX_FALSE_DROP
    assert out["current"]["threshold"] == config.FACTCG_SUPPORTED
    assert out["final"]["n"] == 40 and out["final"]["miss"] == round(1 / 21, 4)
    assert any("want at least" in w for w in out["warnings"])  # 19 supported < MIN_PER_CLASS


def test_calibrate_with_nothing_labelled():
    out = labels.calibrate()
    assert out["best"] is None and out["n_scored"] == 0 and out["warnings"]


# ------------------------------------------------------------------ server

def test_handler_renders_an_item_with_model_hidden():
    _queue(2)
    files.append_jsonl(labels.queue_path(), {
        "item_id": "x", "packet_id": "p", "claim": "Bob said <b>hi</b>.", "previous": "Bob arrived.",
        "decontext": None, "cited_ids": [2], "stratum": "hard", "weight": 1.0,
        "evidence": [{"id": 1, "text": "Bob arrived.", "cited": False},
                     {"id": 2, "text": "Bob said hi.", "cited": True}],
        "model": {"factcg": 0.42, "granite": None, "final": None}})
    status, headers, body = server.call("GET", "/?item=x")
    page = body.decode()
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert "Bob said &lt;b&gt;hi&lt;/b&gt;." in page                     # escaped
    assert "<mark>Bob said hi.</mark>" in page and "<mark>Bob arrived." not in page
    assert "0 / 3" in page
    assert "<details id=model>" in page and "<details id=model open" not in page
    assert "0.420" in page                                               # present, but collapsed
    for value, _, key in server.BUTTONS:
        assert f"value={value} data-key={key}" in page
    assert "<label for=note>" in page


def test_handler_records_a_post_and_moves_on():
    _queue(2)
    status, _, body = server.call("GET", "/")
    assert status == 200 and b"Claim 0." in body
    status, headers, _ = server.call("POST", "/label", b"item_id=i0&label=unsupported&note=wrong+name")
    assert status == 303 and headers["location"] == "/"
    rec = labels.latest_labels()["i0"]
    assert (rec["label"], rec["note"]) == ("unsupported", "wrong name")
    status, _, body = server.call("GET", "/")
    assert b"Claim 1." in body and b"1 / 2" in body and b"?item=i0" in body
    status, _, body = server.call("GET", "/progress.json")
    assert json.loads(body)["unsupported"] == 1


def test_handler_refuses_bad_posts():
    _queue(1)
    assert server.call("POST", "/label", b"item_id=i0&label=maybe")[0] == 400
    assert server.call("POST", "/label", b"item_id=zz&label=skip")[0] == 400
    assert server.call("POST", "/label", b"item_id=i0&label=skip",
                       {"Origin": "http://elsewhere.example"})[0] == 403
    assert server.call("POST", "/label", b"item_id=i0&label=skip", {"Origin": "http://memory"})[0] == 303
    assert server.call("GET", "/nope")[0] == 404
    assert server.call("GET", "/?item=missing")[0] == 404


def test_server_refuses_a_wildcard_bind(monkeypatch):
    monkeypatch.setattr(server, "make_server", lambda *a, **k: pytest.fail("bound a wildcard"))
    assert server.main(["--host", "0.0.0.0"]) == 2


def test_weighted_calibrate_uses_each_items_stratum_weight():
    # One supported claim at 0.4 stands for nine like it (weight 9); one at 0.9 for itself.
    for iid, score, w in (("a", 0.4, 9.0), ("b", 0.9, 1.0)):
        files.append_jsonl(labels.queue_path(), {"item_id": iid, "claim": iid, "evidence": [], "weight": w,
                                                 "model": {"factcg": score, "granite": None, "final": None}})
        labels.record(iid, "supported")
    at = lambda out: next(r for r in out["rows"] if r["threshold"] == 0.5)  # noqa: E731
    assert at(labels.calibrate())["false_drop"] == 0.9
    assert at(labels.calibrate(weighted=False))["false_drop"] == 0.5


def test_handler_lets_code_bugs_through(monkeypatch):
    # record()'s own refusals are a 400; a KeyError or ValueError that means the
    # code or the data is broken must reach the operator, not read "Not recorded".
    _queue(1)

    def broken(item_id):
        raise KeyError("item_id")
    with monkeypatch.context() as m:
        m.setattr(labels, "get_item", broken)
        with pytest.raises(KeyError) as caught:
            server.call("POST", "/label", b"item_id=i0&label=skip")
        assert not isinstance(caught.value, labels.UnknownItem)
    files.write_text(labels.queue_path(), files.read_text(labels.queue_path()) + "{not json\n")
    with pytest.raises(ValueError) as caught:                     # JSONDecodeError
        server.call("POST", "/label", b"item_id=i0&label=skip")
    assert not isinstance(caught.value, labels.BadLabel)
    assert not files.exists(labels.labels_path())


def test_handler_refuses_a_foreign_host_name():
    # DNS rebinding: a page on evil.example re-points its name at this address;
    # the browser then sends Origin and Host that agree with each other.
    _queue(1)
    rebound = {"Host": "evil.example:8765", "Origin": "http://evil.example:8765"}
    assert server.call("GET", "/", headers={"Host": "evil.example:8765"})[0] == 421
    assert server.call("GET", "/progress.json", headers={"Host": "evil.example"})[0] == 421
    assert server.call("POST", "/label", b"item_id=i0&label=unsupported", rebound)[0] == 421
    assert labels.read_labels() == []
    assert server.call("GET", "/", headers={"Host": "MEMORY:8765"})[0] == 200


def test_handler_refuses_a_bad_content_length():
    _queue(1)
    for value in ("abc", "-1", "1e3"):
        raw = (f"POST /label HTTP/1.1\r\nHost: memory\r\nContent-Length: {value}\r\n\r\n"
               "item_id=i0&label=skip").encode()
        sock = server._MemorySocket(raw)
        server.LabellerHandler(sock, ("127.0.0.1", 0), server._NoServer())
        assert bytes(sock.out).split(b"\r\n")[0].split()[1] == b"400", value
    assert labels.read_labels() == []


@pytest.mark.parametrize("host", ["0", "0.0.0.0", "::", "192.168.1.5", "10.0.0.2", "8.8.8.8"])
def test_bind_host_must_be_tailnet_or_loopback(host, monkeypatch):
    def no_bind(*a, **k):
        raise AssertionError("bound a refused host")
    monkeypatch.setattr(server, "make_server", no_bind)
    assert server.check_bind_host(host)
    assert server.main(["--host", host]) == 2


def test_an_empty_host_is_refused_by_the_check():
    # main() reads --host "" as "use the default", so check the helper directly;
    # going through main() would bind the real tailnet address and serve.
    assert server.check_bind_host("")


def test_bind_host_accepts_tailnet_and_loopback():
    assert server.check_bind_host("100.120.134.59") is None
    assert server.check_bind_host("127.0.0.1") is None


def test_allowed_hosts_cover_the_printed_url():
    hosts = server.allowed_hosts("100.120.134.59", "http://ms1.tailde9d6d.ts.net:8765/", ["Extra.Name"])
    assert hosts == {"100.120.134.59", "ms1.tailde9d6d.ts.net", "ms1", "extra.name"}


def test_an_idle_connection_does_not_block_the_server():
    # Loopback only, no network. A browser preconnect opens a socket and sends
    # nothing; the single-threaded server answered nobody else until it closed.
    httpd = server.make_server("127.0.0.1", 0, frozenset({"127.0.0.1"}))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    idle = socket.create_connection(("127.0.0.1", port))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.sendall(f"GET /healthz HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
            assert c.recv(64).startswith(b"HTTP/1.0 200")
    finally:
        idle.close()
        httpd.shutdown()
        httpd.server_close()



def test_evidence_includes_the_verifiers_recorded_premise_spans(tmp_path):
    # verify may add a span that first names the claim's subject; the owner
    # must see the evidence the score was computed on, not just the window.
    s = sentence(0, "Acme X1 costs $5.", ["f6"], score=0.9)
    s["verdicts"]["premise_spans"] = [1, 5, 6, 7]
    labels.build_queue(write_run(tmp_path, [packet("p1", [s])]))
    item = labels.read_queue()[0]
    assert [e["id"] for e in item["evidence"]] == [1, 5, 6, 7]
    assert [e["id"] for e in item["evidence"] if e["cited"]] == [6]
