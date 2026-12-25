"""One night: headlines in, a verified briefing out.

    python -m hyperfeed.nightly [YYYY-MM-DD]

gather -> sift, rank -> for each event worth telling: report, extract, write,
verify -> publish. Each step's result is an artifact written once, so a night
started again repeats nothing it has finished. A story that fails is dropped
with its reason and the next takes its place; a model server that stops
answering stops the night, and the page says there is no briefing.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Sequence

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hyperfeed.app.settings")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from django.utils import timezone as local  # noqa: E402

from hyperfeed import config  # noqa: E402
from hyperfeed.app.models import Artifact, Briefing, Feedback, Interest, Item, Picture, Run, Story  # noqa: E402
from hyperfeed.fetch.client import fetch  # noqa: E402
from hyperfeed.fetch.feeds import when  # noqa: E402
from hyperfeed.fetch.picture import NoPicture, picture  # noqa: E402
from hyperfeed.providers import gateway  # noqa: E402
from hyperfeed.records import Variant, check_spans, fact_from, to_dict  # noqa: E402
from hyperfeed.sources import FEEDS, Feed  # noqa: E402
from hyperfeed.stages import rank as ranking  # noqa: E402
from hyperfeed.stages.extract import extract  # noqa: E402
from hyperfeed.stages.gather import gather  # noqa: E402
from hyperfeed.stages.report import Unreadable, report  # noqa: E402
from hyperfeed.stages.verify import verify_variant  # noqa: E402
from hyperfeed.stages.write import write_variant  # noqa: E402

CODE_BUGS = (TypeError, AttributeError, KeyError, NameError)


class Drop(Exception):
    """This event is not told today, and why. An outcome, not a fault."""

    def __init__(self, reason: str, **record):
        super().__init__(reason)
        self.record = record


@dataclass
class Night:
    run: Run
    feeds: Sequence[Feed] = FEEDS
    fetcher: Callable = fetch
    call: Callable = gateway.json_call
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def step(self, stage: str, key: str, work: Callable[[], dict]) -> dict:
        done = Artifact.objects.filter(run=self.run, stage=stage, key=key).first()
        if done:
            return done.data
        started = time.monotonic()
        data = json.loads(json.dumps(work()))    # what a later start would read back
        seconds = round(time.monotonic() - started, 1)
        Artifact.objects.create(run=self.run, stage=stage, key=key, data=data, seconds=seconds)
        print(f"{stage} {key[:90]} {seconds}s" + (f" DROPPED {data['drop']}" if data.get("drop") else ""),
              flush=True)
        return data


def told_lately(today: date) -> list[dict]:
    """The stories of the last days, each by its latest headline."""
    recent = Item.objects.filter(briefing__date__gte=today - timedelta(days=config.MEMORY_DAYS),
                                 briefing__date__lt=today).order_by("briefing__date", "order")
    return [{"id": k, "headline": h} for k, h in dict(recent.values_list("story_id", "headline")).items()]


def choose(night: Night, interests: Sequence[Interest]) -> list[dict]:
    """[{"interest", "why", "told", "items", "worth", "reason"}]: every event worth telling,
    the interests taking turns, each one's best first."""
    seen = [u for url, others in Item.objects.values_list("url", "others") for u in (url, *(o["url"] for o in others))]
    items = night.step("gather", "", lambda: gather(night.feeds, now=night.now, seen=seen,
                                                    fetcher=night.fetcher))["items"]
    by_n = {i["n"]: i for i in items}
    # The newest first among equals: an older one had its chance last night.
    age = {str(n): when(i["published"]).timestamp() for n, i in by_n.items()}
    short: dict[int, set[int]] = {}
    passed: set[int] = set()
    for it in interests:
        scores = night.step("sift", str(it.id), lambda: ranking.sift(it.text, items, call=night.call))
        on_topic = sorted((n for n, s in scores.items() if s >= config.ON_TOPIC), key=lambda n: (-scores[n], -age[n]))
        short[it.id] = {int(n) for n in on_topic[:config.MAX_SHORTLIST]}
        passed |= {int(n) for n in on_topic}
    listed = sorted(set().union(*short.values()))
    stories = night.step("group", "", lambda: {"stories": ranking.group(
        [by_n[n] for n in listed], told_lately(night.run.date), call=night.call),
        "cut": [by_n[n] for n in sorted(passed - set(listed))]})["stories"]

    queues = []
    for it in interests:
        mine = [s for s in stories if short[it.id] & set(s["items"])]
        taste = {kind: list(Feedback.objects.filter(kind=kind, item__interest=it).order_by("-id")
                            .values_list("item__headline", flat=True)[:10]) for kind in ("more", "less")}

        def rows() -> dict:
            ranked = ranking.rank(it.text, [[by_n[n] for n in s["items"]] for s in mine],
                                  liked=taste["more"], disliked=taste["less"], call=night.call)
            return {"interest": it.text, "rows": [
                {"worth": r["worth"], "reason": r["reason"], "told": mine[r["story"]]["told"],
                 "items": [by_n[n] for n in mine[r["story"]]["items"]]} for r in ranked]}
        queues.append([{"interest": it.id, "why": it.text, **r}
                       for r in night.step("rank", str(it.id), rows)["rows"]
                       if r["worth"] >= config.WORTH_TELLING])
    picks, taken = [], set()
    while any(queues):
        for q in queues:
            while q:
                pick = q.pop(0)
                if pick["items"][0]["n"] not in taken:
                    taken.add(pick["items"][0]["n"])
                    picks.append(pick)
                    break
    return picks


def tell(night: Night, pick: dict, tonight: Sequence[dict] = ()) -> dict:
    """The story as it will be shown, or why there is none. `tonight`: what
    this briefing already tells of the same story."""
    before = Item.objects.filter(story_id=pick["told"] or 0).values_list("facts", flat=True)
    prior = [fact_from(f) for facts in [*before, *(i["facts"] for i in tonight)] for f in facts]
    try:
        try:
            source, item = report(pick["items"], fetcher=night.fetcher)
        except Unreadable as exc:
            raise Drop(f"unreadable: {exc}") from exc
        facts = {f.id: f for f in extract(source, call=night.call, prior_facts=prior)}
        offered = [f for f in facts.values() if f.ok]
        if prior:
            what = ranking.since(offered, prior, call=night.call)
            offered = [f for f in offered if what[f.id] != "told"]
            if "development" not in what.values() or len(offered) < config.MIN_FACT_SENTENCES:
                raise Drop("nothing new since it was told", since={facts[k].text: v for k, v in what.items()})
        variant = write_variant(item["url"], "update" if prior else "full", offered, title=source.title,
                                call=night.call, source=source)
        variant = verify_variant(variant, facts, check_spans(source), call=night.call, title=source.title,
                                 published=source.published, article_text=source.text)
        made = {"variant": to_dict(variant), "source": to_dict(source)}
        if variant.dropped:
            why = variant.detail
            if variant.dropped == "unverifiable":       # the verifier's detail is its whole record
                why = json.loads(why)["drop_reason"]
            raise Drop(f"{variant.dropped}: {why}", **made)
        if not variant.headline:
            raise Drop("no headline could be verified", **made)
    except Drop as exc:
        return {"drop": str(exc), "title": pick["items"][0]["title"], **exc.record}
    except (gateway.Truncated, gateway.BadJSON, gateway.SchemaViolation, gateway.RequestRejected) as exc:
        return {"drop": f"{type(exc).__name__}: {str(exc)[:300]}", "title": pick["items"][0]["title"]}
    return {"item": shown(variant, facts, source, item, pick), **made}


def shown(variant: Variant, facts: dict, source, item: dict, pick: dict) -> dict:
    spans = {s.id: s.text for s in source.spans}

    def lines(sentences) -> list[dict]:
        return [{"text": s.text, "cites": sorted({n for f in s.fact_ids for n in facts[f].span_ids if n in spans})}
                for s in sentences if not s.deleted]
    bullets, spoken = lines(variant.bullets), lines(variant.sentences)
    used = {f for s in [*variant.bullets, *variant.sentences] if not s.deleted for f in s.fact_ids}
    return {"kind": variant.kind, "why": pick["why"], "headline": variant.headline, "bullets": bullets,
            "lines": spoken, "cited": {n: spans[n] for x in bullets + spoken for n in x["cites"]},
            "facts": [to_dict(facts[f]) for f in sorted(used)],
            "url": item["url"], "outlet": source.outlet, "title": source.title,
            "article_published": item["published"],
            "others": [{k: i[k] for k in ("outlet", "url", "title")} for i in pick["items"] if i is not item]}


@transaction.atomic
def publish(run: Run, told: list[tuple[dict, dict]]) -> Briefing:
    briefing = Briefing.objects.create(date=run.date, run=run)
    for order, (pick, item) in enumerate(told, 1):
        story_id = pick["told"] or Story.objects.create().id
        Item.objects.create(briefing=briefing, story_id=story_id, interest_id=pick["interest"],
                            order=order, **item)
    run.status, run.error, run.finished = "done", "", local.now()
    run.save()
    return briefing


def illustrate(briefing: Briefing, fetcher: Callable = fetch) -> None:
    """The articles' pictures, once the briefing is out: no story waits for one."""
    offered = {a.data["item"]["url"]: a.data["source"].get("image", "")
               for a in briefing.run.artifacts.filter(stage="story") if "item" in a.data}
    for item in briefing.items.filter(picture=None):
        url = offered.get(item.url)
        if not url or Picture.objects.filter(url=url).count():     # one shown before says nothing about this story
            continue
        try:
            Picture.objects.create(item=item, url=url, **picture(url, fetcher=fetcher))
        except NoPicture as exc:
            print(f"no picture for {item.url}: {exc}", flush=True)
    Picture.objects.filter(item__briefing__date__lte=briefing.date - timedelta(days=config.PICTURE_DAYS)).delete()


def make(day: date, **parts) -> Briefing:
    """The briefing of `day`: made now, unless it has been."""
    done = Briefing.objects.filter(date=day).first()
    if done:
        illustrate(done, parts.get("fetcher", fetch))
        return done
    run, _ = Run.objects.get_or_create(date=day)
    run.status, run.error = "running", ""
    run.save()
    night = Night(run, **parts)
    try:
        interests = list(Interest.objects.filter(active=True))
        if not interests:
            raise Drop("no interests are set")
        # As they were when the night began: a change counts from the next one.
        interests = [Interest(**r) for r in night.step("interests", "", lambda: {"rows": [
            {"id": i.id, "text": i.text} for i in interests]})["rows"]]
        told: list[tuple[dict, dict]] = []
        failed = 0      # stories in a row the model server did not answer for
        unanswered: list[tuple[dict, Exception]] = []
        for pick in choose(night, interests)[:config.MAX_TRIED]:
            if len(told) == config.MAX_STORIES:
                break
            tonight = [i for p, i in told if p["told"] and p["told"] == pick["told"]]
            try:
                data = night.step("story", pick["items"][0]["url"], lambda: tell(night, pick, tonight))
            except gateway.GatewayError as exc:
                failed += 1
                print(f"story {pick['items'][0]['url']} not answered: {exc}", flush=True)
                unanswered.append((pick, exc))
                if failed == 2:
                    raise
                continue
            failed = 0
            if "item" in data:
                told.append((pick, data["item"]))
        if unanswered and not told:     # an outage is not a quiet day
            raise unanswered[-1][1]
        for pick, exc in unanswered:    # final only now: a night started again tries them again
            night.step("story", pick["items"][0]["url"], lambda: {
                "drop": f"not answered: {exc}", "title": pick["items"][0]["title"]})
        briefing = publish(run, told)
    except BaseException as exc:
        run.status, run.error, run.finished = "failed", f"{type(exc).__name__}: {str(exc)[:500]}", local.now()
        run.save()
        raise
    illustrate(briefing, night.fetcher)
    return briefing


if __name__ == "__main__":
    b = make(date.fromisoformat(sys.argv[1]) if sys.argv[1:] else local.localdate())
    print(f"{b.date}: {b.items.count()} stories")
    for i in b.items.all():
        print(f"  {i.headline} ({i.outlet})")
