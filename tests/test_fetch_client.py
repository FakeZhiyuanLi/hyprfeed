"""The safe fetcher, offline: a fake resolver and httpx.MockTransport stand in
for DNS and the network. One live test fetches https://example.com/."""

from __future__ import annotations

import gzip
import time
import zlib

import httpcore
import httpx
import pytest

from hyperfeed import config
from hyperfeed.fetch import client as client_mod
from hyperfeed.fetch.client import (
    FetchError,
    TooLarge,
    TooManyRedirects,
    _DeadlineStream,
    _PinnedBackend,
    _pinned_transport,
    fetch,
)
from hyperfeed.fetch.floor import Refused

PUBLIC = "93.184.215.14"
PUBLIC_2 = "151.101.0.81"


def resp(status, body=b"", headers=None, *, length=True):
    """A response that STREAMS like a real transport's. httpx.Response(content=bytes)
    reads itself eagerly, which would hide every streaming guard under test."""
    headers = dict(headers or {})
    if length:
        headers.setdefault("content-length", str(len(body)))
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


class IterStream(httpx.SyncByteStream):
    def __init__(self, it):
        self.it = it

    def __iter__(self):
        yield from self.it


def make_resolver(table):
    calls = []

    def resolver(host, port):
        calls.append((host, port))
        return table[host]

    resolver.calls = calls
    return resolver


class Recorder:
    """A MockTransport handler that records every request it was sent."""

    def __init__(self, respond):
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    @property
    def transport(self):
        return httpx.MockTransport(self)


def test_connects_to_checked_ip_with_host_header_and_sni():
    rec = Recorder(lambda r: resp(200, b"<html>ok</html>",
                                            headers={"content-type": "text/html"}))
    res = make_resolver({"news.example.com": [PUBLIC]})
    out = fetch("https://news.example.com/a/b?c=1#frag", resolver=res, transport=rec.transport)
    (req,) = rec.requests
    assert req.url.host == PUBLIC  # pinned: the IP that was checked
    assert req.url.scheme == "https" and req.url.raw_path == b"/a/b?c=1"
    assert req.headers["host"] == "news.example.com"
    assert req.headers.get_list("host") == ["news.example.com"]  # one Host, not IP + name
    assert req.extensions["sni_hostname"] == "news.example.com"
    assert req.headers["user-agent"] == config.FETCH_USER_AGENT
    assert "authorization" not in req.headers and "cookie" not in req.headers
    assert res.calls == [("news.example.com", 443)]
    assert out.status == 200 and out.body == b"<html>ok</html>"
    assert out.final_url == "https://news.example.com/a/b?c=1"
    assert out.headers["content-type"] == "text/html"
    assert [(h.url, h.status, h.address) for h in out.hops] == [
        ("https://news.example.com/a/b?c=1", 200, PUBLIC)]


def test_ipv6_address_is_pinned_too():
    v6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"
    rec = Recorder(lambda r: resp(200, b"x"))
    fetch("http://example.com/", resolver=make_resolver({"example.com": [v6]}),
          transport=rec.transport)
    assert rec.requests[0].url.host == v6
    assert rec.requests[0].headers["host"] == "example.com"


def test_redirect_to_metadata_ip_is_refused_at_the_hop():
    rec = Recorder(lambda r: resp(302, headers={"location": "http://169.254.169.254/latest/meta-data/"}))
    with pytest.raises(Refused, match="IP literal"):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)
    assert len(rec.requests) == 1  # the metadata address was never contacted


def test_redirect_to_name_resolving_private_is_refused_at_the_hop():
    rec = Recorder(lambda r: resp(301, headers={"location": "https://evil.example.net/"}))
    res = make_resolver({"example.com": [PUBLIC], "evil.example.net": [PUBLIC_2, "10.0.0.5"]})
    with pytest.raises(Refused, match="10.0.0.5"):
        fetch("https://example.com/", resolver=res, transport=rec.transport)
    assert len(rec.requests) == 1
    assert res.calls == [("example.com", 443), ("evil.example.net", 443)]


def test_redirect_to_tailnet_is_refused():
    rec = Recorder(lambda r: resp(307, headers={"location": "http://rack1.tailde9d6d.ts.net:8187/"}))
    with pytest.raises(Refused):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)
    assert len(rec.requests) == 1


def test_relative_redirect_is_followed_and_rechecked():
    def respond(r):
        if r.url.raw_path == b"/old":
            return resp(301, headers={"location": "/new#x"})
        return resp(200, b"new")

    rec = Recorder(respond)
    res = make_resolver({"example.com": [PUBLIC]})
    out = fetch("https://example.com/old", resolver=res, transport=rec.transport)
    assert out.body == b"new" and out.final_url == "https://example.com/new"
    assert [h.status for h in out.hops] == [301, 200]
    assert len(res.calls) == 2  # resolved and checked again on the second hop


def test_cross_host_redirect_pins_the_new_host():
    def respond(r):
        if r.headers["host"] == "a.example.com":
            return resp(302, headers={"location": "https://b.example.org/x"})
        return resp(200, b"b")

    rec = Recorder(respond)
    res = make_resolver({"a.example.com": [PUBLIC], "b.example.org": [PUBLIC_2]})
    out = fetch("https://a.example.com/", resolver=res, transport=rec.transport)
    assert [r.url.host for r in rec.requests] == [PUBLIC, PUBLIC_2]
    assert rec.requests[1].extensions["sni_hostname"] == "b.example.org"
    assert out.final_url == "https://b.example.org/x"


def test_redirect_chain_at_limit_is_followed():
    def respond(r):
        n = int(r.url.raw_path.decode().strip("/") or 0)
        if n < config.FETCH_MAX_REDIRECTS:
            return resp(302, headers={"location": f"/{n + 1}"})
        return resp(200, b"end")

    rec = Recorder(respond)
    out = fetch("https://example.com/0", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.body == b"end"
    assert len(out.hops) == config.FETCH_MAX_REDIRECTS + 1


def test_redirect_chain_over_limit_is_refused():
    def respond(r):
        n = int(r.url.raw_path.decode().strip("/") or 0)
        return resp(302, headers={"location": f"/{n + 1}"})

    rec = Recorder(respond)
    with pytest.raises(TooManyRedirects):
        fetch("https://example.com/0", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)
    assert len(rec.requests) == config.FETCH_MAX_REDIRECTS + 1
    assert issubclass(TooManyRedirects, Refused)


def test_redirect_loop_is_refused():
    rec = Recorder(lambda r: resp(302, headers={"location": "/"}))
    with pytest.raises(TooManyRedirects):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)


def test_oversized_body_without_length_is_cut_and_refused():
    streamed = []

    def chunks():
        for _ in range(1000):
            streamed.append(1)
            yield b"x" * 1024

    rec = Recorder(lambda r: httpx.Response(200, stream=IterStream(chunks())))
    with pytest.raises(TooLarge):
        fetch("https://example.com/", max_bytes=10_000,
              resolver=make_resolver({"example.com": [PUBLIC]}), transport=rec.transport)
    assert len(streamed) < 20  # stopped reading, did not drain 1 MB
    assert issubclass(TooLarge, Refused)


def test_declared_oversized_body_is_refused_before_reading():
    rec = Recorder(lambda r: resp(200, b"x" * 20_000))
    with pytest.raises(TooLarge, match="content-length"):
        fetch("https://example.com/", max_bytes=10_000,
              resolver=make_resolver({"example.com": [PUBLIC]}), transport=rec.transport)


def test_body_exactly_at_limit_is_accepted():
    rec = Recorder(lambda r: resp(200, b"x" * 10_000))
    out = fetch("https://example.com/", max_bytes=10_000,
                resolver=make_resolver({"example.com": [PUBLIC]}), transport=rec.transport)
    assert len(out.body) == 10_000


def test_gzip_body_is_decoded():
    payload = b"<html>" + b"news " * 1000 + b"</html>"
    rec = Recorder(lambda r: resp(200, gzip.compress(payload),
                                            headers={"content-encoding": "gzip"}))
    out = fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.body == payload
    assert rec.requests[0].headers["accept-encoding"] == "gzip, deflate"


@pytest.mark.parametrize("wbits", [zlib.MAX_WBITS, -zlib.MAX_WBITS])
def test_deflate_wrapped_and_raw_are_decoded(wbits):
    payload = b"hello deflate " * 200
    c = zlib.compressobj(wbits=wbits)
    body = c.compress(payload) + c.flush()
    rec = Recorder(lambda r: resp(200, body,
                                            headers={"content-encoding": "deflate"}))
    out = fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.body == payload


def test_gzip_bomb_is_refused_on_decoded_size():
    bomb = gzip.compress(b"\0" * 50_000_000)  # ~50 KB on the wire
    assert len(bomb) < 100_000
    rec = Recorder(lambda r: resp(200, bomb,
                                            headers={"content-encoding": "gzip"}))
    with pytest.raises(TooLarge, match="decoded"):
        fetch("https://example.com/", max_bytes=1_000_000,
              resolver=make_resolver({"example.com": [PUBLIC]}), transport=rec.transport)


def test_unadvertised_encoding_is_an_error():
    rec = Recorder(lambda r: resp(200, b"\x00\x01",
                                            headers={"content-encoding": "br"}))
    with pytest.raises(FetchError, match="content-encoding"):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)


def test_corrupt_gzip_is_an_error():
    rec = Recorder(lambda r: resp(200, b"not gzip at all",
                                            headers={"content-encoding": "gzip"}))
    with pytest.raises(FetchError, match="corrupt"):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)


def test_initial_url_is_checked_before_resolving():
    res = make_resolver({})
    with pytest.raises(Refused):
        fetch("http://localhost/", resolver=res, transport=Recorder(lambda r: None).transport)
    assert res.calls == []


def test_name_resolving_to_loopback_is_never_contacted():
    rec = Recorder(lambda r: resp(200))
    with pytest.raises(Refused):
        fetch("https://127.0.0.1.nip.io/", resolver=make_resolver({"127.0.0.1.nip.io": ["127.0.0.1"]}),
              transport=rec.transport)
    assert rec.requests == []


def test_transport_errors_become_fetch_error():
    def boom(r):
        raise httpx.ConnectTimeout("slow", request=r)

    with pytest.raises(FetchError, match="timeout"):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=httpx.MockTransport(boom))


def test_non_2xx_is_returned_not_raised():
    rec = Recorder(lambda r: resp(404, b"gone"))
    out = fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.status == 404 and out.body == b"gone"


def test_redirect_without_location_is_returned():
    rec = Recorder(lambda r: resp(302, b""))
    out = fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.status == 302 and len(rec.requests) == 1



def test_dns_rebinding_between_hops_is_refused():
    """Same name, public on the first lookup, loopback on the second."""
    answers = iter([[PUBLIC], ["127.0.0.1"]])
    calls = []

    def resolver(host, port):
        calls.append(host)
        return next(answers)

    rec = Recorder(lambda r: resp(302, headers={"location": "/again"}))
    with pytest.raises(Refused, match="127.0.0.1"):
        fetch("https://example.com/", resolver=resolver, transport=rec.transport)
    assert calls == ["example.com", "example.com"] and len(rec.requests) == 1


def test_truncated_gzip_is_an_error_not_a_partial_page():
    full = gzip.compress(b"<html>" + b"story " * 2000 + b"</html>")
    rec = Recorder(lambda r: resp(200, full[: len(full) // 2],
                                  headers={"content-encoding": "gzip"}))
    with pytest.raises(FetchError, match="truncated"):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)


def test_multi_member_gzip_is_decoded_whole():
    body = gzip.compress(b"first ") + gzip.compress(b"second")
    rec = Recorder(lambda r: resp(200, body, headers={"content-encoding": "gzip"}))
    out = fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.body == b"first second"


def test_multi_member_gzip_bomb_is_still_capped():
    member = gzip.compress(b"\0" * 400_000)
    rec = Recorder(lambda r: resp(200, member * 5, headers={"content-encoding": "gzip"}))
    with pytest.raises(TooLarge, match="decoded"):
        fetch("https://example.com/", max_bytes=1_000_000,
              resolver=make_resolver({"example.com": [PUBLIC]}), transport=rec.transport)


def test_empty_gzip_labelled_body_is_empty_not_truncated():
    rec = Recorder(lambda r: resp(200, b"", headers={"content-encoding": "gzip"}))
    out = fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
                transport=rec.transport)
    assert out.body == b""


# --- The real httpx/httpcore stack, offline: a fake socket under the pinned backend.
# MockTransport replaces the whole transport, so the tests above cannot see
# what address a real connection goes to; these can.

class FakeStream(httpcore.NetworkStream):
    def __init__(self, reply: bytes, *, trickle: float = 0.0):
        self.reply = reply
        self.trickle = trickle
        self.written = b""
        self.read_timeouts = []

    def read(self, max_bytes, timeout=None):
        self.read_timeouts.append(timeout)
        if self.trickle:
            self.started = getattr(self, "started", None) or time.monotonic()
            if time.monotonic() - self.started > 3:  # fail, rather than hang the suite
                raise AssertionError("still trickling after 3s: no total deadline")
            if timeout is not None and timeout < self.trickle:
                time.sleep(max(timeout, 0))
                raise httpcore.ReadTimeout("fake socket timed out")
            time.sleep(self.trickle)
            out, self.reply = self.reply[:1], self.reply[1:]
            return out
        out, self.reply = self.reply[:max_bytes], self.reply[max_bytes:]
        return out

    def write(self, buffer, timeout=None):
        self.written += buffer

    def close(self):
        pass

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        raise AssertionError("plain http in these tests")

    def get_extra_info(self, info):
        return None


class FakeBackend(httpcore.NetworkBackend):
    stream: FakeStream = None
    connects: list = []

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        FakeBackend.connects.append((host, port, timeout))
        return FakeBackend.stream

    def sleep(self, seconds):
        pass


@pytest.fixture
def fake_socket(monkeypatch):
    """Route _PinnedBackend's real-socket layer to FakeBackend."""
    FakeBackend.connects = []
    monkeypatch.setattr(httpcore, "SyncBackend", FakeBackend)
    return FakeBackend


def test_real_stack_connects_only_to_the_checked_ip(fake_socket):
    fake_socket.stream = FakeStream(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    out = fetch("http://news.example.com/a?b=1",
                resolver=make_resolver({"news.example.com": [PUBLIC]}))
    assert out.body == b"ok" and out.status == 200
    (host, port, timeout), = fake_socket.connects
    assert (host, port) == (PUBLIC, 80)
    assert 0 < timeout <= config.FETCH_TIMEOUT_SECONDS
    sent = fake_socket.stream.written.decode("latin-1")
    assert sent.startswith("GET /a?b=1 HTTP/1.1\r\n")
    assert sent.lower().count("\r\nhost:") == 1
    assert "\r\nHost: news.example.com\r\n" in sent
    assert f"\r\nUser-Agent: {config.FETCH_USER_AGENT}\r\n" in sent


def test_real_transport_carries_the_pinned_backend():
    t = _pinned_transport(PUBLIC, 443, time.monotonic() + 5)
    assert isinstance(t._pool._network_backend, _PinnedBackend)
    assert t._pool._ssl_context.verify_mode.name == "CERT_REQUIRED"
    assert t._pool._ssl_context.check_hostname is True


@pytest.mark.parametrize("host, port", [
    ("10.0.0.1", 443), ("169.254.169.254", 80), (PUBLIC, 22), ("example.com", 443),
])
def test_pinned_backend_refuses_any_other_socket(fake_socket, host, port):
    backend = _PinnedBackend(PUBLIC, 443, time.monotonic() + 5)
    with pytest.raises(Refused):
        backend.connect_tcp(host, port, timeout=5)
    with pytest.raises(Refused):
        backend.connect_unix_socket("/var/run/docker.sock")
    assert fake_socket.connects == []


def test_pinned_backend_accepts_other_spelling_of_same_ipv6(fake_socket):
    fake_socket.stream = FakeStream(b"")
    backend = _PinnedBackend("2606:2800:21f:cb07:6820:80da:af6b:8b2c", 443, time.monotonic() + 5)
    backend.connect_tcp("2606:2800:021f:cb07:6820:80da:af6b:8b2c", 443, timeout=5)
    assert len(fake_socket.connects) == 1


def test_deadline_clamps_every_socket_operation():
    inner = FakeStream(b"abc")
    s = _DeadlineStream(inner, time.monotonic() + 2)
    s.read(10, timeout=20)
    assert 0 < inner.read_timeouts[-1] <= 2
    expired = _DeadlineStream(FakeStream(b"abc"), time.monotonic() - 1)
    with pytest.raises(httpcore.ReadTimeout):
        expired.read(10, timeout=20)
    with pytest.raises(httpcore.WriteTimeout):
        expired.write(b"x", timeout=20)
    with pytest.raises(httpcore.ConnectTimeout):
        expired.start_tls(None, "example.com", timeout=20)


def test_trickled_headers_hit_the_total_deadline(fake_socket, monkeypatch):
    """One header byte at a time, each well inside the per-read timeout, forever."""
    monkeypatch.setattr(client_mod, "FETCH_TOTAL_SECONDS", 0.5)
    fake_socket.stream = FakeStream(b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 100_000, trickle=0.02)
    started = time.monotonic()
    with pytest.raises(FetchError, match="timeout"):
        fetch("http://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}))
    assert time.monotonic() - started < 3


def test_trickled_body_hits_the_total_deadline(monkeypatch):
    monkeypatch.setattr(client_mod, "FETCH_TOTAL_SECONDS", 0.3)

    def slow():
        while True:
            time.sleep(0.05)
            yield b"x"

    rec = Recorder(lambda r: httpx.Response(200, stream=IterStream(slow())))
    with pytest.raises(FetchError, match="in total"):
        fetch("https://example.com/", resolver=make_resolver({"example.com": [PUBLIC]}),
              transport=rec.transport)


@pytest.mark.live
def test_live_example_com():
    out = fetch("https://example.com/")
    assert out.status == 200
    assert b"Example Domain" in out.body
    assert out.final_url == "https://example.com/"
    assert len(out.hops) == 1 and out.hops[0].address


@pytest.mark.live
@pytest.mark.parametrize("url", ["https://wrong.host.badssl.com/", "https://self-signed.badssl.com/"])
def test_live_bad_certificates_are_refused(url):
    """Pinning sends the IP on the URL; the certificate must still be checked
    against the HOSTNAME (SNI) and a trusted chain."""
    # Match the reason: a reset or DNS failure would otherwise pass vacuously.
    # badssl.com resets connections when hit repeatedly; that proves nothing
    # either way, so it skips rather than passes.
    with pytest.raises(FetchError) as info:
        fetch(url)
    if "CERTIFICATE_VERIFY_FAILED" not in str(info.value):
        pytest.skip(f"badssl.com did not complete a handshake: {info.value}")
