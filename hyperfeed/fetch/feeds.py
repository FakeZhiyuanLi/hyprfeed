"""RSS 2.0 and Atom, from bytes the safe fetcher already fetched."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# Not an article: live blogs, video and audio pages, galleries, quizzes.
SKIP_URL_RE = re.compile(
    r"/(live|video|videos|av|sounds|audio|gallery|galleries|podcasts?|iplayer|"
    r"newsletters?|quiz|quizzes|crosswords?|interactive|pictures)(/|$)|/live-", re.I)


@dataclass(frozen=True)
class FeedItem:
    title: str
    link: str
    published: str  # ISO 8601 or ""
    summary: str = ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _iso(date_text: str) -> str:
    date_text = (date_text or "").strip()
    if not date_text:
        return ""
    try:
        return parsedate_to_datetime(date_text).isoformat()
    except (TypeError, ValueError, IndexError):
        return date_text if re.match(r"\d{4}-\d{2}-\d{2}", date_text) else ""


def _plain(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", markup)).split())


def feed_items(xml: bytes) -> list[FeedItem]:
    """Items of an RSS 2.0 or Atom document, in feed order.

    ElementTree never resolves external entities, and the expat it ships
    refuses entity-expansion bombs, so a hostile feed is just a parse error.
    """
    root = ET.fromstring(xml)
    out: list[FeedItem] = []
    for el in root.iter():
        name = _local(el.tag)
        if name not in ("item", "entry"):
            continue
        title = link = date = summary = ""
        for child in el:
            cname = _local(child.tag)
            if cname == "title":
                title = _plain(child.text or "")
            elif cname == "link":
                href = child.get("href")
                if href and child.get("rel", "alternate") == "alternate":
                    link = link or href.strip()
                elif child.text and child.text.strip():
                    link = link or child.text.strip()
            elif cname in ("pubDate", "published") or cname in ("updated", "date") and not date:
                date = child.text or date      # when it came out, not when it was edited
            elif cname in ("description", "summary") and not summary:
                summary = _plain(child.text or "")
        if link:
            out.append(FeedItem(title, link, _iso(date), summary))
    return out


def when(iso: str) -> datetime | None:
    try:
        at = datetime.fromisoformat((iso or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
