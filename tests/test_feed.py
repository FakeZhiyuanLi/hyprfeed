"""The podcast feed — the interface a listener actually holds.

RSS is the interface by decision, which makes this document the product's
public contract: every field here is one a podcast client keys on, and
getting one wrong is invisible locally and permanent in a subscriber's app.
"""

import xml.etree.ElementTree as ET

import pytest

from publish import feed
from storage import runs

ITUNES = f"{{{feed.ITUNES_NS}}}"
CONTENT = f"{{{feed.CONTENT_NS}}}"


@pytest.fixture
def episode():
    return {
        "run_id": "run7", "niche": "tech", "title": "Tech Briefing",
        "summary": "What this morning holds.",
        "stories": ["First story", "Second story"],
        "sources": ["https://example.test/one", "https://example.test/two"],
        "duration_seconds": 902.5,
        "published": "2026-08-18T06:00:00+00:00",
        "audio_bytes": 14_400_000,
    }


def build_one(episode):
    xml = feed.build("tech", [episode],
                     audio_base_url="https://cdn.example/audio",
                     feed_url="https://cdn.example/feed/tech.xml")
    return ET.fromstring(xml).find(".//item")


# --- what a client keys on -------------------------------------------------


def test_the_run_id_is_the_episode_identity(episode):
    # The guid is also the name of the directory holding every artifact
    # behind this audio, so a client can go from an episode to its provenance.
    assert build_one(episode).findtext("guid") == "tech/run7"


def test_the_enclosure_carries_url_type_and_length(episode):
    enclosure = build_one(episode).find("enclosure")
    assert enclosure.get("url") == "https://cdn.example/audio/tech/run7.mp3"
    assert enclosure.get("type") == "audio/mpeg"
    assert enclosure.get("length") == "14400000"


def test_the_date_is_rfc_2822_not_iso(episode):
    # A client seeing an ISO date treats the episode as undated and sorts it
    # last for ever.
    assert build_one(episode).findtext("pubDate") == (
        "Tue, 18 Aug 2026 06:00:00 +0000")


def test_duration_is_hours_minutes_seconds(episode):
    assert build_one(episode).findtext(f"{ITUNES}duration") == "00:15:02"


# --- show notes ------------------------------------------------------------


def test_every_story_links_to_its_source(episode):
    notes = build_one(episode).findtext(f"{CONTENT}encoded")
    assert '<a href="https://example.test/one">First story</a>' in notes
    assert '<a href="https://example.test/two">Second story</a>' in notes


def test_a_story_with_no_source_keeps_its_title(episode):
    # One missing URL costs that story its link, never the whole notes block.
    episode["sources"] = ["https://example.test/one"]
    notes = build_one(episode).findtext(f"{CONTENT}encoded")
    assert '<a href="https://example.test/one">First story</a>' in notes
    assert "Second story" in notes
    assert notes.count("<a href=") == 1


def test_the_running_order_survives_as_plain_text_too(episode):
    # Clients that ignore content:encoded still show itunes:summary.
    assert build_one(episode).findtext(f"{ITUNES}summary") == (
        "- First story\n- Second story")


# --- what is not an episode ------------------------------------------------


def test_a_run_without_narration_is_not_an_episode(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "_runs_root", lambda: tmp_path)
    run = runs.Run.new()
    run.write("niche", {"slug": "tech", "title": "Tech"})
    run.write("segment", {"niche": "tech", "title": "t", "intro": "i",
                          "items": []})
    # A run that stopped before narrate shipped nothing, so it must not appear
    # in a feed as a silent item.
    assert feed.episode_from_run(run.run_id) is None


def test_a_feed_is_capped_so_clients_do_not_truncate_it_differently(episode):
    many = [dict(episode, run_id=f"run{n}",
                 published=f"2026-08-{(n % 28) + 1:02d}T06:00:00+00:00")
            for n in range(feed.MAX_EPISODES + 20)]
    xml = feed.build("tech", many, audio_base_url="https://cdn.example/audio",
                     feed_url="https://cdn.example/feed/tech.xml")
    assert len(ET.fromstring(xml).findall(".//item")) == feed.MAX_EPISODES


def test_show_notes_escape_what_a_publisher_wrote(episode):
    """A headline is somebody else's text, and the notes are HTML.

    ElementTree escapes content:encoded for the XML, and the client undoes
    exactly that when it reads the element — so markup in a title was markup
    again in the listener's app. Escaping it here is what survives that
    round trip.
    """
    hostile = dict(episode,
                   stories=['Grok "leaks" <script>alert(1)</script>'],
                   sources=['https://example.test/a?x=1&y="2"'])
    xml = feed.build("tech", [hostile], audio_base_url="https://audio.test",
                     feed_url="https://feed.test/tech.xml")
    notes = ET.fromstring(xml).find(f".//item/{CONTENT}encoded").text

    assert "<script>" not in notes, "a title must not reach a client as markup"
    assert "&lt;script&gt;" in notes
    assert '?x=1&amp;y=&quot;2&quot;' in notes, "a URL cannot leave its attribute"
    assert notes.startswith("<p>"), "the notes themselves are still HTML"


def test_a_feed_without_an_absolute_audio_url_is_refused():
    """run49 published with no .env loaded: `publish_feed` defaults the base
    URL to "" and every enclosure came out as "/tech/run49.mp3". It uploaded
    cleanly and served 200 — a feed no podcast client can resolve. The RSS
    feed is this product's only interface, so it fails here instead.
    """
    episode = {
        "run_id": "run1", "niche": "tech", "title": "Tech Briefing",
        "summary": "What this morning holds.", "stories": [], "sources": [],
        "duration_seconds": 400.0, "published": "2026-08-22T06:00:00+00:00",
        "bytes": 1234,
    }
    with pytest.raises(ValueError, match="absolute"):
        feed.build("tech", [episode], audio_base_url="",
                   feed_url="https://feed.test/tech.xml")
    with pytest.raises(ValueError, match="absolute"):
        feed.build("tech", [episode], audio_base_url="https://audio.test",
                   feed_url="/tech.xml")
