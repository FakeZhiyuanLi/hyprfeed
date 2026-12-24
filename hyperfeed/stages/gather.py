"""Tonight's headlines: every feed once, the age gate before anything else.

A feed that fails is recorded and the night goes on; only when every feed
fails does it raise. No model is asked anything here.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Callable, Iterable, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from hyperfeed import config
from hyperfeed.fetch.client import fetch
from hyperfeed.fetch.feeds import SKIP_URL_RE, feed_items, when
from hyperfeed.sources import Feed

SUMMARY_CHARS = 300
AHEAD = timedelta(hours=1)      # a clock may run fast; a date further ahead is wrong
CODE_BUGS = (TypeError, AttributeError, KeyError, NameError)


class NoFeeds(Exception):
    """Every feed failed: the network is down, not the news."""


def canonical(url: str) -> str:
    """One address for one article: no tracking parameters, no fragment."""
    u = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(u.query) if not k.lower().startswith(("utm_", "ref", "at_"))]
    return urlunsplit((u.scheme, u.netloc.lower(), u.path, urlencode(query), ""))


def _read(feed: Feed, fetcher: Callable) -> tuple[list, str]:
    try:
        got = fetcher(feed.url)
        return (feed_items(got.body), "") if got.status == 200 else ([], f"HTTP {got.status}")
    except CODE_BUGS:
        raise
    except Exception as exc:  # noqa: BLE001 - one bad feed must not stop the rest
        return [], f"{type(exc).__name__}: {str(exc)[:160]}"


def gather(feeds: Sequence[Feed], *, now: datetime, seen: Iterable[str] = (),
           fetcher: Callable = fetch) -> dict:
    """{"items", "feeds", "skipped"}. `seen`: articles already told from."""
    oldest, taken = now - timedelta(hours=config.FRESH_HOURS), {canonical(u) for u in seen}
    items: list[dict] = []
    report, skipped = [], Counter()
    with ThreadPoolExecutor(config.FEED_CONCURRENCY) as pool:
        read = list(pool.map(lambda f: _read(f, fetcher), feeds))
    for feed, (entries, error) in zip(feeds, read):
        fresh = 0
        for e in entries:
            try:
                url, at = canonical(e.link), when(e.published)
            except ValueError:
                skipped["bad_link"] += 1
                continue
            why = ("undated" if at is None else "old" if at < oldest
                   else "future_dated" if at > now + AHEAD
                   else "elsewhere" if not feed.owns(url)
                   else "not_an_article" if SKIP_URL_RE.search(urlsplit(url).path) or not e.title
                   else "seen" if url in taken else "")
            if why:
                skipped[why] += 1
                continue
            taken.add(url)
            fresh += 1
            items.append({"n": len(items) + 1, "url": url, "title": e.title[:SUMMARY_CHARS], "outlet": feed.outlet,
                          "first_party": feed.first_party, "published": at.isoformat(),
                          "summary": e.summary[:SUMMARY_CHARS]})
        report.append({"outlet": feed.outlet, "url": feed.url, "listed": len(entries),
                       "fresh": fresh, "error": error})
    if feeds and all(r["error"] for r in report):
        raise NoFeeds(f"all {len(report)} feeds failed; the first: {report[0]['error']}")
    return {"items": items, "feeds": report, "skipped": dict(skipped)}


if __name__ == "__main__":
    import sys
    from datetime import timezone

    from hyperfeed.sources import FEEDS
    if "--live" in sys.argv:
        got = gather(FEEDS, now=datetime.now(timezone.utc))
        print(len(got["items"]), "items", got["skipped"], [r for r in got["feeds"] if r["error"]])
    else:
        assert canonical("https://A.com/x?utm_source=rss&id=3#top") == "https://a.com/x?id=3"
        print("gather OK")
