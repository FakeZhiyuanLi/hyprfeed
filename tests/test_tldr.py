"""TLDR AI as a DISCOVERY source.

It is a newsletter that summarises other people's reporting, so it is used the
way Hacker News is: to learn what happened, never as the thing a claim is
checked against. A candidate points at the article TLDR cites, and `report`
fetches THAT — verifying a summary against a summary is how a dropped
qualifier becomes a fact.

One issue carries ~18 stories and a handful of paid placements, and the two
are told apart by the anchor text: a story reads "... (7 minute read)", a
placement reads "... (Sponsor)" or is a bare call to action.
"""

import datetime as _dt

import pytest

from discovery import tldr

ISSUE = """
<html><body>
  <a href="https://www.glean.com/?utm_source=3rd-party">Glean costs 4x less per task. (Sponsor)</a>
  <a href="https://www.glean.com/?utm_source=3rd-party">See how Glean compares</a>
  <a href="https://venturebeat.com/ai/glm-5-3?utm_source=tldrai">GLM-5.3 hits the API at 1.4/4.4 per million tokens (2 minute read)</a>
  <a href="https://openai.com/index/pacing/?utm_source=tldrai">OpenAI Slowed Training Over Cyber Risks (9 minute read)</a>
  <a href="http://pages.awscloud.com/workshop">Workshop: Data pipelines (Sponsor)</a>
  <a href="http://pages.awscloud.com/workshop">Get the deep dive.</a>
  <a href="https://arxiv.org/abs/2608.16157?utm_source=tldrai">FreeToken: Edge-Native MoE Serving (24 minute read)</a>
  <a href="/ai/2026-08-18">yesterday</a>
  <a href="https://tldr.tech/signup">subscribe</a>
</body></html>
"""


def test_only_the_cited_stories_become_candidates():
    got = tldr.stories_in(ISSUE, issue_date="2026-08-19")
    assert [c["title"] for c in got] == [
        "GLM-5.3 hits the API at 1.4/4.4 per million tokens",
        "OpenAI Slowed Training Over Cyber Risks",
        "FreeToken: Edge-Native MoE Serving",
    ]


def test_sponsored_placements_are_not_stories():
    urls = " ".join(c["url"] for c in tldr.stories_in(ISSUE, issue_date="2026-08-19"))
    assert "glean.com" not in urls, "a paid placement is not news"
    assert "awscloud" not in urls
    assert "tldr.tech" not in urls, "TLDR's own pages are not the story"


def test_the_candidate_points_at_the_publisher_not_at_tldr():
    first = tldr.stories_in(ISSUE, issue_date="2026-08-19")[0]
    assert first["url"].startswith("https://venturebeat.com/")
    assert first["source"] == "venturebeat.com"


def test_the_tracking_parameter_is_stripped():
    # utm_source=tldrai would make the same article look like two candidates
    # when a feed also carries it, and it is not part of the article's address.
    for c in tldr.stories_in(ISSUE, issue_date="2026-08-19"):
        assert "utm_source" not in c["url"]


def test_the_reading_time_is_kept_as_a_signal():
    got = tldr.stories_in(ISSUE, issue_date="2026-08-19")
    assert got[0]["minutes"] == 2
    assert got[2]["minutes"] == 24


def test_every_candidate_carries_the_issue_date():
    # A briefing filters by AGE before it ranks, so a candidate with no date
    # is ineligible. The issue's date is the date of everything in it.
    for c in tldr.stories_in(ISSUE, issue_date="2026-08-19"):
        assert c["published"].startswith("2026-08-19")
        assert c["eligible"] is True


def test_a_candidate_matches_the_shape_find_writes():
    got = tldr.stories_in(ISSUE, issue_date="2026-08-19")[0]
    for field in ("title", "url", "published", "summary", "source",
                  "eligible", "ineligible_reason", "hn", "signal_score"):
        assert field in got, f"missing {field}"


def test_an_issue_with_no_stories_yields_nothing_rather_than_guessing():
    assert tldr.stories_in("<html><body><p>nothing</p></body></html>",
                           issue_date="2026-08-19") == []


def test_the_newest_issue_url_comes_from_the_feed():
    feed = """<rss><channel>
      <item><title>A</title><link>https://tldr.tech/ai/2026-08-19</link>
            <pubDate>Wed, 19 Aug 2026 00:00:00 GMT</pubDate></item>
      <item><title>B</title><link>https://tldr.tech/ai/2026-08-18</link>
            <pubDate>Tue, 18 Aug 2026 00:00:00 GMT</pubDate></item>
    </channel></rss>"""
    url, date = tldr.newest_issue(feed)
    assert url == "https://tldr.tech/ai/2026-08-19"
    assert date == "2026-08-19"


def test_an_empty_feed_is_not_an_issue():
    assert tldr.newest_issue("<rss><channel></channel></rss>") == (None, None)


@pytest.mark.parametrize("host,expected", [
    ("www.wsj.com", "wsj.com"),        # the prefix goes
    ("wsj.com", "wsj.com"),            # and nothing else does
    ("wired.com", "wired.com"),        # lstrip ate the w and the i
    ("www.theverge.com", "theverge.com"),
])
def test_the_publisher_is_named_correctly(host, expected):
    """`lstrip("www.")` strips a SET of characters, not a prefix.

    So "wsj.com" was recorded as "sj.com" and "wired.com" as "ired.com" —
    every publisher whose name starts with a w or a dot, mislabelled in the
    candidate the ranker and the logs then show.
    """
    html = (f'<a href="https://{host}/a-story">A story (3 minute read)</a>')
    found = tldr.stories_in(html, issue_date="2026-08-20")
    assert [c["source"] for c in found] == [expected]
