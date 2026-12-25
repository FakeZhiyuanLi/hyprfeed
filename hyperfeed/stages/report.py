"""One event to one article: the first of its reports that can be read whole."""

from __future__ import annotations

from datetime import timedelta
from typing import Callable, Sequence
from urllib.parse import urlsplit

from hyperfeed import config
from hyperfeed.fetch import floor
from hyperfeed.fetch.client import fetch
from hyperfeed.fetch.extract import article_text, links_page
from hyperfeed.fetch.feeds import when
from hyperfeed.records import Source
from hyperfeed.text import genre, outlet

CODE_BUGS = (TypeError, AttributeError, KeyError, NameError)


class Unreadable(Exception):
    """No report of the event could be read; says why for each."""


def _get(url: str, fetcher: Callable):
    got = fetcher(url)
    if got.status != 200:
        raise Unreadable(f"HTTP {got.status}")
    here, there = (floor.registrable_domain(urlsplit(u).hostname or "") for u in (url, got.final_url))
    if here != there:
        raise Unreadable(f"redirected to {there}")
    return got


def report(items: Sequence[dict], *, fetcher: Callable = fetch,
           extractor: Callable = article_text) -> tuple[Source, dict]:
    """(source, the item it came from). A news outlet's report comes before the
    party's own post, which is told as the party's account."""
    faults = []
    for item in sorted(items, key=lambda i: i["first_party"]):
        try:
            got = page = _get(item["url"], fetcher)
            art = extractor(got.body, got.final_url)
            # A review told over several pages has its results on the later ones.
            for n in range(2, config.MAX_PAGES + 1):
                url = links_page(page.body, got.final_url, n)
                if not url:
                    break
                page = _get(url, fetcher)
                art["text"] += "\n\n" + extractor(page.body, url)["text"]
            words = len(art["text"].split())
            if words < config.MIN_ARTICLE_WORDS:
                raise Unreadable(f"{words} words")
            # A feed may give the day of an edit; the page knows the day it is from.
            dated, listed = when(art["published"]), when(item["published"])
            if dated and listed - dated > timedelta(days=config.REDATED_DAYS):
                raise Unreadable(f"an article of {art['published'][:10]}")
        except CODE_BUGS:
            raise
        except Exception as exc:  # noqa: BLE001 - the next report may be readable
            faults.append(f"{item['outlet']}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        hosted = outlet.hosted_org(got.final_url)
        source = outlet.make_source(got.final_url, art["title"] or item["title"], art["text"],
                                    item["published"], "" if hosted else item["outlet"])
        source.image = art.get("image", "")
        meta = genre.describe(source, news_outlet=not item["first_party"])
        source.genre, source.author, source.origin, source.column = \
            meta.genre, meta.author, meta.origin, meta.column
        return source, item
    raise Unreadable("; ".join(faults))
