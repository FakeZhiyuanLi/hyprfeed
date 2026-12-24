"""The feeds a night reads: hand-picked, so every domain on it is trusted.

An item is used only when it links to its own feed's site. Each feed was read
with the safe fetcher, and an article from it extracted, on 2026-12-24.
Refused then: VentureBeat (429), LWN's subscriber articles (403).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Feed:
    outlet: str
    url: str
    first_party: bool = False   # an organisation or a maker writing about its own work
    site: str = ""              # where its articles live, when not on the feed's own host

    def owns(self, link: str) -> bool:
        u = urlsplit(link)
        host = (u.hostname or "").lower().removeprefix("www.")
        site = self.site or (urlsplit(self.url).hostname or "").removeprefix("www.")
        return u.scheme in ("http", "https") and (host == site or host.endswith("." + site))


FEEDS: tuple[Feed, ...] = (
    Feed("Ars Technica", "https://arstechnica.com/feed/"),
    Feed("The Verge", "https://www.theverge.com/rss/index.xml"),
    Feed("The Register", "https://www.theregister.com/headlines.atom", site="theregister.com"),
    Feed("Tom's Hardware", "https://www.tomshardware.com/feeds/all"),
    Feed("Phoronix", "https://www.phoronix.com/rss.php"),
    Feed("ServeTheHome", "https://www.servethehome.com/feed/"),
    Feed("Notebookcheck", "https://www.notebookcheck.net/News.152.100.html"),
    Feed("The Next Platform", "https://www.nextplatform.com/feed/"),
    Feed("MacRumors", "https://www.macrumors.com/macrumors.xml"),
    Feed("9to5Mac", "https://9to5mac.com/feed/"),
    Feed("AppleInsider", "https://appleinsider.com/rss/news/"),
    Feed("Six Colors", "https://sixcolors.com/feed/"),
    Feed("The Decoder", "https://the-decoder.com/feed/"),
    Feed("MIT Technology Review", "https://www.technologyreview.com/feed/"),
    Feed("TechCrunch", "https://techcrunch.com/category/artificial-intelligence/feed/"),
    Feed("Engadget", "https://www.engadget.com/rss.xml"),
    Feed("IEEE Spectrum", "https://spectrum.ieee.org/feeds/feed.rss"),
    Feed("404 Media", "https://www.404media.co/rss/"),
    Feed("BleepingComputer", "https://www.bleepingcomputer.com/feed/"),
    Feed("XDA", "https://www.xda-developers.com/feed/"),
    Feed("Simon Willison", "https://simonwillison.net/atom/everything/"),
    Feed("Interconnects", "https://www.interconnects.ai/feed"),
    Feed("Jeff Geerling", "https://www.jeffgeerling.com/blog.xml"),
    Feed("selfh.st", "https://selfh.st/rss/"),
    Feed("Apple", "https://www.apple.com/newsroom/rss-feed.rss", True),
    Feed("Apple Machine Learning Research", "https://machinelearning.apple.com/rss.xml", True),
    Feed("Hugging Face", "https://huggingface.co/blog/feed.xml", True),
    Feed("OpenAI", "https://openai.com/news/rss.xml", True),
    Feed("Google", "https://blog.google/technology/ai/rss/", True),
    Feed("Google DeepMind", "https://deepmind.google/blog/rss.xml", True),
    Feed("NVIDIA", "https://blogs.nvidia.com/feed/", True),
    Feed("NVIDIA", "https://developer.nvidia.com/blog/feed/", True),
    Feed("Qwen", "https://qwenlm.github.io/blog/index.xml", True),
    Feed("Ollama", "https://ollama.com/blog/rss.xml", True),
    Feed("Tailscale", "https://tailscale.com/blog/index.xml", True),
    Feed("Home Assistant", "https://www.home-assistant.io/atom.xml", True),
    Feed("Proxmox", "https://www.proxmox.com/en/about/company-details/press-releases?format=feed&type=rss", True),
    Feed("Cloudflare", "https://blog.cloudflare.com/rss/", True),
    Feed("GitHub", "https://github.blog/feed/", True),
)


if __name__ == "__main__":
    assert len({f.url for f in FEEDS}) == len(FEEDS)
    assert FEEDS[0].owns("https://arstechnica.com/ai/x/") and not FEEDS[0].owns("https://notarstechnica.com/")
    print(f"{len(FEEDS)} feeds OK")
