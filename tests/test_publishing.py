"""A feed may only advertise episodes that exist where it says they do.

The feed was built from local run directories, so it listed every episode the
laptop had ever produced — twelve of them — while the bucket held two. Ten
entries were permanently 404 in any client that subscribed, and nothing in
the pipeline could tell, because "the audio exists" was answered by looking
at the wrong disk.

Publication is now a FACT recorded on the run, and the feed asks for it.
"""

import pytest

from publish import feed, upload
from storage import runs


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "_runs_root", lambda: tmp_path)
    r = runs.Run.new()
    r.write("niche", {"slug": "tech", "title": "Tech"})
    r.write("segment", {"niche": "tech", "title": "T", "intro": "Morning.",
                        "items": [{"title": "A story", "url": "u1"}]})
    r.write("narration", {"duration_seconds": 420.0, "audio_bytes": 1234,
                          "narrated_at": "2026-08-21T06:00:00+00:00"})
    (r._dir / "narration.mp3").write_bytes(b"audio")
    return r


def test_an_unpublished_run_is_not_in_the_feed(run):
    assert feed.episode_from_run(run.run_id) is None, \
        "local audio is not a published episode"


def test_a_published_run_is_in_the_feed(run):
    run.write("published", {"at": "2026-08-21T06:01:00+00:00",
                            "url": "https://example.test/hyperfeed/tech/x.mp3",
                            "bytes": 1234})
    episode = feed.episode_from_run(run.run_id)
    assert episode is not None
    assert episode["run_id"] == run.run_id


def test_publishing_records_where_the_audio_went(run, monkeypatch):
    sent = {}

    def fake_copy(source, target):
        sent["source"], sent["target"] = source, target

    monkeypatch.setattr(upload, "_copy", fake_copy)
    monkeypatch.setattr(upload, "available", lambda: True)
    upload.publish_run(run)

    assert sent["target"].endswith(f"/tech/{run.run_id}.mp3"), \
        "the key must match what the feed promises: {niche}/{run_id}.mp3"
    marker = run.read("published")
    assert marker["bytes"] == run.file_size("narration.mp3")
    assert marker["at"]


def test_publishing_without_the_client_fails_loudly(run, monkeypatch):
    # Silently skipping would leave the feed advertising a file nobody sent.
    monkeypatch.setattr(upload, "available", lambda: False)
    with pytest.raises(upload.PublishError):
        upload.publish_run(run)


def test_a_run_with_no_audio_cannot_be_published(run, monkeypatch):
    (run._dir / "narration.mp3").unlink()
    monkeypatch.setattr(upload, "available", lambda: True)
    with pytest.raises(upload.PublishError):
        upload.publish_run(run)
