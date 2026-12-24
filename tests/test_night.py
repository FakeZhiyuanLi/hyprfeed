"""A whole night through the real stages, the model and the web stubbed, and
the pages it leaves: that a briefing comes OUT, not that each step could."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from hyperfeed.providers import gateway
from hyperfeed.sources import Feed
from tests.test_harness import SPANS_A, SPANS_B, Stubs

FEED = Feed("Example", "https://example.com/rss")
DAY = date(2026, 12, 24)
MORE = " ".join(f"The hall at number {w} was painted grey that week, a neighbour said." for w in
                "one two three four five six seven eight nine ten eleven twelve".split())


class World:
    """One feed of `heads` [(title, lines)], and a model that likes them all."""

    def __init__(self, *heads, told=""):
        self.heads, self.told = heads, told
        self.model, self.asked, self.down = Stubs(), [], False

    def fetch(self, url):
        if url == FEED.url:
            at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            body = "<rss><channel>" + "".join(
                f"<item><title>{t}</title><link>https://example.com/{k}</link><pubDate>{at}</pubDate></item>"
                for k, (t, _) in enumerate(self.heads)) + "</channel></rss>"
        else:
            title, lines = self.heads[int(url.rsplit("/", 1)[1])]
            body = f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1>" + "".join(
                f"<p>{x}</p>" for x in [*lines, MORE]) + "</article></body></html>"
        return SimpleNamespace(status=200, body=body.encode(), final_url=url)

    def call(self, purpose, messages, schema, *, name, **kw):
        self.asked.append(name)
        if name not in ("sift", "group", "rank"):
            if self.down:
                raise gateway.BudgetExhausted(3, gateway.EmptyResponse("nothing"))
            return self.model.call(purpose, messages, schema, name=name, **kw)
        n = schema["properties"]["rows"]["maxItems"]
        return {"rows": [{"n": k, "score": 3, "same_as": k, "told": self.told, "worth": 3, "reason": "why"}
                         for k in range(1, n + 1)]}


@pytest.fixture
def make(db):
    from hyperfeed import nightly
    from hyperfeed.app.models import Interest
    Interest.objects.create(text="robot arms")
    return lambda world, day=DAY: nightly.make(day, feeds=[FEED], fetcher=world.fetch, call=world.call)


@pytest.fixture
def web():
    from django.test import Client
    return Client(headers={"host": "localhost"})


def test_a_night_makes_a_briefing_that_can_be_read_and_checked(make, web):
    from hyperfeed.app.models import Artifact
    world = World(("Harbor ships Tern 3", SPANS_A))
    briefing = make(world)
    [item] = briefing.items.all()
    assert item.kind == "full" and item.why == "robot arms" and briefing.run.status == "done"
    assert all(line["cites"] for line in item.lines) and len(item.facts) == 3
    page = web.get("/d/2026-12-24").content.decode()
    assert item.headline in page and "The arm costs $4,200, the company said." in page and "robot arms" in page
    for path in ("/archive", "/interests", "/runs/2026-12-24", "/"):
        assert web.get(path).status_code == 200, path
    # Made once: a second start asks nothing.
    asked = len(world.asked)
    assert make(world) == briefing and len(world.asked) == asked
    assert Artifact.objects.filter(stage="story").count() == 1


def test_a_told_story_comes_back_only_with_something_new(make, web):
    from hyperfeed.app.models import Item, Story
    make(World(("Harbor ships Tern 3", SPANS_A)))
    same = World(("Seen", []), ("Harbor ships Tern 3, again", SPANS_A), told="AA")
    assert make(same, DAY + timedelta(days=1)).items.count() == 0
    assert "Nothing new on your interests" in web.get("/d/2026-12-25").content.decode()
    assert "nothing new since it was told" in web.get("/runs/2026-12-25").content.decode()
    more = SPANS_B[:4] + ["Harbor Robotics employs 150 people in Leeds."] + SPANS_B[5:]
    from tests import test_harness
    fact = dict(test_harness.FACTS["f_staff"], text="Harbor Robotics employs 150 people in Leeds.",
                figures=[{"value": "150", "unit": "people", "name": "Harbor Robotics"}])
    with pytest.MonkeyPatch.context() as m:
        m.setitem(test_harness.FACTS, "f_staff", fact)
        [item] = make(World(("Seen", []), ("Seen too", []), ("Harbor grows", more), told="AA"),
                      DAY + timedelta(days=2)).items.all()
    assert item.kind == "update" and Story.objects.count() == 1 and Item.objects.count() == 2
    assert not any("$4,200" in line["text"] for line in item.lines)
    assert "Update on a story" in web.get("/d/2026-12-26").content.decode()


def test_a_night_the_model_stops_goes_on_where_it_stopped(make, web):
    from hyperfeed.app.models import Run
    world = World(("One", SPANS_A), ("Two", SPANS_A), ("Three", SPANS_A))
    world.down = True
    with pytest.raises(gateway.BudgetExhausted):
        make(world)
    assert Run.objects.get().status == "failed" and world.asked.count("extract_facts") == 2
    assert "the night stopped early" in web.get("/d/2026-12-24").content.decode()
    world.down, before = False, world.asked.count("sift")
    assert make(world).items.count() == 3 and world.asked.count("sift") == before
    assert Run.objects.get().status == "done"


def test_our_own_bug_is_never_a_dropped_story(make):
    world = World(("One", SPANS_A))
    world.model.fail_write = KeyError("bug")
    with pytest.raises(KeyError):
        make(world)


def test_a_story_nobody_can_write_is_dropped_with_its_reason(make, web):
    world = World(("One", SPANS_A))
    world.model.fail_write = gateway.RequestRejected(400, "no")
    assert make(world).items.count() == 0
    assert "RequestRejected" in web.get("/runs/2026-12-24").content.decode()


def test_the_reader_answers_back(make, web):
    from hyperfeed.app.models import Feedback, Interest
    [item] = make(World(("Harbor ships Tern 3", SPANS_A))).items.all()
    for count in (1, 0):        # given, then taken back
        assert web.post(f"/items/{item.id}/feedback", {"kind": "more"}).status_code == 302
        assert Feedback.objects.count() == count
    assert web.post(f"/items/{item.id}/feedback", {"kind": "nonsense"}).status_code == 404
    web.post("/interests", {"text": "  <b>bridges</b> "})
    new = Interest.objects.last()
    assert new.text == "<b>bridges</b>" and "&lt;b&gt;bridges" in web.get("/interests").content.decode()
    web.post(f"/interests/{new.id}", {"toggle": "1", "text": "x"})
    new.refresh_from_db()
    assert not new.active and new.text == "<b>bridges</b>"
    assert web.get("/d/2026-13-99").status_code == web.get("/d/2020-01-01").status_code == 404


def test_health_says_when_a_morning_has_no_briefing(db, web, monkeypatch):
    from hyperfeed.app import views
    for hour, status in ((5, 200), (7, 503)):
        monkeypatch.setattr(views.timezone, "localtime", lambda h=hour: datetime(2026, 12, 24, h))
        assert web.get("/healthz").status_code == status
