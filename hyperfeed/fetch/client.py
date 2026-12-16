"""The safe fetcher: the ONLY path from HyperFeed to the open web.

Every hop of every fetch runs the full floor:

    check_url -> resolve -> check_addresses -> connect to THAT address

The connection is pinned to the address that was checked (the request URL
carries the IP; the Host header and TLS SNI carry the hostname, and the
certificate is verified against the hostname). Resolving once to check and
letting the HTTP library resolve again to connect is the DNS-rebinding hole
this exists to close. Under httpx, ``_PinnedBackend`` refuses any socket to
an address other than the checked one and holds every socket operation, TLS
handshake and response headers included, to one wall-clock deadline.

Redirects are followed BY HAND (v1 shipped a gate that judged only the first
address while requests.get followed a 302 to wherever it pointed). Bodies are
streamed and cut at ``max_bytes``, both on the wire and after decoding, so a
gzip bomb is refused rather than inflated. No proxy, .netrc or cookie jar is
consulted: ``trust_env=False`` and a fresh client per hop.

Two failure families, both meant to be caught by a caller that drops the story:
``Refused`` (policy said no, from floor or here) and ``FetchError`` (the
network or server failed).
"""

from __future__ import annotations

import ipaddress
import socket
import time
import zlib
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urljoin

import httpcore
import httpx

from hyperfeed import config
from hyperfeed.fetch.floor import CheckedURL, Refused, check_addresses, check_url

# Wall-clock ceiling for one whole fetch, redirects included. config's timeout
# is per I/O operation, which a server trickling one byte per 19s never trips.
# Not in config.py (owned elsewhere); move it there if it ever needs tuning.
FETCH_TOTAL_SECONDS = 3 * config.FETCH_TIMEOUT_SECONDS

DEFAULT_ACCEPT = (
    "text/html,application/xhtml+xml,application/rss+xml,application/atom+xml,"
    "application/xml;q=0.9,*/*;q=0.5"
)
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ACCEPT_ENCODING = "gzip, deflate"  # only what _Decoder can cap

Resolver = Callable[[str, int], list[str]]


class FetchError(Exception):
    """The network or the server failed: timeout, TLS, reset, corrupt body."""


class TooManyRedirects(Refused):
    pass


class TooLarge(Refused):
    pass


@dataclass(frozen=True)
class Hop:
    url: str
    status: int
    address: str  # the checked IP the connection actually went to


@dataclass(frozen=True)
class FetchResult:
    final_url: str
    status: int
    headers: dict[str, str]  # lowercase names; repeated headers comma-joined
    body: bytes
    hops: tuple[Hop, ...] = field(default=())


def resolve(host: str, port: int) -> list[str]:
    """Every address the system resolver gives for host, in its order, deduplicated."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise FetchError(f"cannot resolve {host!r}: {e}") from None
    seen: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        addr = sockaddr[0]
        if addr not in seen:
            seen.append(addr)
    return seen


def _remaining(deadline: float, timeout: float | None, exc: type[Exception]) -> float:
    """The per-operation timeout, clamped so no single read outlives the deadline."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise exc(f"fetch exceeded {FETCH_TOTAL_SECONDS:.0f}s in total")
    return left if timeout is None else min(timeout, left)


class _DeadlineStream(httpcore.NetworkStream):
    """Every socket operation, headers and TLS included, is bounded by the
    fetch deadline. httpx's own timeout is per operation, so without this a
    server sending one header byte every 19s held a fetch open for hours: the
    body loop's deadline check never ran, because the headers never finished."""

    def __init__(self, inner: httpcore.NetworkStream, deadline: float):
        self._inner = inner
        self._deadline = deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, _remaining(self._deadline, timeout, httpcore.ReadTimeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, _remaining(self._deadline, timeout, httpcore.WriteTimeout))

    def close(self) -> None:
        self._inner.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        t = _remaining(self._deadline, timeout, httpcore.ConnectTimeout)
        return _DeadlineStream(self._inner.start_tls(ssl_context, server_hostname, t),
                               self._deadline)

    def get_extra_info(self, info: str):
        return self._inner.get_extra_info(info)


class _PinnedBackend(httpcore.NetworkBackend):
    """The socket layer under httpx for one hop: it connects to the checked
    address and nowhere else, and holds every operation to the deadline. The
    request URL already carries the IP; this is the belt to that braces, so a
    library that ever resolves or connects on its own is refused, not obeyed."""

    def __init__(self, address: str, port: int, deadline: float,
                 inner: httpcore.NetworkBackend | None = None):
        self._address = address
        self._port = port
        self._deadline = deadline
        self._inner = inner or httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            same = ipaddress.ip_address(host) == ipaddress.ip_address(self._address)
        except ValueError:  # a NAME reached the socket layer: never connect to it
            same = False
        if not same or port != self._port:
            raise Refused(f"connection to {host}:{port} is not the checked "
                          f"{self._address}:{self._port}")
        t = _remaining(self._deadline, timeout, httpcore.ConnectTimeout)
        stream = self._inner.connect_tcp(host, port, t, local_address, socket_options)
        return _DeadlineStream(stream, self._deadline)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise Refused("unix sockets are never fetched")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def _pinned_transport(address: str, port: int, deadline: float) -> httpx.HTTPTransport:
    """httpx's real transport with certificate AND hostname verification on,
    no env (proxies, SSL_CERT_FILE), no connect retries, over _PinnedBackend.

    httpx has no public hook for the network backend, so this sets the pool's
    attribute; tests/test_fetch_client.py asserts it took, and anything else
    raises rather than fetching without the guard."""
    transport = httpx.HTTPTransport(verify=True, trust_env=False, retries=0)
    pool = getattr(transport, "_pool", None)
    if type(pool) is not httpcore.ConnectionPool or not hasattr(pool, "_network_backend"):
        raise RuntimeError("httpx/httpcore internals changed: cannot pin the network backend")
    pool._network_backend = _PinnedBackend(address, port, deadline)
    return transport


class _Decoder:
    """Content-decoding with a hard cap on DECODED size (the bomb guard)."""

    def __init__(self, content_encoding: str, limit: int):
        enc = content_encoding.strip().lower()
        self.limit = limit
        self.total = 0
        self._z = None
        self._deflate_head = b""
        self._is_deflate = False
        self._is_gzip = False
        self._fed = False  # any compressed input at all (an empty body is not truncated)
        if enc in ("", "identity"):
            pass
        elif enc in ("gzip", "x-gzip"):
            self._is_gzip = True
            self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif enc == "deflate":
            self._is_deflate = True
        else:
            raise FetchError(f"unsupported content-encoding {content_encoding!r}")

    def _count(self, out: bytes) -> bytes:
        self.total += len(out)
        if self.total > self.limit:
            raise TooLarge(f"decoded body exceeds {self.limit} bytes")
        return out

    def feed(self, data: bytes) -> bytes:
        if self._is_deflate and self._z is None:
            # "deflate" is zlib-wrapped by the spec and raw in practice; sniff.
            self._deflate_head += data
            if len(self._deflate_head) < 2:
                return b""
            data, self._deflate_head = self._deflate_head, b""
            cmf, flg = data[0], data[1]
            wrapped = (cmf & 0x0F) == 8 and (cmf * 256 + flg) % 31 == 0
            self._z = zlib.decompressobj(zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS)
        if self._z is None:
            return self._count(data)
        out: list[bytes] = []
        while data:
            self._fed = True
            if self._z.eof:
                # Bytes after the end of the stream. gzip allows another member
                # (RFC 1952); anything else is not a body we can vouch for.
                if not self._is_gzip:
                    raise FetchError("data after the end of the deflate body")
                self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
            room = self.limit - self.total
            try:
                # max_length = room + 1: producing more than room means over the
                # cap (raised below), and the rest is never inflated.
                piece = self._z.decompress(data, room + 1)
            except zlib.error as e:
                raise FetchError(f"corrupt compressed body: {e}") from None
            out.append(self._count(piece))
            # Under the cap nothing is left in unconsumed_tail; after the end of
            # a member, what follows it is in unused_data.
            data = self._z.unused_data if self._z.eof else b""
        return b"".join(out)

    def finish(self) -> bytes:
        if self._deflate_head:  # a 1-byte deflate body: not a valid stream
            raise FetchError("truncated compressed body")
        if self._z is None or not self._fed:
            return b""
        try:
            out = self._count(self._z.flush(self.limit - self.total + 1))
        except zlib.error as e:
            raise FetchError(f"corrupt compressed body: {e}") from None
        if not self._z.eof:
            # A body cut short inside the compressed stream used to come back as
            # a silently partial page.
            raise FetchError("truncated compressed body")
        return out


def _pinned_request(client: httpx.Client, checked: CheckedURL, address: str,
                    accept: str) -> httpx.Request:
    url = httpx.URL(scheme=checked.scheme, host=address, port=checked.port,
                    raw_path=checked.target.encode("ascii"))
    headers = {
        "Host": checked.host_header,
        "User-Agent": config.FETCH_USER_AGENT,
        "Accept": accept,
        "Accept-Encoding": ACCEPT_ENCODING,
    }
    return client.build_request(
        "GET", url, headers=headers,
        extensions={"sni_hostname": checked.host},
    )


def _read_body(response: httpx.Response, max_bytes: int, deadline: float) -> bytes:
    declared = response.headers.get("content-length")
    if declared and declared.strip().isdigit() and int(declared) > max_bytes:
        raise TooLarge(f"declared content-length {declared} exceeds {max_bytes} bytes")
    decoder = _Decoder(response.headers.get("content-encoding", ""), max_bytes)
    raw_total = 0
    parts: list[bytes] = []
    for chunk in response.iter_raw():
        raw_total += len(chunk)
        if raw_total > max_bytes:
            raise TooLarge(f"body exceeds {max_bytes} bytes on the wire")
        if time.monotonic() > deadline:
            raise FetchError(f"fetch exceeded {FETCH_TOTAL_SECONDS:.0f}s in total")
        parts.append(decoder.feed(chunk))
    parts.append(decoder.finish())
    return b"".join(parts)


def fetch(
    url: str,
    *,
    max_bytes: int = config.FETCH_MAX_BYTES,
    accept: str = DEFAULT_ACCEPT,
    timeout: float = config.FETCH_TIMEOUT_SECONDS,
    resolver: Resolver | None = None,
    transport: httpx.BaseTransport | None = None,
) -> FetchResult:
    """GET url through the floor, following at most FETCH_MAX_REDIRECTS redirects.

    ``resolver`` and ``transport`` exist for tests; production passes neither.
    Raises Refused (incl. TooManyRedirects, TooLarge) or FetchError.
    """
    resolver = resolver or resolve
    deadline = time.monotonic() + FETCH_TOTAL_SECONDS
    hops: list[Hop] = []
    current = url
    while True:
        checked = check_url(current)
        address = check_addresses(checked.host, resolver(checked.host, checked.port))
        if time.monotonic() > deadline:
            raise FetchError(f"fetch exceeded {FETCH_TOTAL_SECONDS:.0f}s in total")
        # A fresh client per hop: no connection reused across hostnames (the
        # pool keys on the IP, and SNI belongs to the connection), no cookies.
        hop_transport = transport or _pinned_transport(address, checked.port, deadline)
        with httpx.Client(transport=hop_transport, trust_env=False, follow_redirects=False,
                          timeout=timeout) as client:
            request = _pinned_request(client, checked, address, accept)
            try:
                response = client.send(request, stream=True)
                try:
                    status = response.status_code
                    hops.append(Hop(checked.url, status, address))
                    location = response.headers.get("location")
                    if status in REDIRECT_STATUSES and location:
                        if len(hops) > config.FETCH_MAX_REDIRECTS:
                            raise TooManyRedirects(
                                f"more than {config.FETCH_MAX_REDIRECTS} redirects from {url}")
                        current = urljoin(checked.url, location.strip()).split("#", 1)[0]
                        continue
                    body = _read_body(response, max_bytes, deadline)
                    headers = {k.lower(): v for k, v in response.headers.items()}
                finally:
                    response.close()
            except httpx.TimeoutException as e:
                raise FetchError(f"timeout fetching {checked.url}: {type(e).__name__}") from None
            except httpx.HTTPError as e:
                raise FetchError(f"error fetching {checked.url}: {type(e).__name__}: {e}") from None
        return FetchResult(checked.url, status, headers, body, tuple(hops))


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "https://example.com/"
    for u in (target, "http://169.254.169.254/latest/meta-data/"):
        try:
            r = fetch(u)
            print(f"{u}: {r.status} {len(r.body)} bytes via {[h.address for h in r.hops]}"
                  f" final={r.final_url} type={r.headers.get('content-type')}")
        except Refused as e:
            print(f"{u}: REFUSED {e.reason}")
        except FetchError as e:
            print(f"{u}: FETCH ERROR {e}")
