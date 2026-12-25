"""The public site: what leaves, and above all what never does."""

from __future__ import annotations

import io
import tarfile

import pytest

from tests.test_harness import SPANS_A, SPANS_B
from tests.test_night import DAY, World, make, web  # noqa: F401  (fixtures)


@pytest.fixture
def told(make):                                                     # noqa: F811
    """One night of two stories; the interest is still private."""
    return list(make(World(("Harbor ships Tern 3", SPANS_A), ("Mill opens", SPANS_B))).items.all())


def site() -> dict[str, str]:
    from hyperfeed.app import public
    return {k: v.decode() for k, v in public.pages().items() if not k.endswith(".jpg")}


def share(item):
    item.interest.public = True
    item.interest.save()


def test_nothing_is_public_until_its_interest_is(told):
    a = told[0]
    everything = " ".join(site().values())
    assert a.headline not in everything and a.interest.text not in everything
    share(a)
    pages = site()
    assert f"<li>{a.interest.text}</li>" in pages["index.html"]       # what is followed now, at the top
    for page in ("index.html", f"d/{DAY}/index.html", "archive/index.html"):
        assert a.headline in pages[page]
    assert "<details>" in pages["archive/index.html"] and "<details open" not in pages["archive/index.html"]
    [story] = [k for k in pages if k.startswith(f"d/{DAY}/{a.order}-")]
    assert f'href="/{story.removesuffix("index.html")}"' in pages["index.html"]
    assert a.url in pages[story] and a.lines[-1]["text"] in pages[story]
    for page in ("index.html", story):                      # a source never replaces the reader's tab
        assert pages[page].count(f'href="{a.url}"') == pages[page].count(f'href="{a.url}" target="_blank"') > 0


def test_a_story_with_a_line_marked_wrong_comes_down_at_once(told, web):    # noqa: F811
    a, b = told
    share(a)
    for shown in (False, True):         # marked, then taken back
        web.post(f"/items/{a.id}/feedback", {"kind": "wrong", "line": a.lines[0]["text"]})
        pages = site()
        assert any(k.startswith(f"d/{DAY}/{a.order}-") for k in pages) is shown
        assert (f'id="s{a.order}"' in pages["index.html"]) is shown and f'id="s{b.order}"' in pages["index.html"]
    web.post(f"/items/{a.id}/feedback", {"kind": "less"})
    assert f'id="s{a.order}"' in site()["index.html"]


def test_the_articles_sentences_and_the_buttons_stay_home(told):
    a = told[0]
    a.cited = {n: f"The article's own words, {n}." for n in a.cited}
    a.save()
    share(a)
    everything = " ".join(site().values())
    assert "own words" not in everything
    assert everything.count("<script") == everything.count('<script src="/theme.js"></script>') == len(site()) - 2
    assert not any(x in everything for x in ("<form", " style=", "csrf", "/runs/", "/interests"))


def test_every_link_of_the_site_leads_to_a_page_of_it(told):
    import re
    share(told[0])
    pages = site()
    for name, text in pages.items():
        for link in re.findall(r'(?:href|src)="(/[^"#]*)', text):
            assert (link[1:] or "") in pages or f"{link[1:]}index.html" in pages, (name, link)


def test_the_numbers_are_the_nights_own(told):
    share(told[0])
    assert "2 headlines read, 2 on topic, 2 written up" in site()["index.html"]


def test_the_bundle_is_the_site_and_the_same_twice(told, web):      # noqa: F811
    share(told[0])
    first = web.get("/public.tar.gz").content
    assert first == web.get("/public.tar.gz").content
    etag = web.get("/public.tar.gz")["ETag"]
    again = web.get("/public.tar.gz", headers={"If-None-Match": etag})
    assert again.status_code == 304 and not again.content       # vps1 has it: nothing is sent
    told[0].interest.text = "bridges"
    told[0].interest.save()
    assert web.get("/public.tar.gz", headers={"If-None-Match": etag}).status_code == 200
    told[0].interest.text = told[0].why
    told[0].interest.save()
    with tarfile.open(fileobj=io.BytesIO(first)) as tar:
        assert tar.extractfile("index.html").read().decode() == site()["index.html"]
    preview = web.get("/public/").content.decode()
    assert told[0].headline in preview and 'href="/public/archive/"' in preview
    assert web.get("/public/style.css")["Content-Type"].startswith("text/css")
    assert web.get("/public/nope").status_code == 404


def test_a_new_interest_is_private_and_saving_says_which(db, web):  # noqa: F811
    from hyperfeed.app.models import Interest
    web.post("/interests", {"text": "bridges"})
    new = Interest.objects.last()
    assert not new.public
    for given, public in (({"public": "1"}, True), ({}, False)):
        web.post(f"/interests/{new.id}", {"text": "bridges", **given})
        new.refresh_from_db()
        assert new.public is public
    web.post(f"/interests/{new.id}", {"text": "bridges", "public": "1"})
    web.post(f"/interests/{new.id}", {"toggle": "1", "text": "x"})
    new.refresh_from_db()
    assert new.public and not new.active
    assert "bridges" not in " ".join(site().values())       # paused: no longer followed
    assert "Nothing to read yet" in site()["index.html"]


def test_a_day_keeps_the_topics_it_was_made_with(told):
    a = told[0]
    before = a.interest.text
    share(a)
    a.interest.text = "bridges"
    a.interest.save()
    pages = site()
    for page in ("index.html", f"d/{DAY}/index.html", "archive/index.html"):
        assert f"Topics searched: <span>{before}</span>" in pages[page] and f"{before} · " in pages[page]
    assert "<li>bridges</li>" in pages["index.html"] and "bridges" not in pages[f"d/{DAY}/index.html"]
    a.interest.public = False
    a.interest.save()
    assert before not in " ".join(site().values())


def test_the_archive_has_a_page_a_month(told):
    from datetime import timedelta

    from hyperfeed.app.models import Briefing, Run
    a = told[0]
    share(a)
    old = a.briefing.date.replace(day=1) - timedelta(days=1)
    a.pk, a.headline = None, "An old story"
    a.briefing = Briefing.objects.create(date=old, run=Run.objects.create(date=old))
    a.save()
    pages = site()
    now, then = (f"archive/{d:%Y-%m}/index.html" for d in (told[1].briefing.date, old))
    front = pages["archive/index.html"]
    assert told[1].headline in front and "An old story" not in front and f'href="/{then.removesuffix("index.html")}"' in front
    assert "An old story" in pages[then] and told[1].headline not in pages[then]
    assert f'href="/{now.removesuffix("index.html")}"' in pages[then] and f'href="/{then.removesuffix("index.html")}"' in pages[now]
