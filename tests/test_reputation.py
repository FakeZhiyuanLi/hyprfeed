"""Fetch permission after the fixed allowlist.

The allowlist was six domains and dropped nearly every story a discovery
source surfaced — `report._fetch` refuses a non-allowlisted URL, `collect`
records the refusal as a dropped story, and the briefing quietly shrinks. A
model now judges whether a publisher is reputable, and the verdict is cached
per domain so the judgment is made once and can be read back.

WHAT THE MODEL DOES NOT DECIDE is where the request may go. The URLs being
judged come from pages nobody here controls — a link in someone's newsletter,
an entry in a feed — so a poisoned page that talks the judge into approving
`http://169.254.169.254/` would read cloud credentials. That floor is
arithmetic on the address, not an opinion about a brand.
"""

import pytest

from storage import runs, sources


@pytest.fixture(autouse=True)
def isolated_store(monkeypatch):
    """Verdicts go to an in-memory file, never the repo's sources.json.

    The first version of these tests wrote "venturebeat.com" into the real
    data file, which then made the caching test pass vacuously on the next
    run — the verdict it expected to be created was already there.
    """
    store = {"sources": runs.load_data_file("sources.json")["sources"]}
    monkeypatch.setattr(runs, "load_data_file", lambda name: store)
    monkeypatch.setattr(runs, "save_data_file",
                        lambda name, obj: store.update(obj))
    sources.forget_verdicts()
    yield
    sources.forget_verdicts()


# --- the deterministic floor ------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://localhost:4200/admin",
    "http://127.0.0.1/",
    "http://0.0.0.0/",
    "http://169.254.169.254/latest/meta-data/",   # cloud metadata
    "http://10.0.0.5/internal",
    "http://192.168.1.1/router",
    "http://172.16.0.9/",
    "http://[::1]/",
    "file:///etc/passwd",
    "ftp://example.com/x",
    "http://user:pw@example.com/",                # credentials in the URL
    "http://example.com:22/",                     # non-web port
])
def test_unsafe_targets_are_refused_without_asking_a_model(url, monkeypatch):
    def explode(*a, **kw):
        raise AssertionError("the model must never be consulted for these")
    monkeypatch.setattr(sources, "_judge_domain", explode)
    assert sources.is_allowed(url) is False


def test_a_public_url_is_not_refused_by_the_floor():
    assert sources._is_safe_target("https://venturebeat.com/ai/story") is True


# --- reputation, decided once per domain ------------------------------------

def test_a_configured_source_is_trusted_without_a_model_call(monkeypatch):
    def explode(*a, **kw):
        raise AssertionError("a configured source needs no judgment")
    monkeypatch.setattr(sources, "_judge_domain", explode)
    assert sources.is_allowed("https://openai.com/index/anything")


def test_an_unknown_publisher_is_judged_then_remembered(monkeypatch):
    calls = []

    def judge(domain, run=None):
        calls.append(domain)
        return {"reputable": True, "reason": "established tech publication"}

    monkeypatch.setattr(sources, "_judge_domain", judge)
    sources.forget_verdicts()
    assert sources.is_allowed("https://venturebeat.com/ai/one")
    assert sources.is_allowed("https://venturebeat.com/ai/two")
    assert calls == ["venturebeat.com"], "the verdict is cached per domain"


def test_a_publisher_judged_disreputable_is_refused(monkeypatch):
    monkeypatch.setattr(sources, "_judge_domain", lambda d, run=None: {
        "reputable": False, "reason": "content farm with no bylines"})
    sources.forget_verdicts()
    assert sources.is_allowed("https://contentfarm.example/ai") is False


def test_the_verdict_records_why_and_survives_a_reload(monkeypatch, tmp_path):
    monkeypatch.setattr(sources, "_judge_domain", lambda d, run=None: {
        "reputable": True, "reason": "peer-reviewed preprint server"})
    sources.forget_verdicts()
    sources.is_allowed("https://arxiv.org/abs/1234")
    verdict = sources.verdicts()["arxiv.org"]
    assert verdict["reputable"] is True
    assert "preprint" in verdict["reason"]
    assert verdict["decided_at"], "a verdict must carry when it was made"


def test_a_model_that_fails_denies_rather_than_admits(monkeypatch):
    # Fail CLOSED. An exception mid-judgment must not become permission:
    # the whole point of the gate is that an unvetted host is not fetched.
    def broken(domain, run=None):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(sources, "_judge_domain", broken)
    sources.forget_verdicts()
    assert sources.is_allowed("https://unknown.example/x") is False


# --- a verdict must name ONE publisher --------------------------------------
# `markrussinovich.github.io` was reduced to `github.io` and judged as if that
# were a publisher. It refused, which was harmless; had it allowed, every
# GitHub Pages site on the internet would have been permanently trusted by one
# verdict about a hosting suffix.

@pytest.mark.parametrize("host,expected", [
    ("markrussinovich.github.io", "markrussinovich.github.io"),
    ("someone.substack.com", "someone.substack.com"),
    ("roundup.blogspot.com", "roundup.blogspot.com"),
    ("writer.medium.com", "writer.medium.com"),
    ("app.vercel.app", "app.vercel.app"),
    ("blog.bytebytego.com", "bytebytego.com"),
    ("www.venturebeat.com", "venturebeat.com"),
    ("finance.yahoo.com", "yahoo.com"),
    ("arxiv.org", "arxiv.org"),
])
def test_a_multi_tenant_host_is_judged_as_itself(host, expected):
    assert sources._registrable(host) == expected


def test_two_tenants_of_one_host_get_separate_verdicts(monkeypatch):
    judged = []

    def judge(domain, run=None):
        judged.append(domain)
        return {"reputable": False, "reason": "personal blog"}

    monkeypatch.setattr(sources, "_judge_domain", judge)
    sources.forget_verdicts()
    sources.is_allowed("https://alice.github.io/post")
    sources.is_allowed("https://bob.github.io/post")
    assert judged == ["alice.github.io", "bob.github.io"], \
        "one tenant's verdict must not decide another's"


def test_the_judge_is_asked_at_zero_temperature(monkeypatch):
    # The same domain came back reputable in one probe and not in the next,
    # and a verdict is cached forever — so a coin flip becomes standing policy.
    seen = {}
    monkeypatch.setattr(sources.llm, "json_call",
                        lambda *a, **kw: seen.update(kw) or
                        {"reputable": True, "reason": "x"})
    sources._judge_domain("example.com")
    assert seen.get("temperature") == 0.0


# --- the floor is about where the request GOES ------------------------------
# The dot test was not a floor. `169-254-169-254.nip.io` is a public name whose
# whole purpose is to resolve to the cloud metadata address: it has a dot, so
# it passed the arithmetic, and a model's opinion of the "publisher" was the
# only thing left between a poisoned link and those credentials.

def _resolving_to(address):
    """A getaddrinfo that answers with one address, whatever it is asked."""
    return lambda host, *a, **kw: [(2, 1, 6, "", (address, 0))]


def test_a_name_resolving_to_the_metadata_address_is_refused(monkeypatch):
    monkeypatch.setattr(sources.socket, "getaddrinfo",
                        _resolving_to("169.254.169.254"))
    monkeypatch.setattr(sources, "_resolved", {})

    def explode(*a, **kw):
        raise AssertionError("the model must never be consulted for these")

    monkeypatch.setattr(sources, "_judge_domain", explode)
    assert sources.is_allowed("https://169-254-169-254.nip.io/latest/") is False


def test_a_name_resolving_inside_the_network_is_refused(monkeypatch):
    monkeypatch.setattr(sources.socket, "getaddrinfo", _resolving_to("10.0.0.5"))
    monkeypatch.setattr(sources, "_resolved", {})
    assert sources._is_safe_target("https://intranet.example.com/x") is False


def test_a_name_that_does_not_resolve_is_left_to_the_fetch(monkeypatch):
    # Refusing here protects nothing — the fetch cannot reach it either — and
    # it would take the gate down with the resolver, offline included.
    def fail(*a, **kw):
        raise sources.socket.gaierror("no such host")

    monkeypatch.setattr(sources.socket, "getaddrinfo", fail)
    monkeypatch.setattr(sources, "_resolved", {})
    assert sources._is_safe_target("https://venturebeat.com/ai/story") is True


def test_a_public_name_still_passes(monkeypatch):
    monkeypatch.setattr(sources.socket, "getaddrinfo", _resolving_to("93.184.216.34"))
    monkeypatch.setattr(sources, "_resolved", {})
    assert sources._is_safe_target("https://venturebeat.com/ai/story") is True


# --- discovery is not reputation --------------------------------------------

def test_the_newsletter_is_fetchable_as_discovery_without_a_verdict(monkeypatch):
    # TLDR is an aggregator, so `is_allowed` would rightly refuse it — and
    # gating discovery on that answer would silently switch discovery off.
    def explode(*a, **kw):
        raise AssertionError("discovery must not ask for a reputation verdict")

    monkeypatch.setattr(sources, "_judge_domain", explode)
    monkeypatch.setattr(sources.socket, "getaddrinfo", _resolving_to("93.184.216.34"))
    monkeypatch.setattr(sources, "_resolved", {})
    assert sources.is_discovery_target(sources.tldr_feed_url()) is True


@pytest.mark.parametrize("url", [
    "https://elsewhere.example/issue",     # not TLDR at all
    "http://169.254.169.254/latest/",      # the floor still applies first
    "http://tldr.tech:22/issue",           # a port a newsletter is not on
])
def test_discovery_refuses_anything_that_is_not_the_newsletter(url, monkeypatch):
    monkeypatch.setattr(sources.socket, "getaddrinfo", _resolving_to("93.184.216.34"))
    monkeypatch.setattr(sources, "_resolved", {})
    assert sources.is_discovery_target(url) is False
