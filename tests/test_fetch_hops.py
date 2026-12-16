"""A fetch is judged at every hop, not only at the first address.

`requests` follows redirects itself, so gating the URL handed in judged the
one address the request might not end up at: an allowlisted page could answer
302 and send the fetch to `http://169.254.169.254/latest/meta-data/` with
nothing in the pipeline ever seeing that address. The URLs here come from
pages nobody in this project controls, and a Location header is chosen by
whoever serves the page.
"""

import pytest

import config
from stages import report


class _Resp:
    """Just enough of a requests.Response for the hop loop."""

    def __init__(self, status=200, location=None, body=b"<html>hi</html>"):
        self.status_code = status
        self.headers = {"Location": location} if location else {}
        self._body = body
        self.encoding = "utf-8"
        self.closed = False

    @property
    def is_redirect(self):
        return self.status_code in (301, 302, 303, 307, 308) \
            and "Location" in self.headers

    is_permanent_redirect = property(
        lambda self: self.status_code in (301, 308))

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"unexpected status {self.status_code}")

    def close(self):
        self.closed = True


def _chain(monkeypatch, hops: dict):
    """A requests.get that answers from a url -> response map, recording asks."""
    asked = []

    def fake_get(url, **kw):
        asked.append(url)
        assert kw.get("allow_redirects") is False, \
            "the hop loop must own the redirects, not requests"
        return hops[url]

    monkeypatch.setattr(report.requests, "get", fake_get)
    return asked


def test_a_redirect_to_the_metadata_address_is_refused(monkeypatch):
    start = "https://news.example.test/story"
    evil = "http://169.254.169.254/latest/meta-data/"
    asked = _chain(monkeypatch, {start: _Resp(302, location=evil)})
    monkeypatch.setattr(report.sources, "is_allowed",
                        lambda url, run=None: url == start)

    with pytest.raises(RuntimeError, match="non-allowlisted"):
        report._fetch(start)
    assert asked == [start], "the second hop must never reach the network"


def test_an_ordinary_redirect_is_followed_once_it_is_gated(monkeypatch):
    start = "https://news.example.test/story"
    final = "https://news.example.test/2026/story"
    _chain(monkeypatch, {start: _Resp(301, location=final),
                         final: _Resp(200, body=b"<p>the article</p>")})
    monkeypatch.setattr(report.sources, "is_allowed", lambda url, run=None: True)
    assert "the article" in report._fetch(start)


def test_a_relative_location_is_resolved_against_the_hop_it_came_from(monkeypatch):
    start = "https://news.example.test/a/story"
    asked = _chain(monkeypatch, {
        start: _Resp(302, location="/b/story"),
        "https://news.example.test/b/story": _Resp(200, body=b"<p>x</p>")})
    monkeypatch.setattr(report.sources, "is_allowed", lambda url, run=None: True)
    report._fetch(start)
    assert asked[-1] == "https://news.example.test/b/story"


def test_a_redirect_loop_ends(monkeypatch):
    a, b = "https://a.example.test/", "https://b.example.test/"
    _chain(monkeypatch, {a: _Resp(302, location=b), b: _Resp(302, location=a)})
    monkeypatch.setattr(report.sources, "is_allowed", lambda url, run=None: True)
    with pytest.raises(RuntimeError, match="too many redirects"):
        report._fetch(a)


def test_the_body_is_cut_at_the_ceiling(monkeypatch):
    # An origin that streams for ever must cost one story, not the machine:
    # these fetches run several to a thread pool.
    url = "https://news.example.test/huge"
    monkeypatch.setattr(config, "MAX_ARTICLE_BYTES", 1000)
    _chain(monkeypatch, {url: _Resp(200, body=b"x" * 50_000)})
    monkeypatch.setattr(report.sources, "is_allowed", lambda url, run=None: True)
    assert len(report._fetch(url)) == 1000


def test_the_image_fetch_is_gated_the_same_way(monkeypatch):
    # A redirecting <img src> reaches an unjudged address as easily as a link.
    start = "https://cdn.example.test/hero.png"
    _chain(monkeypatch, {start: _Resp(302, location="http://10.0.0.5/x.png")})
    monkeypatch.setattr(report.sources, "is_allowed",
                        lambda url, run=None: url == start)
    with pytest.raises(RuntimeError, match="non-allowlisted"):
        report._fetched_dimensions(start)
