"""Frozen eval packets: v1 dedup and failure seeds, regular-feed selection,
immutable persistence, and extraction that never fetches on its own."""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from hyperfeed import config
from hyperfeed.eval import packets as P
from hyperfeed.fetch import extract
from hyperfeed.records import Packet

ROOT = Path(__file__).resolve().parents[1]

GROK = "https://arstechnica.com/security/2026/08/grok-exfiltrates-user-data/"
MAC = "https://arstechnica.com/apple/2026/08/with-new-mac-studio-and-mac-mini-apple/"
ASANA = "https://openai.com/index/asana"


def _report(url: str, text: str, title: str = "T", slots: dict | None = None) -> dict:
    return {"story": {"title": title, "url": url, "is_update": False, "prior_slots": []},
            "fetched_at": "2026-08-01T00:00:00+00:00", "source_text": text,
            "images": [], "rejected_images": [],
            "slots": slots or {"lede": f"Lede of {title}.", "so_what": "Why.", "numbers": ["n: 5"],
                               "scale_anchor": None, "quote": None, "tension": "But."}}


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    v1, ev = tmp_path / "v1", tmp_path / "eval"
    monkeypatch.setattr(config, "V1_DATA_DIR", v1)
    monkeypatch.setattr(config, "EVAL_DIR", ev)
    return v1, ev


def _seed_runs(v1: Path) -> None:
    runs = v1 / "runs"
    # run9 and run10: string order would make run9 "newest"; numeric must not.
    _write(runs / "run9" / "reports.json", {"reports": [
        _report(ASANA, "Old Asana text here. It has two sentences.", "Asana old"),
        _report(GROK, "Grok old text. Researchers found a hole.", "Grok"),
    ], "dropped": []})
    _write(runs / "run10" / "reports.json", {"reports": [
        _report(ASANA, "New Asana text here. It has three sentences now. Really.", "Asana new"),
        _report(GROK, "Grok new text. Researchers found a hole.", "Grok"),
    ], "dropped": []})
    _write(runs / "run2" / "reports.json", {"reports": [
        _report(ASANA, "Oldest Asana text. Fine.", "Asana oldest",
                slots={"lede": "Asana shipped.", "numbers": ["users: 5"], "quote":
                       {"text": "It works", "name": "Dana Lee", "role": "CEO"}, "tension": "Cost."}),
        _report(GROK, "Grok oldest text. Researchers found a hole.", "Grok"),
    ], "dropped": []})
    _write(runs / "run56" / "reports.json", {"reports": [
        _report(MAC, "Apple refreshed the Mac Studio. macOS 26.2 shipped last December.", "Mac")]})
    _write(runs / "run56" / "segment.json", {"items": [{"url": MAC, "body":
            "Thunderbolt 5 clustering, plus macOS 26.2 arriving in December, is the mechanism. "
            "The starting price is $5,499 — roughly ten midrange GPUs."}]})
    _write(runs / "run56" / "published.json", {"key": "tech/run56.mp3"})
    # run46 lacks reports but carries the Grok transition leak; no published marker.
    _write(runs / "run46" / "segment.json", {"items": [{"url": GROK, "body":
            "Then, to the breach at Microsoft. Researchers found a way past Grok."}]})
    _write(runs / "notarun" / "reports.json", {"reports": [_report("https://x.com/y", "Z. Q.")]})


def test_v1_one_packet_per_url_newest_run_first(dirs):
    v1, _ = dirs
    _seed_runs(v1)
    packets = P.build_v1_packets()
    base = [p for p in packets if "update" not in p.tags]
    assert sorted(p.source.url for p in base) == sorted([ASANA, GROK, MAC])
    asana = next(p for p in base if p.source.url == ASANA)
    assert asana.source.title == "Asana new"          # run10, not run9
    assert asana.id == "v1-asana" and asana.tags[:2] == ["v1", "ai"]
    assert [s.id for s in asana.source.spans] == [1, 2, 3]
    assert "3 run(s) (run2..run10)" in asana.notes
    assert base[0].source.url == MAC                  # newest run first
    assert asana.source.outlet == "OpenAI"


def test_v1_failure_seeds_need_their_evidence(dirs):
    v1, _ = dirs
    _seed_runs(v1)
    by_url = {p.source.url: p for p in P.build_v1_packets() if "update" not in p.tags}
    mac, grok = by_url[MAC], by_url[GROK]
    assert "v1_failure" in mac.tags and "arriving in December" in mac.notes
    assert "midrange GPUs" in mac.notes and mac.source.published == "2026-08"
    assert "v1_failure" in grok.tags and "breach at Microsoft" in grok.notes
    assert "v1_failure" not in by_url[ASANA].tags
    assert "Published in 1 v1 episode(s): run56." in mac.notes
    # Remove the evidence: the seed must not be tagged blindly.
    _write(v1 / "runs" / "run46" / "segment.json", {"items": []})
    grok2 = next(p for p in P.build_v1_packets() if p.source.url == GROK and "update" not in p.tags)
    assert "v1_failure" not in grok2.tags


def test_v1_update_twins_carry_prior_facts(dirs, monkeypatch):
    v1, _ = dirs
    _seed_runs(v1)
    packets = P.build_v1_packets()
    twins = [p for p in packets if "update" in p.tags]
    assert {t.source.url for t in twins} == {ASANA, GROK}   # >= 3 runs each
    asana = next(t for t in twins if t.source.url == ASANA)
    assert asana.id == "v1-asana-update" and "run2" in asana.notes and "CHANGED" in asana.notes
    assert [f.text for f in asana.prior_facts] == ["Asana shipped.", "users: 5",
                                                   'Dana Lee: "It works"', "Cost."]
    assert all(f.kind == "claim" and f.ok and f.span_ids == [] for f in asana.prior_facts)
    assert asana.prior_facts[2].speaker == "Dana Lee"
    grok = next(t for t in twins if t.source.url == GROK)
    assert "CHANGED" in grok.notes                       # three different texts
    assert len({p.id for p in packets}) == len(packets)


def test_gemini_fixture_packet_when_runs_lack_it(dirs):
    v1, _ = dirs
    _seed_runs(v1)
    _write(v1 / "fixtures" / "run6_report.json", _report(
        "https://arstechnica.com/ai/2026/07/google-reveals-gemini-robotics-2-0/",
        "Gemini Robotics 2 includes three models. Gemini Robotics ER 2 identifies key moments "
        "with almost 90 percent accuracy.", "Gemini",
        slots={"lede": "Gemini Robotics 2 can identify key moments with up to 90% accuracy."}))
    gem = [p for p in P.build_v1_packets() if "gemini" in p.id]
    assert len(gem) == 1 and "v1_failure" in gem[0].tags and "near-miss" in gem[0].notes


def test_v1_missing_dir_raises(dirs):
    with pytest.raises(FileNotFoundError):
        P.build_v1_packets()


def test_save_is_immutable_and_load_filters_by_all_tags(dirs):
    v1, ev = dirs
    _seed_runs(v1)
    packets = P.build_v1_packets()
    written, skipped = P.save_packets(packets)
    assert len(written) == len(packets) and not skipped
    assert (ev / "packets" / "v1-asana.json").stat().st_mode & 0o777 == 0o600
    changed = [Packet(packets[0].id, ["v1"], packets[0].source, notes="changed")]
    assert P.save_packets(changed) == ([], [packets[0].id])
    kept = next(p for p in P.load_packets() if p.id == packets[0].id)
    assert kept.notes == packets[0].notes                     # not overwritten
    assert P.save_packets(changed, force=True) == ([packets[0].id], [])
    assert next(p for p in P.load_packets() if p.id == packets[0].id).notes == "changed"
    loaded = {p.id: p for p in P.load_packets()}
    # The genre is read at load and never saved: the loaded packet is the
    # built one with its metadata filled.
    assert loaded["v1-asana-update"] == P.with_metadata(
        next(p for p in packets if p.id == "v1-asana-update"))
    assert {p.id for p in P.load_packets(["v1", "update"])} == {"v1-asana-update",
                                                                 next(p.id for p in packets if "grok" in p.id and "update" in p.tags)}
    assert P.load_packets(["regular"]) == []


# ------------------------------------------------------------- regular


@dataclass
class FakeResult:
    final_url: str
    status: int
    body: bytes


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Sport</title>
<item><title>Live: every goal as it happens</title><link>https://news.example/sport/live/123</link></item>
<item><title>AI referees trialled in league</title><link>https://news.example/sport/ai-refs</link></item>
<item><title>Short teaser</title><link>https://news.example/sport/teaser</link></item>
<item><title>United win the cup final</title><link>https://news.example/sport/cup-final</link>
<pubDate>Tue, 15 Dec 2026 18:30:00 GMT</pubDate></item>
<item><title>Another match report</title><link>https://news.example/sport/other</link></item>
</channel></rss>"""


def _fake_fetch(calls):
    def fetch(url):
        calls.append(url)
        if url.endswith("rss.xml"):
            return FakeResult(url, 200, RSS)
        return FakeResult(url, 200, url.encode())
    return fetch


def _fake_extract(body: bytes, url: str) -> dict:
    words = 50 if url.endswith("teaser") else 450
    return {"title": "", "text": " ".join(["word."] * words), "published": ""}


def test_regular_picks_first_eligible_article(dirs):
    calls: list[str] = []
    feed = P.Feed("Example News", "sports", "https://news.example/sport/rss.xml")
    logs: list[str] = []
    out = P.build_regular_packets((feed,), fetcher=_fake_fetch(calls),
                                  extractor=_fake_extract, log=logs.append)
    assert len(out) == 1
    p = out[0]
    assert p.source.url == "https://news.example/sport/cup-final"
    assert p.tags == ["regular", "sports"] and p.source.outlet == "Example News"
    assert p.source.title == "United win the cup final"
    assert p.source.published == "2026-12-15T18:30:00+00:00"
    assert p.id == "reg-sports-examplenews-cup-final"
    # Never fetched the live blog or the AI story; tried the teaser and skipped it.
    assert "https://news.example/sport/live/123" not in calls
    assert "https://news.example/sport/ai-refs" not in calls
    assert any("50 words" in line for line in logs)


def test_regular_gives_up_on_an_outlet_that_refuses_the_bot(dirs):
    calls: list[str] = []

    def fetch(url):
        calls.append(url)
        if url.endswith("rss.xml"):
            return FakeResult(url, 200, RSS)
        raise RuntimeError("ReadTimeout")
    logs: list[str] = []
    out = P.build_regular_packets((P.Feed("X", "sports", "https://news.example/sport/rss.xml"),),
                                  fetcher=fetch, extractor=_fake_extract, log=logs.append)
    assert out == [] and len(calls) == 1 + P.MAX_FETCH_FAILURES
    assert any("giving up" in line for line in logs)


def test_regular_skips_feeds_already_saved_unless_refresh(dirs):
    feed = P.Feed("Example News", "sports", "https://news.example/sport/rss.xml")
    first = P.build_regular_packets((feed,), fetcher=_fake_fetch([]), extractor=_fake_extract,
                                    log=lambda s: None)
    P.save_packets(first)
    calls: list[str] = []
    again = P.build_regular_packets((feed,), fetcher=_fake_fetch(calls), extractor=_fake_extract,
                                    log=lambda s: None)
    assert again == [] and calls == []
    fresh = P.build_regular_packets((feed,), fetcher=_fake_fetch(calls), extractor=_fake_extract,
                                    log=lambda s: None, refresh=True)
    assert len(fresh) == 1 and fresh[0].id != first[0].id   # never reuses a saved id


def test_regular_bad_feed_is_logged_not_fatal(dirs):
    def fetch(url):
        raise RuntimeError("boom")
    logs: list[str] = []
    out = P.build_regular_packets((P.Feed("X", "science", "https://x.example/f"),),
                                  fetcher=fetch, extractor=_fake_extract, log=logs.append)
    assert out == [] and any("boom" in line for line in logs)


def test_regular_code_bugs_still_raise(dirs):
    def fetch(url):
        raise KeyError("bug")
    with pytest.raises(KeyError):
        P.build_regular_packets((P.Feed("X", "science", "https://x.example/f"),),
                                fetcher=fetch, extractor=_fake_extract, log=lambda s: None)


def test_feed_items_rss_and_atom():
    items = P.feed_items(RSS)
    assert [i.link for i in items][:2] == ["https://news.example/sport/live/123",
                                           "https://news.example/sport/ai-refs"]
    atom = (b"<feed xmlns='http://www.w3.org/2005/Atom'><entry><title>B</title>"
            b"<link rel='enclosure' href='https://x/b.mp3'/><link href='https://x/b'/>"
            b"<updated>2026-12-15T10:00:00Z</updated></entry></feed>")
    assert P.feed_items(atom) == [P.FeedItem("B", "https://x/b", "2026-12-15T10:00:00Z")]


def test_feed_items_refuses_entity_bombs():
    bomb = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaaaaaaaa">'
            + b"".join(f'<!ENTITY a{i} "{"&a;" * 10 if i == 0 else f"&a{i-1};" * 10}">'.encode()
                       for i in range(8))
            + b"]><rss><channel><item><title>&a7;</title><link>u</link></item></channel></rss>")
    with pytest.raises(Exception):
        P.feed_items(bomb)


def test_regular_feeds_are_non_ai_and_balanced():
    topics = [f.topic for f in P.REGULAR_FEEDS]
    assert 14 <= len(topics) <= 18
    assert {"sports", "policy", "science", "business", "culture"} <= set(topics)
    assert "ai" not in topics
    assert all(f.url.startswith("https://") for f in P.REGULAR_FEEDS)


# -------------------------------------------------------------- extract

HTML = b"""<html><head><meta property="og:title" content="Council votes to rebuild the bridge">
<meta property="article:published_time" content="2026-11-02T09:00:00Z"></head><body>
<nav><a href="/">Home</a></nav><article><h1>Council votes to rebuild the bridge</h1>
<p>The city council voted 7 to 2 on Tuesday to rebuild the Elm Street bridge, which has been
closed to traffic since a 2024 inspection found corroded beams in its main span.</p>
<p>Construction is expected to begin next spring and last about 18 months, according to the
city's public works department, which put the cost at $41 million.</p>
<p>Residents on both sides of the river have spent two years on detours that add up to 20
minutes to a trip downtown, business owners told the council at a packed meeting.</p></article>
<div class="comments"><p>First! This council is a joke and so is everyone on it.</p></div>
</body></html>"""


def test_article_text_extracts_body_title_date():
    got = extract.article_text(HTML, "https://example.com/news/bridge")
    assert got["title"] == "Council votes to rebuild the bridge"
    assert "voted 7 to 2" in got["text"] and "$41 million" in got["text"]
    assert "First!" not in got["text"]
    assert "\n\n" in got["text"]
    assert got["published"].startswith("2026-11-02")


def test_article_text_takes_bytes_only():
    with pytest.raises(TypeError):
        extract.article_text("https://example.com/", "https://example.com/")  # type: ignore[arg-type]
    with pytest.raises(extract.ExtractionFailed):
        extract.article_text(b"<html><body></body></html>", "https://example.com/")


def test_extract_never_uses_trafilaturas_own_fetching():
    tree = ast.parse((ROOT / "hyperfeed/fetch/extract.py").read_text())
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    banned = {"fetch_url", "fetch_response", "feeds", "spider", "sitemaps", "downloads"}
    assert not (attrs | names) & banned


# ------------------------------------------------------- real v1 data

@pytest.mark.skipif(not (Path(config.V1_DATA_DIR) / "runs").is_dir(), reason="no v1 data here")
def test_real_v1_data_has_33_articles_and_the_known_failures():
    packets = P.build_v1_packets()
    base = [p for p in packets if "update" not in p.tags]
    urls = {p.source.url for p in base}
    assert len([p for p in base if "fixture" not in p.notes]) == 33 == len(urls) - (
        1 if any("fixture" in p.notes for p in base) else 0)
    failures = {p.id for p in base if "v1_failure" in p.tags}
    assert any("mac-studio" in i for i in failures)
    assert any("grok" in i for i in failures)
    assert 3 <= sum("update" in p.tags for p in packets) <= 5
    assert all(p.source.spans for p in packets)


# ------------------------------------------------------ review regressions


def test_transition_leak_is_found_in_every_run_and_story_it_hit(dirs):
    # The worked transition example leaked into three different stories
    # (run46 Grok, run51 Meta glasses, run54 LFM2.5); one hard-coded seed
    # tagged only the first.
    v1, _ = dirs
    _seed_runs(v1)
    meta = "https://arstechnica.com/tech-policy/2026/08/meta-ai-glasses-may-get-creepier/"
    _write(v1 / "runs" / "run51" / "reports.json", {"reports": [_report(meta, "Meta glasses. They record.")]})
    _write(v1 / "runs" / "run51" / "segment.json", {"items": [{"url": meta, "body":
            "Next, the breach at Microsoft. Meta glasses record people."}]})
    by_url = {p.source.url: p for p in P.build_v1_packets() if "update" not in p.tags}
    assert "v1_failure" in by_url[meta].tags and "run51" in by_url[meta].notes
    assert "Next, the breach at Microsoft." in by_url[meta].notes
    assert "v1_failure" in by_url[GROK].tags and "run46" in by_url[GROK].notes


def test_seed_evidence_must_be_in_that_storys_own_item(dirs):
    v1, _ = dirs
    _seed_runs(v1)
    # The Mac needles moved under ANOTHER story's item: not evidence for the Mac.
    _write(v1 / "runs" / "run56" / "segment.json", {"items": [
        {"url": MAC, "body": "Apple refreshed the Mac Studio."},
        {"url": GROK, "body": "macOS 26.2 arriving in December. roughly ten midrange GPUs."}]})
    mac = next(p for p in P.build_v1_packets() if p.source.url == MAC)
    assert "v1_failure" not in mac.tags


def test_feed_items_refuses_entity_bombs_as_a_parse_error():
    import xml.etree.ElementTree as ET
    bomb = (b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaaaaaaaa">'
            + b"".join(f'<!ENTITY a{i} "{"&a;" * 10 if i == 0 else f"&a{i-1};" * 10}">'.encode()
                       for i in range(8))
            + b"]><rss><channel><item><title>&a7;</title><link>u</link></item></channel></rss>")
    with pytest.raises(ET.ParseError):
        P.feed_items(bomb)


def test_article_text_opens_no_connection(monkeypatch):
    import socket

    def refuse(*a, **k):
        raise AssertionError("article_text tried to reach the network")
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    got = extract.article_text(HTML, "https://example.com/news/bridge")
    assert "voted 7 to 2" in got["text"]


@pytest.mark.skipif(not (Path(config.V1_DATA_DIR) / "runs").is_dir(), reason="no v1 data here")
def test_real_v1_transition_leaks_are_all_tagged():
    base = {p.id: p for p in P.build_v1_packets() if "update" not in p.tags}
    for part in ("grok-exfiltrates", "meta-ai-glasses", "lfm25-dspark"):
        hit = [p for i, p in base.items() if part in i]
        assert hit and "v1_failure" in hit[0].tags and "breach at Microsoft" in hit[0].notes, part


# ------------------------------------------------------------- publisher


LIQUID = "https://huggingface.co/blog/LiquidAI/qad"


def test_a_post_a_site_hosts_for_an_org_is_published_by_that_org():
    # Baseline 5 shipped "Hugging Face says" for Liquid AI's own release posts.
    assert P.outlet_of(LIQUID) == "Liquid AI"                        # path spelled out
    assert P.outlet_of(LIQUID, "Today Liquid AI releases QAD.") == "Liquid AI"
    assert P.outlet_of("https://huggingface.co/blog/Dharma-AI/gpu-pt2") == "Dharma AI"
    # The article's own spelling wins, and a trailing path token it never
    # writes is dropped rather than invented.
    assert P.outlet_of("https://huggingface.co/blog/MultiverseComputingCAI/qah",
                       "This work is part of Multiverse Computing's research.") \
        == "Multiverse Computing"
    assert P.outlet_of("https://huggingface.co/blog/nvidia/x", "NVIDIA ships it.") == "NVIDIA"
    # One word of a longer name never stands for it.
    assert P.outlet_of(LIQUID, "A liquid cooling loop.") == "Liquid AI"


def test_the_sites_own_posts_and_other_sites_keep_their_owner():
    assert P.outlet_of("https://huggingface.co/blog/smollm3") == "Hugging Face"
    assert P.outlet_of("https://huggingface.co/blog/huggingface/some-post") == "Hugging Face"
    assert P.outlet_of("https://huggingface.co/blog/zh/smollm3") == "Hugging Face"
    assert P.outlet_of("https://huggingface.co/LiquidAI/LFM2.5-2.6B") == "Hugging Face"
    assert P.outlet_of(ASANA) == "OpenAI"
    assert P.outlet_of("https://www.theguardian.com/football/2026/dec/16/x") == "The Guardian"
    assert P.hosted_org(ASANA) == "" and P.hosted_org(LIQUID) == "LiquidAI"


def _hosted_packet(outlet: str, url: str = LIQUID, tags=("v1", "ai")) -> Packet:
    from hyperfeed.records import Source
    return Packet("v1-qad", list(tags), Source(url, "QAD", outlet, "", "We release QAD.", []))


def test_recomputed_outlet_changes_only_hosted_posts_with_a_stale_outlet():
    assert P.recomputed_outlet(_hosted_packet("Hugging Face")) == "Liquid AI"
    assert P.recomputed_outlet(_hosted_packet("Liquid AI")) is None
    # A regular packet's outlet is its feed's own name: never recomputed.
    assert P.recomputed_outlet(_hosted_packet("Variety", "https://variety.com/2026/x/",
                                              ("regular", "culture"))) is None


def test_outlets_command_reports_and_writes_only_with_write(dirs, capsys):
    _, ev = dirs
    P.save_packets([_hosted_packet("Hugging Face")])
    assert P.main(["outlets"]) == 0
    out = capsys.readouterr().out
    assert "v1-qad: 'Hugging Face' -> 'Liquid AI'" in out and "nothing written" in out
    assert P.load_packets()[0].source.outlet == "Hugging Face"
    assert P.main(["outlets", "--write"]) == 0
    assert P.load_packets()[0].source.outlet == "Liquid AI"
    assert P.main(["outlets"]) == 0 and "0 packet(s) would change" in capsys.readouterr().out


def test_the_org_name_comes_from_prose_never_a_repo_id():
    # Repo ids spell the org as the path does, and can outnumber the name.
    text = ("Today Liquid AI releases LFM2.5. Download LiquidAI/LFM2.5-1.2B-Instruct "
            "or LiquidAI/LFM2.5-1.2B-GGUF, or LiquidAI/LFM2.5-VL.")
    assert P.outlet_of(LIQUID, text) == "Liquid AI"
    assert P.outlet_of("https://huggingface.co/blog/MultiverseComputingCAI/qah",
                       "Multiverse Computing ships it. See MultiverseComputingCAI/a and "
                       "MultiverseComputingCAI/b.") == "Multiverse Computing"
    # A capitalised spelling beats a lower-case one, however often.
    assert P.outlet_of(LIQUID, "liquid ai, liquid ai, Liquid AI") == "Liquid AI"


def test_a_lower_case_handle_is_named_as_the_article_names_it_or_kept():
    url = "https://huggingface.co/blog/{}/post"
    assert P.outlet_of(url.format("meta-llama"), "Meta releases Llama 4 today.") == "Meta"
    assert P.outlet_of(url.format("ibm-granite"), "IBM released Granite.") == "IBM"
    # Never lower-case path words made to look like a name.
    assert P.outlet_of(url.format("deepseek-ai"), "The model is out.") == "deepseek-ai"
    assert P.outlet_of(url.format("meta-llama"), "the meta data") == "meta-llama"
    assert P.outlet_of(url.format("mlabonne"), "By Maxime Labonne.") == "mlabonne"
    # A camel-case segment still spells out where its capitals break.
    assert P.outlet_of(LIQUID, "We release QAD.") == "Liquid AI"
    assert P.outlet_of(LIQUID, "Liquid cooling helps.") == "Liquid AI"


def test_language_and_site_handles_are_the_sites_own_posts():
    for seg in ("en", "pt-br", "zh-cn", "zh", "hf", "ko"):
        assert P.outlet_of(f"https://huggingface.co/blog/{seg}/smollm3") == "Hugging Face", seg


def test_outlets_write_changes_only_the_outlet(dirs):
    _, ev = dirs
    from hyperfeed.storage import files
    P.save_packets([_hosted_packet("Hugging Face")])
    path = ev / "packets" / "v1-qad.json"
    raw = files.read_json(path)
    raw["prior_facts"] = [{"id": "f1", "text": "QAD ships.", "kind": "event", "span_ids": [1]}]
    files.write_json(path, raw)
    assert P.main(["outlets", "--write"]) == 0
    after = files.read_json(path)
    assert after["source"]["outlet"] == "Liquid AI"
    raw["source"]["outlet"] = "Liquid AI"
    assert after == raw                       # no defaults filled in
