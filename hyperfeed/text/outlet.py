"""Who published an article, read from its URL and its own text."""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlsplit

from hyperfeed.records import Source
from hyperfeed.text.spans import spans as split_spans

OUTLETS = {
    "arstechnica.com": "Ars Technica",
    "theverge.com": "The Verge",
    "openai.com": "OpenAI",
    "huggingface.co": "Hugging Face",
    "mistral.ai": "Mistral AI",
    "harvey.ai": "Harvey",
    "bbc.co.uk": "BBC News",
    "bbc.com": "BBC News",
    "npr.org": "NPR",
    "theguardian.com": "The Guardian",
    "calmatters.org": "CalMatters",
}


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _site_owner(url: str) -> str:
    host = _host(url)
    for domain, name in OUTLETS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return host


# Sites that publish OTHER organisations' posts at /<section>/<org>/<slug>.
# Such a post belongs to the org in the path, and the site only hosts it:
# baseline 5 shipped about twenty "Hugging Face says" sentences for Liquid
# AI's own release posts on huggingface.co/blog/LiquidAI/, because the outlet
# was taken from the domain and the extractor credited every claim to it.
HOSTED_SECTIONS = {"huggingface.co": "blog"}
# Translations of the site's own posts sit at /blog/<language>/<slug> (zh,
# en, pt-br), and the site writes itself as /blog/hf/: a lower-case two-letter
# code in the org position, with an optional region, is the site's own post.
_SITE_OWN_SEGMENT_RE = re.compile(r"[a-z]{2}(?:[-_][a-z]{2,4})?")


def _fold(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def hosted_org(url: str) -> str:
    """The org path segment of a post a site hosts for someone else, or ""."""
    host = _host(url)
    for domain, section in HOSTED_SECTIONS.items():
        if host == domain or host.endswith("." + domain):
            parts = [p for p in urlsplit(url).path.split("/") if p]
            if len(parts) >= 3 and parts[0] == section \
                    and not _SITE_OWN_SEGMENT_RE.fullmatch(parts[1]) \
                    and _fold(parts[1]) != _fold(_site_owner(url)):
                return parts[1]
    return ""


def _org_words(segment: str) -> list[str]:
    """A path segment split the way it would be spoken: "LiquidAI" is Liquid
    AI, "MultiverseComputingCAI" is Multiverse Computing CAI, "Dharma-AI" is
    Dharma AI."""
    spaced = re.sub(r"[-_.]+", " ", segment)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", spaced)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", spaced)
    return spaced.split()


def org_display_name(segment: str, text: str = "") -> str:
    """How the article itself writes the org in `segment`. Tries the whole
    name, then shorter leading runs of it, and takes the article's own
    spelling, so "MultiverseComputingCAI" is the "Multiverse Computing" the
    post names in its own text.

    Only a spelling that names the org in prose counts. Words of a longer name
    must be written apart: "LiquidAI/LFM2.5-1.2B" is a Hub repo id, which
    spells the org the way the path does, and repo ids can outnumber the
    name. A single word stands for a longer name only for a lower-case handle
    ("meta-llama", "ibm-granite") and only where the article capitalises it
    ("Meta", "IBM"); "Liquid" of "LiquidAI" names nothing. A capitalised
    spelling beats a lower-case one.

    With no spelling in the text: a camel-case segment is spelled out
    ("Liquid AI"), because its capitals say where the words break; a
    lower-case handle is kept as the site writes it ("deepseek-ai",
    "mlabonne") rather than guessed into a name the article never gives."""
    words = _org_words(segment)
    if not words:
        return segment
    handle = segment == segment.lower()
    last = 1 if len(words) == 1 or handle else 2
    for k in range(len(words), last - 1, -1):
        pattern = (r"(?<![\w/-])" + r"[\s-]+".join(re.escape(w) for w in words[:k])
                   + r"(?![\w/-])")
        found = Counter(m.group(0) for m in re.finditer(pattern, text or "", re.I))
        if k == 1 and len(words) > 1:
            found = Counter({w: n for w, n in found.items() if w != w.lower()})
        if found:
            return max(found.items(), key=lambda kv: (kv[0] != kv[0].lower(), kv[1]))[0]
    return segment if handle else " ".join(words)


def outlet_of(url: str, text: str = "") -> str:
    """Who published the article at `url`: the site owner, or, for a post a
    site hosts for another org, that org as the article's text writes it."""
    org = hosted_org(url)
    if org:
        return org_display_name(org, text)
    return _site_owner(url)


# Sites that publish only their own organisation's posts (or, on a hosting
# site, another organisation's own posts): the publisher writes about itself.
FIRST_PARTY_DOMAINS = ("openai.com", "huggingface.co", "mistral.ai", "harvey.ai")


def first_party_site(url: str) -> bool:
    host = _host(url)
    return any(host == d or host.endswith("." + d) for d in FIRST_PARTY_DOMAINS)


def make_source(url: str, title: str, text: str, published: str = "",
                outlet: str = "") -> Source:
    return Source(url=url, title=title.strip(), outlet=outlet or outlet_of(url, text),
                  published=published, text=text, spans=split_spans(text))
