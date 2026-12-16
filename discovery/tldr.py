"""TLDR AI as a discovery source: what happened today, not what is true.

TLDR is a newsletter that summarises other people's reporting and links to it.
That makes it the same KIND of input as Hacker News — a signal about what is
worth covering — and emphatically not a source of facts. Every candidate here
points at the ARTICLE TLDR cites, so `report` fetches the publisher's own page
and `verify` checks the briefing against that. Reporting from TLDR's summary
instead would mean checking a summary against a summary, which is exactly how
a dropped qualifier ("Gemini Robotics ER 2" becoming "Gemini Robotics 2")
survives into a script.

The feed carries ONE ENTRY PER DAY — a whole issue — so the usual
one-entry-one-story feed path does not fit and this module exists.

Telling stories from paid placements is not a heuristic: TLDR marks every
cited story with its reading time, "... (7 minute read)", and every placement
with "(Sponsor)" or a bare call to action. The reading time IS the marker.
"""

import datetime as _dt
import logging
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import feedparser
from bs4 import BeautifulSoup

from storage import sources

log = logging.getLogger(__name__)

# TLDR AI covers this show only; another niche gets its own adapter.
NICHE = "tech"

# "GLM-5.3 hits the API (2 minute read)" -> title, 2. Anchored at the end, so
# a title that merely mentions minutes is not mistaken for the marker.
_READING_TIME = re.compile(r"^(?P<title>.+?)\s*\((?P<minutes>\d+)\s*minute\s+read\)\s*$",
                           re.IGNORECASE)
# TLDR's own campaign tag. Stripped so the same article arriving from a feed
# and from TLDR is ONE candidate rather than two that only differ by tracking.
_TRACKING_PARAMS = ("utm_source", "utm_medium", "utm_campaign", "utm_partner",
                    "utm_content", "utm_term")


def _clean_url(url: str) -> str:
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query)
            if k.lower() not in _TRACKING_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(kept), ""))


def newest_issue(feed_text: str) -> tuple[str | None, str | None]:
    """The most recent issue's URL and date from the RSS feed.

    The archive PAGE renders stale — its newest entry was six weeks behind on
    the day this was written — so the feed is the source of truth for what
    today's issue is.
    """
    parsed = feedparser.parse(feed_text)
    for entry in parsed.entries:
        link = entry.get("link")
        if not link:
            continue
        published = entry.get("published_parsed")
        date = (_dt.date(*published[:3]).isoformat() if published
                else _issue_date_from(link))
        return link, date
    return None, None


def _issue_date_from(url: str) -> str | None:
    match = re.search(r"/(\d{4}-\d{2}-\d{2})\b", url or "")
    return match.group(1) if match else None


def stories_in(html: str, *, issue_date: str) -> list[dict]:
    """Every story an issue cites, in the shape `find` writes.

    `issue_date` dates every story in the issue: age is a hard gate applied
    before ranking, and a candidate with no date is ineligible.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    candidates, seen = [], set()
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"]
        if not href.startswith(("http://", "https://")):
            continue
        text = " ".join(anchor.get_text(" ", strip=True).split())
        match = _READING_TIME.match(text)
        if not match:
            continue  # a sponsor, a call to action, or TLDR's own navigation
        url = _clean_url(href)
        # removeprefix, NEVER lstrip: lstrip takes a SET of characters, so
        # "wsj.com" came back "sj.com" and "wired.com" came back "ired.com" —
        # every publisher whose name starts with a w or a dot, mislabelled.
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
        if sources.is_tldr_url(url) or url in seen:
            continue
        seen.add(url)
        candidates.append({
            "title": match["title"].strip(),
            "url": url,
            "published": f"{issue_date}T00:00:00+00:00",
            # TLDR's blurb is deliberately NOT carried: it is a summary, and a
            # summary in the candidate is a summary the writer might quote.
            "summary": "",
            "source": host,
            "eligible": True,
            "ineligible_reason": None,
            "hn": None,
            "signal_score": 0.0,
            "minutes": int(match["minutes"]),
            "via": "tldr",
        })
    return candidates


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    print("TLDR is a DISCOVERY source: candidates point at the publisher it "
          "cites, never at tldr.tech.")
    print("Fetch one issue with:")
    print("  python -m stages.find --niche tech")
    print("  (this module is a discovery adapter, not a pipeline stage)")
