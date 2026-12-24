"""Which headlines reach the reader's interests, and which article is read."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from hyperfeed.fetch.feeds import feed_items
from hyperfeed.sources import Feed
from hyperfeed.stages import gather as g
from hyperfeed.stages.report import Unreadable, report

NOW = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
FEED = Feed("Example", "https://www.example.com/rss")


def rss(*items) -> bytes:
    return ("<rss><channel>" + "".join(
        f"<item><title>{t}</title><link>{u}</link><pubDate>{d}</pubDate>"
        f"<description>&lt;p&gt;Some &amp;amp; more&lt;/p&gt;</description></item>" for t, u, d in items)
        + "</channel></rss>").encode()


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%a, %d %b %Y %H:%M:%S +0000")


def serve(pages: dict):
    def fetcher(url):
        page = pages[url]
        if isinstance(page, Exception):
            raise page
        return SimpleNamespace(status=200, body=page, final_url=url)
    return fetcher


def test_only_a_fresh_dated_article_of_the_feeds_own_site_is_taken():
    page = rss(("New", "https://www.example.com/new?utm_source=rss", ago(2)),
               ("New again", "https://www.example.com/new", ago(2)),
               ("Old", "https://example.com/old", ago(37)), ("Undated", "https://example.com/u", ""),
               ("Tomorrow", "https://example.com/t", ago(-5)), ("Other", "https://notexample.com/x", ago(1)),
               ("Script", "javascript://example.com/%0aalert(1)", ago(1)),
               ("Broken", "https://[example]/x", ago(900)),
               ("Clip", "https://example.com/video/1", ago(1)), ("Told", "https://example.com/told", ago(1)))
    got = g.gather([FEED], now=NOW, seen=["https://example.com/told#top"], fetcher=serve({FEED.url: page}))
    assert [(i["n"], i["title"], i["url"], i["summary"]) for i in got["items"]] == \
        [(1, "New", "https://www.example.com/new", "Some & more")]
    assert got["skipped"] == {"seen": 2, "old": 1, "undated": 1, "future_dated": 1, "elsewhere": 2,
                              "bad_link": 1,
                              "not_an_article": 1}


def test_a_title_is_one_plain_line_and_the_first_date_counts():
    entry = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title type="html"><![CDATA[Apple&#8217;s <em>new</em>
[2] chip]]></title><link href="https://example.com/a"/><updated>2026-12-24T09:00:00Z</updated>
<published>2026-12-21T22:00:00Z</published></entry></feed>"""
    [got] = feed_items(entry)
    assert got.title == "Apple\u2019s new [2] chip" and got.published.startswith("2026-12-21")


def test_a_dead_feed_is_recorded_and_only_all_of_them_stop_the_night():
    dead = Feed("Dead", "https://dead.example/rss")
    pages = {FEED.url: rss(("New", "https://example.com/n", ago(1))), dead.url: OSError("refused")}
    got = g.gather([dead, FEED], now=NOW, fetcher=serve(pages))
    assert len(got["items"]) == 1 and "refused" in got["feeds"][0]["error"]
    with pytest.raises(g.NoFeeds):
        g.gather([dead], now=NOW, fetcher=serve(pages))
    with pytest.raises(TypeError):     # our own bug is not a dead feed
        g.gather([dead], now=NOW, fetcher=serve({dead.url: TypeError("bug")}))


def item(outlet, first_party=False, **kw):
    return {"n": 1, "url": f"https://{outlet.lower()}.example/a", "title": "T", "outlet": outlet,
            "first_party": first_party, "published": NOW.isoformat(), "summary": "", **kw}


def article(words=200, published="2026-12-24"):
    return lambda body, url: {"title": "Title", "text": "A line of six words here. " * (words // 6 + 1),
                              "published": published}


def test_a_news_report_is_read_before_the_partys_own_post():
    pages = {i["url"]: b"x" for i in (item("Maker", True), item("Paper"))}
    source, chosen = report([item("Maker", True), item("Paper")], fetcher=serve(pages), extractor=article())
    assert chosen["outlet"] == source.outlet == "Paper" and source.genre == "news" and source.spans
    source, _ = report([item("Maker", True)], fetcher=serve(pages), extractor=article())
    assert source.genre == "vendor_post"


def test_an_article_of_several_pages_is_read_to_its_end():
    url = item("Paper")["url"]
    pages = {url: f'<a href="{url}/2/">2</a><a href="{url}-other/2/">x</a>'.encode(),
             url + "/2/": f"<a href='{url}/3/'>3</a>".encode(), url + "/3/": b"end"}
    text = {url: "One. ", url + "/2/": "Two. ", url + "/3/": "Three. "}

    def read(body, at):
        return {"title": "T", "text": text[at] * 150, "published": ""}
    source, _ = report([item("Paper")], fetcher=serve(pages), extractor=read)
    assert [source.text.count(w) for w in ("One.", "Two.", "Three.")] == [150] * 3
    pages[url + "/3/"] = OSError("refused")     # half an article is no article
    with pytest.raises(Unreadable, match="refused"):
        report([item("Paper")], fetcher=serve(pages), extractor=read)


def test_the_next_report_is_read_when_one_cannot_be():
    pages = {item("Gone")["url"]: OSError("refused"), item("Paper")["url"]: b"x"}
    assert report([item("Gone"), item("Paper")], fetcher=serve(pages), extractor=article())[1]["outlet"] == "Paper"
    with pytest.raises(Unreadable, match="refused"):
        report([item("Gone")], fetcher=serve(pages), extractor=article())


def test_another_sites_text_is_never_credited_to_the_outlet():
    away = item("Paper", url="https://arstechnica.com/x")

    def moved(to):
        return lambda url: SimpleNamespace(status=200, body=b"x", final_url=to)
    with pytest.raises(Unreadable, match="redirected to theverge.com"):
        report([away], fetcher=moved("https://www.theverge.com/x"), extractor=article())
    assert report([away], fetcher=moved("https://www.arstechnica.com/2026/x"), extractor=article())[0].spans


@pytest.mark.parametrize("page, why", [(article(words=60), "words"), (article(published="2026-12-01"), "2026-12-01")])
def test_a_teaser_or_an_old_page_with_a_new_date_is_not_read(page, why):
    with pytest.raises(Unreadable, match=why):
        report([item("Paper")], fetcher=serve({item("Paper")["url"]: b"x"}), extractor=page)
