"""The morning briefing, as a Prefect flow.

PREFECT LIVES AT THE EDGE. Every task here is a thin wrapper over a stage that
knows nothing about Prefect, and the flow's only jobs are ordering, retries,
concurrency and reporting. Nothing in `stages/` or `checks/` imports this
module, so the pipeline still runs, tests and debugs without a Prefect server
— an orchestrator leaking into the domain would be the same mistake as the
previous build's 10,775 lines.

WHAT PREFECT IS FOR HERE, given the pipeline already had retries:
  - a schedule that survives this machine being asleep at 6am
  - retries chosen per FAILURE KIND rather than one global number: a 429 on a
    free endpoint is a spent quota no backoff clears, while a slow origin is
    worth one more try
  - fanning the per-story reports out concurrently, which is the only real
    parallelism in the run and most of its wall-clock
  - a UI that answers "did this morning's episode ship, and if not where did
    it stop" without reading a log

RUN ARTIFACTS REMAIN THE RECORD. Prefect stores task state, not data. The run
directory is still the whole of the run, so a Prefect outage costs monitoring
and never costs an episode.
"""

import contextlib
import logging
import os
import sys
import time
from pathlib import Path

# Run as a script (`python flows/daily.py`), Python puts flows/ on the path
# and not the project root, so `import config` fails. Every other module here
# runs standalone; this one should too.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Prefect routes ITS OWN loggers to the run log and drops everyone else's, so
# every `log.info` under providers/, stages/ and checks/ vanished the moment
# the pipeline ran inside a flow — including the line each model call prints
# before it blocks, which is the one thing worth having when a run hangs.
# Set BEFORE importing prefect: it is read when logging is configured.
# setdefault, so a real environment variable still wins.
os.environ.setdefault(
    "PREFECT_LOGGING_EXTRA_LOGGERS",
    "providers,providers.llm,providers.tts,stages,checks,storage,publish")
# verify and the report fan-out do their work in a ThreadPoolExecutor, and the
# flow-run context does not cross into a worker thread. Prefect's API handler
# then warns — with a traceback line — for EVERY log line those threads emit,
# which buried the model-call lines it was carrying. The console handler still
# prints them; only the send-to-API attempt is dropped.
os.environ.setdefault("PREFECT_LOGGING_TO_API_WHEN_MISSING_FLOW", "ignore")

from prefect import flow, task  # noqa: E402
from prefect.artifacts import (create_link_artifact,  # noqa: E402
                               create_markdown_artifact,
                               create_table_artifact)
from prefect.futures import wait
from prefect.states import Failed
from prefect.task_runners import ThreadPoolTaskRunner

import config  # noqa: E402
import niches  # noqa: E402
import outcomes  # noqa: E402
from publish import serve  # noqa: E402
from publish import upload  # noqa: E402
from storage import runs  # noqa: E402
from stages import find as find_stage  # noqa: E402
from stages import narrate as narrate_stage
from stages import pick as pick_stage
from stages import report as report_stage
from stages import segment as segment_stage

# Fetching fails for reasons that pass: a slow origin, a transient 5xx.
# Extraction failing twice is a paywall or a layout this parser cannot read,
# and a third attempt spends time to learn nothing.
FETCH_RETRIES = 2
FETCH_RETRY_DELAY_SECONDS = 20

# A model call has its own backoff inside llm.py, tuned per failure kind (429,
# empty body, degenerate body, upstream 400). Retrying the whole task on top
# would multiply the wait, so these get ONE retry — enough to survive a
# task-level fluke, not enough to re-litigate what llm.py already settled.
MODEL_RETRIES = 1
MODEL_RETRY_DELAY_SECONDS = 30


def _adopt_run_id(niche_slug: str, run_id: str) -> None:
    """Rename the Prefect flow run after the HyperFeed run it is driving.

    TWO IDENTIFIERS FOR ONE MORNING, otherwise. Prefect names its runs
    'screeching-caribou'; the pipeline names its own 'run7', and THAT is the
    one indexing every artifact and standing as the podcast feed's guid. With
    both in play, going from a failure in the UI to the transcript that caused
    it meant reading the logs for the mapping.

    Done here rather than through `flow_run_name=`, which Prefect evaluates
    from the flow's PARAMETERS before the body runs — at which point the run
    id does not exist yet, because the pipeline allocates it.

    Best-effort by construction: the name is a convenience and the episode is
    the product, so a Prefect server that is down or unreachable must never
    cost a morning its briefing.
    """
    try:
        from prefect.client.orchestration import get_client
        from prefect.runtime import flow_run as runtime_flow_run

        flow_run_id = runtime_flow_run.id
        if not flow_run_id:
            return  # running outside a flow context, e.g. a direct call
        with get_client(sync_client=True) as client:
            client.update_flow_run(flow_run_id, name=f"{niche_slug}-{run_id}")
    except Exception as e:
        print(f"could not rename the flow run (harmless): {type(e).__name__}: {e}")


# The domain's own loggers. Prefect attaches a handler to each (see
# PREFECT_LOGGING_EXTRA_LOGGERS above) but leaves them at NOTSET, so they
# inherit the root level — which Prefect sets to WARNING. Every INFO line the
# pipeline emits was therefore filtered before it reached the handler that was
# waiting for it: the handler existed, the level threw the record away first.
_DOMAIN_LOGGERS = ("providers", "stages", "checks", "storage", "publish")


def _configure_domain_logging() -> None:
    """Let the domain's INFO lines through, inside a flow run or outside one.

    Called at flow start rather than import: Prefect configures logging when a
    run begins, and anything set earlier is overwritten.
    """
    for name in _DOMAIN_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)


@contextlib.contextmanager
def _stage(name: str, run_id: str):
    """Announce a stage before it runs and time it.

    Prefect logs that a task STARTED and that it finished, but the interesting
    question during a slow run is which stage is currently blocking and for
    how long — the model transcripts answer it afterwards, and only if the
    call returned. A line on the way in means `tail -f` always shows the last
    thing that began.
    """
    print(f"▶ {name} ({run_id})")
    started = time.perf_counter()
    try:
        yield
    except Exception as e:
        print(f"✗ {name} failed after {time.perf_counter() - started:.1f}s: "
              f"{type(e).__name__}")
        raise
    else:
        print(f"✔ {name} in {time.perf_counter() - started:.1f}s")


def _not_a_refusal(task, task_run, state) -> bool:
    """Retry a FAULT, never a refusal.

    `find` and `pick` raise EpisodeRefused for deliberate outcomes — no
    candidates, nothing fresh, a thin news day — and those verdicts are
    computed from the same feeds and the same ledger, so a second attempt
    reaches the identical answer thirty seconds later. Retrying them re-ran
    the whole ranker against a tier capped at 50 requests A DAY, and re-fetched
    every feed plus the HN fan-out three times over.
    """
    try:
        state.result(raise_on_failure=True)
    except outcomes.EpisodeRefused:
        return False
    except Exception:
        return True
    return True


@task(name="find", retries=FETCH_RETRIES,
      retry_delay_seconds=FETCH_RETRY_DELAY_SECONDS,
      retry_condition_fn=_not_a_refusal)
def find_task(run_id: str) -> int:
    """The niche comes from the run's own `niche` artifact, not a parameter —
    every stage reads it the same way, including under `run.py --stage`."""
    run = runs.Run.resume(run_id)
    with _stage("find", run_id):
        find_stage.run(run)
    return len(run.read("candidates")["candidates"])


@task(name="pick", retries=MODEL_RETRIES,
      retry_delay_seconds=MODEL_RETRY_DELAY_SECONDS,
      retry_condition_fn=_not_a_refusal)
def pick_task(run_id: str) -> list[dict]:
    run = runs.Run.resume(run_id)
    with _stage("pick", run_id):
        pick_stage.run(run)
    return run.read("stories")["stories"]


@task(name="report-story", retries=FETCH_RETRIES,
      retry_delay_seconds=FETCH_RETRY_DELAY_SECONDS)
def report_story_task(run_id: str, story: dict, index: int) -> dict:
    """ONE story. Fanned out — stories are independent by construction, each
    report coming from one article and later verified against that article."""
    run = runs.Run.resume(run_id)
    # Named by INDEX and headline: these run concurrently, so "report started"
    # three times over tells you nothing about which one is wedged.
    with _stage(f"report {index} — {story.get('title', '?')[:44]}", run_id):
        return report_stage.report_one(story, run, label=f"report-{index}")


# NO PREFECT RETRY. The stage already retries MAX_SEGMENT_ATTEMPTS times, and
# each of those retries is INFORMED: it shows the writer its own draft and
# names the one defect, keeping everything that passed. A task-level retry on
# top throws all of that away and starts from nothing — the "start over is the
# wrong retry" mistake, reintroduced one layer up — and it multiplies rather
# than adds: 5 attempts x 2 tries was ten generations and eighteen minutes on
# the first live run.
@task(name="segment", retries=0)
def segment_task(run_id: str) -> dict:
    run = runs.Run.resume(run_id)
    with _stage("segment", run_id):
        segment_stage.run(run)
    return run.read("segment")


@task(name="narrate", retries=MODEL_RETRIES,
      retry_delay_seconds=MODEL_RETRY_DELAY_SECONDS)
def narrate_task(run_id: str) -> dict:
    run = runs.Run.resume(run_id)
    with _stage("narrate", run_id):
        narrate_stage.run(run)
    return run.read("narration")


# UPLOADS FAIL FOR REASONS THAT PASS — a flaky connection, a bucket briefly
# unreachable. They also fail for reasons that do not, and `mc` being absent is
# one; upload.py refuses rather than skipping there, and one more attempt at a
# missing binary costs 30 seconds to learn the same thing.
PUBLISH_RETRIES = 2
PUBLISH_RETRY_DELAY_SECONDS = 15


@task(name="publish", retries=PUBLISH_RETRIES,
      retry_delay_seconds=PUBLISH_RETRY_DELAY_SECONDS)
def publish_task(run_id: str, niche_slug: str) -> dict:
    """Put the episode where the feed says it is, then rebuild the feed.

    IN THIS ORDER, ALWAYS. The feed is written after the audio lands, because
    a feed naming a file that has not arrived is the same lie in a smaller
    window — and publish/feed.py only lists runs whose bytes are already up.
    """
    run = runs.Run.resume(run_id)
    with _stage("publish", run_id):
        marker = upload.publish_run(run)
        upload.publish_feed(niche_slug)
    return marker


def _human_bytes(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f} MB"
    if count >= 1_000:
        return f"{count / 1_000:.1f} kB"
    return f"{count} B"


def _publish_provenance(run, niche_title: str,
                        niche_slug: str) -> None:
    """Attach this run's files and model calls to the Prefect flow run.

    The flow run and the HyperFeed run are two identifiers for one thing, and
    until now the only way to get from a Prefect run to the audio it produced
    was to read a log and go looking in the filesystem. Two artifacts close
    that: what the run left on disk, and which model produced it.

    Published from a `finally`, because a FAILED run is exactly when the
    transcript is worth having — the runs that died at segment are the ones
    whose calls someone will want to read.

    This NEVER raises. It is a record of the work, not the work; masking a
    real pipeline error with a formatting bug would be a poor trade.
    """
    try:
        calls = run.llm_calls()
        files = run.files()
        spent = sum(c["cost_usd"] or 0.0 for c in calls)
        rows = [{"#": c["file"].split("-", 1)[0], "purpose": c["purpose"] or "?",
                 "model": c["model"] or "?",
                 "effort": c["reasoning_effort"] or "-",
                 "finish": c["finish_reason"] or "-",
                 "in": c["input_tokens"], "out": c["output_tokens"],
                 "cost $": f"{c['cost_usd']:.4f}" if c["cost_usd"] is not None
                           else "-"}
                for c in calls]
        if rows:
            create_table_artifact(
                key="model-calls", table=rows,
                description=(f"{run.run_id}: {len(rows)} model call(s), "
                             f"${spent:.4f}"))

        audio = serve.AUDIO_FILENAME
        audio_url = None
        if run.file_size(audio) is not None:
            audio_url = serve.audio_url(niche_slug, run.run_id)
            # A LINK artifact, not a path: the Prefect UI is http, and a
            # browser will not navigate from an http page to file://, so a
            # filesystem path renders as a link that does nothing when
            # clicked. This URL is the one publish/feed.py already promises
            # podcast clients, served by `python -m publish.serve`.
            create_link_artifact(
                key="episode-audio", link=audio_url,
                link_text=f"\u25b6 {niche_title} — {run.run_id}",
                description=(f"{run.run_id}: "
                             f"{_human_bytes(run.file_size(audio))} of audio "
                             f"(needs `python -m publish.serve`)"))

        lines = [f"## {niche_title} — `{run.run_id}`", ""]
        if audio_url:
            lines += [f"**Listen:** [{audio_url}]({audio_url})",
                      "_served by `python -m publish.serve`_", ""]
        lines += [
                 f"Run directory: `{runs.run_dir_path(run.run_id)}`", "",
                 "| file | size |", "| --- | --- |"]
        lines += [f"| `{f['name']}` | {_human_bytes(f['bytes'])} |"
                  for f in files] or ["| _nothing written_ | |"]
        lines += ["", f"{len(calls)} model transcript(s) under `llm/`, "
                      f"${spent:.4f} spent on models."]
        create_markdown_artifact(
            key="run-outputs", markdown="\n".join(lines),
            description=f"{run.run_id}: {len(files)} file(s) produced")
    except Exception as e:  # noqa: BLE001 - a record must not break the run
        print(f"could not publish run provenance: {e}")


@flow(name="morning-briefing",
      task_runner=ThreadPoolTaskRunner(max_workers=config.REPORT_CONCURRENCY),
      log_prints=True)
def morning_briefing(niche_slug: str = niches.DEFAULT_NICHE,
                     narrate: bool = True) -> dict:
    """One niche, one morning, one episode.

    `narrate` exists because narration is the only step that spends real
    money — everything upstream runs on free endpoints — so a dry run that
    stops at the finished script is the normal way to work on the writing.
    """
    _configure_domain_logging()
    niche = niches.get(niche_slug)
    runs.load_env()
    run = runs.Run.new()
    # The FIRST fact about the run: find scopes to this niche's feeds, pick
    # ranks by its guidance, and feed.py files the episode under its show.
    run.write("niche", {"slug": niche.slug, "title": niche.title})
    # So the UI entry and the run directory carry the same name.
    _adopt_run_id(niche.slug, run.run_id)
    print(f"{niche.title}: run {run.run_id}")

    try:
        return _briefing(run, niche, narrate)
    except outcomes.EpisodeRefused as e:
        # A REFUSAL, not a fault. The pipeline worked and declined to publish:
        # a thin news day, nothing new since yesterday, a claim the articles
        # do not support. Still terminal and still red — CLAUDE.md is explicit
        # that a run with no audio must look like an error — but named, so a
        # recurring outcome is not mistaken for a bug at a glance.
        #
        # Prefect renders `name` as the state, so the dashboard reads
        # "ThinNewsDay" rather than a second identical "Failed".
        state_name = "".join(word.capitalize() for word in e.reason.split())
        print(f"refused: {e.reason} — {e}")
        return Failed(name=state_name,
                      message=f"no episode ({e.reason}): {e}")
    finally:
        # A failed run is when the transcript matters most.
        _publish_provenance(run, niche.title, niche.slug)


def _briefing(run, niche, narrate: bool) -> dict:
    """The pipeline itself. Split out so the flow can publish provenance in a
    `finally` without indenting every step under a try."""
    candidates = find_task(run.run_id)
    print(f"{candidates} candidates")

    stories = pick_task(run.run_id)
    print(f"{len(stories)} stories picked")

    # The only real parallelism in the run: each story is an independent fetch
    # plus one model call.
    futures = [report_story_task.submit(run.run_id, story, i)
               for i, story in enumerate(stories, 1)]
    wait(futures)

    # The flow owns the FAN-OUT; report.collect owns what a dropped story
    # means, the minimum, and the artifact shape. Duplicating that policy here
    # is how the two paths had already started to diverge.
    results = []
    for future in futures:
        try:
            results.append(future.result())
        except (TypeError, AttributeError, KeyError, NameError):
            # A BUG reaches the operator; a fetch that failed becomes a
            # dropped story. Collecting all four here let a renamed key
            # arrive at `collect` as nine dropped stories and surface as a
            # thin news day — the same inversion stages/report.py applies.
            raise
        except Exception as e:
            results.append(e)
    artifact = report_stage.collect(stories, results, run)
    print(f"{len(artifact['reports'])} reports written, "
          f"{len(artifact['dropped'])} dropped")

    segment = segment_task(run.run_id)
    print(f"segment: {segment['story_count']} stories, "
          f"{segment['word_count']} words, "
          f"~{segment['estimated_seconds'] / 60:.1f} min")

    result = {
        "run_id": run.run_id,
        "niche": niche.slug,
        "title": segment["title"],
        "story_count": segment["story_count"],
        "word_count": segment["word_count"],
        "narrated": False,
    }
    if not narrate:
        print("narration skipped (narrate=False)")
        return result

    narration = narrate_task(run.run_id)
    result["narrated"] = True
    result["duration_seconds"] = narration["duration_seconds"]
    result["audio_path"] = narration.get("run_audio_path",
                                         narration["audio_path"])
    print(f"audio: {result['audio_path']} "
          f"({narration['duration_seconds'] / 60:.1f} min)")

    # THE LAST STEP IS THE ONLY ONE A LISTENER SEES. Nothing called
    # publish_run outside its own tests, and publish/feed.py lists no run
    # without the `published` marker that only publish_run writes — so
    # /{niche}.xml served a well-formed channel with ZERO items, permanently,
    # while every finished episode sat on a laptop. A pipeline that stops at
    # the audio file has not published anything.
    marker = publish_task(run.run_id, niche.slug)
    result["published"] = True
    result["episode_url"] = marker["url"]
    print(f"published: {marker['url']}")
    return result


@flow(name="every-niche")
def every_niche(narrate: bool = True) -> list[dict]:
    """Every registered niche, each its own episode.

    Sequential on purpose: the niches share one free-tier request budget, and
    running them at once turns a daily cap into a burst that spends it.
    """
    results = []
    for slug in niches.slugs():
        try:
            results.append(morning_briefing(slug, narrate=narrate))
        except Exception as e:
            # One niche failing is not the others failing.
            print(f"{slug} failed: {type(e).__name__}: {e}")
            results.append({"niche": slug, "error": f"{type(e).__name__}: {e}"})
    return results


# The deployment `python -m flows.daily --serve` registers. A deployment is
# the ONLY way to start a run through Prefect's REST API — `create_flow_run`
# takes a deployment id, and without one the API can read history and start
# nothing. Naming it here rather than at the call site means the phone tool
# and this module agree on the name without either importing the other.
DEPLOYMENT_NAME = "dev"


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="run the morning briefing flow")
    parser.add_argument("--niche", default=niches.DEFAULT_NICHE,
                        choices=niches.slugs())
    parser.add_argument("--all-niches", action="store_true")
    parser.add_argument("--no-narrate", action="store_true",
                        help="stop at the finished script; spend no credits")
    parser.add_argument("--serve", action="store_true",
                        help="register the deployment and wait for triggers "
                             "(blocks; needed to start a run from the API)")
    args = parser.parse_args()

    if args.serve:
        # BLOCKS, like `prefect server start` does. `.serve()` registers the
        # deployment and then polls for runs somebody else scheduled, which
        # is what makes the REST trigger work: the API only records the
        # INTENT to run, and this process is what actually executes it. With
        # nothing serving, a triggered run sits in SCHEDULED for ever and
        # looks like a hang rather than a missing worker.
        print(f"serving morning-briefing/{DEPLOYMENT_NAME} — ctrl-c to stop")
        morning_briefing.serve(name=DEPLOYMENT_NAME)
    elif args.all_niches:
        print(every_niche(narrate=not args.no_narrate))
    else:
        print(morning_briefing(args.niche, narrate=not args.no_narrate))
