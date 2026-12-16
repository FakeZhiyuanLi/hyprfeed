"""The podcast feed: how an episode reaches a listener.

RSS IS THE INTERFACE, deliberately, over a private API. An iPhone app can read
this feed — and so can Apple Podcasts, Overcast and every other client, which
means the app never becomes the only way to listen and shipping it is not a
prerequisite for the pipeline being useful. A private JSON API would have to
be designed, versioned and kept alive for one consumer that does not exist.

The app can still show more than the feed carries: every `<item>` holds the
run id, so a client that wants the running order, the source URLs or the
verified claims can read that run's artifacts and show them under the player.
Those are additions to a working feed, not things standing between here and a
listener.

ONE FEED PER NICHE. A subscriber chose a subject; mixing niches into one feed
delivers them mornings they did not ask for.
"""

import datetime as _dt
import html
import xml.etree.ElementTree as ET

import niches
from storage import runs

# The public base under which audio is served. Episodes are addressed as
# {AUDIO_BASE_URL}/{niche}/{run_id}.mp3, so a feed can be generated before
# anything is uploaded and the paths still resolve once it is.
AUDIO_BASE_URL_ENV = "PODCAST_AUDIO_BASE_URL"
FEED_BASE_URL_ENV = "PODCAST_FEED_BASE_URL"
# Where a feed points when nothing is configured. RFC 2606 reserves
# `.invalid`, so an unconfigured feed is obviously unconfigured rather than
# quietly pointing somewhere real — and `build` rejects a relative base
# outright, which is the failure this pair exists to make visible.
_UNCONFIGURED_AUDIO = "https://example.invalid/audio"
_UNCONFIGURED_FEED = "https://example.invalid/feed"


def default_urls(niche_slug: str) -> tuple[str, str]:
    """(audio_base_url, feed_url) from the environment, for a CLI caller.

    Both entry points that print a feed by hand — `run.py --feed` and this
    module's own __main__ — built this pair themselves off the same two env
    vars and the same two literals. Two copies of a default is two places for
    it to drift.
    """
    import os
    return (os.environ.get(AUDIO_BASE_URL_ENV, _UNCONFIGURED_AUDIO),
            os.environ.get(FEED_BASE_URL_ENV, _UNCONFIGURED_FEED)
            + f"/{niche_slug}.xml")


ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM_NS = "http://www.w3.org/2005/Atom"
# Show notes. `episode_from_run` has always collected each story's source URL
# and `build` has always dropped it, so the running order reached a listener
# as bare titles with nothing to read behind them — in a NEWS feed, where the
# article is the point. content:encoded is where every podcast client looks
# for linked notes.
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"

# How many episodes a feed carries. A daily show with an unbounded feed grows
# until clients truncate it themselves, at a length none of them agree on.
MAX_EPISODES = 90


def _rfc2822(when: _dt.datetime) -> str:
    """RSS dates are RFC 2822, not ISO 8601 — a client seeing an ISO date
    treats the episode as undated and sorts it last, permanently."""
    return when.strftime("%a, %d %b %Y %H:%M:%S +0000")


def _duration_hms(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _show_notes(episode: dict) -> str:
    """The running order as HTML, each story linked to where it came from.

    ElementTree escapes this rather than wrapping it in CDATA. Both are valid
    RSS and clients unescape either; CDATA is a serialiser convenience, not a
    requirement of the format.

    Zipped defensively. `stories` and `sources` are built from the same
    `segment["items"]` and so agree today, but a title with no URL should cost
    that ONE story its link, never the whole notes block.

    ESCAPED, because this is HTML and its content is not ours. A headline and
    a URL both arrive from somebody else's feed, and ElementTree's escaping is
    undone by the client the moment it reads content:encoded — so a title
    carrying markup was markup again by the time a listener saw it. Escaping
    here means the client renders the title, not the tag inside it.
    """
    stories = episode.get("stories") or []
    sources = episode.get("sources") or []
    items = []
    for index, title in enumerate(stories):
        url = sources[index] if index < len(sources) else None
        safe_title = html.escape(str(title))
        items.append(
            f'<li><a href="{html.escape(str(url), quote=True)}">'
            f"{safe_title}</a></li>" if url else f"<li>{safe_title}</li>")
    return (f"<p>{html.escape(str(episode['summary']))}</p>"
            f"<ol>{''.join(items)}</ol>")


def episode_from_run(run_id: str) -> dict | None:
    """One episode's facts, or None when the run produced no audio.

    A run that failed, or stopped before narration, is not an episode.
    Returning None rather than raising lets a feed be built from whatever the
    runs directory holds, including mornings that did not ship.
    """
    run = runs.Run.resume(run_id)
    if not (run.exists("segment") and run.exists("narration")):
        return None
    # PUBLISHED, not merely narrated. Local audio says nothing about whether a
    # listener can reach it: this feed once advertised twelve episodes while
    # the bucket held two, and the other ten were 404 in every client that
    # subscribed. publish/upload.py writes this marker only after the bytes
    # land somewhere fetchable.
    if not run.exists("published"):
        return None
    segment = run.read("segment")
    narration = run.read("narration")
    # Read as FACTS, not defaults. `niche`, `built_at`, `narrated_at` and
    # `audio_bytes` are written by segment and narrate; defaulting them here
    # filed every episode under one show, undated and unsized, and no test
    # could see it because a default always succeeds.
    return {
        "run_id": run_id,
        "niche": segment["niche"],
        "title": segment["title"],
        "summary": segment["intro"],
        "stories": [item["title"] for item in segment["items"]],
        "sources": [item["url"] for item in segment["items"]],
        "duration_seconds": narration["duration_seconds"],
        "published": narration["narrated_at"],
        "audio_bytes": narration["audio_bytes"],
    }


def episodes_for(niche_slug: str) -> list[dict]:
    """Every shipped episode for a niche."""
    found = []
    # Newest first, stopping at the feed's length. A year of daily runs is
    # tens of MB of JSON — narration.json alone carries every word timing —
    # and build() discards everything past MAX_EPISODES anyway.
    for run_id in reversed(runs.all_run_ids()):
        if len(found) >= MAX_EPISODES:
            break
        episode = episode_from_run(run_id)
        if episode and episode["niche"] == niche_slug:
            found.append(episode)
    return found


def build(niche_slug: str, episodes: list[dict], *,
          audio_base_url: str, feed_url: str) -> str:
    """The RSS document for one niche, newest episode first."""
    # AN ENCLOSURE URL MUST BE ABSOLUTE. Publishing without loading .env left
    # `audio_base_url` empty and every enclosure came out as "/tech/run49.mp3"
    # — a feed that uploaded cleanly, served 200, and cannot be resolved by
    # any podcast client. The feed is the product's only interface, so a
    # broken one must fail here rather than reach a subscriber.
    for label, value in (("audio_base_url", audio_base_url),
                         ("feed_url", feed_url)):
        if not str(value or "").startswith(("http://", "https://")):
            raise ValueError(
                f"{label} must be an absolute http(s) URL, got {value!r} — "
                f"set {AUDIO_BASE_URL_ENV}/{FEED_BASE_URL_ENV} (runs.load_env "
                "reads .env) before building a feed")
    niche = niches.get(niche_slug)
    ET.register_namespace("itunes", ITUNES_NS)
    ET.register_namespace("atom", ATOM_NS)
    ET.register_namespace("content", CONTENT_NS)

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = niche.title
    ET.SubElement(channel, "description").text = niche.description
    ET.SubElement(channel, "language").text = "en-us"
    ET.SubElement(channel, "link").text = feed_url
    ET.SubElement(channel, f"{{{ATOM_NS}}}link", {
        "href": feed_url, "rel": "self", "type": "application/rss+xml"})
    ET.SubElement(channel, f"{{{ITUNES_NS}}}summary").text = niche.description
    # A daily briefing is episodic, not serial: a new listener starts with
    # today, never with episode one.
    ET.SubElement(channel, f"{{{ITUNES_NS}}}type").text = "episodic"

    newest = sorted(episodes, key=lambda e: e.get("published") or "",
                    reverse=True)[:MAX_EPISODES]
    for episode in newest:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = episode["title"]
        ET.SubElement(item, "description").text = episode["summary"]
        # The run id IS the episode id: already unique, already the name of
        # the directory holding every artifact behind the episode, so a client
        # can fetch the running order and sources for this exact audio.
        guid = ET.SubElement(item, "guid", {"isPermaLink": "false"})
        guid.text = f"{niche.slug}/{episode['run_id']}"
        enclosure = {
            "url": f"{audio_base_url.rstrip('/')}/{niche.slug}/"
                   f"{episode['run_id']}.mp3",
            "type": "audio/mpeg",
        }
        if episode.get("audio_bytes"):
            enclosure["length"] = str(episode["audio_bytes"])
        ET.SubElement(item, "enclosure", enclosure)
        ET.SubElement(item, f"{{{ITUNES_NS}}}duration").text = _duration_hms(
            episode["duration_seconds"])
        if episode.get("published"):
            when = _dt.datetime.fromisoformat(episode["published"])
            if when.tzinfo is None:
                when = when.replace(tzinfo=_dt.timezone.utc)
            ET.SubElement(item, "pubDate").text = _rfc2822(
                when.astimezone(_dt.timezone.utc))
        if episode.get("stories"):
            ET.SubElement(item, f"{{{ITUNES_NS}}}subtitle").text = (
                f"{len(episode['stories'])} stories")
            ET.SubElement(item, f"{{{ITUNES_NS}}}summary").text = "\n".join(
                f"- {title}" for title in episode["stories"])
            ET.SubElement(item, f"{{{CONTENT_NS}}}encoded").text = _show_notes(
                episode)

    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(rss, encoding="unicode"))


if __name__ == "__main__":
    import os
    import sys

    runs.load_env()
    slug = sys.argv[1] if len(sys.argv) > 1 else niches.DEFAULT_NICHE
    audio_base, feed_url = default_urls(slug)

    found = episodes_for(slug)
    print(f"{len(found)} episode(s) for {slug}")

    demo = found or [{
        "run_id": "run1", "niche": slug, "title": "Tech Briefing",
        "summary": "What this morning holds.",
        "stories": ["A story", "Another story"], "sources": [],
        "duration_seconds": 902.5, "published": "2026-08-18T06:00:00+00:00",
        "audio_bytes": 14_400_000,
    }]
    xml = build(slug, demo, audio_base_url=audio_base, feed_url=feed_url)
    print(xml[:1400])
    if not found:
        print("\n(no run has both a segment and narration yet — the item "
              "above is a shape demo)")
    print("feed OK")
