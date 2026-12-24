"""A whole night through the real stages, the model and the web stubbed, and
the pages it leaves: that a briefing comes OUT, not that each step could."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from hyperfeed.providers import gateway
from hyperfeed.sources import Feed
from tests.test_harness import FACTS, SPANS_A, SPANS_B, Stubs

FEED = Feed("Example", "https://example.com/rss")
DAY = date(2026, 12, 24)
MORE = " ".join(f"The hall at number {w} was painted grey that week, a neighbour said." for w in
                "one two three four five six seven eight nine ten eleven twelve".split())


class World:
    """One feed of `heads` [(title, lines)], and a model that likes them all."""

    def __init__(self, *heads, told="", landing=""):
        self.heads, self.told, self.landing = heads, told, landing
        self.model, self.asked, self.down = Stubs(), [], ()

    def fetch(self, url):
        if url == FEED.url:
            now = datetime.now(timezone.utc)        # the first is the newest
            body = "<rss><channel>" + "".join(
                f"<item><title>{t}</title><link>https://example.com/{k}</link><pubDate>{(now - timedelta(hours=k + 1)).isoformat()}</pubDate></item>"
                for k, (t, _) in enumerate(self.heads)) + "</channel></rss>"
        else:
            title, lines = self.heads[int(url.rsplit("/", 1)[1])]
            body = f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1>" + "".join(
                f"<p>{x}</p>" for x in [*lines, MORE]) + "</article></body></html>"
        return SimpleNamespace(status=200, body=body.encode(), final_url=url + self.landing)

    def call(self, purpose, messages, schema, *, name, **kw):
        self.asked.append(name)
        if name == "since":
            told, facts = messages[1]["content"].split("Today's facts:\n")
            rows = [x.split("] ", 1)[1] for x in facts.splitlines()]
            return {"rows": [{"n": k, "adds": "", "what": "told" if f"- {x}\n" in told else "development"}
                             for k, x in enumerate(rows, 1)]}
        if name not in ("sift", "group", "rank"):
            if any(t in messages[1]["content"] for t in self.down):
                raise gateway.BudgetExhausted(3, gateway.EmptyResponse("nothing"))
            return self.model.call(purpose, messages, schema, name=name, **kw)
        n = schema["properties"]["rows"]["maxItems"]
        return {"rows": [{"n": k, "score": 3, "same_as": k, "told": self.told, "worth": 3, "reason": "why"}
                         for k in range(1, n + 1)]}


@contextmanager
def grown():
    """The article a day later: another figure for the staff, and a second factory."""
    line = "Harbor Robotics employs 150 people in Leeds."
    with pytest.MonkeyPatch.context() as m:
        m.setitem(FACTS, "f_staff", dict(FACTS["f_staff"], text=line, figures=[
            {"value": "150", "unit": "people", "name": "Harbor Robotics"}]))
        yield [*SPANS_B[:4], line, *SPANS_B[5:]]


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
    with grown() as more:       # two events of the one story: the second has nothing to add to the first
        [item] = make(World(("Seen", []), ("Seen too", []), ("Harbor grows", more), ("Harbor still grows", more),
                            told="AA"), DAY + timedelta(days=2)).items.all()
    assert web.get("/runs/2026-12-26").content.decode().count("nothing new since it was told") == 2
    assert item.kind == "update" and Story.objects.count() == 1 and Item.objects.count() == 2
    assert not any("$4,200" in line["text"] for line in item.lines)
    assert "Update on a story" in web.get("/d/2026-12-26").content.decode()


def test_a_night_the_model_stops_goes_on_where_it_stopped(make, web):
    from hyperfeed.app.models import Run
    world = World(("One", SPANS_A), ("Two", SPANS_A), ("Three", SPANS_A))
    world.down = ("One", "Two", "Three")
    with pytest.raises(gateway.BudgetExhausted):
        make(world)
    assert Run.objects.get().status == "failed" and world.asked.count("extract_facts") == 2
    assert "the night stopped early" in web.get("/d/2026-12-24").content.decode()
    world.down, before = (), world.asked.count("sift")
    assert make(world).items.count() == 3 and world.asked.count("sift") == before
    assert Run.objects.get().status == "done"


@pytest.mark.parametrize("names, made", [(("One",), None), (("One", "Two"), 1), (("Two", "One"), 1)])
def test_an_outage_is_never_a_quiet_day_or_a_silent_gap(make, web, names, made):
    world = World(*((n, SPANS_A) for n in names))
    world.down = ("One",)
    if made is None:
        with pytest.raises(gateway.BudgetExhausted):
            make(world)
        world.down = ()
        assert make(world).items.count() == 1
    else:
        assert make(world).items.count() == made
        page = web.get("/runs/2026-12-24").content.decode()
        assert "not answered" in page and "One" in page


def test_an_article_told_from_or_listed_beside_it_is_not_read_again(make):
    from hyperfeed.app.models import Artifact, Item
    heads = ("Harbor ships Tern 3", SPANS_A), ("Tern 3 is out", SPANS_A)
    make(World(*heads, landing="/"))        # the site adds a slash of its own
    first = Item.objects.first()
    first.others = [{"outlet": "Example", "url": "https://example.com/1", "title": "x"}]
    first.save()
    Item.objects.exclude(id=first.id).delete()
    make(World(*heads, landing="/"), DAY + timedelta(days=1))
    assert Artifact.objects.get(run__date=DAY + timedelta(days=1), stage="gather").data["skipped"] == {"seen": 2}


def test_the_night_keeps_the_interests_it_began_with(make):
    from hyperfeed.app.models import Interest
    world = World(("One", SPANS_A))
    world.down = ("One",)
    with pytest.raises(gateway.BudgetExhausted):
        make(world)
    Interest.objects.update(text="bridges")
    Interest.objects.create(text="new")
    world.down = ()
    [item] = make(world).items.all()
    assert item.why == "robot arms" and world.asked.count("sift") == 1


def test_a_long_shortlist_keeps_the_newest_and_shows_what_it_cut(make, web, monkeypatch):
    from hyperfeed import config
    monkeypatch.setattr(config, "MAX_SHORTLIST", 1)
    make(World(("One", SPANS_A), ("Two", SPANS_A)))
    page = web.get("/runs/2026-12-24").content.decode()
    assert "past the limit" in page and page.count("Two (Example)") == 1 and "One (Example)" not in page


def test_a_story_with_no_verified_headline_is_dropped_with_its_record(make, web, monkeypatch):
    from hyperfeed import nightly
    from hyperfeed.app.models import Artifact
    real = nightly.verify_variant

    def headless(*a, **kw):
        v = real(*a, **kw)
        v.headline = ""
        return v
    monkeypatch.setattr(nightly, "verify_variant", headless)
    assert make(World(("One", SPANS_A))).items.count() == 0
    assert Artifact.objects.get(stage="story").data["variant"]["sentences"]
    assert "what was tried was dropped" in web.get("/d/2026-12-24").content.decode()


def test_a_refused_story_says_why_in_a_few_words(make, web):
    from hyperfeed.app.models import Artifact
    world = World(("One", SPANS_A))
    world.model.unreadable = lambda line: True
    make(world)
    drop = Artifact.objects.get(stage="story").data
    assert drop["drop"].startswith("unverifiable: ") and "{" not in drop["drop"] and drop["source"]["spans"]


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
    assert web.post(f"/items/{item.id}/feedback", {"kind": "wrong", "line": "never said"}).status_code == 404
    web.post(f"/items/{item.id}/feedback", {"kind": "wrong", "line": item.lines[1]["text"]})
    assert item.lines[1]["text"] in web.get("/runs/2026-12-24").content.decode()
    assert web.get("/d/2026-12-24").content.decode().count('aria-pressed="true"') == 1
    web.post("/interests", {"text": "  <b>bridges</b> "})
    new = Interest.objects.last()
    assert new.text == "<b>bridges</b>" and "&lt;b&gt;bridges" in web.get("/interests").content.decode()
    web.post(f"/interests/{new.id}", {"toggle": "1", "text": "x"})
    new.refresh_from_db()
    assert not new.active and new.text == "<b>bridges</b>"
    assert web.get("/d/2026-13-99").status_code == web.get("/d/2020-01-01").status_code == 404


def test_a_bullet_can_be_checked_too(make, web):
    [item] = make(World(("Harbor ships Tern 3", SPANS_A))).items.all()
    item.bullets = [{"text": "Only a bullet says this.", "cites": item.lines[0]["cites"]}]
    item.save()
    assert "<dt>Only a bullet says this.</dt>" in web.get("/d/2026-12-24").content.decode()


def test_health_says_when_a_morning_has_no_briefing(db, web, monkeypatch):
    from hyperfeed.app import views
    for hour, status in ((5, 200), (7, 503)):
        monkeypatch.setattr(views.timezone, "localtime", lambda h=hour: datetime(2026, 12, 24, h))
        assert web.get("/healthz").status_code == status
