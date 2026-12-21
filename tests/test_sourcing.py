"""fix7/sourcing: genre and byline read from the source, attribution_unbound,
column_outlet_credit, relative times, the people list and their plumbing.

The cases are baseline 7's own shipped errors (reg-policy-theguardian-trump,
propublica, cnbc, bbc sports, the Oakland Roots column) and the true credits
the first prototype of the check misread (the stored replay's near misses).
"""

from __future__ import annotations

import pytest

from hyperfeed.checks import credit
from hyperfeed.checks import facts as fact_checks
from hyperfeed.records import (BYLINE_SPAN_ID, Fact, Person, Sentence, Source, Span, byline,
                               byline_genre, check_spans, fact_from, to_dict)
from hyperfeed.text import genre


def spans_of(lines, outlet="The Guardian", genre_="", author="", origin=""):
    src = Source("https://example.test/a", "T", outlet, "2026-12-16", " ".join(lines),
                 [Span(i, t) for i, t in enumerate(lines, 1)], genre=genre_, author=author,
                 origin=origin)
    return check_spans(src)


def fact(text, span_ids, attribution="", voice="speech", fid="f1"):
    return Fact(fid, text, "claim", list(span_ids), attribution=attribution, voice=voice)


# ------------------------------------------------------------------ genre

def src(url, title, lines, outlet="X"):
    return Source(url, title, outlet, "", " ".join(lines), [Span(i, t) for i, t in enumerate(lines, 1)])


def test_a_commentary_url_is_opinion():
    assert genre.describe(src("https://calmatters.org/commentary/2026/12/x/", "T",
                              ["Newsom appeared this week to have suffered a setback."])).genre \
        == "opinion"


def test_a_closing_author_bio_makes_a_signed_column_and_names_its_author():
    m = genre.describe(src("https://www.theguardian.com/football/2026/dec/16/x", "T",
                           ["The Oakland Roots seemed to have everything going for them.",
                            "And the club's demise is instructive.",
                            "Leander Schaerlaeckens is the author of The Long Game, which is out now.",
                            "He teaches at Marist University."]))
    assert (m.genre, m.author) == ("opinion", "Leander Schaerlaeckens")


def test_materials_provided_by_is_a_republished_release_with_its_issuer():
    m = genre.describe(src("https://www.sciencedaily.com/releases/2026/12/x.htm", "T",
                           ["Scientists have discovered that stone tools date back 146,000 years.",
                            "Materials provided by Field Museum."]))
    assert (m.genre, m.origin) == ("press_release", "Field Museum")


def test_a_podcast_url_or_a_narrator_introducing_a_guest_is_an_interview():
    assert genre.describe(src("https://www.theverge.com/podcast/982434/x", "T",
                              ["Hello there everyone."])).genre == "interview"
    assert genre.describe(src("https://example.test/a/b", "T",
                              ["Today on the show, I'm talking with Robert Hart about maths."])) \
        .genre == "interview"


def test_first_person_narration_in_the_opening_lines_is_a_column():
    lines = ["Napoleon is master of Europe", "I see it is once again time to talk finance.",
             "Five firms are working with Nvidia on $500 billion in financing.",
             "I want to point something out.", "This is not a done deal.",
             "The guess I would make is that the deal shrinks.", "Huang said chips are assets."]
    assert genre.describe(src("https://www.theverge.com/ai/1/x", "T", lines)).genre == "opinion"


def test_a_quoted_statement_late_in_a_news_story_is_not_a_column():
    lines = ["Toby Gorman is out as head of the studio, Variety has confirmed.",
             "There is no word yet on who will run the division.",
             "Under his watch the division produced several series.",
             "Gorman shared a statement with staff on Tuesday.",
             "The network thanked him for his work.", "Deadline was first with the news.",
             "Getting to make television with people this talented has been a privilege.",
             "What I will remember most is how much fun we had along the way.",
             "I am grateful to everyone who made it possible."]
    assert genre.describe(src("https://variety.com/2026/tv/news/x/", "T", lines)).genre == "news"


def test_a_publishers_own_post_is_a_vendor_post_or_a_customer_story():
    lines = ["Using OpenAI Codex, Asana replaced a testing system.",
             "Asana completed the work in two weeks.", "Asana engineers reviewed it."]
    assert genre.describe(src("https://openai.com/index/asana",
                              "Asana cleared 5 years of engineering work in 2 weeks with Codex",
                              lines, "OpenAI"), news_outlet=False).genre == "customer_story"
    assert genre.describe(src("https://openai.com/index/teens", "Introducing ChatGPT for Teens",
                              ["We are introducing ChatGPT for Teens."], "OpenAI"),
                          news_outlet=False).genre == "vendor_post"


def test_additional_reporting_is_not_the_author():
    m = genre.describe(src("https://arstechnica.com/ai/2026/08/x/", "T",
                           ["Meta ran ads for an app.", "Additional reporting by Tim Marchman."]))
    assert m.author == ""


def test_packets_are_labelled_at_load_and_never_written_back(tmp_path, monkeypatch):
    from hyperfeed import config
    from hyperfeed.eval import packets as P
    from hyperfeed.records import Packet
    monkeypatch.setattr(config, "EVAL_DIR", tmp_path)
    p = Packet("reg-x", ["regular"], src("https://calmatters.org/commentary/2026/12/x/", "T",
                                         ["Newsom suffered a setback."], "CalMatters"))
    P.save_packets([p])
    saved = (tmp_path / "packets" / "reg-x.json").read_text()
    assert '"genre": ""' in saved
    assert P.load_packets()[0].source.genre == "opinion"


# ----------------------------------------------------------------- byline

def test_the_byline_names_a_columns_author_and_still_ends_on_the_publisher():
    b = byline(Source("u", "T", "The Guardian", "", "x", [Span(1, "x")], genre="opinion",
                      author="Leander Schaerlaeckens"))
    assert b.text == ("This opinion column was written by Leander Schaerlaeckens and "
                      "published by The Guardian.")
    assert byline_genre(b) == "opinion"
    plain = byline(Source("u", "T", "BBC News", "", "x", [Span(1, "x")], genre="news"))
    assert plain.text == "This article was published by BBC News." and byline_genre(plain) == ""
    release = byline(Source("u", "T", "ScienceDaily", "", "x", [Span(1, "x")],
                            genre="press_release", origin="Field Museum"))
    assert release.text == ("This press release was issued by Field Museum and published by "
                            "ScienceDaily.")


def test_the_mutation_generator_still_reads_the_publisher():
    from hyperfeed.eval import mutations
    spans = spans_of(["x."], genre_="opinion", author="Jane Roe")
    assert mutations._publisher(spans) == "The Guardian"


def test_people_round_trip_and_old_facts_load_without_them():
    f = Fact("f1", "x", "event", [1], people=[Person("Robert Hart", "The Verge's AI reporter", 1)])
    assert fact_from(to_dict(f)) == f
    old = to_dict(Fact("f1", "x", "event", [1]))
    del old["people"]
    assert fact_from(old).people == []


# ------------------------------------------------------ attribution_unbound

TRUMP = ["Let's take a brief guide to how he spent 2026.",
         "Renee Good, a 37-year-old mother of three, is shot and killed by immigration agents "
         "in Minneapolis.",
         "Good was observing agents' activities, and Trump defends the shooting, calling her a "
         "\u201cprofessional agitator\u201d.",
         "Two weeks later, agents shoot and kill Alex Pretti, a 37-year-old nurse."]


def test_the_outlets_report_credited_to_a_party_it_quotes_is_unbound():
    spans = spans_of(TRUMP)
    f3 = fact("Renee Good is shot and killed by immigration agents in Minneapolis, and Donald "
              "Trump defends the shooting.", [2, 3], "Donald Trump")
    line = ("Donald Trump says Renee Good, a 37-year-old mother of three who was observing "
            "immigration agents' activities, was shot and killed by immigration agents in "
            "Minneapolis.")
    got = credit.attribution_unbound(line, [f3], spans)
    assert got and "Donald Trump" in got[0] and "[2] narrator" in got[0]
    assert not credit.attribution_unbound("Donald Trump defended the shooting, calling Good a "
                                          "professional agitator.", [f3], spans)


KAO = ["\u201cI never brokered any such arrangement,\u201d he wrote in an email to ProPublica.",
       "Federal law at the time barred individuals from contributing more than $2,600 to a "
       "candidate during a primary.",
       "Kao estimated he, his wife and Navatek spent close to $250,000."]


def test_a_statement_of_the_law_is_not_kaos_and_his_estimate_is():
    spans = spans_of(KAO, outlet="ProPublica")
    f7 = fact("Federal law barred contributions over $2,600, and Kao estimated he spent close "
              "to $250,000.", [2, 3], "Martin Kao")
    assert credit.attribution_unbound("Kao said federal law at the time barred individuals from "
                                      "contributing more than $2,600 to a candidate during a "
                                      "primary.", [f7], spans)
    assert not credit.attribution_unbound("Kao estimated he, his wife and Navatek spent close "
                                          "to $250,000.", [f7], spans)
    merged = credit.fact_attribution_unbound(f7, spans)
    assert merged and "make that clause a fact of its own" in merged[0]


def test_a_speech_verb_does_not_reach_back_over_a_leading_clause():
    spans = spans_of(["It would mandate ADS-B In on all aircraft.",
                      "While the House of Representatives still needs to pass the bill before "
                      "ADS-B In technology is mandated by the FAA, Transportation Secretary Sean "
                      "Duffy said he expects the change to finally take place soon."],
                     outlet="CNBC")
    f3 = fact("The House still needs to pass the bill, but Sean Duffy said he expects the change "
              "soon.", [2], "Sean Duffy")
    got = credit.attribution_unbound("Transportation Secretary Sean Duffy said the House of "
                                     "Representatives still needs to pass the bill before ADS-B "
                                     "In technology is mandated by the FAA.", [f3], spans)
    assert got and "(clause)" in got[0]
    assert not credit.attribution_unbound("Sean Duffy said he expects the change to finally "
                                          "take place soon.", [f3], spans)


def test_an_attribution_placed_last_reaches_back_over_its_sentence():
    spans = spans_of(["Supermicro has confirmed that it has already made changes.",
                      "It also fired several employees that an internal investigation "
                      "connected to the scheme, Tom's Hardware reported."], outlet="Ars Technica")
    f = fact("Supermicro fired several employees an internal investigation connected to the "
             "scheme.", [2], "Tom's Hardware")
    assert not credit.attribution_unbound("Tom's Hardware reported that Supermicro fired "
                                          "several employees an internal investigation "
                                          "connected to the scheme.", [f], spans)
    swapped = credit.attribution_unbound("Supermicro has confirmed it fired several employees "
                                         "that an internal investigation connected to the "
                                         "scheme.", [f], spans)
    assert swapped and "other" in swapped[0]


@pytest.mark.parametrize("lines,line,party", [
    # A quotation opening the next sentence comments on one that credits no one.
    (["Adversa didn't report the behavior to Google.",
      "Over the past few weeks, however, Gemini has grown increasingly resistant to the attack.",
      "\u201cWe can't attribute the change,\u201d the security firm said."],
     "Adversa said Gemini has grown increasingly resistant to the attack over the past few weeks.",
     "Adversa"),
    # A paraphrase continued from the sentence before, attribution placed last there.
    (["A fund drive to build their own playing venue had fallen short, the team said.",
      "The club could not sustain themselves without a stadium.",
      "\u201cWe are heartbroken to step away from this dream,\u201d read a statement."],
     "The Oakland Roots said the club could not sustain themselves without a stadium.",
     "Oakland Roots"),
    # A list a speaker introduces.
    (["Nandy also announced plans to move BBC headquarters out of London.",
      "- Current exemptions will remain for those aged 75 or over",
      "- The new fee will be collected through the existing TV licensing system, not via "
      "council tax"],
     "Nandy said the new fee would be collected through the existing TV licensing system, not "
     "via council tax.", "Nandy"),
    # A host relaying the news is speaking.
    (["Jimmy Kimmel opened Tuesday's show with news that the Open AI leaders Sam Altman and "
      "Greg Brockman were making the rounds in Washington to convince Congress to take AI "
      "regulation more seriously."],
     "Jimmy Kimmel reported that Open AI leaders Sam Altman and Greg Brockman were making the "
     "rounds in Washington to convince Congress to take AI regulation more seriously.",
     "Jimmy Kimmel"),
    # A second verb of the same subject.
    (["The FAA finished 2025 with 14,832 controllers on staff but expects to lose 1,711 of them "
      "this year."],
     "The FAA expects to lose 1,711 of its 14,832 controllers this year.", "FAA"),
    # A described party, written in lower case in the source.
    (["For years, archaeologists generally believed that ancient humans in East Asia had "
      "relatively limited technological development."],
     "Archaeologists have generally believed that ancient humans in East Asia had relatively "
     "limited technological development.", "Archaeologists"),
])
def test_true_credits_the_prototype_misread_stay_quiet(lines, line, party):
    spans = spans_of(lines, outlet="BBC News")
    f = fact(line, list(range(1, len(lines) + 1)), party)
    assert credit.attribution_unbound(line, [f], spans) == []


def test_the_same_claim_credited_elsewhere_in_the_article_clears_it():
    """Stampli: OpenAI narrates the 243-to-77 result, and later the Stampli
    team is said to estimate it. A shared figure is enough to clear."""
    lines = ["With OpenAI tools, they compressed an estimated 243 hours of production work into "
             "about 77, while keeping full human review on everything customer-facing."] \
        + [f"Filler sentence number {i} about the launch." for i in range(2, 9)] \
        + ["Across the workflow, the Stampli team estimates the launch would have taken about "
           "243 modeled active role-hours without Codex.",
           "With Codex, it took approximately 77, saving roughly 166 hours."]
    spans = spans_of(lines, outlet="OpenAI")
    f = fact("Stampli estimates the team compressed 243 hours of work into about 77.", [1],
             "Stampli")
    assert credit.attribution_unbound("Stampli estimates that with OpenAI tools the team "
                                      "compressed an estimated 243 hours of production work "
                                      "into about 77 hours.", [f], spans) == []


def test_owners_and_interviews_and_non_credits_are_never_unbound():
    spans = spans_of(["Agentic Search introduces a multi-step retrieval loop for finding "
                      "information across sources."], outlet="Mistral AI")
    f = fact("Agentic Search introduces a multi-step retrieval loop.", [1], "", "none")
    # "adds" with no reported clause is a feature, not a credit.
    assert credit.attribution_unbound("Mistral Agentic Search adds a multi-step retrieval loop "
                                      "for finding information across sources.", [f], spans) == []
    # The publisher owns the article's voice.
    assert credit.attribution_unbound("Mistral AI says Agentic Search introduces a multi-step "
                                      "retrieval loop for finding information.", [f], spans) == []
    # An interview has no narrator.
    iv = spans_of(["OpenAI said the problems had seen no progress in ten years.",
                   "The wording was later changed quite quietly."], outlet="The Verge",
                  genre_="interview")
    g = fact("The wording was later changed quite quietly.", [2], "Robert Hart")
    assert credit.attribution_unbound("Robert Hart says the wording was later changed quite "
                                      "quietly.", [g], iv) == []
    assert credit.fact_attribution_unbound(g, iv) == []


def test_a_fact_clause_naming_its_own_party_is_not_a_merge():
    spans = spans_of(["Marques Brownlee took issue with Haapoja likening generative AI to a "
                      "camera, and emphasized that gen AI is trained on human-made material."],
                     outlet="The Verge")
    f = fact("Marques Brownlee took issue with Haapoja likening generative AI to a camera, and "
             "emphasized that gen AI is trained on human-made material.", [1], "Marques Brownlee",
             "quoted")
    assert credit.fact_attribution_unbound(f, spans) == []


def test_check_fact_records_a_merge_as_advisory():
    spans = spans_of(KAO, outlet="ProPublica")
    f7 = fact("Federal law at the time barred individuals from contributing more than $2,600 to "
              "a candidate during a primary, and Kao estimated he spent close to $250,000.",
              [2, 3], "Martin Kao")
    fact_checks.check_fact(f7, spans)
    assert f7.checks["attribution_unbound"]["ok"] is False
    assert "attribution_unbound" in fact_checks.ADVISORY_FACT_CHECKS


# ---------------------------------------------------- column_outlet_credit

OAKLAND = ["The Oakland Roots seemed to have everything going for them.",
           "The uprooting says a lot about why pro sports look the way they do."]


def test_a_signed_columns_argument_credited_to_its_outlet_is_blocking():
    spans = spans_of(OAKLAND, genre_="opinion", author="Leander Schaerlaeckens")
    got = credit.column_outlet_credit("The Guardian says the uprooting says a lot about why pro "
                                      "sports look the way they do.", spans)
    assert got and got[0][1] is True and "Leander Schaerlaeckens" in got[0][0]
    assert credit.column_outlet_credit("Leander Schaerlaeckens argues the uprooting says a lot.",
                                       spans) == []


def test_an_unsigned_column_reporting_is_advisory_and_arguing_is_fine():
    spans = spans_of(["Newsom could still win."], outlet="CalMatters", genre_="opinion")
    got = credit.column_outlet_credit("CalMatters reports that Newsom could still win.", spans)
    assert got and got[0][1] is False
    assert credit.column_outlet_credit("CalMatters argues that Newsom could still win.", spans) == []
    news = spans_of(["Newsom could still win."], outlet="CalMatters")
    assert credit.column_outlet_credit("CalMatters reports that Newsom could still win.", news) == []


def test_verify_turns_an_unbound_credit_into_a_blocking_defect():
    from hyperfeed.stages import verify
    spans = spans_of(KAO, outlet="ProPublica")
    f7 = fact("Federal law barred contributions over $2,600, and Kao estimated he spent close "
              "to $250,000.", [2, 3], "Martin Kao")
    s = Sentence(0, "Kao said federal law at the time barred individuals from contributing more "
                    "than $2,600 to a candidate during a primary.", "fact", ["f1"])
    got = verify._credit_defects(s, {"f1": f7}, spans)
    assert [(d.check, d.blocking) for d in got] == [("attribution_unbound", True)]
    assert verify._credit_defects(Sentence(1, s.text, "context", []), {"f1": f7}, spans) == []


# ----------------------------------------------------------- relative_time

@pytest.mark.parametrize("text,bad", [
    ("Streeter said a hike tomorrow still looks more likely than not.", True),
    ("The Oakland Roots announced the week before last that they were folding.", True),
    ("In December, Minnesota prosecutors will go on to charge an agent.", True),
    ("Preorders start today and ship on September 22.", True),
    ("The Oakland Roots announced in early December that they were folding.", False),
    ("Meta expects to produce 20 million glasses this year.", False),
    ("Kimmel joked, \u201cI'll see you tomorrow\u201d.", False),
])
def test_relative_times_in_a_facts_own_words_are_sent_back(text, bad):
    f = Fact("f1", text, "claim", [1])
    assert bool(fact_checks.relative_time_problems(f)) is bad


# ------------------------------------------------------- extract plumbing

def test_people_keep_only_descriptors_the_article_writes():
    from hyperfeed.stages import extract as ex
    spans = spans_of(["Today on Decoder, I'm talking with Robert Hart, The Verge's London-based "
                      "AI reporter, about mathematics.",
                      "Johannes Schmitt said he was impressed."], outlet="The Verge")
    got = ex.valid_people([
        {"name": "Robert Hart", "descriptor": "The Verge's London-based AI reporter", "span_id": 1},
        {"name": "Johannes Schmitt", "descriptor": "a mathematician", "span_id": 2},
        {"name": "Robert Hart", "descriptor": "a reporter", "span_id": 0},
    ], spans)
    assert list(got) == ["Robert Hart"]
    assert got["Robert Hart"].descriptor == "The Verge's London-based AI reporter"


def test_a_columns_outlet_credit_becomes_its_author_and_people_attach():
    from hyperfeed.stages import extract as ex
    source = Source("https://www.theguardian.com/football/x", "T", "The Guardian", "2026-12-16",
                    "x", [Span(1, "x")], genre="opinion", author="Leander Schaerlaeckens")
    f = Fact("f1", "The uprooting says a lot about US sports.", "claim", [1],
             attribution="The Guardian", voice="speech")
    hart = Person("Robert Hart", "The Verge's AI reporter", 1)
    out = ex._finish(f, source, {"Robert Hart": hart})
    assert (out.voice, out.attribution, out.people) == ("publisher", "Leander Schaerlaeckens", [])
    g = ex._finish(Fact("f2", "Hart thinks the paperwork runs to hundreds of pages.", "claim", [1],
                        attribution="Robert Hart", voice="speech"), source, {"Robert Hart": hart})
    assert g.people == [hart]


def test_the_user_prompt_carries_genre_author_and_issuer():
    from hyperfeed.stages import extract as ex
    s = Source("u", "T", "ScienceDaily", "2026-12-16", "x", [Span(1, "x")],
               genre="press_release", origin="Field Museum")
    p = ex.user_prompt(s, s.spans, 1)
    assert "Genre: press_release" in p and "Issued by: Field Museum" in p
    s2 = Source("u", "T", "The Guardian", "", "x", [Span(1, "x")], genre="opinion",
                author="Leander Schaerlaeckens")
    assert "Author: Leander Schaerlaeckens" in ex.user_prompt(s2, s2.spans, 1)


def test_the_genre_decides_first_party_over_the_models_reading():
    from hyperfeed.stages import extract as ex
    base = dict(url="u", title="T", outlet="OpenAI", published="", text="x", spans=[Span(1, "x")])
    assert ex._first_party(Source(**base, genre="customer_story"), {"article": "news"})
    assert not ex._first_party(Source(**base, genre="news"), {"article": "first_party"})
    assert ex._first_party(Source(**base), {"article": "first_party"})


def test_the_writer_is_given_each_persons_descriptor():
    from hyperfeed.stages import write
    f = Fact("f1", "Hart thinks the paperwork runs long.", "claim", [1], attribution="Robert Hart",
             voice="speech", people=[Person("Robert Hart", "The Verge's AI reporter", 1)])
    assert "Robert Hart is described as The Verge's AI reporter" in write.fact_lines([f], set())


def test_the_new_roles_exist():
    from hyperfeed.records import FACT_ROLES
    assert {"allegation", "response", "thesis"} <= set(FACT_ROLES)


def test_a_source_read_at_extract_time_keeps_only_what_its_text_shows():
    from hyperfeed.stages import extract as ex
    column = Source("https://calmatters.org/commentary/2026/12/x/", "T", "CalMatters", "",
                    "x", [Span(1, "Newsom suffered a setback.")])
    assert ex.with_genre(column).genre == "opinion"
    plain = Source("https://openai.com/index/x", "T", "OpenAI", "", "x",
                   [Span(1, "We are introducing a product.")])
    # "news" would only be a default here: the model's own reading stays.
    assert ex.with_genre(plain).genre == ""
