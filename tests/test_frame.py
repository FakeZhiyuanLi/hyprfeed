"""fix7/frame: how a spoken story credits its sources.

A story names its source when the source starts speaking and again only
when the speaker changes; a story whose source is one party's own account
(a vendor post, a customer story, a press release, a column) says so once,
in one fixed sentence spoken after the first. Baseline 7 opened all ten lines
of asana-update with OpenAI says (listenability 2.67 -> 2.42). Also here:
times relative to the article's day, surnames credited before the full
name, and an allegation aired without the response the facts carry."""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from hyperfeed.checks import spoken
from hyperfeed.checks.facts import check_fact
from hyperfeed.providers import gateway
from hyperfeed.records import Fact, Sentence, Source, Span, Variant, variant_from, to_dict
from hyperfeed.stages import verify as vf
from hyperfeed.stages import write as wr

ASANA = Source("https://openai.com/index/asana", "Asana cleared five years of work with Codex",
               "OpenAI", "", "", genre="customer_story")
NEWS = Source("https://www.propublica.org/article/x", "Schatz and Kao", "ProPublica", "", "",
              genre="news")


FRAME = "That is OpenAI's own account, from a post it published."


# ------------------------------------------------------------- the frame

def described(url, outlet, title, lines, *, news=True):
    """The source as the packet loader reads it, and its frame and party."""
    from hyperfeed.text import genre
    src = Source(url, title, outlet, "", " ".join(lines),
                 [Span(i, x) for i, x in enumerate(lines, 1)])
    m = genre.describe(src, news_outlet=news)
    src.genre, src.author, src.origin, src.column = m.genre, m.author, m.origin, m.column
    return src, *spoken.story_frame(src)


def test_vendor_posts_and_customer_stories_take_the_same_frame():
    assert spoken.story_frame(ASANA) == (FRAME, "OpenAI")
    assert spoken.story_frame(replace(ASANA, genre="vendor_post")) == (FRAME, "OpenAI")
    # The review's: a title that reads as a customer's is the vendor's own product.
    for title in ("Codex gets faster with GPT-5.6", "Hackers target schools using ChatGPT"):
        src, frame, _ = described("https://openai.com/index/x", "OpenAI", title,
                                  [f"{title.split()[0]} line {i} is here." for i in range(4)],
                                  news=False)
        assert src.genre == "customer_story" and frame == FRAME
        assert "customer" not in spoken.source_line(src)


NOTHING = ("", "")
BATTERY = ["Contoso opened a battery plant in Ashford on June 3.",
           "The plant employs 400 people and cost $2 billion."]


@pytest.mark.parametrize("line,issuer", [
    ("Materials provided by Field Museum.", "Field Museum"),
    ("Materials provided by the University of Leeds", "University of Leeds"),
    ("Story Source: Materials provided by Acme, Inc.", "Acme, Inc"),
    ("It makes battery cells from raw materials supplied by Northwind Metals.", ""),
    ("The teachers used materials provided by Contoso.", ""),
    ("Prosecutors relied on training materials supplied by Northwind Cloud.", ""),
    ("Raw materials supplied by Northwind Metals.", ""),
    ("Materials provided by Contoso were used in all 40 classrooms.", ""),
    ("Materials provided by the school were old and worn.", ""),
    ("Materials Provided By Contoso Fail Safety Tests", ""),
])
def test_only_a_line_that_is_the_notice_makes_a_release(line, issuer):
    src, frame, party = described("https://www.reuters.com/business/x", "Reuters",
                                  "Contoso opens a battery plant", BATTERY + [line])
    assert (src.genre, src.origin, party) == ("press_release" if issuer else "news", issuer, issuer)
    assert frame == (f"That is from a press release issued by {issuer}." if issuer else "")


# Issuers in ScienceDaily's style. Main read 60 of them, and a pattern of
# what a name looks like lost 13 of those.
ISSUERS = [
    "Field Museum", "University of California - San Diego", "University of California - Berkeley",
    "Massachusetts Institute of Technology", "eLife", "Ecole Polytechnique Fédérale de Lausanne",
    "École polytechnique fédérale de Lausanne", "ETH Zurich", "Rice University",
    "Texas A&M University", "St. Jude Children's Research Hospital",
    "Washington University in St. Louis",
    "University of Illinois at Urbana-Champaign, News Bureau", "University of Texas at Austin",
    "Cell Press", "PLOS", "American Chemical Society", "Max-Planck-Gesellschaft",
    "Helmholtz-Zentrum Dresden-Rossendorf", "DOE/Lawrence Berkeley National Laboratory",
    "DOE/Los Alamos National Laboratory", "NASA/Goddard Space Flight Center",
    "NASA/Jet Propulsion Laboratory", "University of Colorado at Boulder",
    "Université de Montréal", "University of Göttingen", "Karolinska Institutet",
    "The Mount Sinai Hospital / Mount Sinai School of Medicine", "University of Eastern Finland",
    "Penn State", "University of Tokyo", "Brigham and Women's Hospital",
    "H. Lee Moffitt Cancer Center & Research Institute",
    "University of Maryland, Baltimore County", "de Duve Institute", "King's College London",
    "Estonian Research Council", "Society for Neuroscience", "Ohio State University",
    "North Carolina State University", "Johns Hopkins Medicine", "Virginia Tech",
    "Science China Press", "University of Barcelona", "Universität Bonn",
    "Okinawa Institute of Science and Technology (OIST) Graduate University",
    "Institute of Science and Technology Austria", "Academia Sinica", "Northwestern University",
    "University of Hawaii at Manoa", "AIP - American Institute of Physics",
    "Ludwig-Maximilians-Universität München", "University of Alabama at Birmingham",
    "Friedrich-Alexander-Universität Erlangen-Nürnberg", "Vrije Universiteit Brussel",
    "Trinity College Dublin", "Universidad Politécnica de Madrid", "Universidade de São Paulo",
    "Technical University of Munich (TUM)", "European Molecular Biology Laboratory",
    "University of Wisconsin-Madison", "Wiley", "Weizmann Institute of Science",
    "Centro Nacional de Investigaciones Cardiovasculares Carlos III (F.S.P.)",
]


@pytest.mark.parametrize("issuer", ISSUERS + ["\u6771\u4eac\u5927\u5b66", "\u041c\u0413\u0423"])
def test_an_issuer_is_any_text_that_starts_with_a_letter(issuer):
    for line in (f"Materials provided by {issuer}.", f"Story Source: Materials provided by {issuer}"):
        src, frame, party = described("https://www.sciencedaily.com/releases/2026/12/x.htm",
                                      "ScienceDaily", "Old tools found", BATTERY + [line])
        assert (src.genre, src.origin, party) == ("press_release", issuer, issuer)
        assert frame == f"That is from a press release issued by {issuer}."


@pytest.mark.parametrize("line", [
    "Materials provided by Contoso. The plant opened in June.",
    "Materials provided by the school. It closed.", "Materials provided by 40 suppliers.",
    "Materials provided by (see below).", "Materials provided by the lab have aged badly.",
])
def test_a_notice_with_a_sentence_end_or_a_verb_in_it_names_no_issuer(line):
    src, *got = described("https://www.reuters.com/business/x", "Reuters", "t", BATTERY + [line])
    assert src.genre == "news" and tuple(got) == NOTHING


def test_a_release_whose_page_carries_no_notice_takes_no_frame():
    """"Issued by PR Newswire" is false: the site is not the issuer."""
    for url, outlet, news in (("https://www.prnewswire.com/news-releases/acme.html", "PR Newswire", True),
                              ("https://acme.example/press/widget", "Acme", False)):
        src, *got = described(url, outlet, "Acme launches a widget",
                              ["Acme today announced a widget."], news=news)
        assert src.genre == "press_release" and tuple(got) == NOTHING
        assert "No source sentence is spoken" in spoken.source_line(src)


COLUMN = ["The county should not sell the Riverside hospital this winter.",
          "It would leave 40,000 people without an emergency room.",
          "A buyer will not keep the ward open."]
BIO = "Jane Smith is a professor of history at Yale."
GUARDIAN = "That is from an opinion column published by The Guardian."


def column(section, lines):
    return described(f"https://www.theguardian.com/{section}/2026/dec/1/x", "The Guardian",
                     "Do not sell our hospital", lines)


@pytest.mark.parametrize("lines", [
    COLUMN, ["By Jane Smith"] + COLUMN, COLUMN + [BIO], ["By Jane Smith and John Roe"] + COLUMN,
    ["By The Numbers"] + COLUMN, ["By Columnist Jane Smith"] + COLUMN,
    COLUMN + ["Ana Ruiz is the author of The Long Game, published by Contoso Press."],
    COLUMN + ["Ana Ruiz is a writer who translated this column from Spanish."],
    COLUMN + ["The ruling is rare, said Jane Smith.", BIO],
])
def test_a_labelled_column_is_announced_and_its_author_never_is(lines):
    for section in ("opinion", "opinions", "commentisfree", "commentary"):
        src, frame, party = column(section, lines)
        assert (src.genre, src.column, frame) == ("opinion", "labelled", GUARDIAN)
        # An author the page names is whoever the lines credit, as before.
        assert party == ("" if src.author else "the Guardian opinion column")


@pytest.mark.parametrize("section", ["voices", "perspectives", "editorial", "columnists",
                                     "letters", "opinion/letters", "football"])
def test_a_section_that_is_not_clearly_opinion_takes_no_frame(section):
    prose = ["I have never believed in private wards.", "I was born in this one, and I miss it.",
             "I would keep it open, and so should you."] + COLUMN
    for lines in (COLUMN, prose, ["By Jane Smith"] + prose, prose + [BIO]):
        assert tuple(column(section, lines)[1:]) == NOTHING


def test_a_page_label_announces_nothing():
    """"Commentary" heads a live match feed, "Opinion" a news page's menu."""
    for label in ("Opinion", "Commentary"):
        src, *got = column("us-news", [label] + COLUMN)
        assert (src.genre, src.column, *got) == ("news", "", *NOTHING)


QA = ["Q: Why does the sale matter?", "A: It would leave 40,000 people without care."]


@pytest.mark.parametrize("url,lines", [
    ("https://www.latimes.com/opinion/letters-to-the-editor/story/2026-12-16/hospital", COLUMN),
    ("https://www.sfchronicle.com/opinion/letterstotheeditor/article/hospital-1.php", COLUMN),
    ("https://www.nytimes.com/2026/12/16/opinion/hospital-letters.html", COLUMN),
    ("https://www.cnn.com/2026/12/16/opinions/ruiz-interview/index.html", COLUMN),
    ("https://www.nytimes.com/2026/12/16/opinion/ruiz-Transcript.html", COLUMN),
    ("https://www.nytimes.com/2026/12/16/opinion/klein-podcast-ruiz.html", COLUMN),
    ("https://yougov.co.uk/opinion/articles/123-hospital-poll", COLUMN),
    ("https://www.nytimes.com/2026/12/16/opinion/hospital.html", COLUMN + QA),
    ("https://www.supremecourt.gov/opinions/26pdf/26-101_abc.pdf", COLUMN),
    ("https://supremecourt.uk/opinions/2026/hospital", COLUMN),
    ("https://www.ca9.uscourts.gov/opinions/2026/hospital", COLUMN),
    ("https://www.health.gov.uk/commentary/2026/hospital", COLUMN),
])
def test_what_an_opinion_section_holds_beside_columns_takes_no_frame(url, lines):
    src, *got = described(url, "The Ledger", "Keep the hospital", lines)
    assert src.genre == "opinion" and tuple(got) == NOTHING


def test_what_takes_no_frame():
    assert spoken.story_frame(NEWS) == spoken.story_frame(None) == NOTHING
    assert spoken.story_frame(Source("u", "t", "The Verge", "", "", genre="interview")) == NOTHING
    assert spoken.story_frame(Source("u", "t", "", "", "", genre="vendor_post")) == NOTHING


def test_compose_and_decompose():
    said = spoken.compose(FRAME, "The team removed Enzyme in two weeks.")
    assert said == "The team removed Enzyme in two weeks. " + FRAME
    assert spoken.decompose(FRAME, said) == "The team removed Enzyme in two weeks."
    # Runs up to baseline 9 stored it in front of the line.
    assert spoken.decompose(FRAME, FRAME + " The team removed Enzyme.") == "The team removed Enzyme."
    assert spoken.decompose(FRAME, "Asana removed Enzyme.") is None
    # A model that writes it out may curl the apostrophe.
    assert spoken.decompose(FRAME, FRAME.replace("'", "\u2019")) == ""


def _pub(i, text, who="Northwind Cloud", voice="publisher", role="detail"):
    return Fact(f"f{i}", text, "claim", [i], voice=voice, attribution=who, role=role)


VENDOR = {f.id: f for f in [
    _pub(1, "Northwind Cloud said the outage lasted nine hours."),
    _pub(2, "Contoso said its customers were affected for two days.", "Contoso", "speech"),
    _pub(3, "Northwind Cloud said storage prices will fall in March."),
    _pub(4, "Northwind Cloud said Contoso copied its recovery code.", role="allegation"),
    _pub(5, "Northwind Cloud said a rollback button is ready."),
    Fact("f6", "The outage began on December 3.", "event", [6])]}


def test_an_allegation_needs_its_own_credit():
    bare = [("Contoso copied the recovery code.", "fact", ["f4"])]
    got = wr.spoken_credit_problems(bare, VENDOR, "Northwind Cloud")
    assert list(got) == [0] and "allegation" in got[0]
    # The writer is told so: the fact is tagged as credited, not as framed.
    tags = wr.fact_lines([VENDOR["f4"], VENDOR["f3"]], set(), "Northwind Cloud").splitlines()
    assert "credited to Northwind Cloud" in tags[0] and "source sentence credits" in tags[1]


KAO_SAID = Fact("f1", "Martin Kao, then-CEO of the Hawaiian defense contractor Navatek, told FBI "
                "agents that he contributed thousands of dollars in unreported in-kind donations to "
                "help Brian Schatz win a Senate seat in 2014.", "claim", [1], voice="speech",
                attribution="Martin Kao", role="allegation")
CHARGED = Fact("f1", "Prosecutors charged Martin Kao with bank fraud in 2020.", "claim", [1],
               voice="speech", attribution="prosecutors", role="allegation")


@pytest.mark.parametrize("fact,line,flagged", [
    (CHARGED, "Kao was charged with bank fraud in 2020.", False),
    (CHARGED, "Kao was indicted for bank fraud.", False),
    (CHARGED, "Kao was sued over bank fraud.", False),
    (CHARGED, "Kao pleaded guilty to bank fraud.", False),
    (CHARGED, "Kao was convicted of bank fraud.", False),
    (CHARGED, "Kao stands accused of bank fraud.", False),
    (CHARGED, "Kao committed bank fraud in 2020.", True),
    (CHARGED, "Kao is guilty of bank fraud.", True),
    (CHARGED, "Kao was in charge of a bank fraud.", True),
    (KAO_SAID, "Schatz is now a Hawaii senator.", False),
    (KAO_SAID, "Schatz took unreported donations.", True),
    (KAO_SAID, "Schatz owed his win to thousands of hidden dollars.", True),
])
def test_only_a_charge_said_as_fact_is_an_uncredited_allegation(fact, line, flagged):
    assert (spoken.allegation_uncredited(line, [fact]) is not None) is flagged


def test_the_party_is_named_again_after_someone_else_speaks():
    flow = [("Northwind Cloud says the outage lasted nine hours.", "fact", ["f1"]),
            ("Contoso said customers were affected for two days.", "fact", ["f2"]),
            ("The outage began on December 3.", "fact", ["f6"]),
            ("Northwind Cloud says storage prices will fall in March.", "fact", ["f3"]),
            ("Northwind Cloud says a rollback button is ready.", "fact", ["f5"])]
    assert spoken.returns_to_party(flow, VENDOR, "Northwind Cloud") == {3}
    bare = [flow[0], flow[1], ("Storage prices will fall in March.", "fact", ["f3"]),
            ("A rollback button is ready.", "fact", ["f5"])]
    got = wr.spoken_credit_problems(bare, VENDOR, "Northwind Cloud")
    assert list(got) == [2] and "Northwind Cloud" in got[2]


@pytest.mark.parametrize("line,speaks", [
    ("Some teachers say the rollback button leaks student data.", True),
    ("Critics say the rollback button leaks data.", True),
    ("Critics of the company warned that the button leaks data.", True),
    ("After the outage, some customers said they had lost files.", True),
    ("The button leaks data, one parent said.", True),
    ("The button leaks data, according to former staff.", True),
    ("\u201cIt leaks data,\u201d said one parent.", True),
    ("Northwind Cloud, which sells storage, said it would fix the button.", False),
    ("Many users fear the button leaks data.", True),
    ("He says the button leaks data.", True),
    ("Contoso's lawyers say the button leaks data.", True),
    ("The company says the button is safe.", False),
    ("Its engineers say the button is safe.", False),
    ("The button is safe, according to the company.", False),
    ("Northwind Cloud's engineers say the button is safe.", False),
    ("The outage changed which tools customers say they trust.", False),
    ("The claim is false.", False),
    ("The button is out, a move the company says is final.", False),
    ("The button is out, a tool it says is safe.", False),
    ("The spec goes further, and says the button should be locked.", False),
    ("The ostensible think tank praised the button.", False),
    ("The company denied that claim.", False),
    ("The button is ready.", False),
])
def test_after_unnamed_speakers_the_party_is_named_again(line, speaks):
    """The review's: "Some teachers say ... leaks student data" and then the
    vendor's denial spoken as plain fact."""
    flow = [(line, "fact", ["f1"]), ("Storage prices will fall in March.", "fact", ["f3"]),
            ("A rollback button is ready.", "fact", ["f5"])]
    assert spoken.returns_to_party(flow, VENDOR, "Northwind Cloud") == ({1} if speaks else set())
    got = wr.spoken_credit_problems(flow, VENDOR, "Northwind Cloud")
    assert (1 in got) is speaks and 2 not in got
    # Two in a row: the second is theirs too, not the party's return.
    assert spoken.returns_to_party([flow[0], flow[0], flow[1]], VENDOR, "Northwind Cloud") \
        == ({2} if speaks else set())


def test_a_view_inside_the_partys_own_line_changes_no_speaker():
    facts = {f.id: f for f in OPENAI}
    flow = [("The experience changed which projects Asana believes are practical.", "fact", ["f1"]),
            ("The work cost about $12,000.", "fact", ["f2"])]
    assert spoken.returns_to_party(flow, facts, "OpenAI") == set()
    flow[0] = ("Asana believes such projects are practical.", "fact", ["f1"])
    assert spoken.returns_to_party(flow, facts, "OpenAI") == {1}


def test_a_shared_surname_is_not_the_same_party():
    for a, b in [("John Smith", "Jane Smith"), ("Melania Trump", "Donald Trump")]:
        assert not spoken.same_party(a, b) and not spoken.same_party(b, a)
    for a, b in [("Smith", "Jane Smith"), ("B. Schatz", "Brian Schatz"), ("OpenAI", "OpenAI"),
                 ("Sen. Brian Schatz", "Brian Schatz"), ("Dan Smith", "Daniel Smith")]:
        assert spoken.same_party(a, b) and spoken.same_party(b, a), (a, b)


def test_the_frame_round_trips_in_a_stored_variant():
    v = Variant("s1", "full", ["f1"], frame=FRAME, frame_party="OpenAI")
    assert variant_from(to_dict(v)) == v
    old = to_dict(Variant("s1", "full", ["f1"]))
    del old["frame"], old["frame_party"]
    assert variant_from(old).frame == ""


# ------------------------------------------------------------ deictic

@pytest.mark.parametrize("text,found", [
    ("Rates rise tomorrow, she said.", ["tomorrow"]),
    ("The club folded the week before last.", ["the week before last"]),
    ("Ads expand to 31 markets next week.", ["next week"]),
    ("Today, Apple announced a chip.", ["today"]),
    ("He told USA Today about it.", []),
    ("She appeared on The Tonight Show.", []),
    ("The plant opened last year.", []),
    ("Days earlier, the board met.", []),
])
def test_deictic_times(text, found):
    assert spoken.deictic_times(text) == found


@pytest.mark.parametrize("text", [
    "The deal closed in the last week of August.",
    "The strike began on March 3; the next week, 400 nurses joined.",
    "The run ended on the last night of the season.",
    "This Week in Startups hosted the founders.",
    "Last Week Tonight covered the case in 2019.",
    "The song \u201cYesterday\u201d topped the chart.",
])
def test_a_name_or_a_period_the_line_places_is_no_deictic_time(text):
    assert vf._deictic_defects(text) == []


TIMED_LINES = ("They will decide whether to put up interest rates this week.",
               "Tomorrow, the Bank decides.", "The Ashford museum offers free entry this weekend.",
               "It is the third outage this week.", "The court will not rule this week.",
               "Pulse reads last night's messages and lists what needs a reply.",
               "The recipe most teams use today is QAT.")


def test_a_deictic_time_is_recorded_and_asks_for_nothing():
    for text in TIMED_LINES:
        assert [(d.check, d.blocking) for d in vf._deictic_defects(text)] == [("deictic_time", False)]
        f = Fact("f1", text, "event", [1])
        assert wr.line_problems([{"text": text, "type": "fact", "fact_ids": ["f1"]}], {"f1": f}) == {}
        # One call: the draft. A repair would find no reply to pop.
        v = wr.write_variant("s1", "full", [f], title="t", source=NEWS,
                             call=Stub(draft([(text, ["f1"])], headline="Decision due")))
        assert v.sentences[0].text == text and not v.detail


# ------------------------------------------------------------- surnames

HART = Fact("f1", "Robert Hart thinks the paperwork runs to several hundred pages.", "claim",
            [1], voice="speech", attribution="Robert Hart")


def test_a_surname_credited_before_the_full_name_is_flagged():
    got = spoken.unintroduced_surnames(["Hart thinks the paperwork runs to pages."], [HART])
    assert list(got) == [0] and "Robert Hart" in got[0]
    assert spoken.unintroduced_surnames(
        ["Robert Hart, an AI reporter, says it is big.", "Hart thinks it runs to pages."],
        [HART]) == {}
    # ", said Zhao" and "according to Kao" are surname credits too.
    zhao = Fact("f2", "Yuchao Zhao said it was new.", "claim", [2], voice="speech",
                attribution="Yuchao Zhao")
    assert spoken.unintroduced_surnames(["Hard times force change, Zhao said."], [zhao])
    # A one-word organisation is not a surname.
    assert spoken.unintroduced_surnames(["OpenAI says it ran the tests."], [HART]) == {}


def test_an_authorless_frame_introduces_no_columnist():
    f = Fact("f1", "Leander Schaerlaeckens says he fears for lower leagues.", "claim", [1],
             voice="publisher", attribution="Leander Schaerlaeckens")
    src = Source("https://www.theguardian.com/commentisfree/x", "t", "The Guardian", "", "",
                 genre="opinion", author="Leander Schaerlaeckens", column="labelled")
    line = "Leander Schaerlaeckens says he fears for lower leagues."
    stub = Stub(draft([("Schaerlaeckens says he fears for lower leagues.", ["f1"])],
                      headline="Leander Schaerlaeckens fears for lower leagues"),
                {"sentences": [{"index": 0, "text": line}]})
    v = wr.write_variant("s1", "full", [f], title="t", call=stub, source=src)
    assert (v.frame, v.frame_party, v.sentences[0].text) == (GUARDIAN, "", line) and not v.detail
    prompt = stub.calls[0]["messages"][1]["content"]
    assert GUARDIAN in prompt and "It credits no one" in prompt
    assert "credited to Leander Schaerlaeckens" in prompt


def test_another_persons_denial_does_not_answer_for_the_accused():
    a = Fact("f1", "Martin Kao alleged Brian Schatz secured funding.", "claim", [1],
             voice="speech", attribution="Martin Kao", role="allegation")
    own = Fact("f5", "A spokesman for Schatz denied the claim.", "claim", [5], role="response")
    other = Fact("f11", "Andy Winer rejected the allegations.", "claim", [11], role="response")
    assert spoken.missing_response([["f1"], ["f11"]], [a, own, other]) == ["f5"]
    assert spoken.missing_response([["f1"], ["f5"]], [a, own, other]) == []
    # With no denial of the accused's own on offer, the one given stands.
    assert spoken.missing_response([["f1"], ["f11"]], [a, other]) == []


# --------------------------------------------------------- a dropped name

PROBE = "The US arrested a founder in March, after which Taiwan launched a separate probe."
SERVERS = "Investigators found the servers were installed at a facility in Taiwan."


@pytest.mark.parametrize("line,ref,hole", [
    ("Investigators found the servers were installed at a facility in.", SERVERS, True),
    ("After that arrest, launched a separate probe.", PROBE, True),
    ("After that arrest, Taiwan launched a separate probe.", PROBE, False),
    ("The servers were installed at a facility there.", SERVERS, False),
    ("This is the town she grew up in.", "She grew up in Ohio.", False),
    ("The company he sold a stake in is closing.", "He sold a stake in Contoso.", False),
    ("Launched in May, the tool costs five dollars.", "OpenAI launched in May.", False),
    ("Contoso found the leak, fired two people, and launched a separate probe.",
     "Contoso launched a separate probe.", False),
    ("The trip was paid for.", "The trip was paid for by Kao.", False),
    # The recheck's: a gap inside the sentence, and a last word stranded in a
    # line that does not open as the fact does.
    ("Servers bound for were seized at the port.",
     "Investigators in Taiwan said servers bound for China were seized at the port.", True),
    ("The servers were later seized in.",
     "Investigators say the servers were later seized in Taiwan.", True),
    ("Officials in said the chips were moved twice.",
     "Officials in Taiwan said the chips were moved twice.", True),
    ("After that arrest, launched separate probes.",
     "After that arrest, Taiwan launched separate probes.", True),
    # Sound neighbours.
    ("The man the money was sent to was charged.",
     "The man whose car was sent to Kao was charged.", False),
    ("The firm he worked for was sold.", "He worked for Contoso, which was sold.", False),
    ("The state stepped in.", "Officials said the state stepped in Nevada's way.", False),
    ("The mayor was sworn in.", "Officials say the mayor was sworn in Ohio.", False),
    ("The rules were voted in, and the club agreed.", "The rules were voted in Taiwan.", False),
    ("The bill was voted on.", "Leaders said the bill was voted on Tuesday.", False),
    ("It is the plant the servers were seized in.", "The servers were seized in Taiwan.", False),
    ("In May, prices fell sharply.", "In May, Contoso prices fell sharply.", False),
    ("Servers were seized at the port.", "Servers bound for China were seized at the port.", False),
    # A day, a month or a holiday left out leaves a whole sentence, in every shape.
    ("The deal the two sides agreed to would raise pay by 10%.",
     "The deal the two sides agreed to Monday would raise pay by 10%.", False),
    ("The vote the party pushed for will go ahead.",
     "The vote the party pushed for Christmas Day will go ahead.", False),
    ("Donations poured in.", "Donations poured in Monday after the fire.", False),
    ("Tributes flooded in.", "The group said tributes flooded in December.", False),
    ("The town set the money aside for a parade in.",
     "The town set the money aside for a parade in Sept. 2027.", False),
    ("The town set the money aside for a parade in.",
     "The town set the money aside for a parade in the New Year.", False),
    ("After the vote, launched a separate probe.",
     "After the vote, Tuesday launched a separate probe.", False),
    ("The bridge was closed to.", "The bridge was closed to Kent.", True),
    ("The town set the money aside for a parade in.",
     "The town set the money aside for a parade in Marchwood.", True),
])
def test_a_hole_where_a_name_was(line, ref, hole):
    assert (spoken.dropped_name(line, [ref]) is not None) is hole


def test_a_line_with_a_hole_is_repaired_by_the_writer_and_noted_in_verify():
    f = Fact("f1", SERVERS, "event", [1], names=["Taiwan"])
    bad = "Investigators found the servers were installed at a facility in."
    fixed = {"sentences": [{"index": 0, "text": SERVERS}]}
    stub = Stub(draft([(bad, ["f1"])], headline="Servers found"), fixed)
    v = wr.write_variant("s1", "full", [f], title="t", call=stub, source=NEWS)
    assert v.sentences[0].text == SERVERS and not v.detail
    got = vf._spoken_defects(Sentence(0, bad, "fact", ["f1"]), {"f1": f})
    assert [(d.check, d.blocking) for d in got] == [("name_dropped", False)]


def test_a_repair_that_leaves_a_hole_is_a_failed_repair():
    """The repair is told to leave a name out and leaves the words around it.
    No cited fact has the name, so only the draft shows what is missing."""
    before = Variant("s1", "full", ["f1"], "h", [],
                     [Sentence(0, "The servers were installed at a facility in Asia.", "fact", ["f1"])])
    hole = Variant("s1", "full", ["f1"], "h", [],
                   [Sentence(0, "The servers were installed at a facility in.", "fact", ["f1"],
                             repaired=True)])
    undone = vf._undo_holes(before, hole)
    assert undone[0]["missing"].startswith("Asia")
    assert hole.sentences[0].text == before.sentences[0].text and not hole.sentences[0].repaired
    # The reply kept the draft's line and added a broken copy: the copy goes.
    both = Variant("s1", "full", ["f1"], "Servers found at a facility in", [],
                   [Sentence(0, before.sentences[0].text, "fact", ["f1"]),
                    Sentence(1, "The servers were installed at a facility in.", "fact", ["f1"],
                             repaired=True)])
    before.headline = "Servers found at a facility in Asia"
    vf._undo_holes(before, both)
    assert [s.text for s in both.sentences] == [before.sentences[0].text]
    assert both.headline == before.headline
    whole = Variant("s1", "full", ["f1"], before.headline, [],
                    [Sentence(0, "The servers were installed at a facility.", "fact", ["f1"],
                              repaired=True)])
    assert vf._undo_holes(before, whole) == [] and whole.sentences[0].repaired


def test_a_repair_is_undone_only_for_a_hole_it_made():
    def story(*texts):
        return Variant("s1", "full", ["f1"], "h", [],
                       [Sentence(i, x, "fact", ["f1"], repaired=i == 0) for i, x in enumerate(texts)])
    plant = "The plant is at a facility in Taiwan."
    # The draft had the hole already: the repair changed other words.
    before = story("The servers were installed at a facility in.", plant)
    after = story("Investigators found the servers were installed at a facility in.", plant)
    assert vf._undo_holes(before, after) == [] and len(after.sentences) == 2
    # The same rewrite of a whole line made the hole.
    before = story("The servers were installed at a facility there.", plant)
    assert vf._undo_holes(before, after) and [s.text for s in after.sentences] == [plant]
    # A weekday left out is no hole.
    before = story("The deal the two sides agreed to Monday would raise pay.")
    after = story("The deal the two sides agreed to would raise pay.")
    assert vf._undo_holes(before, after) == []


def test_missing_response():
    a = Fact("f1", "Kao alleged Schatz secured funding.", "claim", [1], role="allegation")
    r = Fact("f2", "Winer rejected the allegations.", "claim", [2], role="response")
    assert spoken.missing_response([["f1"]], [a, r]) == ["f2"]
    assert spoken.missing_response([["f1"], ["f2"]], [a, r]) == []
    assert spoken.missing_response([["f2"]], [a, r]) == []          # no allegation aired
    assert spoken.missing_response([["f1"]], [a]) == []             # no response to give
    r.ok = False
    assert spoken.missing_response([["f1"]], [a, r]) == []          # a failed fact is not offered


# ------------------------------------------------------------- the writer

class Stub:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append({"messages": messages, "schema": schema, "name": name})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        problems = gateway.validate(r, schema)
        if problems:
            raise gateway.SchemaViolation(problems, r)
        return r


OPENAI = [Fact(f"f{i}", t, "claim", [i], voice="publisher", attribution="OpenAI")
          for i, t in enumerate(["Asana removed Enzyme in two weeks with Codex.",
                                 "The work cost about $12,000.",
                                 "An engineer checked progress twice a day.",
                                 "Simpler instructions worked better."], 1)]


def draft(sentences, headline="Asana removed Enzyme in two weeks, OpenAI says", bullets=()):
    return {"headline": headline, "bullets": list(bullets),
            "sentences": [{"text": t, "type": "fact", "fact_ids": ids} for t, ids in sentences]}


def test_a_frame_the_writer_wrote_out_is_not_a_line_of_the_story():
    """Two of 17 framed stories came back with it, one with the prompt's own
    note after it. The code speaks it, so it would have been heard twice."""
    lines = [("OpenAI says Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             (FRAME + " It credits OpenAI.", ["f1"]), (FRAME, ["f1"]),
             ("An engineer checked progress twice a day.", ["f3"])]
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=Stub(draft(lines)),
                         source=ASANA)
    assert [(s.idx, s.text) for s in v.sentences] == [(0, lines[0][0]), (1, lines[3][0])]
    # What shares its sentence stays, and a reply of nothing else is redrafted.
    lines[1] = (FRAME + " The work cost about $12,000.", ["f2"])
    stub = Stub(draft([(FRAME, ["f1"])]), draft(lines))
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=stub, source=ASANA)
    assert [s.text for s in v.sentences] == [lines[0][0], "The work cost about $12,000.", lines[3][0]]
    assert len(stub.calls) == 2


def test_a_framed_story_needs_no_credit_per_line_and_keeps_the_ones_it_has():
    lines = [("OpenAI says Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("OpenAI says the work cost about $12,000.", ["f2"]),
             ("An engineer checked progress twice a day.", ["f3"]),
             ("Simpler instructions worked better.", ["f4"])]
    stub = Stub(draft(lines))
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=stub, source=ASANA)
    assert [c["name"] for c in stub.calls] == ["write_full"] and not v.detail
    assert v.frame == FRAME and v.frame_party == "OpenAI"
    assert [s.text for s in v.sentences] == [t for t, _ in lines]
    # The code writes the frame: the reply has no field for one.
    assert set(stub.calls[0]["schema"]["properties"]) == {"headline", "bullets", "sentences"}
    prompt = stub.calls[0]["messages"][1]["content"]
    assert FRAME in prompt and "It credits OpenAI." in prompt
    # The facts of the frame party's account are not tagged as credited per line.
    assert "OpenAI's own account, which the source sentence credits" in prompt
    assert "credited to OpenAI" not in prompt


def test_a_sentence_that_names_the_framed_party_is_left_to_the_verifier():
    """Code once took these out as introductions of the source, a true line
    about the party with them, and the next line's It changed its meaning."""
    r = draft([("OpenAI says Asana removed Enzyme in two weeks with Codex.", ["f1"]),
               ("It cost about $12,000.", ["f2"])])
    r["sentences"].insert(1, {"text": "OpenAI built Codex to work through large code bases.",
                              "type": "context", "fact_ids": []})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=Stub(r), source=ASANA)
    assert [s.text for s in v.sentences] == [x["text"] for x in r["sentences"]] and not v.detail


def test_the_same_story_without_a_frame_still_needs_its_credits():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"])]
    got = wr.spoken_credit_problems([(t, "fact", ids) for t, ids in lines],
                                    {f.id: f for f in OPENAI})
    assert sorted(got) == [0, 1]
    assert wr.spoken_credit_problems([(t, "fact", ids) for t, ids in lines],
                                     {f.id: f for f in OPENAI}, frame_party="OpenAI").keys() == {0}


@pytest.mark.parametrize("line,asked", [
    ("OpenAI says Asana removed Enzyme in two weeks with Codex.", False),
    ("Asana removed Enzyme in two weeks, according to OpenAI.", False),
    ("OpenAI banned the accounts that removed Enzyme.", False),
    ("OpenAI's Codex removed Enzyme in two weeks.", True),
    ("OpenAI Codex removed Enzyme in two weeks.", True),
    ("Asana removed Enzyme in two weeks with OpenAI's Codex.", True),
    ("Asana removed Enzyme in two weeks.", True),
])
def test_the_line_before_the_frame_credits_the_party_or_says_what_it_did(line, asked):
    """The first line is heard before the frame. The one after it is not."""
    facts = {f.id: f for f in OPENAI}
    got = wr.spoken_credit_problems([(line, "fact", ["f1"]), (line, "fact", ["f1"])], facts, "OpenAI")
    assert sorted(got) == ([0] if asked else [])


def test_the_line_after_the_frame_names_its_subject():
    """"It cost about $12,000" right after "That is OpenAI's own account" is
    the cost of the account."""
    lines = [("OpenAI says Asana removed Enzyme in two weeks.", ["f1"]),
             ("It cost about $12,000.", ["f2"]), ("It was checked twice a day.", ["f3"])]
    fixed = {"sentences": [{"index": 1, "text": "The work cost about $12,000."}]}
    stub = Stub(draft(lines), fixed)
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=stub, source=ASANA)
    assert [s.text for s in v.sentences] == [lines[0][0], "The work cost about $12,000.", lines[2][0]]
    assert "names its subject" not in v.detail and "name its subject" in \
        stub.calls[1]["messages"][1]["content"]
    assert wr.line_problems([{"text": t, "type": "fact", "fact_ids": i} for t, i in lines],
                            {f.id: f for f in OPENAI}, "OpenAI") == {}      # no frame, no reason


def test_news_takes_no_frame():
    facts = [Fact("f1", "Kao told FBI agents he gave thousands.", "claim", [1], voice="speech",
                  attribution="Martin Kao")]
    stub = Stub(draft([("Martin Kao told FBI agents he gave thousands.", ["f1"])],
                      headline="Kao told the FBI he gave"))
    v = wr.write_variant("s1", "full", facts, title=NEWS.title, call=stub, source=NEWS)
    assert v.frame == "" and v.frame_party == ""
    assert "No source sentence is spoken" in stub.calls[0]["messages"][1]["content"]


KAO = {"f1": Fact("f1", "Martin Kao told FBI agents he gave Schatz thousands.", "claim", [1],
                  voice="speech", attribution="Martin Kao"),
       "f2": Fact("f2", "Kao said Navatek paid for banners.", "claim", [2], voice="speech",
                  attribution="Martin Kao"),
       "f3": Fact("f3", "Kao said Schatz secured funding for Navatek in exchange.", "claim", [3],
                  voice="speech", attribution="Martin Kao", role="allegation"),
       "f4": Fact("f4", "The election was held in 2014.", "event", [4])}


def test_a_speaker_is_credited_when_they_start_and_again_when_the_speaker_changes():
    run = [("Martin Kao told FBI agents he gave Schatz thousands.", "fact", ["f1"]),
           ("Navatek paid for banners.", "fact", ["f2"])]
    assert wr.spoken_credit_problems(run, KAO) == {}
    # Anything in another voice ends the run: Kao is credited again.
    broken = [run[0], ("The election was held in 2014.", "fact", ["f4"]), run[1]]
    assert list(wr.spoken_credit_problems(broken, KAO)) == [2]


def test_an_allegation_is_never_carried():
    run = [("Martin Kao told FBI agents he gave Schatz thousands.", "fact", ["f1"]),
           ("Schatz secured funding for Navatek in exchange.", "fact", ["f3"])]
    got = wr.spoken_credit_problems(run, KAO)
    assert list(got) == [1] and "allegation" in got[1]
    ok = [run[0], ("He says Schatz secured funding for Navatek in exchange.", "fact", ["f3"])]
    assert wr.spoken_credit_problems(ok, KAO) == {}


def test_an_unintroduced_surname_is_repaired_in_place():
    lines = [("Hart thinks the paperwork runs to several hundred pages.", ["f1"])]
    fixed = {"sentences": [{"index": 0, "text": "Robert Hart thinks the paperwork runs to "
                                                "several hundred pages."}]}
    stub = Stub(draft(lines, headline="Hart weighs in"), fixed)
    v = wr.write_variant("s1", "full", [HART], title="t", call=stub, source=NEWS)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_credit"]
    assert v.sentences[0].text == fixed["sentences"][0]["text"] and not v.detail
    # A rewrite that does not fix its line is not used.
    stub = Stub(draft(lines, headline="Hart weighs in"),
                {"sentences": [{"index": 0, "text": "Hart thinks it runs to hundreds of pages."}]})
    v = wr.write_variant("s1", "full", [HART], title="t", call=stub, source=NEWS)
    assert v.sentences[0].text == lines[0][0] and "surname alone" in v.detail


def test_an_allegation_aired_without_its_response_gets_the_response_added():
    facts = [Fact("f1", "Martin Kao told FBI agents Schatz secured funding in exchange.", "claim",
                  [1], voice="speech", attribution="Martin Kao", role="allegation"),
             Fact("f2", "Andy Winer rejected the allegations of wrongdoing.", "claim", [2],
                  voice="speech", attribution="Andy Winer", role="response"),
             Fact("f3", "Navatek won $30 million in contracts.", "figure", [3])]
    lines = [("Martin Kao told FBI agents Schatz secured funding in exchange.", ["f1"]),
             ("Navatek won $30 million in contracts.", ["f3"])]
    added = {"added": [{"after": 0, "text": "Andy Winer, the chief of staff, rejected the "
                                            "allegations of wrongdoing.", "fact_ids": ["f2"]}]}
    stub = Stub(draft(lines, headline="Kao alleges, Winer denies"), added)
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_credit"]
    assert stub.calls[1]["schema"]["properties"]["added"]["items"]["properties"]["fact_ids"][
        "items"]["enum"] == ["f2"]
    assert [s.fact_ids for s in v.sentences] == [["f1"], ["f2"], ["f3"]]
    assert "added the response (f2) as sentence 1" in v.detail
    # What the writer did is recorded beside what is left wrong.
    stub = Stub(draft(lines, headline="Kao alleges, Winer denies", bullets=[
        {"text": "Schatz secured funding in exchange.", "fact_ids": ["f1"]}]),
        gateway.BadJSON("x", "{"), added)
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert "page: " in v.detail and "added the response (f2)" in v.detail
    # An added line that cites no response is not used, and the gap is recorded.
    stub = Stub(draft(lines, headline="Navatek won $30 million in contracts"), {"added": []})
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert len(v.sentences) == 2 and "gives no response" in v.detail


@pytest.mark.parametrize("rest,answer,at", [
    # "He said he spent" after "Schatz denied" is heard as Schatz.
    (["He said he spent $40,000 on ads."], "Schatz denied knowing of it.", 2),
    (["He said he spent $40,000 on ads.", "In May, he quit.", "Navatek won $30 million."],
     "Schatz denied knowing of it.", 3),
    (["Navatek won $30 million.", "He quit in May."], "Schatz denied knowing of it.", 1),
    # Moved, a response that opens on a pronoun would name the wrong person.
    (["He said he spent $40,000 on ads."], "He denied knowing of it.", None),
])
def test_an_added_response_never_goes_before_a_pronoun(rest, answer, at):
    facts = [Fact("f1", "Martin Kao told the FBI he paid Brian Schatz.", "claim", [1],
                  voice="speech", attribution="Martin Kao", role="allegation"),
             Fact("f2", "Brian Schatz denied knowing of it.", "claim", [2], voice="speech",
                  attribution="Brian Schatz", role="response"),
             Fact("f3", "Martin Kao spent $40,000 on ads.", "event", [3])]
    lines = [("Martin Kao told the FBI he paid Brian Schatz.", ["f1"])] + [(x, ["f3"]) for x in rest]
    stub = Stub(draft(lines, headline="Kao tells the FBI of payments"),
                {"added": [{"after": 0, "text": answer, "fact_ids": ["f2"]}]})
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    said = [x for x, _ in lines]
    if at is None:
        assert "gives no response (f2)" in v.detail
    else:
        said.insert(at, answer)
        assert f"added the response (f2) as sentence {at}" in v.detail
    assert [s.text for s in v.sentences] == said


def test_the_writer_prompts_state_the_principle_without_examples_or_targets():
    rules = " ".join(wr.SYSTEM_PROMPT.lower().split())
    assert "say whose it is when that voice starts, and again when the speaker changes" in rules
    assert "never leave it out two sentences running" not in rules
    assert "source sentence" in rules
    QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')
    for text in (wr.SYSTEM_PROMPT, wr.CREDIT_REPAIR, spoken.source_line(ASANA), spoken.source_line(NEWS), vf.REPAIR_SYSTEM):
        low = text.lower()
        assert QUOTED.findall(text) == []
        for marker in ("for example", "e.g.", "such as", "for instance", "like this"):
            assert marker not in low
        assert not re.search(r"\b(words?|seconds?|minutes?|at least)\b", low), text


# ------------------------------------------------------------- the verifier

@pytest.fixture
def asana():
    spans = {0: Span(0, "This article was published by OpenAI."),
             1: Span(1, "Asana removed Enzyme in two weeks with Codex."),
             2: Span(2, "Asana's migration cost about $12,000."),
             3: Span(3, "The experience changed which projects the company believes are "
                        "practical to take on."),
             4: Span(4, "\u201cWe moved fast,\u201d said Ada Moss, Asana's head of engineering.")}
    facts = {
        "f1": Fact("f1", "Asana removed Enzyme in two weeks with Codex.", "event", [1],
                   voice="publisher", attribution="OpenAI", names=["Asana", "Enzyme", "Codex"]),
        "f2": Fact("f2", "Asana's migration cost about $12,000.", "figure", [2],
                   voice="publisher", attribution="OpenAI", names=["Asana"]),
        "f3": Fact("f3", "The experience changed which projects Asana believes are practical "
                         "to take on.", "claim", [3], voice="publisher", attribution="OpenAI",
                   names=["Asana"]),
        "f4": Fact("f4", "Ada Moss said the team moved fast.", "claim", [4], voice="speech",
                   attribution="Ada Moss", names=["Ada Moss", "Asana"]),
    }
    facts = {k: check_fact(f, spans) for k, f in facts.items()}
    assert all(f.ok for f in facts.values()), {k: f.checks for k, f in facts.items()}
    return facts, spans


class Model:
    def __init__(self, repair=()):
        self.repair = list(repair)
        self.calls = []

    def __call__(self, purpose, messages, schema, *, name, **kw):
        self.calls.append(name)
        if name == "read":
            line = messages[-1]["content"].rsplit("\nLine to check: ", 1)[1].split("\n")[0]
            ok = line not in REFUTED
            return {"references": [], "assertions": [{"assertion": line, "evidence": [1] if ok else [],
                                                      "verdict": "stated" if ok else "not_stated"}]}
        if name == "listen":
            return {"references": []}
        r = self.repair.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


REFUTED: set[str] = set()   # lines the reader refuses


def framed(sentences, frame=FRAME):
    return Variant("s1", "full", ["f1", "f2", "f3", "f4"], "Asana removed Enzyme, OpenAI says",
                   [], [Sentence(i, t, "fact", ids) for i, (t, ids) in enumerate(sentences)],
                   frame=frame, frame_party="OpenAI")


def verify(v, facts, spans, *, repair=()):
    return vf.verify_variant(v, facts, spans, call=Model(repair))


def test_the_frame_is_spoken_after_the_first_surviving_line(asana):
    facts, spans = asana
    v = framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                ("Asana's migration cost about $12,000.", ["f2"])])
    out = verify(v, facts, spans)
    assert out.sentences[0].text == "Asana removed Enzyme in two weeks with Codex. " + FRAME
    assert out.sentences[0].verdicts["framed"]["text"].startswith("Asana removed")
    assert json.loads(out.detail)["frame"]["sentence"] == 0
    # Re-verified (the mutation harness does), it is not framed twice, even
    # with a line inserted before the framed one.
    again = verify(out, facts, spans)
    assert again.sentences[0].text == out.sentences[0].text
    moved = framed([("Asana's migration cost about $12,000.", ["f2"]),
                    (out.sentences[0].text, ["f1"])])
    again = verify(moved, facts, spans)
    assert [s.text.count(FRAME) for s in again.sentences] == [1, 0]
    # A deleted opening does not take the frame with it.
    first = "Asana removed Enzyme in two weeks with Codex."
    REFUTED.add(first)
    try:
        out = verify(v, facts, spans, repair=[gateway.BadJSON("x", "{")])
    finally:
        REFUTED.clear()
    assert out.sentences[0].deleted and out.sentences[1].text == "Asana's migration cost about $12,000. " + FRAME
    # Nor is it said twice when a model wrote it too, in the draft or a repair.
    for copy_ in ([(first + " " + FRAME, ["f1"])], [(first, ["f1"]), (FRAME, ["f1"])]):
        out = verify(framed(copy_ + [("Asana's migration cost about $12,000.", ["f2"])]), facts, spans)
        assert [s.text for s in out.sentences] == [first + " " + FRAME,
                                                   "Asana's migration cost about $12,000."]


def test_the_frame_waits_for_a_line_that_opens_on_a_pronoun(asana):
    """The opening was deleted, so no writer's repair saw the pair."""
    facts, spans = asana
    cost, it = ("Asana's migration cost about $12,000.", ["f2"]), ("It took Asana two weeks.", ["f1"])
    third = ("Asana removed Enzyme in two weeks with Codex.", ["f1"])
    out = verify(framed([cost, it, third]), facts, spans)
    assert [s.text.endswith(FRAME) for s in out.sentences if not s.deleted] == [False, True, False]
    out = verify(framed([cost, it]), facts, spans)          # never the last line
    assert [s.text.endswith(FRAME) for s in out.sentences] == [True, False]


def test_the_line_before_the_frame_is_checked_without_it(asana):
    """"Asana believes" opening OpenAI's story is heard as Asana speaking."""
    facts, spans = asana
    line = "After the experience, Asana believes other projects are practical to take on."
    rest = [("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
            ("Asana's migration cost about $12,000.", ["f2"])]
    out = verify(framed([(line, ["f3"])] + rest), facts, spans)
    alarms = [[d["check"] for d in s.verdicts["deterministic"] if d["check"] == "speaker_swap"]
              for s in out.sentences]
    assert alarms == [["speaker_swap"], [], []]             # the reader answers it


def test_under_the_frame_a_publisher_line_may_say_who_believes_it(asana):
    """Read bare, "Asana believes" over OpenAI's narration is the swap the
    publisher-voice rule exists for; with OpenAI's credit in force (the
    frame) it is the customer's view inside that credit, as fix6 reads
    "OpenAI says ... Asana believes"."""
    facts, spans = asana
    line = "After the experience, Asana believes other projects are practical to take on."
    bare = vf._check_sentence(Sentence(0, line, "fact", ["f3"]), facts, spans, None)
    assert any(d.check == "speaker_swap" and d.blocking for d in bare)
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         (line, ["f3"])]), facts, spans)
    assert not out.sentences[1].deleted, out.sentences[1].verdicts


def test_a_speaker_change_under_the_frame_names_the_new_speaker(asana):
    facts, spans = asana
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         ("The team moved fast.", ["f4"]),
                         ("Ada Moss said the team moved fast.", ["f4"])]), facts, spans)
    flagged = [s.idx for s in out.sentences
               if any(d["check"] == "frame_speaker_unnamed" for d in s.verdicts["deterministic"])]
    assert flagged == [1]
    assert not any(s.deleted for s in out.sentences)          # advisory


def test_a_swapped_speaker_is_still_caught_under_the_frame(asana):
    """The frame is read as a sentence of its own, so a name after it keeps
    its binding: a frame in front never clears a swap."""
    facts, spans = asana
    spans = {**spans, 5: Span(5, "Bo Lind, Asana's CTO, said the rollout was smooth.")}
    s = Sentence(0, "Bo Lind said the team moved fast.", "fact", ["f4"])
    bare = vf._check_sentence(s, facts, spans, None)
    framed_ = vf._frame_defects(s, facts, spans, "OpenAI")
    assert [d.check for d in bare if d.check == "speaker_swap"] \
        == [d.check for d in framed_ if d.check == "speaker_swap"] == ["speaker_swap"]


def test_an_allegation_said_as_fact_is_recorded(asana):
    facts, spans = asana
    facts = {**facts, "f5": Fact("f5", "OpenAI said Contoso copied the migration code.", "claim",
                                 [1], voice="publisher", attribution="OpenAI", role="allegation")}
    said = Sentence(0, "Contoso copied the migration code.", "fact", ["f5"])
    got = vf._spoken_defects(said, facts)
    assert [(d.check, d.blocking) for d in got] == [("allegation_uncredited", False)]
    for ok in ("OpenAI says Contoso copied the migration code.",
               "Contoso allegedly copied the migration code."):
        assert vf._spoken_defects(Sentence(0, ok, "fact", ["f5"]), facts) == []


def test_a_hole_asks_for_a_repair_and_deletes_nothing_itself(asana):
    facts, spans = asana
    hole = "Asana removed Enzyme in two weeks with."
    v = framed([(hole, ["f1"]), ("Asana's migration cost about $12,000.", ["f2"])])
    failed = [gateway.BadJSON("x", "{")]
    out = verify(v, facts, spans, repair=failed)
    asked = json.loads(out.detail)["repair"]["problems"]
    assert [(p["where"], p["check"]) for p in asked] == [("sentence 0", "name_dropped")]
    assert not out.sentences[0].deleted and out.sentences[0].verdicts["final"] == "pass"
    assert any(d["check"] == "name_dropped" for d in out.sentences[0].verdicts["deterministic"])


@pytest.mark.parametrize("line,orphan", [
    ("The project management company Asana cut its bill.", False),
    ("The model GPT-5.6 costs less.", False),
    ("The company CEO resigned in May.", True),
    ("The company's CEO resigned in May.", True),
    ("The company IPO is in May.", True),
    ("The company APIs were down.", True),
    ("The club Monday named a coach.", True),
])
def test_a_title_or_a_weekday_after_the_company_names_no_one(line, orphan):
    assert vf.orphan_opening(line) is orphan


def test_a_response_deleted_after_the_writer_gave_it_is_recorded(asana):
    facts, spans = asana
    facts = {**facts, "f1": replace(facts["f1"], role="allegation"),
             "f2": replace(facts["f2"], role="response")}
    answer = "Asana's migration cost about $12,000."
    v = framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]), (answer, ["f2"])])
    assert "response_missing" not in json.loads(verify(v, facts, spans).detail)
    REFUTED.add(answer)
    try:
        out = verify(v, facts, spans, repair=[gateway.BadJSON("x", "{")])
    finally:
        REFUTED.clear()
    assert out.sentences[1].deleted and json.loads(out.detail)["response_missing"] == ["f2"]


def test_a_return_to_the_frame_party_left_unnamed_is_recorded(asana):
    facts, spans = asana
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         ("Ada Moss said the team moved fast.", ["f4"]),
                         ("The migration cost about $12,000.", ["f2"])]), facts, spans)
    assert json.loads(out.detail)["frame_return_unnamed"] == [2]
    assert not any(s.deleted for s in out.sentences)


OPENED = "Asana removed Enzyme in two weeks with Codex."
TIMED = "Asana's migration cost about $12,000 last week."


def test_a_time_asks_for_no_repair_and_never_costs_a_line(asana):
    facts, spans = asana
    moss = ("Ada Moss said the team moved fast.", ["f4"])
    out = verify(framed([(OPENED, ["f1"]), (TIMED, ["f2"])]), facts, spans)   # no repair to pop
    assert json.loads(out.detail)["repair"] == {"attempted": False}
    assert out.sentences[1].text == TIMED and not out.sentences[1].deleted
    assert [d["blocking"] for d in out.sentences[1].verdicts["deterministic"]
            if d["check"] == "deictic_time"] == [False]
    # A repair for something else is not told about the time.
    model = Model([{"headline": "Asana removed Enzyme, OpenAI says", "bullets": [],
                    "sentences": [{"text": x, "type": "fact", "fact_ids": ids}
                                  for x, ids in ((OPENED, ["f1"]), (TIMED, ["f2"]), moss)]}])
    seen = []
    def call(purpose, messages, schema, *, name, **kw):
        seen.append((name, messages[-1]["content"]))
        return model(purpose, messages, schema, name=name, **kw)
    nine = "Asana removed Enzyme in nine weeks with Codex."
    REFUTED.add(nine)
    try:
        out = vf.verify_variant(framed([(nine, ["f1"]), (TIMED, ["f2"]), moss]), facts, spans, call=call)
    finally:
        REFUTED.discard(nine)
    assert [s.text for s in out.sentences] == [OPENED + " " + FRAME, TIMED, moss[0]]
    asked = [c for n, c in seen if n == "repair"]
    assert len(asked) == 1 and "deictic" not in asked[0] and "later day" not in asked[0]


def test_a_surname_left_unintroduced_is_recorded_not_deleted(asana):
    facts, spans = asana
    out = verify(framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                         ("Moss said the team moved fast.", ["f4"])]), facts, spans)
    assert not out.sentences[1].deleted
    assert json.loads(out.detail)["surname_unintroduced"][0]["idx"] == 1


def test_the_noun_notes_credits_no_one():
    f = _pub(1, "Asana's team used Codex to connect meeting notes, decisions and guidelines.",
             "OpenAI")
    line = "Asana's team used Codex to connect meeting notes, decisions and guidelines."
    assert wr._uncredited(line, [f]) == [f]
    assert wr._uncredited("OpenAI notes that Asana's team used Codex.", [f]) == []


def test_the_reader_reads_the_line_without_the_frame():
    """The opening joins two facts with a cause no source sentence states and
    is refused; the line behind it is read again, first now, and the frame is
    spoken after that line, which was read without it."""
    spans = {0: Span(0, "This article was published by OpenAI."),
             1: Span(1, "Contoso opened its Ashford warehouse on June 3."),
             2: Span(2, "Nobody expected much of the pilot."),
             3: Span(3, "Dockworkers in Lisbon tested a new badge reader."),
             4: Span(4, "We wrote the inventory software in two weeks."),
             5: Span(5, "The software cost about $12,000.")}
    facts = {f.id: check_fact(f, spans) for f in [
        Fact("f1", "Contoso opened its Ashford warehouse on June 3.", "event", [1],
             names=["Contoso", "Ashford"]),
        Fact("f2", "Dockworkers in Lisbon tested a new badge reader.", "event", [3], names=["Lisbon"]),
        Fact("f3", "OpenAI wrote the inventory software in two weeks.", "event", [4],
             voice="publisher", attribution="OpenAI", names=["OpenAI"]),
        Fact("f4", "The software cost about $12,000.", "figure", [5], voice="publisher",
             attribution="OpenAI")]}
    assert all(f.ok for f in facts.values()), {k: f.checks for k, f in facts.items()}
    caused = ("Contoso opened its Ashford warehouse because dockworkers in Lisbon tested a new "
              "badge reader.")
    ours = "Inventory software was written in two weeks."
    cost = "The software cost about $12,000 last week."
    read, heard = [], []

    def call(purpose, messages, schema, *, name, **kw):
        if name == "read":
            read.append(messages[-1]["content"])
            verdict = "not_stated" if read[-1].endswith(f"\nLine to check: {caused}") else "stated"
            return {"assertions": [{"assertion": "a", "evidence": [4], "verdict": verdict}]}
        if name == "listen":
            heard.append(messages[-1]["content"])
            return {"references": []}
        assert name == "repair", name
        raise gateway.BadJSON("x", "{")

    v = Variant("s1", "full", list(facts), "Contoso opened its Ashford warehouse", [],
                [Sentence(0, caused, "fact", ["f1", "f2"]), Sentence(1, ours, "fact", ["f3"]),
                 Sentence(2, cost, "fact", ["f4"])], frame=FRAME, frame_party="OpenAI")
    out = vf.verify_variant(v, facts, spans, call=call)
    first, second, third = out.sentences
    assert first.deleted and first.verdicts["blocking"] == ["entailment"]
    assert second.text == ours + " " + FRAME and not second.deleted
    assert second.verdicts["reader_reread"]["ok"] and second.verdicts["reader_reread"]["before"] == ""
    asked = [t.split("\n\nLine spoken before: ")[1] for t in read]
    assert {f"{caused}\nLine to check: {ours}", f"(none)\nLine to check: {ours}"} <= set(asked)
    assert all(t.startswith("Article, published by OpenAI on an unknown date:\n[1] ") for t in read)
    assert third.text == cost and not third.deleted
    assert json.loads(out.detail)["frame"]["sentence"] == 1
    # The listener hears the frame, behind whatever line comes first.
    assert not any(FRAME in t for t in read)
    assert {f"Story:\n1. {caused} {FRAME}\n2. {ours}\n3. {cost}", f"Story:\n1. {ours} {FRAME}"} <= set(heard)


def test_a_site_that_hosts_other_peoples_posts_takes_no_own_account_frame():
    from types import SimpleNamespace as NS
    def frame(outlet, genre="vendor_post"):
        return spoken.story_frame(NS(genre=genre, outlet=outlet, origin="", column="", author=""))
    for host in ("Hugging Face", "Medium", "GitHub", "arXiv"):
        assert frame(host) == ("", ""), host
        assert frame(host, "customer_story") == ("", ""), host
    assert frame("Liquid AI")[1] == "Liquid AI"
