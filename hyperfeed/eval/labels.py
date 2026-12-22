"""Owner labels for calibrating the verifiers.

The verifier thresholds in config (FACTCG_SUPPORTED, FACTCG_BORDERLINE) are
guesses until the owner has labelled ~200 claim/evidence pairs. This module
turns a harness run into a labelling QUEUE, stores the owner's answers, and
fits the FactCG threshold against them. The browser front end lives in
services/labeller/; everything here is pure logic plus storage.files.

Files, both under config.EVAL_DIR/labels/ and both APPEND-ONLY:

  queue.jsonl   one item per line: a written claim, the SOURCE spans it cites
                (+/- config.CITATION_WINDOW, the same window the verifiers
                judge), and the model verdicts, which the UI hides by default
                so the owner is not anchored by them.
  labels.jsonl  one answer per line. Re-labelling appends; the LATEST answer
                for an item wins, so a mistake is corrected, never edited.

Evidence comes from the source spans, never from the fact sheet: a fact that
paraphrased its span wrongly must not be what the claim is checked against.

The queue over-samples the cases a threshold actually depends on (the
verifiers disagreeing, or a FactCG score inside config.FACTCG_BORDERLINE):
about HARD_SHARE of each batch, the rest sampled at random from the easy
pool. Each item records an inverse-probability WEIGHT for its stratum, so
calibrate() estimates rates for the whole population rather than for the
over-sampled slice.

Run standalone:  uv run python -m hyperfeed.eval.labels
"""

from __future__ import annotations

import hashlib
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hyperfeed import config
from hyperfeed.storage import files

LABELS = ("supported", "unsupported", "judgment", "skip")
HARD_SHARE = 0.4              # share of each batch drawn from disagreements / borderline
MAX_FALSE_DROP = 0.15         # a threshold may drop at most this share of supported claims
MIN_PER_CLASS = 30            # below this many supported or unsupported, calibrate() warns
SWEEP = tuple(round(0.05 * i, 2) for i in range(1, 20))   # 0.05 .. 0.95

# How verifier verdicts are written varies by checker; these words are read
# as a pass or a fail. Anything else (including "judgment") is no opinion.
_PASS_WORDS = frozenset({"supported", "pass", "passed", "ok", "grounded", "entailed", "keep", "kept"})
_FAIL_WORDS = frozenset({"unsupported", "fail", "failed", "refuted", "ungrounded", "not_supported",
                         "drop", "dropped", "contradicted"})


class UnknownItem(KeyError):
    """record() was given an item_id that is not in the queue. A subclass, so a
    caller can refuse THIS without also swallowing a KeyError that means a bug."""


class BadLabel(ValueError):
    """record() was given a label outside LABELS."""


# ------------------------------------------------------------------ paths

def labels_dir() -> Path:
    # Read config at call time so a test (or HYPERFEED_EVAL_DIR) can repoint it.
    return Path(config.EVAL_DIR) / "labels"


def queue_path() -> Path:
    return labels_dir() / "queue.jsonl"


def labels_path() -> Path:
    return labels_dir() / "labels.jsonl"


# ------------------------------------------------------------------ verdicts

def verdict_supported(v: Any) -> bool | None:
    """True / False / None (no opinion) for one stored verifier verdict."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        word = v.strip().lower().replace(" ", "_")
        if word in _PASS_WORDS:
            return True
        if word in _FAIL_WORDS:
            return False
        return None
    if isinstance(v, dict):
        for key in ("supported", "grounded", "ok", "pass", "passed"):
            if isinstance(v.get(key), bool):
                return v[key]
        for key in ("risk", "ungrounded", "unsupported"):
            if isinstance(v.get(key), bool):
                return not v[key]
        for key in ("verdict", "label", "result", "status"):
            if isinstance(v.get(key), str):
                return verdict_supported(v[key])
    return None


def factcg_score(v: Any) -> float | None:
    if isinstance(v, dict):
        v = v.get("score")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    return None


def is_borderline(score: float | None) -> bool:
    lo, hi = config.FACTCG_BORDERLINE
    return score is not None and lo <= score <= hi


def is_disagreement(model: dict) -> bool:
    """The verifiers (and the final verdict) do not all say the same thing."""
    opinions = set()
    score = model.get("factcg")
    if score is not None:
        opinions.add(score >= config.FACTCG_SUPPORTED)
    for key in ("granite", "reader", "final"):   # granite: runs before the reader
        o = verdict_supported(model.get(key))
        if o is not None:
            opinions.add(o)
    return len(opinions) > 1


def is_hard(item: dict) -> bool:
    return is_borderline(item["model"].get("factcg")) or is_disagreement(item["model"])


# ------------------------------------------------------------------ queue building

def item_id_for(packet_id: str, claim: str) -> str:
    return hashlib.sha256(f"{packet_id}\x00{claim}".encode()).hexdigest()[:16]


def _variants(packet: dict) -> list[dict]:
    """Every variant in a harness packet file. The harness writes "variant"
    (the full one) AND "variants" (full plus, for an update packet, the
    update): the list wins when present, or update claims would never be
    queued."""
    if isinstance(packet.get("variants"), list):
        return [v for v in packet["variants"] if isinstance(v, dict)]
    if isinstance(packet.get("variant"), dict):
        return [packet["variant"]]
    return []


def candidates_from_packet(packet: dict, window: int | None = None, *, deleted: bool = False) -> list[dict]:
    """Labelling items for one harness packet. Pure.

    Every non-deleted bullet, and every non-deleted sentence of type "fact",
    whose cited facts all exist and all have spans in the source. A claim
    citing nothing has no evidence to judge it by, and the verifiers fail it
    closed anyway; a claim whose evidence is incomplete would be mislabelled.

    With deleted=True, the DELETED claims instead, under the same rules. A
    queue of survivors only cannot measure a false drop: every claim the
    verifier wrongly deleted is missing from it, and those are the claims a
    threshold is calibrated against. A deleted line was never heard, so its
    "previous" is the last line that survived.
    """
    window = config.CITATION_WINDOW if window is None else window
    packet_id = str(packet["packet_id"])
    spans = {int(s["id"]): s["text"] for s in packet.get("spans", [])}
    fact_spans = {f["id"]: [int(i) for i in f.get("span_ids", [])] for f in packet.get("facts", [])}
    out: list[dict] = []
    seen: set[str] = set()
    for variant in _variants(packet):
        rows = [(s, "bullet") for s in variant.get("bullets", [])]
        rows += [(s, "sentence") for s in variant.get("sentences", [])]
        previous = {"bullet": "", "sentence": variant.get("headline", "")}
        for s, where in rows:
            text = (s.get("text") or "").strip()
            if not text:
                continue
            gone = bool(s.get("deleted"))
            # The line before, as the reader heard it: a pronoun subject is
            # claim-bearing and only resolvable against it (v1 pitfall).
            prior = previous[where]
            if not gone:
                previous[where] = text
            if gone != deleted:
                continue
            if where == "sentence" and s.get("type") != "fact":
                continue
            fids = s.get("fact_ids", [])
            # The evidence shown must be ALL the evidence the claim cites. A
            # cited fact the packet lacks, one with no spans, or a span id the
            # source does not have would show part of it, and the owner would
            # label "unsupported" a claim whose support was simply not shown.
            if not fids or any(not fact_spans.get(fid) or any(i not in spans for i in fact_spans[fid])
                               for fid in fids):
                continue
            cited = sorted({i for fid in fids for i in fact_spans[fid]})
            verdicts = s.get("verdicts") or {}
            shown = sorted({j for i in cited for j in range(i - window, i + window + 1) if j in spans})
            # The verifier's own premise when it recorded one: it may add the
            # span that first names the claim's subject, and the owner must
            # judge the same evidence the score was computed on.
            recorded = verdicts.get("premise_spans")
            if isinstance(recorded, list):
                shown = sorted(set(shown) | {int(j) for j in recorded if int(j) in spans})
            # And the article sentences the reader rested on: it reads the
            # whole article, so its evidence may lie outside that premise.
            read = (verdicts.get("reader") or {}).get("assertions") or []
            shown = sorted(set(shown) | {j for a in read for j in a["evidence"] if j in spans})
            iid = item_id_for(packet_id, text)
            if iid in seen:
                continue
            seen.add(iid)
            out.append({
                "item_id": iid,
                "packet_id": packet_id,
                "story_id": variant.get("story_id", ""),
                "where": where,
                "claim": text,
                "previous": prior,
                "decontext": verdicts.get("decontext"),
                # What FactCG actually scored when it was not the claim or its
                # rewrite: the lower of two claims, or the decontext fallback's
                # "<earlier fact line> <claim>".
                "scored_claim": verdicts.get("factcg_claim"),
                "decontext_fallback": verdicts.get("decontext_fallback"),
                "evidence": [{"id": j, "text": spans[j], "cited": j in cited} for j in shown],
                "cited_ids": cited,
                "deleted": gone,
                "delete_reason": s.get("delete_reason") or "",
                "model": {
                    "factcg": factcg_score(verdicts.get("factcg")),
                    "granite": verdicts.get("granite"),   # runs before the reader
                    "reader": verdicts.get("reader"),
                    "final": verdicts.get("final"),
                },
            })
    return out


def select(candidates: list[dict], limit: int, seed: int = 0, hard_share: float = HARD_SHARE) -> list[dict]:
    """Stratified sample of at most `limit` items, in a shuffled order. Pure.

    About hard_share of the batch comes from the hard pool (disagreements and
    borderline FactCG), the rest from the easy pool; when one pool runs short
    the other fills in. Each chosen item gets its stratum and an inverse
    sampling-probability weight.
    """
    rng = random.Random(seed)
    pool = sorted(candidates, key=lambda c: c["item_id"])
    hard = [c for c in pool if is_hard(c)]
    easy = [c for c in pool if not is_hard(c)]
    limit = max(0, min(limit, len(pool)))
    n_hard = min(len(hard), round(limit * hard_share))
    n_easy = min(len(easy), limit - n_hard)
    n_hard = min(len(hard), limit - n_easy)      # easy ran short: hard fills in
    chosen = []
    for stratum, members, n in (("hard", hard, n_hard), ("easy", easy, n_easy)):
        weight = len(members) / n if n else 0.0
        for c in rng.sample(members, n):
            chosen.append({**c, "stratum": stratum, "weight": round(weight, 6)})
    rng.shuffle(chosen)
    return chosen


def read_queue() -> list[dict]:
    return files.read_jsonl(queue_path())


def read_labels() -> list[dict]:
    return files.read_jsonl(labels_path())


def latest_labels() -> dict[str, dict]:
    """item_id -> its latest label record (append-only file, last one wins)."""
    latest: dict[str, dict] = {}
    for rec in read_labels():
        latest[rec["item_id"]] = rec
    return latest


def build_queue(run_dir: Path, *, limit: int = 200, seed: int = 0) -> int:
    """Append up to `limit` new items from a harness run; returns how many.

    Layout: run_dir/packets/<packet_id>.json, each {"packet_id", "facts",
    "spans", "variant"}. Items already queued or already labelled are skipped,
    so running it again on a new run tops the queue up without duplicates.
    """
    run_dir = Path(run_dir)
    known = {i["item_id"] for i in read_queue()} | set(latest_labels())
    candidates: list[dict] = []
    for path in files.list_files(run_dir / "packets", "*.json"):
        packet = files.read_json(path)
        candidates += [c for c in candidates_from_packet(packet) if c["item_id"] not in known]
    run = run_dir.name
    added = 0
    for item in select(candidates, limit, seed):
        files.append_jsonl(queue_path(), {**item, "run": run})
        added += 1
    return added


def add_deleted(run_dir: Path, *, seed: int = 0) -> int:
    """Append EVERY deleted claim of a harness run as stratum "deleted", weight
    1.0; returns how many. The run's kept claims were sampled from a pool
    that never held these, so taking all of them, rather than a sample,
    leaves the kept strata's weights correct. Already queued or labelled
    items are skipped."""
    run_dir = Path(run_dir)
    known = {i["item_id"] for i in read_queue()} | set(latest_labels())
    found: list[dict] = []
    for path in files.list_files(run_dir / "packets", "*.json"):
        packet = files.read_json(path)
        found += [c for c in candidates_from_packet(packet, deleted=True) if c["item_id"] not in known]
    found.sort(key=lambda c: c["item_id"])
    random.Random(seed).shuffle(found)
    for item in found:
        files.append_jsonl(queue_path(), {**item, "stratum": "deleted", "weight": 1.0, "run": run_dir.name})
    return len(found)


# ------------------------------------------------------------------ answering

def get_item(item_id: str) -> dict | None:
    for item in read_queue():
        if item["item_id"] == item_id:
            return item
    return None


def next_item() -> dict | None:
    """The first queued item with no label yet (a skip counts as answered)."""
    done = latest_labels()
    for item in read_queue():
        if item["item_id"] not in done:
            return item
    return None


def record(item_id: str, label: str, note: str = "", by: str = "owner") -> dict:
    """Append one answer. Raises on an unknown label or item: a typo must not
    become a silent row that calibrate() quietly ignores.

    `by` says who answered ("owner" from the page, or a model name). A model's
    labels are a stand-in for the owner's, so calibrate() reports the mix; an
    owner answer given later for the same item still wins, as any later one does."""
    if label not in LABELS:
        raise BadLabel(f"label must be one of {LABELS}, got {label!r}")
    if get_item(item_id) is None:
        raise UnknownItem(f"no queued item {item_id!r}")
    by = (by or "").strip()
    if not by:
        raise ValueError("by must name who answered")
    rec = {"item_id": item_id, "label": label, "note": (note or "").strip(), "by": by,
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    files.append_jsonl(labels_path(), rec)
    return rec


def progress() -> dict:
    queue = read_queue()
    queued = {i["item_id"] for i in queue}
    done = {k: v for k, v in latest_labels().items() if k in queued}
    counts = {label: 0 for label in LABELS}
    for rec in done.values():
        counts[rec["label"]] += 1
    return {"total": len(queue), "labelled": len(done), "remaining": len(queue) - len(done), **counts}


def agreement(other: Path, *, by: str = "owner") -> dict:
    """Compare the latest `by` answers in labels.jsonl with another labeller's
    answers kept in a side file (same record shape, e.g. a model's answers
    for a held-out sample the owner then labels blind). Only items both have
    answered count. Returns counts and every disagreement."""
    mine = {k: v for k, v in latest_labels().items() if (v.get("by") or "owner") == by}
    theirs: dict[str, dict] = {}
    for rec in files.read_jsonl(Path(other)):
        theirs[rec["item_id"]] = rec
    both = sorted(set(mine) & set(theirs))
    claims = {i["item_id"]: i["claim"] for i in read_queue()}
    pairs: dict[str, int] = {}
    differ = []
    for iid in both:
        a, b = mine[iid]["label"], theirs[iid]["label"]
        pairs[f"{a}/{b}"] = pairs.get(f"{a}/{b}", 0) + 1
        if a != b:
            differ.append({"item_id": iid, "claim": claims.get(iid, ""), by: a, "other": b,
                           "note": mine[iid].get("note", ""), "other_note": theirs[iid].get("note", "")})
    agree = len(both) - len(differ)
    return {"compared": len(both), "agree": agree, "rate": _ratio(agree, len(both)),
            "waiting": sorted(set(theirs) - set(mine)), "pairs": pairs, "disagreements": differ}


def evidence_text(item: dict) -> str:
    return " ".join(e["text"] for e in item["evidence"])


def export_pairs(include: tuple[str, ...] = ("supported", "unsupported")) -> list[tuple[str, str, str]]:
    """(claim, evidence text, label) for every labelled item whose latest label
    is in `include`, in queue order. Evidence is the window the verifiers see."""
    done = latest_labels()
    return [(i["claim"], evidence_text(i), done[i["item_id"]]["label"])
            for i in read_queue() if i["item_id"] in done and done[i["item_id"]]["label"] in include]


# ------------------------------------------------------------------ calibration

def _ratio(a: float, b: float) -> float | None:
    return round(a / b, 4) if b else None


def threshold_row(points: list[tuple[float, str, float]], t: float) -> dict:
    """Metrics for one threshold. points: (score, label, weight); label is
    "supported" or "unsupported". A score below t is a DROP (predicted
    unsupported); "unsupported" is the positive class."""
    tp = fp = fn = tn = 0.0
    for score, label, w in points:
        dropped = score < t
        if label == "unsupported":
            tp, fn = (tp + w, fn) if dropped else (tp, fn + w)
        else:
            fp, tn = (fp + w, tn) if dropped else (fp, tn + w)
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    f1 = (round(2 * precision * recall / (precision + recall), 4)
          if precision is not None and recall is not None and precision + recall else None)
    return {
        "threshold": t,
        "accuracy": _ratio(tp + tn, tp + tn + fp + fn),
        "false_drop": _ratio(fp, fp + tn),   # supported claims the verifier would drop
        "miss": _ratio(fn, tp + fn),         # unsupported claims it would let through
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def best_row(rows: list[dict], max_false_drop: float = MAX_FALSE_DROP) -> dict | None:
    """Highest F1 on "unsupported" among thresholds within the false-drop cap.
    Ties: lower false drop, then higher accuracy, then the lower threshold."""
    ok = [r for r in rows if r["f1"] is not None and r["false_drop"] is not None
          and r["false_drop"] <= max_false_drop]
    if not ok:
        return None
    return min(ok, key=lambda r: (-r["f1"], r["false_drop"], -(r["accuracy"] or 0), r["threshold"]))


def calibrate(*, thresholds: tuple[float, ...] = SWEEP, max_false_drop: float = MAX_FALSE_DROP,
              weighted: bool = True) -> dict:
    """Sweep FactCG thresholds against the owner's labels.

    Uses items labelled supported/unsupported that carry a FactCG score;
    judgment and skip are counted and left out. With weighted=True each item
    counts by its stratum weight, undoing the queue's over-sampling of
    borderline cases. Also scores the stored "final" verdict as it stands.
    """
    done = latest_labels()
    counts = {label: 0 for label in LABELS}
    by: dict[str, int] = {}
    points: list[tuple[float, str, float]] = []
    final_points: list[tuple[float, str, float]] = []
    unscored = 0
    for item in read_queue():
        rec = done.get(item["item_id"])
        if rec is None:
            continue
        counts[rec["label"]] += 1
        who = rec.get("by") or "owner"       # rows from before `by` existed came from the page
        by[who] = by.get(who, 0) + 1
        if rec["label"] not in ("supported", "unsupported"):
            continue
        w = float(item.get("weight") or 1.0) if weighted else 1.0
        score = item["model"].get("factcg")
        if score is None:
            unscored += 1
        else:
            points.append((float(score), rec["label"], w))
        final = verdict_supported(item["model"].get("final"))
        if final is not None:
            final_points.append((1.0 if final else 0.0, rec["label"], w))
    grid = sorted(set(thresholds) | {config.FACTCG_SUPPORTED})
    rows = [threshold_row(points, t) for t in grid]
    n_sup = sum(1 for p in points if p[1] == "supported")
    n_uns = len(points) - n_sup
    warnings = []
    if min(n_sup, n_uns) < MIN_PER_CLASS:
        warnings.append(f"only {n_sup} supported and {n_uns} unsupported scored labels; "
                        f"want at least {MIN_PER_CLASS} of each before trusting a threshold")
    if unscored:
        warnings.append(f"{unscored} labelled items have no FactCG score")
    if set(by) - {"owner"}:
        warnings.append("labels by " + ", ".join(f"{k}: {v}" for k, v in sorted(by.items()))
                        + "; a model labeller is a stand-in for the owner, not ground truth")
    return {
        "labels": counts,
        "labelled_by": by,
        "n_scored": len(points),
        "n_supported": n_sup,
        "n_unsupported": n_uns,
        "weighted": weighted,
        "max_false_drop": max_false_drop,
        "rows": rows,
        "best": best_row(rows, max_false_drop),
        "current": next(r for r in rows if r["threshold"] == config.FACTCG_SUPPORTED),
        "final": {**threshold_row(final_points, 0.5), "threshold": None, "n": len(final_points)},
        "warnings": warnings,
    }


if __name__ == "__main__":
    # Pure self-check: no files (this package may not create temp dirs).
    sup = {"supported": True}
    packet = {
        "packet_id": "p1",
        "spans": [{"id": i, "text": f"Span {i}."} for i in range(1, 7)],
        "facts": [{"id": "f1", "span_ids": [2]}, {"id": "f2", "span_ids": [5]}],
        "variant": {"story_id": "s1", "kind": "full", "fact_ids": ["f1", "f2"], "headline": "H",
                    "bullets": [{"idx": 0, "text": "Bullet one.", "type": "fact", "fact_ids": ["f1"]}],
                    "sentences": [
                        {"idx": 0, "text": "Claim A.", "type": "fact", "fact_ids": ["f1"],
                         "verdicts": {"factcg": {"score": 0.9}, "granite": sup, "final": "supported"}},
                        {"idx": 1, "text": "Context.", "type": "context", "fact_ids": ["f1"]},
                        {"idx": 2, "text": "Gone.", "type": "fact", "fact_ids": ["f2"], "deleted": True},
                        {"idx": 3, "text": "Claim B.", "type": "fact", "fact_ids": ["f2"],
                         "verdicts": {"factcg": {"score": 0.5}}},
                        {"idx": 4, "text": "Uncited.", "type": "fact", "fact_ids": []},
                    ]}}
    items = candidates_from_packet(packet, window=1)
    assert [i["claim"] for i in items] == ["Bullet one.", "Claim A.", "Claim B."], items
    a = items[1]
    assert [e["id"] for e in a["evidence"]] == [1, 2, 3] and a["cited_ids"] == [2]
    assert [e["cited"] for e in a["evidence"]] == [False, True, False]
    assert a["previous"] == "H" and items[2]["previous"] == "Context."
    assert a["model"]["factcg"] == 0.9 and not is_hard(a) and is_hard(items[2])
    assert item_id_for("p1", "Claim A.") == a["item_id"]
    broken = {**packet, "facts": [{"id": "f1", "span_ids": [2, 99]}, {"id": "f2", "span_ids": [5]}]}
    assert [i["claim"] for i in candidates_from_packet(broken, window=1)] == ["Claim B."]
    assert is_disagreement({"factcg": 0.9, "granite": {"risk": True}})
    assert is_disagreement({"factcg": 0.2, "reader": {"ok": True, "assertions": [], "seconds": 1.0}})
    pts = [(0.9, "supported", 1.0), (0.8, "supported", 1.0), (0.2, "unsupported", 1.0), (0.6, "unsupported", 1.0)]
    r = threshold_row(pts, 0.5)
    assert (r["accuracy"], r["false_drop"], r["miss"], r["f1"]) == (0.75, 0.0, 0.5, 0.6667), r
    assert best_row([threshold_row(pts, t) for t in SWEEP])["threshold"] == 0.65
    print("labels OK")
