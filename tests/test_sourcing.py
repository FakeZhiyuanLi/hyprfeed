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


def test_first_person_inside_single_quotes_or_in_a_dispatch_is_not_a_column():
    uk = ["\u2018I thought I was going to die,\u2019 said Sarah Jones, 34, who was trapped.",
          "\u2018My children were screaming and I could not reach them,\u2019 she told the BBC.",
          "Flooding hit 400 homes in the town on Sunday night.",
          "\u2018I have lived here 40 years and never seen anything like it,\u2019 said Tom Black.",
          "The Environment Agency issued 12 flood warnings."]
    assert genre.describe(src("https://www.bbc.co.uk/news/articles/abc", "Floods", uk)).genre == "news"
    dispatch = ["When I arrived at the factory gates on Monday, 200 workers were on the picket line.",
                "The strike, over a 3% pay offer, is the first at the plant in 30 years.",
                "Union official Mark Hall told me the members would not back down.",
                "I asked the company for comment, and a spokesperson said talks would resume.",
                "Management has offered 3%, while the union wants 7%."]
    assert genre.describe(src("https://www.reuters.com/business/strike/", "Strike", dispatch)).genre \
        == "news"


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


def test_verify_records_an_unbound_credit_near_its_party_as_advisory():
    # Kao is named in the next sentence, so the reading cannot rule out a
    # frame it does not know: advisory, which still stops a Granite rescue.
    from hyperfeed.stages import verify
    spans = spans_of(KAO, outlet="ProPublica")
    f7 = fact("Federal law barred contributions over $2,600, and Kao estimated he spent close "
              "to $250,000.", [2, 3], "Martin Kao")
    s = Sentence(0, "Kao said federal law at the time barred individuals from contributing more "
                    "than $2,600 to a candidate during a primary.", "fact", ["f1"])
    got = verify._credit_defects(s, {"f1": f7}, spans)
    assert [(d.check, d.blocking) for d in got] == [("attribution_unbound", False)]
    assert "attribution_unbound" in verify._NO_RESCUE_CHECKS
    assert verify._credit_defects(Sentence(1, s.text, "context", []), {"f1": f7}, spans) == []


def test_verify_blocks_an_unbound_credit_whose_party_is_written_nowhere_near():
    from hyperfeed.stages import verify
    spans = spans_of(["The company lost $2 billion last year, its third straight annual loss.",
                      "Jones runs the firm's Asian business.",
                      "Shares fell 4% on the news."], outlet="Reuters")
    f1 = fact("The company lost $2 billion last year.", [1], "Smith")
    s = Sentence(0, "Smith says the company lost $2 billion last year.", "fact", ["f1"])
    got = verify._credit_defects(s, {"f1": f1}, spans)
    assert [(d.check, d.blocking) for d in got] == [("attribution_unbound", True)]


def test_a_merge_with_the_partys_own_later_frame_blocks():
    spans = spans_of(["While the House of Representatives still needs to pass the bill before "
                      "ADS-B In technology is mandated by the FAA, Transportation Secretary Sean "
                      "Duffy said he expects the change to finally take place soon."], outlet="CNBC")
    got = credit.attribution_unbound_defects(
        "Sean Duffy said the House of Representatives still needs to pass the bill before ADS-B "
        "In technology is mandated by the FAA.", [fact("x", [1], "Sean Duffy")], spans)
    assert got and got[0][1] is True


# Review of fix7/sourcing: true credits in phrasings no stored run held.
@pytest.mark.parametrize("lines,line", [
    (["Microsoft announced on Tuesday that it will invest $10 billion in data centres in "
      "Portugal over five years.", "The investment will create about 1,000 jobs, the company said."],
     "Microsoft says it will invest $10 billion in data centres in Portugal over five years."),
    (["Microsoft announced in a blog post that it will invest $10 billion in data centres in "
      "Portugal over five years."],
     "Microsoft says it will invest $10 billion in data centres in Portugal over five years."),
    (["Nvidia announced Tuesday it will raise the price of its AI servers by 15 percent starting "
      "in January."],
     "Nvidia says it will raise the price of its AI servers by 15 percent starting in January."),
    (["Microsoft on Tuesday announced plans to invest $10 billion in data centres in Portugal "
      "over five years."],
     "Microsoft says it plans to invest $10 billion in data centres in Portugal over five years."),
    (["Global smartphone shipments fell 4% in the third quarter to 289 million units.",
      "That's according to IDC, which tracks the market."],
     "IDC says global smartphone shipments fell 4% in the third quarter to 289 million units."),
    (["Global smartphone shipments fell 4% in the third quarter to 289 million units.",
      "That is according to new figures from IDC."],
     "IDC says global smartphone shipments fell 4% in the third quarter to 289 million units."),
    (["Acme will buy Beta Labs for $2 billion, and the deal is expected to close in March, "
      "according to Bloomberg News.", "Acme declined to comment."],
     "According to Bloomberg News, Acme will buy Beta Labs for $2 billion."),
    (["Shipments fell 4% to 289 million units in the third quarter, while Apple gained share for "
      "the fifth straight quarter, according to IDC."],
     "According to IDC, shipments fell 4% to 289 million units in the third quarter."),
    (["In a filing on Monday, the Justice Department laid out its case:",
      "Kao funneled $150,000 through straw donors between 2014 and 2016."],
     "The Justice Department says Kao funneled $150,000 through straw donors between 2014 and 2016."),
])
def test_common_true_credit_phrasings_are_not_flagged(lines, line):
    spans = spans_of(lines, outlet="Reuters")
    cited = [fact(line, list(range(1, len(lines) + 1)), "x")]
    assert credit.attribution_unbound(line, cited, spans) == []


@pytest.mark.parametrize("lines,line", [
    # Bass is in the sentence before, Smith in the one before: advisory at most.
    (["At a news conference on Tuesday, Mayor Karen Bass unveiled her transit plan.",
      "Under the plan, the city will spend $40 million on electric buses by 2028."],
     "Mayor Karen Bass says the city will spend $40 million on electric buses by 2028."),
    (["The plant will close in June, Smith said.",
      "Its 400 workers will be offered jobs at the Ohio site."],
     "Smith says the plant's 400 workers will be offered jobs at the Ohio site."),
])
def test_a_party_written_next_to_the_claim_never_blocks(lines, line):
    spans = spans_of(lines, outlet="Reuters")
    got = credit.attribution_unbound_defects(line, [fact(line, [2], "x")], spans)
    assert all(not blocking for _why, blocking in got)


def test_a_quotation_tagged_with_another_speaker_is_theirs():
    spans = spans_of(["Kao told FBI agents he gave thousands in unreported donations.",
                      "\u201cSenator Schatz complies with all campaign finance laws,\u201d said "
                      "Mike Inacay, Schatz\u2019s communications director."], outlet="ProPublica")
    line = "Kao says Senator Schatz complies with all campaign finance laws."
    assert credit.attribution_unbound(line, [fact(line, [2], "Kao")], spans)
    ok = "Mike Inacay says Senator Schatz complies with all campaign finance laws."
    assert credit.attribution_unbound(ok, [fact(ok, [2], "Mike Inacay")], spans) == []


def test_a_listed_place_or_a_reported_subject_is_not_a_credited_party():
    spans = spans_of(["Greg Kelley said the effects ripple far beyond a single neighborhood."])
    assert credit._credited_parties(
        "Greg Kelley, president of SEIU Healthcare Illinois, which represents workers in Illinois, "
        "Indiana, Kansas and Missouri, said the effects ripple far.", spans) == []
    assert "Europe" not in credit._credited_parties(
        "Josef Aschbacher, the director general of Esa, said Europe has made a historic decision.",
        spans)


def test_a_sources_point_folded_into_the_writers_thesis_is_sent_back():
    spans = spans_of(["This new compute consortium seems like a pretty good deal for Nvidia.",
                      "Last year, when I talked to Stanford University's Vikrant Vig, he noted that "
                      "the majority of GPU loans were made with Nvidia chips as collateral.",
                      "If the deals get finalized, that will make it even easier to get financing "
                      "for Nvidia chips."], outlet="The Verge", genre_="opinion")
    f = Fact("f11", "The consortium seems like a pretty good deal for Nvidia, because the deals will "
                    "make it easier to get financing for Nvidia chips, since the majority of GPU "
                    "loans were already made with Nvidia chips as collateral.", "claim", [1, 2, 3],
             attribution="the Verge opinion column", voice="publisher")
    assert credit.fact_voice_absorbed(f, spans)
    own = Fact("f1", "The consortium seems like a pretty good deal for Nvidia.", "claim", [1],
               attribution="the Verge opinion column", voice="publisher")
    assert credit.fact_voice_absorbed(own, spans) == []
    # The party the claim is about is not its speaker.
    news = spans_of(["Basically, if the neocloud bails on the loan, Nvidia has agreed to pay up to "
                     "25 percent on some of these contracts."], outlet="The Verge")
    g = Fact("f2", "Nvidia has agreed to pay up to 25 percent on some of these contracts if the "
                   "neocloud bails on the loan.", "event", [1], attribution="The Verge",
             voice="publisher")
    assert credit.fact_voice_absorbed(g, news) == []


def test_a_column_citing_its_own_outlets_reporting_is_advisory():
    spans = spans_of(["The Oakland Roots folded, and it matters.",
                      "As the Guardian reported in October, the club lost $3m last year."],
                     genre_="opinion", author="Jane Roe")
    got = credit.column_outlet_credit("The Guardian reported in October that the club lost $3m "
                                      "last year.", spans)
    assert got and got[0][1] is False


# ----------------------------------------------------------- relative_time

@pytest.mark.parametrize("text,bad", [
    ("Streeter said a hike tomorrow still looks more likely than not.", True),
    ("The Oakland Roots announced the week before last that they were folding.", True),
    ("In December, Minnesota prosecutors will go on to charge an agent.", True),
    ("Preorders start today and ship on September 22.", True),
    ("The Oakland Roots announced in early December that they were folding.", False),
    ("Meta expects to produce 20 million glasses this year.", False),
    ("Kimmel joked, \u201cI'll see you tomorrow\u201d.", False),
    ("USA Today reported that the airline cancelled 1,200 flights.", False),
    ("Kimmel competes with The Tonight Show for viewers.", False),
    ("The plan was first reported by the BBC's Today programme.", False),
    ("Today, Apple announced two new chips.", True),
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


def test_a_descriptor_must_sit_next_to_its_persons_name():
    from hyperfeed.stages import extract as ex
    spans = spans_of(["Robert Hart spoke with Jane Doe, a mathematician at Oxford, about the results.",
                      "Javed Shafi, 71, who co-owns the shop, said he was pleased.",
                      "Republican Gov. George Deukmejian appointed him in 1990.",
                      "Leander Schaerlaeckens is the author of The Long Game."])
    got = ex.valid_people([
        {"name": "Robert Hart", "descriptor": "a mathematician at Oxford", "span_id": 1},
        {"name": "Jane Doe", "descriptor": "a mathematician at Oxford", "span_id": 1},
        {"name": "Javed Shafi", "descriptor": "who co-owns the shop", "span_id": 2},
        {"name": "George Deukmejian", "descriptor": "Republican Gov.", "span_id": 3},
        {"name": "Leander Schaerlaeckens", "descriptor": "the author of The Long Game.", "span_id": 4},
    ], spans)
    assert sorted(got) == ["George Deukmejian", "Jane Doe", "Javed Shafi", "Leander Schaerlaeckens"]
    assert got["George Deukmejian"].descriptor == "Republican Gov."
    assert got["Leander Schaerlaeckens"].descriptor == "the author of The Long Game"


def test_an_unsigned_columns_outlet_credit_becomes_the_column():
    from hyperfeed.stages import extract as ex
    source = Source("https://calmatters.org/commentary/x", "T", "CalMatters", "", "x",
                    [Span(1, "x")], genre="opinion")
    f = ex._finish(Fact("f1", "Newsom could still win.", "claim", [1], attribution="CalMatters",
                        voice="publisher"), source, {})
    assert (f.voice, f.attribution) == ("publisher", "the CalMatters opinion column")
    verge = Source("https://www.theverge.com/x", "T", "The Verge", "", "x", [Span(1, "x")],
                   genre="opinion")
    g = ex._finish(Fact("f2", "Nvidia wins.", "claim", [1], attribution="The Verge",
                        voice="publisher"), verge, {})
    assert g.attribution == "the Verge opinion column"
    # A column's own argument extracted with no party at all gets the column.
    h = ex._finish(Fact("f3", "Nvidia wins.", "claim", [1], voice="publisher"), verge, {})
    assert h.attribution == "the Verge opinion column"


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
