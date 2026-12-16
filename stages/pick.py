"""pick: choose the one story this run will cover. Writes the story artifact.

Gates run in order; the first two are free and happen BEFORE any model call:

  1. AGE     — anything older than MAX_STORY_AGE_HOURS is dropped. Age is a
               gate, not a score. If nothing survives, the run FAILS naming
               the newest candidate; the window does not widen.
  2. COVERED — anything already in the ledger by URL is dropped. A related
               title (find_related) is NOT dropped: it is flagged
               is_update=True with the prior slots attached.
  3. RANK    — one "rank" model call scoring all survivors together, title
               plus the first ~400 chars of summary each. Never one call per
               candidate.

Final order: model score, HN signal_score as tiebreak. The chosen story is
the top-level content of story.json; the full table is under "ranking".
"""

import datetime as _dt
import logging

import config
import outcomes
from storage import ledger
from providers import llm
import niches

log = logging.getLogger(__name__)

_RANK_SCHEMA = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "score": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["index", "score", "reason"],
            },
        },
    },
    "required": ["scores"],
}

_RANK_PROMPT = """\
You are ranking candidates for {title}, a daily audio news briefing. SEVERAL
will be chosen and read in one episode, so score each candidate on its own
merit — you are not picking a single winner. Score from 0 to {max_score} on
how strong a story it is TODAY:

{guidance}

Penalise heavily: patch notes, minor version bumps, pure marketing with no
numbers behind it.

Score every candidate, using exactly the indices given.

Candidates:
{candidates}
"""


def _age_hours(published_iso: str, now: _dt.datetime) -> float:
    published = _dt.datetime.fromisoformat(published_iso)
    return (now - published).total_seconds() / 3600


def _gate_age(candidates: list[dict], now: _dt.datetime) -> list[dict]:
    dated = [c for c in candidates if c["published"]]
    if not dated:
        raise outcomes.NothingFresh("no candidate carries a published date; "
                           "freshness cannot be established — failing the run")
    fresh = []
    for cand in dated:
        age = _age_hours(cand["published"], now)
        if age <= config.MAX_STORY_AGE_HOURS:
            fresh.append({**cand, "age_hours": round(age, 1)})
    if not fresh:
        newest = min(dated, key=lambda c: _age_hours(c["published"], now))
        raise outcomes.NothingFresh(
            f"no candidate younger than {config.MAX_STORY_AGE_HOURS}h — newest is "
            f"{newest['title']!r} at {_age_hours(newest['published'], now):.0f}h old. "
            "The age window does not widen.")
    log.info("age gate: %d of %d candidates fresh", len(fresh), len(candidates))
    return fresh


def _gate_covered(candidates: list[dict]) -> list[dict]:
    survivors = []
    for cand in candidates:
        if ledger.is_covered(cand["url"]):
            log.info("covered, dropping: %s", cand["title"])
            continue
        related = ledger.find_related(cand["title"])
        cand["is_update"] = bool(related)
        cand["prior_slots"] = sorted({s for r in related for s in (r["slots"] or [])})
        if related:
            log.info("update to prior coverage (%s): %s",
                     ", ".join(r["run_id"] for r in related), cand["title"])
        survivors.append(cand)
    if not survivors:
        raise outcomes.NothingFresh("every fresh candidate is already in the ledger — "
                           "nothing new to cover today")
    return survivors


def _score_batch(batch: list[dict], run, niche, *, label: str) -> dict:
    """Scores for one batch, keyed by the batch's own 0-based index."""
    lines = []
    for i, cand in enumerate(batch):
        summary = cand["summary"][:config.RANK_SUMMARY_CHARS]
        lines.append(f"[{i}] {cand['title']}\n    {summary}")
    prompt = _RANK_PROMPT.format(max_score=config.RANK_MAX_SCORE,
                                 title=niche.title,
                                 guidance=niche.ranking_guidance,
                                 candidates="\n".join(lines))
    result = llm.json_call("rank", prompt, _RANK_SCHEMA, run=run, label=label)
    return {s["index"]: s for s in result["scores"]}


def _rank(survivors: list[dict], run, niche) -> list[dict]:
    """Score every candidate, in batches small enough to come back whole.

    ONE CALL CANNOT SCORE THE WHOLE POOL. Asked for 40 the ranker returned
    exactly 32 — not truncation, a cap on how many elements a nested array
    comes back with. Batching is the same fix the writer needed: smaller
    requests, and every candidate still gets a real score rather than a
    guessed one.
    """
    size = config.RANK_BATCH_SIZE
    for start in range(0, len(survivors), size):
        batch = survivors[start:start + size]
        label = ("rank" if len(survivors) <= size
                 else f"rank-{start // size + 1}")
        by_index = _score_batch(batch, run, niche, label=label)
        missing = [i for i in range(len(batch)) if i not in by_index]
        if missing:
            # Named against the WHOLE pool, so the message points at the
            # candidate a human would go looking for.
            raise RuntimeError(
                f"ranker omitted candidate indices "
                f"{[start + i for i in missing]}; refusing to guess their scores")
        for i, cand in enumerate(batch):
            cand["model_score"] = min(max(float(by_index[i]["score"]), 0.0),
                                      float(config.RANK_MAX_SCORE))
            cand["model_reason"] = by_index[i]["reason"]
        if len(survivors) > size:
            log.info("ranked %d-%d of %d", start + 1,
                     min(start + size, len(survivors)), len(survivors))
    return sorted(survivors,
                  key=lambda c: (c["model_score"], c["signal_score"]),
                  reverse=True)


def select(ranked: list[dict]) -> list[dict]:
    """The running order's worth of stories, best first.

    A CEILING, never a target. A quiet morning is a shorter briefing, and
    padding it with the eighth-best story of the day is how a daily show
    becomes unlistenable. The floor applies first — anything below
    MIN_STORY_SCORE is not worth a listener's time whatever the count — and
    the ceiling only trims what survives it.
    """
    good = [c for c in ranked if c["model_score"] >= config.MIN_STORY_SCORE]
    return good[:config.MAX_STORIES_PER_SEGMENT]


def run(run) -> None:
    now = _dt.datetime.now(_dt.timezone.utc)
    candidates = run.read("candidates")["candidates"]
    fresh = _gate_age(candidates, now)
    survivors = _gate_covered(fresh)
    # Shortlist BEFORE ranking, highest signal first. The model scores a
    # bounded list; the ones dropped here are those a human editor would not
    # have reached either.
    shortlist = sorted(survivors, key=lambda c: c["signal_score"],
                       reverse=True)[:config.RANK_MAX_CANDIDATES]
    if len(survivors) > len(shortlist):
        log.info("ranking the top %d of %d fresh candidates by signal",
                 len(shortlist), len(survivors))
    ranked = _rank(shortlist, run, niches.for_run(run))
    chosen = select(ranked)

    if len(chosen) < config.MIN_STORIES_PER_SEGMENT:
        raise outcomes.ThinNewsDay(
            f"only {len(chosen)} story/stories scored at least "
            f"{config.MIN_STORY_SCORE}; a briefing needs "
            f"{config.MIN_STORIES_PER_SEGMENT}. A thin news day is a real "
            "outcome — no episode beats a padded one.")

    for i, story in enumerate(chosen, 1):
        log.info("picked %d/%d (model %.1f, signal %.2f): %s",
                 i, len(chosen), story["model_score"], story["signal_score"],
                 story["title"])
    run.write("stories", {
        "picked_at": now.isoformat(timespec="seconds"),
        "stories": chosen,
        "ranking": ranked,
    })


def _print_table(picked: dict, top_n: int) -> None:
    print(f"{'':2} {'age(h)':>7} {'signal':>7} {'model':>6}  title")
    for i, cand in enumerate(picked["ranking"][:top_n]):
        marker = "*" if i == 0 else " "
        update = " [update]" if cand.get("is_update") else ""
        print(f"{marker:2} {cand['age_hours']:>7.1f} {cand['signal_score']:>7.2f} "
              f"{cand['model_score']:>6.1f}  {cand['title'][:70]}{update}")
    # THE RUNNING ORDER, not "the pick". `story` was never rebound when this
    # stage began writing `stories`, so the last line of the table raised
    # NameError every time — after the ranking calls had already been spent.
    for i, story in enumerate(picked["stories"], 1):
        print(f"\npicked {i}/{len(picked['stories'])}: {story['title']}"
              f"\n  {story['url']}\n  model said: {story['model_reason']}")


if __name__ == "__main__":
    import argparse

    from storage import runs

    parser = argparse.ArgumentParser(description="run the pick stage standalone")
    parser.add_argument("--run-id", help="run to pick within (default: latest)")
    parser.add_argument("--top-n", type=int, default=10, metavar="N",
                        help="show the top N candidates side by side")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")

    runs.load_env()
    current = runs.Run.resume(args.run_id) if args.run_id else runs.Run.latest()
    print(f"run {current.run_id}")
    # `stories`, the artifact this stage actually writes. Guarding on the old
    # name meant an already-picked run always re-entered run(), spent both
    # ranking calls against a tier capped per DAY, and then died on
    # ArtifactExistsError because artifacts are immutable.
    if not current.exists("stories"):
        run(current)
    _print_table(current.read("stories"), args.top_n)
