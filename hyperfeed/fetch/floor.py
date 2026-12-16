"""The safety floor for every URL HyperFeed fetches. Pure functions, no I/O.

Two questions, both arithmetic, neither ever put to a model:

* ``check_url``: may this URL be fetched at all? Scheme, userinfo, port, and a
  hostname that is a real public DNS name (never an IP literal in any spelling,
  never a private/special-use suffix, always with a registrable domain).
* ``check_addresses``: is every address that name resolved to a public one?
  All-or-nothing: a name that answers with ONE private address is refused,
  because the caller must never be able to land on it.

The URLs judged here come from pages nobody here controls (v1: a poisoned link
would otherwise talk a judge into fetching 169.254.169.254). Reputation is a
separate, later question; this module only says what can never be fetched.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from functools import lru_cache

import httpx
from publicsuffixlist import PublicSuffixList

from hyperfeed import config

DEFAULT_PORTS = {"http": 80, "https": 443}

# Suffixes that are never the open web, whatever the public suffix list says.
# Several (.local, .internal, .lan) are already absent from the PSL and fail
# that test too; listing them here keeps the refusal reason readable and
# survives a PSL update that adds one.
BLOCKED_SUFFIXES = (
    "localhost",
    "localdomain",
    "local",
    "internal",
    "intranet",
    "lan",
    "home",
    "corp",
    "private",
    "arpa",  # home.arpa, in-addr.arpa, ip6.arpa
    "test",
    "example",
    "invalid",
    "onion",
    "alt",
    "tailde9d6d.ts.net",  # this tailnet, ahead of ts.net so the refusal names it
    "ts.net",  # Tailscale MagicDNS
    "beta.tailscale.net",  # older MagicDNS suffix
)

# Networks refused even if Python's is_global were to call them public.
# 100.64/10 (CGNAT, Tailscale's v4 range) is already non-global in Python and
# is listed anyway: the tailnet is the one private network this host is sure
# to be on.
BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/96",  # IPv4-compatible (deprecated); Python calls ::7f00:1 global
        "::ffff:0:0/96",  # IPv4-mapped: judged by unwrapping, never as itself
        "64:ff9b:1::/48",  # local-use NAT64
        "100::/64",
        "2001::/32",  # Teredo: never a news site, refused outright
        "2001:db8::/32",
        "2002::/16",  # 6to4: deprecated, refused outright
        "fc00::/7",
        "fd7a:115c:a1e0::/48",  # Tailscale IPv6
        "fe80::/10",
        "fec0::/10",
        "ff00::/8",
    )
)

NAT64_WKP = ipaddress.ip_network("64:ff9b::/96")

_LABEL = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$")
_NUMERIC_PART = re.compile(r"^(?:0x[0-9a-f]*|[0-9]+)$")


class Refused(ValueError):
    """The fetch is refused by policy. ``reason`` says why, for the log."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CheckedURL:
    url: str  # normalised: lowercase IDNA host, no userinfo, no fragment
    scheme: str
    host: str  # IDNA (ASCII), lowercase, no trailing dot
    port: int  # always explicit
    target: str  # raw path + query, as sent on the request line
    registrable_domain: str

    @property
    def host_header(self) -> str:
        if self.port == DEFAULT_PORTS[self.scheme]:
            return self.host
        return f"{self.host}:{self.port}"


@lru_cache(maxsize=1)
def _psl() -> PublicSuffixList:
    return PublicSuffixList()


def _looks_like_ip(host: str) -> bool:
    """True for an IP literal in ANY spelling a resolver or browser accepts."""
    if ":" in host or "[" in host or "]" in host:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    try:
        socket.inet_aton(host)  # 127.1, 2130706433, 0x7f000001, 0177.0.0.1
        return True
    except OSError:
        pass
    parts = host.split(".")
    if len(parts) <= 4 and all(_NUMERIC_PART.match(p) for p in parts):
        return True
    # WHATWG: a host whose last label is numeric is parsed as IPv4.
    return bool(_NUMERIC_PART.match(parts[-1]))


def registrable_domain(host: str) -> str | None:
    """The registrable domain per the public suffix list: www.bbc.co.uk -> bbc.co.uk.

    None for a bare public suffix (co.uk), an unknown TLD, or a single label.
    """
    host = host.strip().rstrip(".").lower()
    if not host or "." not in host:
        return None
    return _psl().privatesuffix(host, accept_unknown=False)


def check_host(host: str) -> tuple[str, str]:
    """Validate an (already IDNA-encoded) hostname. Returns (host, registrable)."""
    host = host.lower()
    if host.endswith("."):
        host = host[:-1]
    if not host:
        raise Refused("empty host")
    if _looks_like_ip(host):
        raise Refused(f"IP literal host {host!r}: hostnames only")
    if len(host) > 253:
        raise Refused("host too long")
    labels = host.split(".")
    for label in labels:
        if not _LABEL.match(label):
            raise Refused(f"invalid host label {label!r} in {host!r}")
    if len(labels) < 2:
        raise Refused(f"single-label host {host!r}")
    for suffix in BLOCKED_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            raise Refused(f"non-public suffix .{suffix} in {host!r}")
    if _psl().publicsuffix(host, accept_unknown=False) is None:
        raise Refused(f"no public suffix for {host!r}")
    reg = registrable_domain(host)
    if reg is None:
        raise Refused(f"no registrable domain for {host!r}")
    return host, reg


def check_url(url: str) -> CheckedURL:
    """Refuse anything but an http(s) URL on an allowed port naming a public host."""
    if not isinstance(url, str):
        raise Refused("URL is not a string")
    if any(c in url for c in "\x00\r\n\t\\"):
        raise Refused("control character or backslash in URL")
    try:
        parsed = httpx.URL(url.strip())
    except Exception as e:  # httpx.InvalidURL and friends
        raise Refused(f"unparseable URL: {e}") from None
    scheme = parsed.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise Refused(f"scheme {scheme!r} not allowed")
    if parsed.userinfo:
        raise Refused("credentials in URL")
    try:
        raw_host = parsed.raw_host.decode("ascii")
    except UnicodeDecodeError:
        raise Refused("host is not IDNA-encodable") from None
    host, reg = check_host(raw_host)
    port = parsed.port if parsed.port is not None else DEFAULT_PORTS[scheme]
    if port not in config.FETCH_PORTS:
        raise Refused(f"port {port} not allowed")
    target = parsed.raw_path.decode("ascii") or "/"
    netloc = host if port == DEFAULT_PORTS[scheme] else f"{host}:{port}"
    return CheckedURL(
        url=f"{scheme}://{netloc}{target}",
        scheme=scheme,
        host=host,
        port=port,
        target=target,
        registrable_domain=reg,
    )


def _address_problem(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """Why this address may not be fetched from, or None if it may."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            inner = _address_problem(ip.ipv4_mapped)
            return inner and f"IPv4-mapped {ip}: {inner}"
        if ip in NAT64_WKP:  # DNS64 networks answer public sites this way
            inner = _address_problem(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
            return inner and f"NAT64 {ip}: {inner}"
        if ip.scope_id:
            return f"{ip} carries a zone id"
    for net in BLOCKED_NETWORKS:
        if ip.version == net.version and ip in net:
            return f"{ip} is in blocked network {net}"
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return f"{ip} is multicast/reserved/unspecified"
    if ip.is_loopback or ip.is_link_local or ip.is_private:
        return f"{ip} is loopback/link-local/private"
    if not ip.is_global:
        return f"{ip} is not globally routable"
    return None


def check_addresses(host: str, addrs) -> str:
    """Return the first address to connect to, or raise if ANY address is disallowed."""
    addrs = list(addrs)
    if not addrs:
        raise Refused(f"{host!r} resolved to no addresses")
    checked = []
    for a in addrs:
        try:
            ip = ipaddress.ip_address(str(a))
        except ValueError:
            raise Refused(f"{host!r} resolved to unparseable address {a!r}") from None
        problem = _address_problem(ip)
        if problem:
            raise Refused(f"{host!r} resolves to a disallowed address: {problem}")
        checked.append(ip)
    return str(checked[0])


if __name__ == "__main__":
    for u in ["https://www.bbc.co.uk/news", "http://169.254.169.254/", "http://127.1/",
              "https://rack1.tailde9d6d.ts.net/", "https://example.com:22/"]:
        try:
            c = check_url(u)
            print(f"ALLOW  {u} -> {c.url} [{c.registrable_domain}]")
        except Refused as e:
            print(f"REFUSE {u}: {e.reason}")
    for host, addrs in [("example.com", ["93.184.215.14"]),
                        ("mixed.example.com", ["93.184.215.14", "10.0.0.1"]),
                        ("x.nip.io", ["127.0.0.1"])]:
        try:
            print(f"ALLOW  {host} {addrs} -> {check_addresses(host, addrs)}")
        except Refused as e:
            print(f"REFUSE {host} {addrs}: {e.reason}")
