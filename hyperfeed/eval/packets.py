"""Frozen story packets: the eval harness's fixed inputs.

Two families, both written once under config.EVAL_DIR/packets/<id>.json and
never rewritten unless --force:

  v1       Every DISTINCT article v1 ever reported, from its run directories.
           v1 re-reported the same articles across dozens of runs (one
           article 32 times), so one packet per URL, taken from the NEWEST run
           that reported it. Articles behind a real v1 failure are tagged
           "v1_failure" and say what went wrong in `notes`, but only after the
           evidence for that failure is found in the run data itself: a seed
           whose evidence is missing is not tagged. A few widely re-reported
           articles also get an "-update" twin whose prior_facts are an
           earlier run's notes, for update-variant testing.
  regular  About fifteen NON-AI articles fetched fresh from public section
           feeds through the safe fetcher, so verification is measured on the
           news people actually read and not only on AI launch posts.

EVAL_DIR holds copyrighted article snapshots: it lives outside the repo, and
its files are written 0600 by storage.files. The directory itself should be
0700 (see the module's CLI note; storage/ has no chmod helper yet).

Run:  python -m hyperfeed.eval.packets build [--regular] [--force]
      python -m hyperfeed.eval.packets list
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from hyperfeed import config
from hyperfeed.records import Fact, Packet, Source, packet_from, to_dict
from hyperfeed.storage import files
from hyperfeed.text import genre as genre_lib
from hyperfeed.text.spans import spans as split_spans

# ----------------------------------------------------------------- locations


def _packets_dir() -> Path:
    # Read at call time: tests point config.EVAL_DIR at a temp dir.
    return Path(config.EVAL_DIR) / "packets"


def _v1_runs_dir() -> Path:
    return Path(config.V1_DATA_DIR) / "runs"


def _v1_fixtures_dir() -> Path:
    return Path(config.V1_DATA_DIR) / "fixtures"


# ------------------------------------------------------------------- helpers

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

# v1 URL path sections -> topic tag. Domains of AI labs are "ai" whatever
# their path says.
_SECTION_TOPICS = {
    "ai": "ai", "ai-artificial-intelligence": "ai", "security": "security",
    "tech-policy": "policy", "apple": "tech", "transportation": "transport",
    "podcast": "ai",
}
_AI_DOMAINS = ("openai.com", "huggingface.co", "mistral.ai", "harvey.ai")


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


def recomputed_outlet(packet: Packet) -> str | None:
    """The outlet `packet` would get from today's outlet_of, when that differs
    from the saved one, else None. Only hosted-org posts are recomputed: a
    regular packet's outlet is the feed's own name, which no URL rule knows."""
    src = packet.source
    if not hosted_org(src.url):
        return None
    new = outlet_of(src.url, src.text)
    return new if new != src.outlet else None


# Sites that publish only their own organisation's posts (or, on a hosting
# site, another organisation's own posts): the publisher writes about itself.
FIRST_PARTY_DOMAINS = _AI_DOMAINS


def first_party_site(url: str) -> bool:
    host = _host(url)
    return any(host == d or host.endswith("." + d) for d in FIRST_PARTY_DOMAINS)


def with_metadata(packet: Packet) -> Packet:
    """`packet` with its source's genre, author and origin read from the
    source (text.genre), computed at load and never written back: the frozen
    packets stay as they were saved. A genre already saved is kept."""
    src = packet.source
    if not src.genre:
        meta = genre_lib.describe(src, news_outlet=not first_party_site(src.url))
        src.genre, src.author, src.origin = meta.genre, meta.author, meta.origin
        src.column = meta.column
    return packet


def topic_of(url: str) -> str:
    host = _host(url)
    if host.endswith(_AI_DOMAINS):
        return "ai"
    for part in urlsplit(url).path.split("/"):
        if part in _SECTION_TOPICS:
            return _SECTION_TOPICS[part]
    return "tech"


def slug_of(url: str, limit: int = 60) -> str:
    """The last meaningful path segment, lowercased and hyphenated."""
    parts = [p for p in urlsplit(url).path.split("/") if p]
    tail = parts[-1] if parts else _host(url)
    if tail.isdigit() and len(parts) > 1:  # /news/12345 -> use the section too
        tail = f"{parts[-2]}-{tail}"
    slug = re.sub(r"[^a-z0-9]+", "-", tail.lower()).strip("-")
    return slug[:limit].rstrip("-") or "untitled"


def _url_month(url: str) -> str:
    """ISO 8601 at month precision from a /YYYY/MM/ path, or ""."""
    m = re.search(r"/(20\d\d)/(0[1-9]|1[0-2])/", url)
    return f"{m.group(1)}-{m.group(2)}" if m else ""


def _unique(base: str, taken: set[str]) -> str:
    pid, n = base, 2
    while pid in taken:
        pid, n = f"{base}-{n}", n + 1
    taken.add(pid)
    return pid


def make_source(url: str, title: str, text: str, published: str = "",
                outlet: str = "") -> Source:
    return Source(url=url, title=title.strip(), outlet=outlet or outlet_of(url, text),
                  published=published, text=text, spans=split_spans(text))


# ===================================================================== v1


@dataclass(frozen=True)
class _Occurrence:
    run: int
    report: dict


@dataclass(frozen=True)
class FailureSeed:
    """A known v1 failure, tied to the evidence that proves it happened."""
    url_part: str        # substring of the article URL
    run: int             # the run whose artifact shows the failure
    artifact: str        # file in that run directory holding the evidence
    needles: tuple[str, ...]  # every one must appear in the artifact
    note: str


FAILURE_SEEDS: tuple[FailureSeed, ...] = (
    FailureSeed(
        "with-new-mac-studio-and-mac-mini", 56, "segment.json",
        ("macOS 26.2 arriving in December", "roughly ten midrange GPUs"),
        "v1 run56 narrated \"macOS 26.2 arriving in December\" where the source says "
        "26.2 SHIPPED last December (status/tense flip; the report's numbers slot "
        "already said \"macOS 26.2 release: December\"), and \"$5,499 - roughly ten "
        "midrange GPUs\", a comparison the source never makes (invented specific from "
        "a hand-kept reference price)."),
    FailureSeed(
        "quantization-aware-healing", 55, "segment.json",
        ("Then, to Quantization-Aware Healing.",),
        "v1 run55 narrated \"Then, to Quantization-Aware Healing.\" five times inside "
        "this one story (self-repetition from a writer filling a passage quota)."),
)

# v1's writer prompt carried a worked transition naming "the breach at
# Microsoft", and the writer copied it into stories that are not about
# Microsoft at all: run46 (Grok), run51 (Meta glasses), run54 (LFM2.5). The
# leak is found by scanning every run, not by listing the runs it was noticed
# in: a hard-coded seed tagged only the first of the three.
TRANSITION_LEAK = "breach at Microsoft"
TRANSITION_LEAK_OWNER = "microsoft"   # a story whose URL says this may say it

# The same article published in this many episodes is a staleness failure:
# v1 had no memory of what it had already told the listener.
RETOLD_FAILURE_EPISODES = 5

GEMINI_FIXTURE = "run6_report.json"
GEMINI_NOTE = (
    "v1 run6 (fixture) shipped \"Gemini Robotics 2 identifies the key moments with "
    "almost 90% accuracy\"; the source credits 90% to Gemini Robotics ER 2, one of the "
    "three models \"Gemini Robotics 2\" names as a family (near-miss name; the "
    "figure must be bound to the name used in the SAME source sentence).")

# Update twins: this many articles whose text changed across runs, plus one
# whose text never changed (the "nothing new to say" control).
UPDATE_CHANGED = 4
UPDATE_UNCHANGED = 1
UPDATE_MIN_RUNS = 3


def _read_optional(path: Path):
    """The JSON at path, or None when there is no such file."""
    found = files.list_files(path.parent, path.name)
    return files.read_json(found[0]) if found else None


def _strings(obj) -> list[str]:
    """Every string value in a JSON document, recursively."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return []


def _run_number(path: Path) -> int | None:
    m = re.fullmatch(r"run(\d+)", path.name)
    return int(m.group(1)) if m else None


def _v1_runs() -> list[tuple[int, Path]]:
    """Run directories, NEWEST FIRST, sorted on the integer (run10 > run9)."""
    runs = [(n, d) for d in files.iter_dirs(_v1_runs_dir())
            if (n := _run_number(d)) is not None]
    return sorted(runs, reverse=True)


def _occurrences() -> dict[str, list[_Occurrence]]:
    """URL -> every report of it, newest run first."""
    by_url: dict[str, list[_Occurrence]] = defaultdict(list)
    for n, d in _v1_runs():
        data = _read_optional(d / "reports.json")
        if data is None:
            continue
        for report in data.get("reports", []):
            url = (report.get("story") or {}).get("url")
            if url and report.get("source_text"):
                by_url[url].append(_Occurrence(n, report))
    return by_url


def _published_episodes() -> dict[str, list[int]]:
    """URL -> runs whose episode was actually published carrying it."""
    out: dict[str, list[int]] = defaultdict(list)
    for n, d in _v1_runs():
        if _read_optional(d / "published.json") is None:
            continue
        segment = _read_optional(d / "segment.json")
        if segment is None:
            continue
        for item in segment.get("items", []):
            if item.get("url"):
                out[item["url"]].append(n)
    return {u: sorted(v) for u, v in out.items()}


def _items_for(data, url_part: str) -> list[dict]:
    return [it for it in (data or {}).get("items", [])
            if isinstance(it, dict) and url_part in (it.get("url") or "")]


def _seed_evidence(seed: FailureSeed) -> bool:
    """Every needle appears in THAT story's own item of the artifact: a
    phrase found under a neighbouring story is not evidence about this one."""
    data = _read_optional(_v1_runs_dir() / f"run{seed.run}" / seed.artifact)
    text = "\n".join(s for it in _items_for(data, seed.url_part) for s in _strings(it))
    return bool(text) and all(needle in text for needle in seed.needles)


def _transition_leaks() -> dict[str, list[tuple[int, str]]]:
    """URL -> [(run, sentence)] for every narrated item carrying the leaked
    worked example, in a story that is not about its subject."""
    out: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for n, d in sorted(_v1_runs()):
        segment = _read_optional(d / "segment.json")
        for it in (segment or {}).get("items", []):
            url = (it.get("url") or "") if isinstance(it, dict) else ""
            if not url or TRANSITION_LEAK_OWNER in url.lower():
                continue
            for text in _strings(it):
                m = re.search(r"[^.!?]*" + re.escape(TRANSITION_LEAK) + r"[^.!?]*[.!?]", text)
                if m:
                    out[url].append((n, m.group(0).strip()))
                    break
    return out


def facts_from_slots(slots: dict, prefix: str = "p") -> list[Fact]:
    """v1 report slots as prior-edition facts: kind claim, no spans, ok.

    v1 notes carry no span ids, so these are claims about an earlier edition,
    not checkable facts. scale_anchor is skipped: it was arithmetic against a
    hand-kept reference, not something the source said.
    """
    texts: list[tuple[str, dict]] = []
    for key in ("lede", "so_what"):
        if slots.get(key):
            texts.append((str(slots[key]), {}))
    for number in slots.get("numbers") or []:
        if number:
            texts.append((str(number), {}))
    quote = slots.get("quote")
    if isinstance(quote, dict) and quote.get("text"):
        speaker = quote.get("name") or quote.get("speaker") or ""
        said = f'{speaker}: "{quote["text"]}"' if speaker else f'"{quote["text"]}"'
        texts.append((said, {"quote": quote["text"], "speaker": speaker or None}))
    if slots.get("tension"):
        texts.append((str(slots["tension"]), {}))
    return [Fact(id=f"{prefix}{i}", text=t, kind="claim", span_ids=[], ok=True, **extra)
            for i, (t, extra) in enumerate(texts, 1)]


def _v1_packet(pid: str, occ: list[_Occurrence], published: list[int],
               failure_notes: list[str]) -> Packet:
    newest = occ[0]
    story = newest.report["story"]
    url = story["url"]
    source = make_source(url, story.get("title", ""), newest.report["source_text"],
                         published=story.get("published") or _url_month(url))
    runs = sorted(o.run for o in occ)
    lines = [f"v1 reported this article in {len(runs)} run(s) "
             f"(run{runs[0]}..run{runs[-1]}); text from run{newest.run}."]
    if published:
        lines.append(f"Published in {len(published)} v1 episode(s): "
                     + ", ".join(f"run{r}" for r in published) + ".")
    lines += failure_notes
    tags = ["v1", topic_of(url)] + (["v1_failure"] if failure_notes else [])
    return Packet(id=pid, tags=tags, source=source, notes="\n".join(lines))


def _gemini_packet(taken: set[str]) -> Packet | None:
    report = _read_optional(_v1_fixtures_dir() / GEMINI_FIXTURE)
    if report is None:
        return None
    text = report.get("source_text") or ""
    lede = ((report.get("slots") or {}).get("lede")) or ""
    # Evidence: the notes name the family where the source names the model.
    if not ("Gemini Robotics 2" in lede and "90" in lede and "Gemini Robotics ER 2" in text):
        return None
    url = report["story"]["url"]
    source = make_source(url, report["story"].get("title", ""), text,
                         published=report["story"].get("published") or _url_month(url))
    return Packet(id=_unique(f"v1-{slug_of(url)}", taken),
                  tags=["v1", topic_of(url), "v1_failure"], source=source,
                  notes=f"From the v1 test fixture {GEMINI_FIXTURE}.\n{GEMINI_NOTE}")


def _update_candidates(by_url: dict[str, list[_Occurrence]]) -> list[str]:
    def changed(url: str) -> bool:
        return len({o.report["source_text"] for o in by_url[url]}) > 1

    eligible = [u for u, occ in by_url.items() if len(occ) >= UPDATE_MIN_RUNS]
    eligible.sort(key=lambda u: (-len(by_url[u]), u))
    picked = [u for u in eligible if changed(u)][:UPDATE_CHANGED]
    picked += [u for u in eligible if not changed(u)][:UPDATE_UNCHANGED]
    return picked


def build_v1_packets() -> list[Packet]:
    """One packet per distinct v1 article URL, plus the Gemini fixture and
    3-5 update twins. Raises FileNotFoundError when V1_DATA_DIR has no runs."""
    by_url = _occurrences()
    if not by_url:
        raise FileNotFoundError(f"no v1 reports under {_v1_runs_dir()}")
    published = _published_episodes()

    notes_for: dict[str, list[str]] = defaultdict(list)
    for seed in FAILURE_SEEDS:
        if not _seed_evidence(seed):
            continue
        for url in by_url:
            if seed.url_part in url:
                notes_for[url].append(seed.note)
    for url, leaks in _transition_leaks().items():
        if url not in by_url:
            continue
        runs = ", ".join(f"run{n} (\"{said}\")" for n, said in leaks)
        notes_for[url].append(
            f"v1 opened this story with the prompt's worked transition example in {runs}: "
            f"it names a breach at Microsoft the story is not about (example copied "
            f"verbatim; cross-story leak).")
    for url, eps in published.items():
        if url in by_url and len(eps) >= RETOLD_FAILURE_EPISODES:
            notes_for[url].append(
                f"v1 told this same story in {len(eps)} published episodes "
                f"(staleness: no memory of what the listener already heard).")

    taken: set[str] = set()
    packets: list[Packet] = []
    # Newest first: order by the newest run that reported each URL.
    order = sorted(by_url, key=lambda u: (-by_url[u][0].run, u))
    for url in order:
        pid = _unique(f"v1-{slug_of(url)}", taken)
        packets.append(_v1_packet(pid, by_url[url], published.get(url, []), notes_for[url]))

    if not any("gemini-robotics" in u for u in by_url):
        gemini = _gemini_packet(taken)
        if gemini is not None:
            packets.append(gemini)

    for url in _update_candidates(by_url):
        occ = by_url[url]
        oldest = occ[-1]
        base = next(p for p in packets if p.source.url == url)
        prior = facts_from_slots(oldest.report.get("slots") or {})
        if not prior:
            continue
        changed = len({o.report["source_text"] for o in occ}) > 1
        packets.append(Packet(
            id=_unique(f"{base.id}-update", taken),
            tags=["v1", topic_of(url), "update"],
            source=base.source,
            prior_facts=prior,
            notes=(f"Update twin: prior_facts are v1 run{oldest.run}'s notes on this article; "
                   f"source is run{occ[0].run}'s text "
                   + ("(the article text CHANGED between those runs)."
                      if changed else "(text UNCHANGED: the right update says nothing new)."))))
    return packets


# ================================================================ regular


@dataclass(frozen=True)
class Feed:
    outlet: str
    topic: str
    url: str
    extra_tags: tuple[str, ...] = ()


# Public, non-paywalled section feeds. One article each; NON-AI topics only.
# NPR was dropped (2026-12-16): its feeds load but every article page stalled
# or reset the connection for this fetcher's honest user agent.
REGULAR_FEEDS: tuple[Feed, ...] = (
    Feed("BBC News", "sports", "https://feeds.bbci.co.uk/sport/rss.xml"),
    Feed("Sky Sports", "sports", "https://www.skysports.com/rss/12040"),
    Feed("The Guardian", "sports", "https://www.theguardian.com/sport/rss"),
    Feed("BBC News", "policy", "https://feeds.bbci.co.uk/news/politics/rss.xml"),
    Feed("ProPublica", "policy", "https://www.propublica.org/feeds/propublica/main"),
    Feed("The Guardian", "policy", "https://www.theguardian.com/us-news/us-politics/rss"),
    Feed("CalMatters", "policy", "https://calmatters.org/feed/", ("local",)),
    Feed("BBC News", "science", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"),
    Feed("ScienceDaily", "science", "https://www.sciencedaily.com/rss/top/science.xml"),
    Feed("The Guardian", "science", "https://www.theguardian.com/science/rss"),
    Feed("BBC News", "business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    Feed("CNBC", "business", "https://www.cnbc.com/id/10001147/device/rss/rss.html"),
    Feed("The Guardian", "business", "https://www.theguardian.com/business/rss"),
    Feed("BBC News", "culture", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml"),
    Feed("Variety", "culture", "https://variety.com/feed/"),
    Feed("The Guardian", "culture", "https://www.theguardian.com/culture/rss"),
)

MIN_WORDS = 400
MAX_ITEMS_TRIED = 8
# An outlet that refuses or stalls our fetcher twice running is refusing the
# bot, not having a bad article: move on rather than spend 60 s per item on it
# (NPR timed out on every article page while serving its feeds). Never retry
# with a disguised client: an outlet that declines automated reads is declined.
MAX_FETCH_FAILURES = 2

# Not an article: live blogs, video and audio pages, galleries, quizzes.
_SKIP_URL_RE = re.compile(
    r"/(live|video|videos|av|sounds|audio|gallery|galleries|podcasts?|iplayer|"
    r"newsletters?|quiz|quizzes|crosswords?|interactive|pictures)(/|$)|/live-", re.I)
# The point of these packets is NON-AI news; an AI story here would just be
# more of what v1 already covers.
_AI_TITLE_RE = re.compile(
    r"\b(AI|A\.I\.|artificial intelligence|ChatGPT|OpenAI|chatbots?|LLMs?|"
    r"machine learning|deepfakes?|Nvidia|Anthropic|Gemini|Copilot)\b", re.I)


@dataclass(frozen=True)
class FeedItem:
    title: str
    link: str
    published: str  # ISO 8601 or ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _iso(date_text: str) -> str:
    date_text = (date_text or "").strip()
    if not date_text:
        return ""
    try:
        return parsedate_to_datetime(date_text).isoformat()
    except (TypeError, ValueError, IndexError):
        return date_text if re.match(r"\d{4}-\d{2}-\d{2}", date_text) else ""


def feed_items(xml: bytes) -> list[FeedItem]:
    """Items of an RSS 2.0 or Atom document, in feed order.

    ElementTree never resolves external entities, and the expat it ships
    refuses entity-expansion bombs, so a hostile feed is just a parse error.
    """
    root = ET.fromstring(xml)
    out: list[FeedItem] = []
    for el in root.iter():
        name = _local(el.tag)
        if name not in ("item", "entry"):
            continue
        title = link = date = ""
        for child in el:
            cname = _local(child.tag)
            if cname == "title":
                title = (child.text or "").strip()
            elif cname == "link":
                href = child.get("href")
                if href and child.get("rel", "alternate") == "alternate":
                    link = link or href.strip()
                elif child.text and child.text.strip():
                    link = link or child.text.strip()
            elif cname in ("pubDate", "published", "updated", "date") and not date:
                date = child.text or ""
        if link:
            out.append(FeedItem(title, link, _iso(date)))
    return out


def _fetch_body(fetcher: Callable, url: str) -> bytes:
    result = fetcher(url)
    if result.status != 200:
        raise RuntimeError(f"HTTP {result.status} for {url}")
    return result.body


def _regular_packet(feed: Feed, fetcher: Callable, extractor: Callable,
                    taken: set[str], log: Callable[[str], None]) -> Packet | None:
    try:
        items = feed_items(_fetch_body(fetcher, feed.url))
    except Exception as e:  # noqa: BLE001 - one bad feed must not stop the rest
        if isinstance(e, (TypeError, AttributeError, KeyError, NameError)):
            raise
        log(f"  feed {feed.url}: {type(e).__name__}: {e}")
        return None
    tried = failures = 0
    for item in items:
        if failures >= MAX_FETCH_FAILURES:
            log(f"  feed {feed.url}: {failures} article fetches failed in a row; giving up on it")
            return None
        if tried >= MAX_ITEMS_TRIED:
            break
        if _SKIP_URL_RE.search(urlsplit(item.link).path) or _AI_TITLE_RE.search(item.title):
            continue
        tried += 1
        try:
            final = fetcher(item.link)
            if final.status != 200:
                log(f"  skip {item.link}: HTTP {final.status}")
                continue
        except Exception as e:  # noqa: BLE001
            if isinstance(e, (TypeError, AttributeError, KeyError, NameError)):
                raise
            failures += 1
            log(f"  skip {item.link}: {type(e).__name__}: {e}")
            continue
        failures = 0
        try:
            art = extractor(final.body, final.final_url)
        except Exception as e:  # noqa: BLE001
            if isinstance(e, (TypeError, AttributeError, KeyError, NameError)):
                raise
            log(f"  skip {item.link}: {type(e).__name__}: {e}")
            continue
        words = len(art["text"].split())
        title = art["title"] or item.title
        if words < MIN_WORDS:
            # Short is not a reason to dig: a paywall or teaser stays short.
            log(f"  skip {item.link}: {words} words < {MIN_WORDS}")
            continue
        if _AI_TITLE_RE.search(title):
            continue
        source = make_source(final.final_url, title, art["text"],
                             published=art["published"] or item.published,
                             outlet=feed.outlet)
        outlet_slug = re.sub(r"[^a-z0-9]+", "", feed.outlet.lower())
        pid = _unique(f"reg-{feed.topic}-{outlet_slug}-{slug_of(final.final_url, 48)}", taken)
        return Packet(id=pid, tags=["regular", feed.topic, *feed.extra_tags], source=source,
                      notes=f"Fresh {feed.topic} article from {feed.outlet} ({words} words), "
                            f"via {feed.url}.")
    log(f"  feed {feed.url}: no eligible article in the first {MAX_ITEMS_TRIED} tried")
    return None


def build_regular_packets(feeds: tuple[Feed, ...] = REGULAR_FEEDS, *,
                          fetcher: Callable | None = None,
                          extractor: Callable | None = None,
                          log: Callable[[str], None] = print,
                          refresh: bool = False) -> list[Packet]:
    """One recent >= MIN_WORDS article per feed, fetched through the safe
    fetcher. A feed whose (outlet, topic) already has a saved packet is
    skipped unless ``refresh``, so re-running fills gaps instead of piling up
    a second article per feed. ``fetcher``/``extractor`` exist for offline
    tests."""
    if fetcher is None:
        from hyperfeed.fetch.client import fetch as fetcher
    if extractor is None:
        from hyperfeed.fetch.extract import article_text as extractor
    saved = load_packets()
    taken = {p.id for p in saved}
    have = {(p.source.outlet, p.tags[1]) for p in saved if "regular" in p.tags and len(p.tags) > 1}
    packets = []
    for feed in feeds:
        if not refresh and (feed.outlet, feed.topic) in have:
            log(f"{feed.outlet} / {feed.topic}: already saved, skipped")
            continue
        log(f"{feed.outlet} / {feed.topic}: {feed.url}")
        packet = _regular_packet(feed, fetcher, extractor, taken, log)
        if packet is not None:
            log(f"  -> {packet.id} ({packet.source.published or 'undated'})")
            packets.append(packet)
    return packets


# ============================================================ persistence


def save_packets(packets: list[Packet], *, force: bool = False) -> tuple[list[str], list[str]]:
    """Write each packet to EVAL_DIR/packets/<id>.json. Immutable: an existing
    packet is SKIPPED unless force. Returns (written ids, skipped ids)."""
    written, skipped = [], []
    for p in packets:
        path = _packets_dir() / f"{p.id}.json"
        try:
            files.write_json(path, to_dict(p), immutable=not force)
            written.append(p.id)
        except files.AlreadyExists:
            skipped.append(p.id)
    return written, skipped


def _rewrite_outlet(packet_id: str, outlet: str) -> None:
    """Change source.outlet in a saved packet and nothing else: the packet
    is edited as saved, not rebuilt through to_dict, which would also fill
    every default a saved field left out (prior facts' role, attribution)."""
    path = _packets_dir() / f"{packet_id}.json"
    raw = files.read_json(path)
    raw["source"]["outlet"] = outlet
    files.write_json(path, raw)


def load_packets(tags: list[str] | None = None) -> list[Packet]:
    """Every saved packet, sorted by id; with ``tags``, only packets carrying
    ALL of them (["v1", "update"] is the v1 update twins)."""
    want = set(tags or [])
    out = []
    for path in files.list_files(_packets_dir(), "*.json"):
        packet = with_metadata(packet_from(files.read_json(path)))
        if want <= set(packet.tags):
            out.append(packet)
    return sorted(out, key=lambda p: p.id)


def tag_counts(packets: list[Packet]) -> Counter:
    return Counter(t for p in packets for t in p.tags)


def _print_counts(packets: list[Packet]) -> None:
    counts = tag_counts(packets)
    print(f"{len(packets)} packets; by tag: "
          + ", ".join(f"{t}={n}" for t, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m hyperfeed.eval.packets")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build v1 packets (and --regular ones) and save them")
    b.add_argument("--regular", action="store_true", help="also fetch fresh non-AI packets")
    b.add_argument("--no-v1", action="store_true", help="skip the v1 packets")
    b.add_argument("--force", action="store_true",
                   help="overwrite existing packets (and re-fetch every regular feed)")
    ls = sub.add_parser("list", help="list saved packets")
    ls.add_argument("--tag", action="append", default=[], help="filter: packets with ALL tags")
    ou = sub.add_parser("outlets", help="show saved packets whose outlet outlet_of now "
                                        "gives differently (--write to save them)")
    ou.add_argument("--write", action="store_true",
                    help="rewrite those packets with the new outlet (overwrites them)")
    sub.add_parser("genres", help="show each saved packet's genre and author, read at load")
    args = ap.parse_args(argv)

    if args.cmd == "genres":
        for p in load_packets():
            meta = genre_lib.describe(p.source, news_outlet=not first_party_site(p.source.url))
            print(f"{p.id:70} {meta.genre:15} author={meta.author or '-'} "
                  f"origin={meta.origin or '-'}  [{'; '.join(meta.evidence)}]")
        return 0

    if args.cmd == "outlets":
        changed = []
        for p in load_packets():
            new = recomputed_outlet(p)
            if new is not None:
                print(f"{p.id}: {p.source.outlet!r} -> {new!r}  ({p.source.url})")
                changed.append((p.id, new))
        if args.write and changed:
            for pid, new in changed:
                _rewrite_outlet(pid, new)
            print(f"rewrote the outlet of {len(changed)} packet(s) in {_packets_dir()}")
        else:
            print(f"{len(changed)} packet(s) would change"
                  + ("" if args.write else "; nothing written (use --write)"))
        return 0

    if args.cmd == "build":
        built: list[Packet] = []
        if not args.no_v1:
            v1 = build_v1_packets()
            print(f"v1: built {len(v1)} packets")
            built += v1
        if args.regular:
            regular = build_regular_packets(refresh=args.force)
            print(f"regular: built {len(regular)} packets")
            built += regular
        written, skipped = save_packets(built, force=args.force)
        print(f"saved {len(written)}, kept {len(skipped)} existing (use --force to overwrite) "
              f"in {_packets_dir()}")
        _print_counts(load_packets())
        return 0

    packets = load_packets(args.tag or None)
    for p in packets:
        flag = " *" if "v1_failure" in p.tags else ""
        print(f"{p.id:70} {','.join(p.tags):28} spans={len(p.source.spans):4} "
              f"prior={len(p.prior_facts)}{flag}")
    _print_counts(packets)
    return 0


if __name__ == "__main__" and len(sys.argv) > 1:
    raise SystemExit(main())

if __name__ == "__main__" and len(sys.argv) == 1:
    # Self-check, offline: helpers and the feed parser.
    assert slug_of("https://arstechnica.com/ai/2026/08/meta-ran-ads/") == "meta-ran-ads"
    assert slug_of("https://www.bbc.co.uk/sport/football/articles/c123") == "c123"
    assert topic_of("https://openai.com/index/asana") == "ai"
    assert topic_of("https://arstechnica.com/tech-policy/2026/08/x/") == "policy"
    assert outlet_of("https://www.theverge.com/a/1") == "The Verge"
    assert outlet_of("https://huggingface.co/blog/LiquidAI/qad") == "Liquid AI"
    assert outlet_of("https://huggingface.co/blog/some-post") == "Hugging Face"
    assert _url_month("https://arstechnica.com/apple/2026/08/x/") == "2026-08"
    rss = (b"<?xml version='1.0'?><rss><channel><item><title>A</title>"
           b"<link>https://example.com/a</link><pubDate>Tue, 15 Dec 2026 10:00:00 GMT</pubDate>"
           b"</item></channel></rss>")
    atom = (b"<feed xmlns='http://www.w3.org/2005/Atom'><entry><title>B</title>"
            b"<link rel='alternate' href='https://example.com/b'/>"
            b"<published>2026-12-15T10:00:00Z</published></entry></feed>")
    assert feed_items(rss) == [FeedItem("A", "https://example.com/a", "2026-12-15T10:00:00+00:00")]
    assert feed_items(atom)[0].link == "https://example.com/b"
    facts = facts_from_slots({"lede": "L.", "numbers": ["n1", "n2"], "scale_anchor": {"x": 1},
                              "quote": {"text": "Q", "name": "Katie Paul"}, "tension": "T."})
    assert [f.id for f in facts] == ["p1", "p2", "p3", "p4", "p5"]
    assert facts[3].speaker == "Katie Paul" and all(f.kind == "claim" and f.ok for f in facts)
    print("packets OK (run `build` or `list` for the real thing)")
