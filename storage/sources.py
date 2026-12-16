"""The one place that decides whether a URL may be fetched.

TWO GATES, and only the second is a judgment.

The FLOOR is arithmetic on the address: scheme, credentials, port, and
whether the host is a private, loopback, link-local or metadata address. It
is not a matter of opinion and no model is consulted for it. The URLs judged
here come from pages nobody in this project controls — a link in someone
else's newsletter, an entry in a feed — so a page that talks a model into
approving http://169.254.169.254/ would be reading cloud credentials. A
deterministic check is the only one that cannot be argued out of a verdict.

REPUTATION is a judgment, and a model makes it: is this publisher one worth
stating facts from? The fixed six-domain allowlist that used to answer this
refused almost every story a discovery source turned up, and every new
publisher meant hand-editing a file.

A verdict is made ONCE PER DOMAIN and written back to sources.json with its
reason and date, so it is auditable, costs a handful of calls a week rather
than one per story, and can be corrected by editing a data file. It FAILS
CLOSED: an error mid-judgment denies, because an unvetted host must not be
fetched on the strength of a broken call.
"""

import datetime as _dt
import ipaddress
import socket
import threading
from urllib.parse import urlsplit

import logging

import config
from providers import llm
from storage import runs

# Hacker News is RANKING SIGNAL ONLY: its API may be fetched, but pages HN
# links to are subject to the same allowlist as everything else — facts come
# exclusively from allowlisted primary sources. The endpoint lives here (not
# in find.py) because this module decides what may be fetched.
_HN_API_BASE = "https://hacker-news.firebaseio.com/v0"

log = logging.getLogger(__name__)

# TLDR AI is a DISCOVERY source, exactly like Hacker News above: its issues
# say what happened, and the ARTICLES IT CITES are what gets fetched, vetted
# and quoted. Its endpoints live here because this module owns what may be
# fetched, and because domain literals belong in this file.
_TLDR_HOST = "tldr.tech"
_TLDR_RSS = "https://tldr.tech/api/rss/ai"


def tldr_feed_url() -> str:
    """The AI newsletter's feed. The /ai/archives PAGE renders stale — six
    weeks behind on the day this was written — so the feed is authoritative."""
    return _TLDR_RSS


def is_tldr_url(url: str) -> bool:
    """TLDR's own pages: fetchable as discovery, never a story's source."""
    host = (urlsplit(url or "").hostname or "").lower().rstrip(".")
    return host == _TLDR_HOST or host.endswith("." + _TLDR_HOST)


def is_discovery_target(url: str) -> bool:
    """May this URL be fetched as DISCOVERY — for what happened, not for facts?

    `find` read the newsletter's issue URL out of the newsletter's own feed
    and handed it to urlopen with nothing judging it, which is the one fetch
    in the pipeline that skipped this module entirely. It cannot go through
    `is_allowed`, because that asks REPUTATION — "may a briefing state facts
    from this publisher" — and the honest answer for an aggregator is no.
    That is why TLDR is a discovery source: the answer is no, and the stories
    it cites go through `is_allowed` on their own merits.

    So the floor applies, and identity replaces the judgment: the address
    must be safe AND must be TLDR's, which no redirect can talk it out of.
    """
    return _is_safe_target(url) and is_tldr_url(url)


_cache: list[dict] | None = None
_verdicts: dict | None = None
_verdict_lock = threading.Lock()


def hn_api_url(path: str) -> str:
    return f"{_HN_API_BASE}/{path}"


def all_sources() -> list[dict]:
    global _cache
    if _cache is None:
        data = runs.load_data_file(config.SOURCES_FILE)
        _cache = data["sources"]
        for entry in _cache:
            for field in ("domain", "feed_url", "name", "added_by", "added_at", "slot_yield"):
                if field not in entry:
                    raise ValueError(
                        f"source entry {entry.get('domain', '?')!r} missing {field!r}")
    return _cache


def reload() -> None:
    global _cache
    _cache = None


def allowed_domains() -> list[str]:
    return [s["domain"].lower() for s in all_sources()]


def feeds_for(niche_slug: str) -> list[str]:
    """Feed URLs belonging to one niche, in file order.

    Niche membership is a field on the source rather than a list in
    `niches.py`, so every domain in the tree appears exactly once — here, in
    the allowlist that also decides whether it may be fetched. A domain kept
    in two places is a domain that will eventually disagree with itself.

    Sources with no feed (an image CDN reachable only for fetching) carry
    feed_url=None and are skipped: they are fetch targets, never discovery
    targets.
    """
    return [s["feed_url"] for s in all_sources()
            if s.get("niche") == niche_slug and s.get("feed_url")]


def _is_public_address(address: str) -> bool:
    """Is this literal IP on the public internet?

    Arithmetic, and the same arithmetic whether the address came from the URL
    or from a DNS answer — which is the point: `169.254.169.254` and a name
    that resolves to it are one attack, so they get one test.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (parsed.is_private or parsed.is_loopback
                or parsed.is_link_local or parsed.is_reserved
                or parsed.is_multicast or parsed.is_unspecified)


# Answers cached for the process. A verdict about where a name points is worth
# holding: report fans stories out across threads, and every image on a page
# asks about the same host.
_resolved: dict[str, bool] = {}


def _resolves_publicly(host: str) -> bool:
    """Does every address this NAME resolves to sit on the public internet?

    THE DOT TEST WAS NOT A FLOOR. A host was accepted for containing a dot,
    so `169-254-169-254.nip.io` — a public name whose only job is to resolve
    to the cloud metadata address — passed the arithmetic and left a model's
    opinion of the "publisher" as the only thing between a poisoned link and
    the credentials on that address. Resolution is what makes the check about
    where the request actually goes.

    A name that does not resolve is NOT refused: the fetch that follows
    cannot reach it either, so nothing is protected by failing here, and
    failing would take the gate down with the resolver — including offline,
    where the test suite runs.

    This narrows the window rather than closing it: the name is resolved
    again when the connection is made, so a record that changes between the
    two answers is not caught here. Pinning the checked address for the
    connection is the only complete fix and it costs TLS name verification;
    re-gating every redirect hop (see `stages/report.py`) is what makes the
    remaining window a single unresolved lookup rather than an open door.
    """
    cached = _resolved.get(host)
    if cached is not None:
        return cached
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError) as e:
        # Deliberately NOT cached: a resolver failure is a fact about this
        # moment, not a verdict about the host.
        log.info("could not resolve %s (%s); leaving it to the fetch", host, e)
        return True
    ok = all(_is_public_address(info[4][0]) for info in infos)
    if not ok:
        log.warning("refusing %s: it resolves to a non-public address (%s)",
                    host, ", ".join(sorted({i[4][0] for i in infos})))
    _resolved[host] = ok
    return ok


def _is_safe_target(url: str) -> bool:
    """Could this address be fetched at all, whoever publishes there?

    Refuses anything that is not a public web address: a non-http scheme,
    credentials in the URL, a port a news article is never served on, and any
    host that is or resolves to a private, loopback, link-local or metadata
    address. `localhost` has no dot and is refused with them.
    """
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if parts.username or parts.password:
        return False  # https://good.example@evil.example/ reads as evil
    try:
        port = parts.port
    except ValueError:
        return False
    if port is not None and port not in config.WEB_PORTS:
        return False
    host = parts.hostname
    if not host:
        return False
    host = host.lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        # A NAME, not a literal address. A bare name with no dot is internal
        # ("localhost", "intranet"); a public publisher always has a dot —
        # and then the name has to point somewhere public too.
        return "." in host and _resolves_publicly(host)
    return _is_public_address(host)


# Hosts that give every user a subdomain. A verdict about one of THESE is a
# verdict about a hosting company, not a publisher: `markrussinovich.github.io`
# collapsed to `github.io`, and one answer about that suffix would have decided
# every GitHub Pages site at once. Kept short and literal on purpose — the
# alternative is a public-suffix dependency for a list that changes yearly.
_MULTI_TENANT_HOSTS = (
    "github.io", "gitlab.io", "blogspot.com", "substack.com", "medium.com",
    "wordpress.com", "tumblr.com", "netlify.app", "vercel.app", "pages.dev",
    "notion.site", "ghost.io", "webflow.io", "squarespace.com", "wixsite.com",
)


def _registrable(host: str) -> str:
    """The name a reputation verdict is ABOUT.

    Normally the last two labels — news.example.com and www.example.com are
    one publisher. On a multi-tenant host the tenant IS the publisher, so one
    more label is kept.
    """
    host = (host or "").lower().rstrip(".")
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    for suffix in _MULTI_TENANT_HOSTS:
        if host.endswith("." + suffix):
            keep = len(suffix.split(".")) + 1
            return ".".join(labels[-keep:])
    return ".".join(labels[-2:])


def _configured(host: str) -> bool:
    """Is this host one of the sources the project was set up with?

    They are trusted without asking: someone put them in sources.json on
    purpose, and re-litigating that with a model would be both slower and
    less reliable than the decision already made.
    """
    return any(host == d or host.endswith("." + d) for d in allowed_domains())


def verdicts() -> dict:
    """Every reputation verdict made so far, by domain."""
    global _verdicts
    if _verdicts is None:
        data = runs.load_data_file(config.SOURCES_FILE)
        _verdicts = data.get("verdicts") or {}
    return _verdicts


def forget_verdicts() -> None:
    """Drop the in-memory verdicts (tests, and after editing the file)."""
    global _verdicts
    _verdicts = None


def _record(domain: str, verdict: dict) -> None:
    """Persist one verdict. Read-modify-write under a lock: reports are fanned
    out across threads, and two of them vetting different domains at once
    would otherwise each write back a file missing the other's answer."""
    with _verdict_lock:
        data = runs.load_data_file(config.SOURCES_FILE)
        data.setdefault("verdicts", {})[domain] = verdict
        runs.save_data_file(config.SOURCES_FILE, data)
        verdicts()[domain] = verdict


_VET_SCHEMA = {
    "type": "object",
    "properties": {
        "reputable": {
            "type": "boolean",
            "description": "may a daily news briefing state facts from this "
                           "publisher without a human checking them first?"},
        "reason": {"type": "string",
                   "description": "one short sentence, naming what the "
                                  "publisher is"},
    },
    "required": ["reputable", "reason"],
}

_VET_PROMPT = """A news briefing is about to fetch an article from this domain and state its claims as fact:

  {domain}

Is this a publisher whose reporting can be stated as fact without a human checking it first?

REPUTABLE covers established news organisations and trade press, primary sources (a company's own newsroom, a research lab's blog, a preprint or standards body), and well-known technical publications. A primary source is reputable ABOUT ITSELF even when it is promotional — a vendor blog is where that vendor's announcements actually live.

NOT REPUTABLE covers content farms and SEO aggregators, sites that republish others' work without reporting, link shorteners and redirectors, personal blogs with no editorial process, forums and user-generated posts, and anything you do not recognise. Say so plainly when you do not recognise it — a briefing that skips a story is fine; one that states a fabrication as fact is not.
"""


def _judge_domain(domain: str, run=None) -> dict:
    """Ask the model. Separated so tests can answer for it."""
    # TEMPERATURE 0. cursor.com came back reputable in one probe and not in
    # the next, and the first answer is cached forever — sampling variance
    # would become this briefing's standing policy on a publisher.
    return llm.json_call("vet", _VET_PROMPT.format(domain=domain),
                         _VET_SCHEMA, run=run, temperature=0.0,
                         label=f"vet-{domain}")


def _fresh(verdict: dict) -> bool:
    decided = verdict.get("decided_at")
    if not decided:
        return False
    try:
        when = _dt.date.fromisoformat(decided)
    except ValueError:
        return False
    age = (_dt.date.today() - when).days
    return age < config.VERDICT_TTL_DAYS


def is_allowed(url: str, run=None) -> bool:
    """May this URL be fetched?

    The floor first, always. Then: a configured source is trusted, a domain
    already judged keeps its verdict, and anything else is judged now.
    """
    if not _is_safe_target(url):
        return False
    host = urlsplit(url).hostname.lower().rstrip(".")
    if _configured(host):
        return True

    domain = _registrable(host)
    existing = verdicts().get(domain)
    if existing and _fresh(existing):
        return bool(existing["reputable"])

    try:
        answer = _judge_domain(domain, run=run)
    except Exception as e:  # noqa: BLE001 - an unvetted host is not fetched
        log.warning("could not vet %s (%s); refusing the fetch", domain, e)
        return False
    verdict = {"reputable": bool(answer["reputable"]),
               "reason": str(answer.get("reason", ""))[:200],
               "decided_at": _dt.date.today().isoformat(),
               "decided_by": llm.model_for("vet")}
    _record(domain, verdict)
    log.info("vetted %s: %s — %s", domain,
             "reputable" if verdict["reputable"] else "REFUSED",
             verdict["reason"])
    return verdict["reputable"]


if __name__ == "__main__":
    for s in all_sources():
        print(f"source: {s['domain']:<20} feed={s['feed_url']}")

    cases = [
        ("https://huggingface.co/blog/some-post", True),
        ("https://www.theverge.com/ai/story", True),
        ("https://evil-huggingface.co/blog", False),        # subdomain spoof
        ("https://huggingface.co.evil.example/x", False),   # suffix spoof
        ("https://huggingface.co@evil.example/x", False),   # userinfo trick
        ("ftp://huggingface.co/file", False),               # scheme
        ("not a url", False),
    ]
    for url, expected in cases:
        got = is_allowed(url)
        status = "ok " if got == expected else "FAIL"
        print(f"{status} is_allowed({url!r}) = {got}")
        assert got == expected, url
    print("sources OK")
