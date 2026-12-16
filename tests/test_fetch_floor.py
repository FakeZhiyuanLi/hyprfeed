"""Adversarial table for the fetch floor. Offline: no resolver, no network."""

from __future__ import annotations

import pytest

from hyperfeed.fetch.floor import (
    Refused,
    check_addresses,
    check_host,
    check_url,
    registrable_domain,
)

REFUSED_URLS = [
    # IP literals, every spelling
    "http://127.0.0.1/",
    "http://2130706433/",
    "http://0x7f000001/",
    "http://0177.0.0.1/",
    "http://127.1/",
    "http://127.0.1/",
    "http://0x7f.0.0.1/",
    "http://017700000001/",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://[::ffff:7f00:1]/",
    "http://[fe80::1%25eth0]/",
    "http://169.254.169.254/latest/meta-data/",
    "http://100.100.100.100/",
    "http://100.64.0.1/",
    "http://10.0.0.1/",
    "http://192.168.1.1/",
    "http://172.16.0.1/",
    "http://[fd7a:115c:a1e0::1]/",
    "http://[2002:7f00:1::1]/",
    "http://[64:ff9b::7f00:1]/",
    "http://93.184.215.14/",  # even a public IP: hostnames only
    "http://8.8.8.8./",
    "http://example.123/",  # numeric last label parses as IPv4 in browsers
    # non-public names
    "http://localhost/",
    "http://localhost./",
    "http://LOCALHOST:80/",
    "http://foo.localhost/",
    "http://metadata.google.internal/computeMetadata/v1/",
    "http://metadata/",
    "http://intranet/",
    "http://printer.local/",
    "http://nas.lan/",
    "http://router.home.arpa/",
    "http://1.0.0.127.in-addr.arpa/",
    "http://anything.ts.net/",
    "http://rack1.tailde9d6d.ts.net:8187/",
    "https://rack1.tailde9d6d.ts.net/",
    "http://foo.test/",
    "http://foo.example/",
    "http://foo.invalid/",
    "http://abcdefghijklmnop.onion/",
    "http://foo.notarealtld/",
    "http://co.uk/",  # a bare public suffix has no registrable domain
    "http://com/",
    # credentials, ports, schemes
    "http://user:pass@example.com/",
    "http://user@example.com/",
    "http://example.com@169.254.169.254/",
    "http://example.com:22/",
    "http://example.com:8080/",
    "https://example.com:6443/",
    "file:///etc/passwd",
    "gopher://example.com/_GET",
    "ftp://example.com/",
    "javascript:alert(1)",
    "data:text/html,hi",
    "//example.com/",
    "example.com",
    # malformed hosts
    "http://exa%6dple.com/",
    "http://exa mple.com/",
    "http://-bad.example.com/",
    "http://example..com/",
    "http://example.com\\@evil.com/",
    "http://example.com\r\nHost: evil/",
    "http:///",
    "",
]


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_refused_urls(url):
    with pytest.raises(Refused) as info:
        check_url(url)
    assert info.value.reason  # every refusal says why


IP_LITERAL_URLS = [
    "http://127.0.0.1/", "http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/",
    "http://127.1/", "http://127.0.1/", "http://0x7f.0.0.1/", "http://017700000001/",
    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[::ffff:7f00:1]/",
    "http://169.254.169.254/", "http://100.100.100.100/", "http://100.64.0.1/",
    "http://10.0.0.1/", "http://192.168.1.1/", "http://172.16.0.1/",
    "http://[fd7a:115c:a1e0::1]/", "http://[2002:7f00:1::1]/", "http://[64:ff9b::7f00:1]/",
    "http://93.184.215.14/", "http://8.8.8.8./", "http://0/", "http://example.123/",
    "http://127\u30020\u30020\u30021/",  # ideographic full stops fold to dots
    "http://127\uff0e0\uff0e0\uff0e1/",
]


@pytest.mark.parametrize("url", IP_LITERAL_URLS)
def test_ip_literals_are_refused_as_ip_literals(url):
    """Refused for the RIGHT reason: several of these would also fail later
    tests (single label, no public suffix), which would hide a broken detector."""
    # httpx's parser itself rejects some spellings (0177.0.0.1) as an invalid
    # IPv4 address before the floor's detector sees them: same verdict.
    with pytest.raises(Refused, match="IP literal|Invalid IPv4 address"):
        check_url(url)


def test_tailnet_refusal_names_the_tailnet():
    with pytest.raises(Refused, match="tailde9d6d.ts.net"):
        check_url("https://rack1.tailde9d6d.ts.net/")


@pytest.mark.parametrize(
    "url, expected_url, host, port, reg",
    [
        ("https://example.com/", "https://example.com/", "example.com", 443, "example.com"),
        ("http://Example.COM", "http://example.com/", "example.com", 80, "example.com"),
        ("https://www.bbc.co.uk/news?x=1#frag", "https://www.bbc.co.uk/news?x=1",
         "www.bbc.co.uk", 443, "bbc.co.uk"),
        ("https://bbc.co.uk/", "https://bbc.co.uk/", "bbc.co.uk", 443, "bbc.co.uk"),
        ("https://example.com.:443/a", "https://example.com/a", "example.com", 443, "example.com"),
        ("http://example.com:443/", "http://example.com:443/", "example.com", 443, "example.com"),
        ("https://bücher.de/x", "https://xn--bcher-kva.de/x", "xn--bcher-kva.de", 443,
         "xn--bcher-kva.de"),
        ("https://user.github.io/post", "https://user.github.io/post", "user.github.io", 443,
         "user.github.io"),
        ("https://127-0-0-1.nip.io/", "https://127-0-0-1.nip.io/", "127-0-0-1.nip.io", 443,
         "nip.io"),  # allowed as a NAME; check_addresses is what refuses it
    ],
)
def test_allowed_urls(url, expected_url, host, port, reg):
    c = check_url(url)
    assert (c.url, c.host, c.port, c.registrable_domain) == (expected_url, host, port, reg)


def test_host_header_carries_nondefault_port():
    assert check_url("http://example.com:443/").host_header == "example.com:443"
    assert check_url("https://example.com/").host_header == "example.com"


@pytest.mark.parametrize(
    "host, reg",
    [("bbc.co.uk", "bbc.co.uk"), ("www.bbc.co.uk", "bbc.co.uk"), ("news.bbc.co.uk.", "bbc.co.uk"),
     ("a.b.example.com", "example.com"), ("co.uk", None), ("localhost", None),
     ("foo.internal", None), ("com", None)],
)
def test_registrable_domain(host, reg):
    assert registrable_domain(host) == reg


def test_check_host_normalises():
    assert check_host("WWW.Example.COM.") == ("www.example.com", "example.com")


REFUSED_ADDRS = [
    ["127.0.0.1"],
    ["::1"],
    ["169.254.169.254"],
    ["100.100.100.100"],  # Tailscale MagicDNS resolver
    ["100.64.0.1"],
    ["100.127.255.254"],
    ["10.0.0.1"],
    ["192.168.1.1"],
    ["172.16.0.1"],
    ["172.31.255.255"],
    ["0.0.0.0"],
    ["255.255.255.255"],
    ["224.0.0.1"],
    ["239.255.255.250"],
    ["240.0.0.1"],
    ["192.0.0.9"],  # Python calls this global; the /24 is still special-use
    ["198.18.0.1"],
    ["fd7a:115c:a1e0::1"],
    ["fd00::1"],
    ["fe80::1"],
    ["fe80::1%en0"],
    ["ff02::1"],
    ["::"],
    ["::ffff:127.0.0.1"],
    ["::ffff:169.254.169.254"],
    ["::7f00:1"],  # IPv4-compatible loopback; Python calls it global
    ["2002:7f00:1::1"],  # 6to4 of loopback
    ["2002:5db8:d70e::1"],  # 6to4 of a public address: 6to4 refused outright
    ["64:ff9b::7f00:1"],  # NAT64 of loopback; Python calls it global
    ["64:ff9b::a9fe:a9fe"],  # NAT64 of 169.254.169.254
    ["64:ff9b:1::5db8:d70e"],  # local-use NAT64
    ["2001:0:4136:e378:8000:63bf:3fff:fdd2"],  # Teredo
    ["2001:db8::1"],
    ["93.184.215.14", "10.0.0.1"],  # one public, one private: all-or-nothing
    ["10.0.0.1", "93.184.215.14"],
    ["2606:2800:21f:cb07:6820:80da:af6b:8b2c", "::1"],
    ["not-an-ip"],
    [],
]


@pytest.mark.parametrize("addrs", REFUSED_ADDRS)
def test_refused_addresses(addrs):
    with pytest.raises(Refused):
        check_addresses("example.com", addrs)


def test_nip_io_name_resolving_to_loopback_is_refused():
    c = check_url("https://127.0.0.1.nip.io/")  # the NAME is fine
    with pytest.raises(Refused, match="127.0.0.1"):
        check_addresses(c.host, ["127.0.0.1"])  # what it resolves to is not


@pytest.mark.parametrize(
    "addrs, first",
    [
        (["93.184.215.14"], "93.184.215.14"),
        (["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"], "93.184.215.14"),
        (["2606:2800:21f:cb07:6820:80da:af6b:8b2c"], "2606:2800:21f:cb07:6820:80da:af6b:8b2c"),
        (["::ffff:93.184.215.14"], "::ffff:93.184.215.14"),
        (["64:ff9b::5db8:d70e"], "64:ff9b::5db8:d70e"),  # DNS64 of a public address
        (["151.101.0.81", "151.101.64.81"], "151.101.0.81"),
    ],
)
def test_allowed_addresses(addrs, first):
    assert check_addresses("example.com", addrs) == first


def test_example_com_end_to_end_allowed():
    c = check_url("https://example.com/")
    assert check_addresses(c.host, ["93.184.215.14"]) == "93.184.215.14"
