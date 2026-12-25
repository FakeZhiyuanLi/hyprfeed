"""Article text out of HTML BYTES the safe fetcher already fetched.

trafilatura is a SELF-FETCHING library (tests/test_architecture.py): handed a
URL by the wrong function it would fetch it with its own HTTP stack, past the
floor in fetch/floor.py. So this module only ever hands it the DOCUMENT. The
url argument goes to ``bare_extraction`` as metadata (hostname, sitename) and
is never fetched there; nothing here calls ``fetch_url`` or ``feeds``.

Precision over recall: a sentence of site chrome or a comment that survives
extraction becomes a numbered source span, and a span is what every claim is
checked against. Missing a paragraph costs coverage; admitting a comment
manufactures a "source".
"""

from __future__ import annotations

import re
import warnings
from urllib.parse import urljoin

# trafilatura imports urllib3, which warns about optional SOCKS support on
# import. Nothing here uses urllib3; the warning is noise in every CLI run.
warnings.filterwarnings("ignore", message=r".*SOCKS support.*")

import trafilatura  # noqa: E402  (after the filter, on purpose)

# Paragraphs come back one per line; spans.py splits on lines either way, but
# a blank line between paragraphs is what a reader (and a human labeller) sees.
_LINE_RE = re.compile(r"[ \t]*\n[ \t\n]*")


class ExtractionFailed(Exception):
    """The document has no extractable article body."""


def _paragraphs(text: str) -> str:
    lines = [ln.strip() for ln in _LINE_RE.split(text or "")]
    return "\n\n".join(ln for ln in lines if ln)


def article_text(html: bytes, url: str) -> dict:
    """{"title", "text", "published", "image"} for one article document.

    ``html`` is the BODY the safe fetcher returned; ``url`` is where it came
    from, used for metadata only. ``published`` is ISO 8601 (a date, as
    htmldate reports it) or "" when the page does not say. Raises
    ExtractionFailed when trafilatura finds no main text.
    """
    if not isinstance(html, (bytes, bytearray)):
        raise TypeError("article_text takes the fetched BYTES, never a URL or str")
    doc = trafilatura.bare_extraction(
        bytes(html),
        url=url,
        favor_precision=True,
        include_comments=False,
        include_tables=False,
        include_images=False,
        include_links=False,
        include_formatting=False,
        with_metadata=True,
        output_format="python",
        date_extraction_params={"extensive_search": False, "original_date": True},
    )
    if doc is None:
        raise ExtractionFailed(f"no article body found in {url}")
    text = _paragraphs(getattr(doc, "text", "") or "")
    image = (getattr(doc, "image", "") or "").strip()
    if not text:
        raise ExtractionFailed(f"empty article body in {url}")
    return {
        "title": (getattr(doc, "title", "") or "").strip(),
        "text": text,
        "published": (getattr(doc, "date", "") or "").strip(),
        "image": urljoin(url, image) if image else "",
    }


def links_page(html: bytes, url: str, n: int) -> str:
    """The address of page `n` of the article at `url`, if this page links to
    it: the article's own address and the number. "" when it does not."""
    m = re.search(re.escape(url.rstrip("/")) + rf"/(?:page/)?{n}/?(?=[\"'])", html.decode("utf-8", "replace"))
    return m.group() if m else ""


if __name__ == "__main__":
    sample = b"""<html><head><title>Ignored | Site</title>
<meta property="og:title" content="Council votes to rebuild the old bridge">
<meta property="article:published_time" content="2026-11-02T09:00:00Z">
</head><body><nav><a href="/">Home</a> <a href="/news">News</a></nav>
<article><h1>Council votes to rebuild the old bridge</h1>
<p>The city council voted 7 to 2 on Tuesday to rebuild the Elm Street bridge,
which has been closed to traffic since a 2024 inspection found corroded beams.</p>
<p>Construction is expected to begin next spring and last about 18 months,
according to the city's public works department, which put the cost at $41 million.</p>
<p>Residents on both sides of the river have spent two years on detours that add
up to 20 minutes to a trip downtown, and several business owners told the council
that the closure had cut their foot traffic by a third.</p>
</article><div class="comments"><p>First! This council is a joke.</p></div>
<footer>Copyright 2026</footer></body></html>"""
    got = article_text(sample, "https://example.com/news/bridge")
    print(got)
    assert got["title"] == "Council votes to rebuild the old bridge", got["title"]
    assert "7 to 2" in got["text"] and "$41 million" in got["text"]
    assert "First!" not in got["text"] and "Copyright" not in got["text"]
    assert "\n\n" in got["text"]
    assert got["published"].startswith("2026-11-02"), got["published"]
    try:
        article_text("https://example.com/", "https://example.com/")  # type: ignore[arg-type]
        raise SystemExit("a URL string was accepted")
    except TypeError:
        pass
    print("extract OK")
