"""Serving finished episodes over HTTP.

A Prefect artifact linking `file:///...` renders but does nothing: browsers
refuse to navigate to file:// from an http page, and the Prefect UI is http.
The episode has to be reachable over HTTP to be clickable, and the URL shape
is the one publish/feed.py already promises the podcast client:
{base}/{niche}/{run_id}.mp3
"""

import pytest

from publish import serve
from storage import runs


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "_runs_root", lambda: tmp_path)
    r = runs.Run.new()
    r.write("niche", {"slug": "tech", "title": "Tech"})
    (r._dir / "narration.mp3").write_bytes(b"ID3fake-audio")
    return r


def test_an_episode_url_resolves_to_that_run(run):
    assert serve.resolve(f"/tech/{run.run_id}.mp3") == run.run_id


def test_a_run_without_audio_is_not_found(run, tmp_path, monkeypatch):
    (run._dir / "narration.mp3").unlink()
    assert serve.resolve(f"/tech/{run.run_id}.mp3") is None


def test_a_url_naming_the_wrong_niche_is_refused(run):
    # The path is a claim about which show the episode belongs to. Serving
    # run17 under /finance/ would put a tech episode in the wrong feed.
    assert serve.resolve(f"/finance/{run.run_id}.mp3") is None


@pytest.mark.parametrize("path", [
    "/tech/../../../etc/passwd",
    "/tech/run1/../../secrets.mp3",
    "/../runs/run1.mp3",
    "/tech/run1.mp3/../../../.env",
    "//etc/passwd",
    "/tech/.env",
])
def test_traversal_and_junk_paths_are_refused(path, run):
    assert serve.resolve(path) is None, f"{path} must not resolve"


def test_only_run_shaped_ids_are_accepted(run):
    assert serve.resolve("/tech/latest.mp3") is None
    assert serve.resolve("/tech/run.mp3") is None


def test_the_index_lists_every_episode_with_audio(run):
    body = serve.index_html()
    assert run.run_id in body
    assert f"/tech/{run.run_id}.mp3" in body


def test_audio_url_follows_the_feed_convention(monkeypatch):
    monkeypatch.setenv("PODCAST_AUDIO_BASE_URL", "https://cdn.example/audio")
    assert serve.audio_url("tech", "run17") == (
        "https://cdn.example/audio/tech/run17.mp3")


def test_audio_url_falls_back_to_the_local_server(monkeypatch):
    monkeypatch.delenv("PODCAST_AUDIO_BASE_URL", raising=False)
    assert serve.audio_url("tech", "run17").endswith("/tech/run17.mp3")
    assert serve.audio_url("tech", "run17").startswith("http://127.0.0.1:")


# --- the feed, over HTTP ---------------------------------------------------
#
# "RSS is the interface" was true of the document and false of the network:
# feed.py could build it and only `run.py --feed` could show it, so nothing a
# listener owns could subscribe.


def test_a_registered_niche_has_a_feed(run):
    assert serve.resolve_feed("/tech.xml") == "tech"


def test_an_unregistered_niche_has_no_feed(run):
    # An empty channel is worse than a 404: a client stores the URL and polls
    # a show that will never publish.
    assert serve.resolve_feed("/finance.xml") is None


@pytest.mark.parametrize("path", [
    "/tech", "/tech.rss", "/tech.xml/../.env", "/../tech.xml",
    "/tech/run1.mp3", "/.env.xml",
])
def test_junk_feed_paths_are_refused(path, run):
    assert serve.resolve_feed(path) is None, f"{path} must not resolve"


def test_the_index_links_every_feed(run):
    assert "/tech.xml" in serve.index_html()


def test_feed_url_follows_the_deployed_base(monkeypatch):
    monkeypatch.setenv("PODCAST_FEED_BASE_URL", "https://cdn.example/feed")
    assert serve.feed_url("tech") == "https://cdn.example/feed/tech.xml"


def test_feed_url_falls_back_to_the_local_server(monkeypatch):
    monkeypatch.delenv("PODCAST_FEED_BASE_URL", raising=False)
    assert serve.feed_url("tech").startswith("http://127.0.0.1:")


# --- byte ranges -----------------------------------------------------------
#
# A podcast client scrubs, and scrubbing is a range request.


def test_no_range_header_means_the_whole_file():
    assert serve.parse_range(None, 1000) is None


def test_a_range_is_inclusive_of_both_ends():
    assert serve.parse_range("bytes=0-99", 1000) == (0, 99)


def test_an_open_ended_range_runs_to_the_last_byte():
    assert serve.parse_range("bytes=900-", 1000) == (900, 999)


def test_a_suffix_range_counts_back_from_the_end():
    # `bytes=-500` is the LAST 500 bytes, not the first 500.
    assert serve.parse_range("bytes=-500", 1000) == (500, 999)


def test_a_range_past_the_end_is_clamped():
    assert serve.parse_range("bytes=900-99999", 1000) == (900, 999)


@pytest.mark.parametrize("header", ["bytes=1000-", "bytes=5000-6000", "bytes=-0"])
def test_an_unsatisfiable_range_is_distinct_from_absent(header):
    # 416 and 200 are different answers, so None must not stand for both.
    assert serve.parse_range(header, 1000) is serve.UNSATISFIABLE


@pytest.mark.parametrize("header", [
    "items=0-99", "bytes=abc-def", "bytes=0-99,200-299", "garbage",
])
def test_a_range_this_server_cannot_honour_falls_back_to_the_whole_file(header):
    # Multipart is a different content type and no audio client asks for one.
    assert serve.parse_range(header, 1000) is None


def test_the_listening_socket_declares_reuse_before_it_binds():
    """`server_bind` reads the flag WHILE binding.

    It used to be set on the instance the constructor had already finished
    with, so it did nothing and a restart inside TIME_WAIT — which is every
    restart after `make stop` — failed with "Address already in use".
    """
    assert serve._Server.allow_reuse_address is True
    assert serve._Server.daemon_threads is True, \
        "an in-flight range request must not hold the process open"
