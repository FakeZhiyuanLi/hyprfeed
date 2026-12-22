"""fix7/frame: how a spoken story credits its sources.

A story names its source when the source starts speaking and again only
when the speaker changes; a story whose source is one party's own account
(a vendor post, a customer story, a press release, a column) says so once,
in a frame spoken before the first sentence. Baseline 7 opened all ten lines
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


# ------------------------------------------------------------- the frame

def test_the_frame_party_comes_from_the_packet():
    assert spoken.frame_party(ASANA) == "OpenAI"
    assert spoken.frame_party(Source("u", "t", "Liquid AI", "", "", genre="vendor_post")) == "Liquid AI"
    assert spoken.frame_party(Source("u", "t", "ScienceDaily", "", "", genre="press_release",
                                     origin="Field Museum")) == "Field Museum"
    assert spoken.frame_party(Source("u", "t", "The Guardian", "", "", genre="opinion",
                                     author="Leander Schaerlaeckens")) == "Leander Schaerlaeckens"
    assert spoken.frame_party(Source("u", "t", "CalMatters", "", "", genre="opinion")) \
        == "the CalMatters opinion column"
    # News reporting on others, and an interview, take no frame.
    assert spoken.frame_party(NEWS) == ""
    assert spoken.frame_party(Source("u", "t", "The Verge", "", "", genre="interview")) == ""
    assert spoken.frame_party(None) == ""


@pytest.mark.parametrize("frame,ok", [
    ("This is OpenAI's own account, from a customer story about Asana.", True),
    ("What follows comes from a case study OpenAI published.", True),
    ("OpenAI says so.", False),                                        # no kind of piece
    ("This is Asana's own customer story.", False),                    # not the frame's party
    ("This is OpenAI's own post about 40 projects.", False),           # a figure
    ("This is OpenAI's customer story about Replit.", False),          # a name no fact gives
    ("OpenAI published a customer story. It says this.", False),      # two sentences
    ("In a customer story it published, OpenAI says", False),          # not a sentence
    ("This is OpenAI's own account of how Asana saved millions.", False),  # a claim of its own
])
def test_a_frame_is_checked_against_the_packet(frame, ok):
    got = spoken.frame_problems(frame, "OpenAI", "customer_story", ["Asana used Codex."])
    assert (got == []) is ok, got


@pytest.mark.parametrize("frame,party,genre", [
    ("This is not OpenAI's own account.", "OpenAI", "customer_story"),
    ("This is Asana's own account of using OpenAI's product.", "OpenAI", "customer_story"),
    ("This is OpenAI's own account of a customer using its product.", "OpenAI", "vendor_post"),
    ("This is a research paper by OpenAI.", "OpenAI", "vendor_post"),
    ("This is an opinion column by Jane Smith, and the account that follows is his own.",
     "Jane Smith", "opinion"),
    ("This is an opinion column by John Smith.", "Jane Smith", "opinion"),
    # No main verb: the fix7/frame trial's, spoken as a fragment.
    ("OpenAI's own account of a customer using its product, from a story OpenAI published "
     "about that use.", "OpenAI", "customer_story"),
])
def test_a_false_frame_is_refused(frame, party, genre):
    assert spoken.frame_problems(frame, party, genre, ["Asana used Codex.", "John Smith spoke."])


def test_a_release_on_a_wire_takes_no_frame():
    """"Issued by PR Newswire" is false: the site is not the issuer."""
    from hyperfeed.text import genre
    def src(url, outlet, lines):
        return Source(url, "Acme launches a widget", outlet, "", " ".join(lines),
                      [Span(i, t) for i, t in enumerate(lines, 1)])
    wire = src("https://www.prnewswire.com/news-releases/acme-302.html", "PR Newswire",
               ["Acme today announced a widget."])
    meta = genre.describe(wire)
    wire.genre, wire.origin = meta.genre, meta.origin
    assert wire.genre == "press_release" and spoken.frame_party(wire) == ""
    assert "takes no source_frame" in spoken.source_line(wire)
    own = src("https://acme.example/press/widget", "Acme", ["Acme today announced a widget."])
    assert genre.describe(own, news_outlet=False).origin == "Acme"
    # An expert the story quotes near its end is not its author.
    story = src("https://www.latimes.com/business/story/x", "Los Angeles Times",
                ["A federal court rejected the plan on Tuesday, ending a two-year fight.",
                 "The state said it would appeal the ruling to the Ninth Circuit.",
                 "Jane Doe is a professor of law at UCLA who has followed the case.",
                 "She called the ruling unusual and said an appeal would take a year."])
    meta = genre.describe(story)
    assert (meta.genre, meta.author) == ("news", "")


COLUMN = ["The county should not sell the Riverside hospital this winter.",
          "It would leave 40,000 people without an emergency room.",
          "A buyer will not keep the ward open."]


@pytest.mark.parametrize("lines", [
    COLUMN + ["Jane Smith is a writer and the host of a podcast called The Ward."],
    COLUMN + ["Jane Smith is a columnist for the Guardian and author of a novel called The Ward."],
    ["Selling the county's hospital would be a disaster for the poor, argues Jane Smith."] + COLUMN
    + ["Jane Smith is a columnist who lives in Riverside."],
    COLUMN + ["Jane Smith is a professor of history at Yale.",
              "Mayor says the hospital sale will go ahead"],
    # Someone else speaks, and a book is not a quotation.
    COLUMN + ["Mayor Bob Hill said the offer was final.", "Jane Smith is a professor of history."],
    COLUMN + ["My brother, Bob Smith, disagrees.", "Bob Smith said it would close anyway.",
              "Jane Smith is a professor of history at Yale."],
    COLUMN + ["Jane Smith is a professor of history at Yale.",
              "She told the story of the ward in her book, The Ward."],
    COLUMN + ["Jane Smith is a professor of history at Yale.",
              "Jane Smith says the health service is broken"],
])
@pytest.mark.parametrize("section", ["commentisfree", "us-news"])
def test_a_columnists_bio_keeps_its_author(lines, section):
    from hyperfeed.text import genre
    src = Source(f"https://www.theguardian.com/{section}/2026/dec/1/x", "Do not sell our hospital",
                 "The Guardian", "", " ".join(lines), [Span(i, x) for i, x in enumerate(lines, 1)])
    meta = genre.describe(src)
    assert (meta.genre, meta.author) == ("opinion", "Jane Smith"), meta


@pytest.mark.parametrize("proof", [
    ["Jane Doe is a professor of law at UCLA who has followed the case.",
     "She called the ruling unusual and said an appeal would take a year."],
    ["Jane Doe is a professor of law at UCLA who has followed the case.",
     "\u201cThis is unusual,\u201d she said."],
    ["Doe said the ruling was unusual.", "Jane Doe is a professor of law at UCLA."],
    ["\u201cThis is unusual,\u201d said Jane Doe.", "Jane Doe is a professor of law at UCLA."],
])
def test_a_person_quoted_in_the_body_is_not_the_author(proof):
    from hyperfeed.text import genre
    lines = ["A federal court rejected the plan on Tuesday, ending a two-year fight.",
             "The state said it would appeal the ruling to the Ninth Circuit."] + proof
    src = Source("https://www.latimes.com/business/story/x", "Court rejects plan",
                 "Los Angeles Times", "", " ".join(lines),
                 [Span(i, x) for i, x in enumerate(lines, 1)])
    meta = genre.describe(src)
    assert (meta.genre, meta.author) == ("news", ""), meta


def test_a_column_frame_names_the_columnist_and_the_column():
    assert spoken.frame_problems("This is an opinion column Leander Schaerlaeckens wrote for "
                                 "the Guardian.", "Leander Schaerlaeckens", "opinion",
                                 ["the Guardian"]) == []
    assert spoken.frame_problems("This is a Guardian news story.", "Leander Schaerlaeckens",
                                 "opinion", ["the Guardian"])


@pytest.mark.parametrize("party,genre", [("OpenAI", "customer_story"), ("Liquid AI", "vendor_post"),
                                         ("Field Museum", "press_release"),
                                         ("Leander Schaerlaeckens", "opinion"),
                                         ("the CalMatters opinion column", "opinion")])
def test_the_fallback_frame_passes_its_own_check(party, genre):
    frame = spoken.fallback_frame(party, genre)
    assert spoken.frame_problems(frame, party, genre, []) == [], frame


def test_compose_and_decompose():
    said = spoken.compose(FRAME, "The team removed Enzyme in two weeks.")
    assert said == FRAME + " The team removed Enzyme in two weeks."
    assert spoken.decompose(FRAME, said) == "The team removed Enzyme in two weeks."
    assert spoken.decompose(FRAME, "Asana removed Enzyme.") is None


@pytest.mark.parametrize("line,out", [
    ("OpenAI says Asana removed Enzyme.", "Asana removed Enzyme."),
    ("OpenAI says that Asana removed Enzyme.", "Asana removed Enzyme."),
    ("According to OpenAI, Asana removed Enzyme.", "Asana removed Enzyme."),
    ("Asana removed Enzyme, OpenAI says.", "Asana removed Enzyme."),
    ("Asana removed Enzyme, according to OpenAI.", "Asana removed Enzyme."),
    ("In two weeks, OpenAI says, Asana removed Enzyme.", "In two weeks, OpenAI says, Asana removed Enzyme."),
    ("In two weeks, OpenAI says Asana removed Enzyme.", "In two weeks, Asana removed Enzyme."),
    # The credit supplies a referent: keep it.
    ("OpenAI says it removed Enzyme.", "OpenAI says it removed Enzyme."),
    ("OpenAI says the company removed Enzyme.", "OpenAI says the company removed Enzyme."),
    # "that" was the subject, not the complementizer; and a credit that is
    # more than the party's name is not touched.
    ("Stampli says that was done in a week.", "Stampli says that was done in a week."),
    ("It ran, according to OpenAI (see the notes).", "It ran, according to OpenAI (see the notes)."),
    # Someone else's credit is not the frame's to take.
    ("Asana says it removed Enzyme.", "Asana says it removed Enzyme."),
    ("Ada Moss said the team moved fast.", "Ada Moss said the team moved fast."),
])
def test_a_credit_to_the_frame_party_is_left_to_the_frame(line, out):
    party = "Stampli" if line.startswith("Stampli") else "OpenAI"
    assert spoken.strip_frame_credit(line, party, names=["Asana"]) == out


@pytest.mark.parametrize("line", [
    # The recheck's repros: "said" and no "that" right after it, so nothing
    # marks where the reported clause begins.
    "OpenAI said Tuesday that the tools were made 90,000 years ago.",
    "OpenAI said Monday the dig was paid for by a state grant.",
    "OpenAI said little about how the tools were dated.",
    "OpenAI says why the model was delayed.",
    "OpenAI said again that prices were cut.",
    "OpenAI said via email that prices were cut.",
    "OpenAI said without elaborating that prices were cut.",
    "OpenAI said yesterday that prices were cut.",
    "OpenAI said no to a request the board made.",
    "OpenAI says plenty about how Codex was built.",
    "OpenAI said when prices were cut that costs fell.",
    "According to OpenAI, demand from customers in Europe.",
    # The same faults behind a determiner or a name.
    "OpenAI said the same day that prices were cut.",
    "OpenAI said the next day the outage was over.",
    "OpenAI said a week later prices were cut.",
    "OpenAI said the day prices were cut that costs fell.",
    "OpenAI said many times the tool was safe.",
    "OpenAI said a lot about how Codex was built.",
    "OpenAI said a few words about what was lost.",
    "OpenAI said the opposite when the tool was launched.",
    "OpenAI says the magic words the crowd wanted.",
    "OpenAI said Christmas sales were strong.",
    "OpenAI said the names of the victims.",
    "According to OpenAI, the costs for teams in Europe.",
    "According to OpenAI, a tool used in Europe.",
    "According to OpenAI, Tuesday was the worst day.",
    "A tool that cuts costs for teams, OpenAI says.",
    "Little about how the tools were dated, OpenAI said.",
    "For the smaller models, OpenAI says again that the speedup was larger.",
    # A second reported clause hangs on the credit.
    "OpenAI said that costs fell, that teams saved time and that errors dropped.",
    "OpenAI said that the tool was free and, for teams in Europe, that hiring had stopped.",
    "OpenAI said the tool cut costs and, in Europe, that hiring stopped.",
    "OpenAI says the tool cut costs, a claim researchers dispute.",
    # Whole without the credit, but not on the list: a repeat is acceptable.
    "OpenAI says users should not rely on the tool.",
    "Costs fell, OpenAI says.",
])
def test_a_credit_stays_unless_what_follows_is_surely_a_whole_clause(line):
    assert spoken.strip_frame_credit(line, "OpenAI", names=["Asana", "Codex"]) == line


@pytest.mark.parametrize("line,out", [
    ("OpenAI says the outage lasted nine hours.", "The outage lasted nine hours."),
    ("OpenAI said no customers were hit.", "No customers were hit."),
    ("OpenAI said most teams saved time.", "Most teams saved time."),
    ("OpenAI says the loop answers more questions with fewer tokens.",
     "The loop answers more questions with fewer tokens."),
    ("OpenAI says the checkpoints match Q5_K_M quality.", "The checkpoints match Q5_K_M quality."),
    ("OpenAI said Altman's claim was false.", "Altman's claim was false."),
    ("OpenAI said that the tool, which cuts costs, is free.", "The tool, which cuts costs, is free."),
    ("OpenAI says Codex helped remove Enzyme, an old system that had become a blocker.",
     "Codex helped remove Enzyme, an old system that had become a blocker."),
    ("According to OpenAI, the figure cited by Contoso was wrong.",
     "The figure cited by Contoso was wrong."),
    ("The outage lasted nine hours, according to OpenAI.", "The outage lasted nine hours."),
    ("Codex handled the work, OpenAI says.", "Codex handled the work."),
])
def test_a_credit_before_a_sure_clause_is_taken(line, out):
    assert spoken.strip_frame_credit(line, "OpenAI", names=["Codex"]) == out


@pytest.mark.parametrize("line", [
    # The verb carries the claim, or the party's stand on it: taking it away
    # inverts the line or leaves a fragment. The first version did both.
    "OpenAI denied that customer data was taken during the outage.",
    "OpenAI denies the models were trained on private messages.",
    "OpenAI announced a new monitoring service called Beacon on December 10.",
    "OpenAI expects the Beacon service to reach every region by June.",
    "OpenAI hopes developers will adopt the new models quickly.",
    "OpenAI believes the tool will save support teams 16 hours a week.",
    "OpenAI added a rollback button for administrators.",
    "OpenAI urged regulators to adopt a single standard.",
    "OpenAI told customers the change is permanent.",
    "OpenAI confirmed the breach on Tuesday.",
    "OpenAI reports a 45.6-point gain on the benchmark.",
    "OpenAI reports utilization moving from 52% to 72%.",
    "For the smaller models, OpenAI reports Q4_K_M quality at a higher throughput.",
    "After the outage, OpenAI added a rollback button.",
    # What is left is not a sentence, or leans on the credit.
    "OpenAI says that leaves open a legal window for Newsom.",
    "OpenAI says up to 40 teams a week.",
    "OpenAI says 16 hours a week.",
    "OpenAI says otherwise.",
    "OpenAI says to wait for the update.",
    "OpenAI said in March that the tool was ready.",
    "OpenAI states that conversations stay private and that ads are labeled.",
    "OpenAI says costs fell and expects more savings.",
    "OpenAI says the tool will cut its support costs.",
    "OpenAI says the model is \u201csafe for everyone.\u201d",
    # The front places the saying, or holds a view of its own.
    "In March, OpenAI says costs fell.",
    "In a blog post, OpenAI says costs fell.",
    "While Asana says the tool saved time, OpenAI says costs fell.",
    "Up to three times faster, OpenAI says.",
    "Anthropic says the tool is unsafe, according to OpenAI.",
])
def test_a_credit_the_line_needs_is_left_alone(line):
    assert spoken.strip_frame_credit(line, "OpenAI") == line


def test_an_argument_is_left_to_the_frame_only_in_a_column():
    line = "Jane Smith argues that a grassroots team cannot compete."
    end = "A grassroots team cannot compete, Jane Smith argues."
    for t in (line, end):
        assert spoken.strip_frame_credit(t, "Jane Smith") == t
        assert spoken.strip_frame_credit(t, "Jane Smith", opinion=True) \
            == "A grassroots team cannot compete."


def _pub(i, text, who="Northwind Cloud", voice="publisher", role="detail"):
    return Fact(f"f{i}", text, "claim", [i], voice=voice, attribution=who, role=role)


VENDOR = {f.id: f for f in [
    _pub(1, "Northwind Cloud said the outage lasted nine hours."),
    _pub(2, "Contoso said its customers were affected for two days.", "Contoso", "speech"),
    _pub(3, "Northwind Cloud said storage prices will fall in March."),
    _pub(4, "Northwind Cloud said Contoso copied its recovery code.", role="allegation"),
    _pub(5, "Northwind Cloud said a rollback button is ready."),
    Fact("f6", "The outage began on December 3.", "event", [6])]}


def test_an_allegation_keeps_its_credit_and_needs_one():
    line = "Northwind Cloud says Contoso copied the recovery code."
    assert spoken.strip_frame_credit(line, "Northwind Cloud") == "Contoso copied the recovery code."
    assert spoken.strip_frame_credits([(line, "fact", ["f4"])], VENDOR, "Northwind Cloud") == {}
    bare = [("Contoso copied the recovery code.", "fact", ["f4"])]
    got = wr.spoken_credit_problems(bare, VENDOR, "Northwind Cloud")
    assert list(got) == [0] and "allegation" in got[0]
    # The writer is told so: the fact is tagged as credited, not as framed.
    tags = wr.fact_lines([VENDOR["f4"], VENDOR["f3"]], set(), "Northwind Cloud").splitlines()
    assert "credited to Northwind Cloud" in tags[0] and "source_frame credits" in tags[1]


def test_the_party_is_named_again_after_someone_else_speaks():
    flow = [("Northwind Cloud says the outage lasted nine hours.", "fact", ["f1"]),
            ("Contoso said customers were affected for two days.", "fact", ["f2"]),
            ("The outage began on December 3.", "fact", ["f6"]),
            ("Northwind Cloud says storage prices will fall in March.", "fact", ["f3"]),
            ("Northwind Cloud says a rollback button is ready.", "fact", ["f5"])]
    # Only the first claim after Contoso needs the credit; the frame covers
    # the first line, and the return covers the last.
    assert spoken.returns_to_party(flow, VENDOR, "Northwind Cloud") == {3}
    assert spoken.strip_frame_credits(flow, VENDOR, "Northwind Cloud") == {
        0: "The outage lasted nine hours.", 4: "A rollback button is ready."}
    bare = [flow[0], flow[1], ("Storage prices will fall in March.", "fact", ["f3"]),
            ("A rollback button is ready.", "fact", ["f5"])]
    got = wr.spoken_credit_problems(bare, VENDOR, "Northwind Cloud")
    assert list(got) == [2] and "Northwind Cloud" in got[2]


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
        assert spoken.strip_frame_credit(f"{a} says the plan will fail.", b).startswith(a)
    for a, b in [("Smith", "Jane Smith"), ("B. Schatz", "Brian Schatz"), ("OpenAI", "OpenAI"),
                 ("Sen. Brian Schatz", "Brian Schatz"), ("Dan Smith", "Daniel Smith")]:
        assert spoken.same_party(a, b) and spoken.same_party(b, a), (a, b)
    facts = {"f1": _pub(1, "John Smith said the buyer will keep every ward.", "John Smith", "speech")}
    # A surname alone reads as whoever the cited fact credits.
    line = ("Smith says the buyer will keep every ward.", "fact", ["f1"])
    assert spoken.strip_frame_credits([line], facts, "Jane Smith") == {}


def test_the_frame_round_trips_in_a_stored_variant():
    v = Variant("s1", "full", ["f1"], frame="In its own post, OpenAI says", frame_party="OpenAI")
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
    "The survey asked whether people had looked for work in the past week.",
    "The plant is meant to train the workers of tomorrow.",
    "This Week in Startups hosted the founders.",
    "Last Week Tonight covered the case in 2019.",
    "The song \u201cYesterday\u201d topped the chart.",
    "He said in 1963 that he would march tomorrow.",
    "The email read, \u201csend the money tomorrow,\u201d prosecutors said.",
    "The app shows how many hours a person worked this week.",
])
def test_a_day_word_that_may_not_be_the_articles_day_never_blocks(text):
    assert not any(d.blocking for d in vf._deictic_defects(text))
    assert spoken.deictic_problem(text) is None


@pytest.mark.parametrize("text", [
    # The recheck's: a habit of a product or a person, or an event the line
    # dates itself.
    "Pulse reads last night's messages and lists what needs a reply.",
    "With the new planner, ChatGPT drafts meals for next week from a photo of the fridge.",
    "On Mondays, Codex summarises last week's tickets for the support team.",
    "In August, the mayor told residents that the bridge would reopen next week.",
    "At the time, the club promised a decision next week.",
    "She had promised to be back tomorrow.",
    "The agent plans next week's rota each Friday.",
    "The ring scores last night's sleep.",
    "The song says the sun will come out tomorrow.",
    "ChatGPT can draft meals for next week from a photo of the fridge.",
    "Workers log this week's hours before they leave.",
    "The system forecasts how busy a ward will be tomorrow.",
])
def test_no_date_is_asked_for_a_habit_or_a_time_the_line_places(text):
    assert spoken.deictic_problem(text) is None
    assert not any(d.blocking for d in vf._deictic_defects(text))


def test_a_deictic_time_asks_for_a_date_and_never_blocks():
    for text in ("They will decide whether to put up interest rates this week.",
                 "Tomorrow, the Bank decides.", "The club folded the week before last.",
                 "OpenAI announced that ads will expand to 31 markets next week.",
                 "The film debuted last week without much fanfare.",
                 "The figure muddies the waters ahead of the rate decision this week."):
        assert spoken.deictic_problem(text), text
        assert [(d.check, d.blocking) for d in vf._deictic_defects(text)] \
            == [("deictic_time", False)], text
    # "today" also means nowadays ("the recipe most teams use today").
    text = "The recipe most teams use today is QAT."
    assert spoken.deictic_problem(text) is None and vf._deictic_defects(text)


BANK = "The Bank of England decides on rates this week."


@pytest.mark.parametrize("before,after,fact,ok", [
    (BANK, "The Bank of England decides on rates on Thursday.", "The Bank decides on Thursday.", True),
    ("Tomorrow, the Bank of England decides on rates.",
     "On Thursday, the Bank of England decides on rates.", "The Bank decides on Thursday.", True),
    # No date to give: the time is left out and nothing else.
    (BANK, "The Bank of England decides on rates.", "The Bank decides on rates.", True),
    (BANK, "The Bank of England decides on rates.", "The Bank decides on Thursday.", False),
    (BANK, "The Bank of England decides on rates on Friday.", "The Bank decides on Thursday.", False),
    (BANK, "The Bank decides on Thursday.", "The Bank decides on Thursday.", False),
    (BANK, "The Bank of England decides on rates next week.", "The Bank decides on Thursday.", False),
    (BANK, "The Bank of England never decides on rates on Thursday.",
     "The Bank never decides, except on Thursday.", False),
    (BANK, "The Bank of England decides on rates on Thursday, December 18.",
     "The Bank decides on Thursday, December 18.", True),
    # Another claim of the fact's is not the time, and could fail.
    (BANK, "The Bank of England decides on rates on Thursday, and analysts expect a rise.",
     "The Bank decides on Thursday, and analysts expect a rise.", False),
    # Which of two dates is this event's, no rule here can tell.
    (BANK, "The Bank of England decides on rates on December 4.",
     "The Bank met on December 4 and decides on December 18.", False),
    ("The Bank will decide on rates this week.", "The Bank decided on rates on Thursday.",
     "The Bank decides on Thursday.", False),
])
def test_a_dated_line_says_everything_the_line_said(before, after, fact, ok):
    got = spoken.time_rewrite_problem(before, after, [Fact("f1", fact, "event", [1])])
    assert (got is None) is ok, got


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


def test_the_frame_introduces_the_columnist():
    f = Fact("f1", "Leander Schaerlaeckens says he fears for lower leagues.", "claim", [1],
             voice="publisher", attribution="Leander Schaerlaeckens")
    line = [{"text": "Schaerlaeckens says he fears for lower leagues.", "type": "fact",
             "fact_ids": ["f1"]}]
    assert wr.line_problems(line, {"f1": f}, "Leander Schaerlaeckens") == {}
    assert 0 in wr.line_problems(line, {"f1": f})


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
])
def test_a_hole_where_a_name_was(line, ref, hole):
    assert (spoken.dropped_name(line, [ref]) is not None) is hole


def test_a_line_with_a_hole_is_repaired_by_the_writer_and_blocks_in_verify():
    f = Fact("f1", SERVERS, "event", [1], names=["Taiwan"])
    bad = "Investigators found the servers were installed at a facility in."
    fixed = {"sentences": [{"index": 0, "text": SERVERS}]}
    stub = Stub(draft([(bad, ["f1"])], headline="Servers found"), fixed)
    v = wr.write_variant("s1", "full", [f], title="t", call=stub, source=NEWS)
    assert v.sentences[0].text == SERVERS and not v.detail
    got = vf._spoken_defects(Sentence(0, bad, "fact", ["f1"]), {"f1": f})
    assert [(d.check, d.blocking) for d in got] == [("name_dropped", True)]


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


def draft(sentences, frame=None, headline="Asana removed Enzyme in two weeks, OpenAI says",
          bullets=()):
    r = {"headline": headline, "bullets": list(bullets),
         "sentences": [{"text": t, "type": "fact", "fact_ids": ids} for t, ids in sentences]}
    if frame is not None:
        r["source_frame"] = frame
    return r


FRAME = "This is OpenAI's own account, from a customer story about Asana."


def test_a_framed_story_needs_no_credit_per_line():
    lines = [("OpenAI says Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"]),
             ("An engineer checked progress twice a day, OpenAI says.", ["f3"]),
             ("Simpler instructions worked better.", ["f4"])]
    stub = Stub(draft(lines, FRAME, bullets=[]))
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=stub, source=ASANA)
    assert [c["name"] for c in stub.calls] == ["write_full"], v.detail
    assert v.frame == FRAME and v.frame_party == "OpenAI"
    # The frame says OpenAI's credit once: no line repeats it.
    assert [s.text for s in v.sentences] == ["Asana removed Enzyme in two weeks with Codex.",
                                             "The work cost about $12,000.",
                                             "An engineer checked progress twice a day.",
                                             "Simpler instructions worked better."]
    assert "2 spoken credit(s) to OpenAI left to the frame" in v.detail
    prompt = stub.calls[0]["messages"][1]["content"]
    assert "give the story a source_frame crediting OpenAI" in prompt
    # The facts of the frame party's account are not tagged as credited per line.
    assert "OpenAI's own account, which the source_frame credits" in prompt
    assert "credited to OpenAI" not in prompt


def test_what_the_writer_did_is_recorded_beside_what_is_left_wrong():
    """`A if problems else [] + notes` dropped the notes of every story that
    still had a problem."""
    lines = [("OpenAI says Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000 last week.", ["f2"])]
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, source=ASANA,
                         call=Stub(draft(lines), gateway.BadJSON("x", "{")))
    assert "page: " in v.detail and "built from the packet" in v.detail
    assert "1 spoken credit(s) to OpenAI left to the frame" in v.detail


def test_a_sentence_that_only_introduces_the_source_is_dropped():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"])]
    r = draft(lines, FRAME, bullets=[])
    r["sentences"].insert(0, {"text": "This is an account from OpenAI about a customer.",
                              "type": "context", "fact_ids": []})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=Stub(r), source=ASANA)
    assert [s.text for s in v.sentences] == [t for t, _ in lines]
    assert "only introduced the source" in v.detail


def test_the_same_story_without_a_frame_still_needs_its_credits():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
             ("The work cost about $12,000.", ["f2"])]
    got = wr.spoken_credit_problems([(t, "fact", ids) for t, ids in lines],
                                    {f.id: f for f in OPENAI})
    assert sorted(got) == [0, 1]
    assert wr.spoken_credit_problems([(t, "fact", ids) for t, ids in lines],
                                     {f.id: f for f in OPENAI}, frame_party="OpenAI") == {}


def test_a_missing_frame_is_repaired_once_and_then_built_from_the_packet():
    lines = [("Asana removed Enzyme in two weeks with Codex.", ["f1"])]
    good = Stub(draft(lines), {"source_frame": FRAME})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=good, source=ASANA)
    assert [c["name"] for c in good.calls] == ["write_full", "write_credit"]
    assert "source_frame" in good.calls[1]["schema"]["properties"]
    assert v.frame == FRAME
    bad = Stub(draft(lines), {"source_frame": "Asana says"})
    v = wr.write_variant("s1", "full", OPENAI, title=ASANA.title, call=bad, source=ASANA)
    assert v.frame == spoken.fallback_frame("OpenAI", "customer_story")
    assert "built from the packet" in v.detail


def test_news_takes_no_frame_and_a_frame_given_is_dropped():
    facts = [Fact("f1", "Kao told FBI agents he gave thousands.", "claim", [1], voice="speech",
                  attribution="Martin Kao")]
    stub = Stub(draft([("Martin Kao told FBI agents he gave thousands.", ["f1"])],
                      "In a news story, ProPublica says", headline="Kao told the FBI he gave"))
    v = wr.write_variant("s1", "full", facts, title=NEWS.title, call=stub, source=NEWS)
    assert v.frame == "" and v.frame_party == ""
    assert "takes no source_frame" in stub.calls[0]["messages"][1]["content"]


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


def test_a_deictic_line_and_an_unintroduced_surname_are_repaired_in_place():
    facts = [HART, Fact("f2", "The vote is on Thursday.", "event", [2])]
    lines = [("Hart thinks the paperwork runs to several hundred pages.", ["f1"]),
             ("The vote is tomorrow.", ["f2"])]
    fixed = {"sentences": [{"index": 0, "text": "Robert Hart thinks the paperwork runs to "
                                                "several hundred pages."},
                           {"index": 1, "text": "The vote is on Thursday."}]}
    stub = Stub(draft(lines, headline="Hart weighs in"), fixed)
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert [c["name"] for c in stub.calls] == ["write_full", "write_credit"]
    assert [s.text for s in v.sentences] == [x["text"] for x in fixed["sentences"]]
    assert not v.detail


def test_a_rewrite_that_does_not_fix_its_line_is_not_used():
    facts = [Fact("f2", "The vote is on Thursday.", "event", [2])]
    stub = Stub(draft([("The vote is tomorrow.", ["f2"])], headline="Vote due"),
                {"sentences": [{"index": 0, "text": "The vote is tomorrow morning."}]})
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert v.sentences[0].text == "The vote is tomorrow." and "tomorrow" in v.detail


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
    # An added line that cites no response is not used, and the gap is recorded.
    stub = Stub(draft(lines, headline="Navatek won $30 million in contracts"), {"added": []})
    v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
    assert len(v.sentences) == 2 and "gives no response" in v.detail


def test_the_writer_prompts_state_the_principle_without_examples_or_targets():
    rules = " ".join(wr.RULES.lower().split())
    assert "credit a source when it starts speaking, and again only when the speaker changes" \
        in rules
    assert "never leave it out two sentences running" not in rules
    assert "source_frame" in rules and "an allegation against someone is credited in its own" \
        in rules
    QUOTED = re.compile(r'["“][^"”\n]*\s[^"”\n]*["”]')
    for text in (wr.RULES, wr.CREDIT_REPAIR, spoken.source_line(ASANA), spoken.source_line(NEWS),
                 vf.REPAIR_SYSTEM):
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
        if name.startswith("decontext"):
            items = json.loads(messages[-1]["content"].split("Items:\n", 1)[1])
            return {"items": [{"i": it["i"], "standalone": it["sentence"], "kind": "judgment"}
                              for it in items]}
        r = self.repair.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def scorer(scores=None, default=0.9):
    return lambda pairs: [(scores or {}).get(c, default) for _, c in pairs]


def granite(d, c):
    return {"supported": c not in REFUTED}


REFUTED: set[str] = set()


def framed(sentences, frame=FRAME):
    return Variant("s1", "full", ["f1", "f2", "f3", "f4"], "Asana removed Enzyme, OpenAI says",
                   [], [Sentence(i, t, "fact", ids) for i, (t, ids) in enumerate(sentences)],
                   frame=frame, frame_party="OpenAI")


def verify(v, facts, spans, *, scores=None, repair=()):
    return vf.verify_variant(v, facts, spans, call=Model(repair), factcg=scorer(scores),
                             granite=granite, granite_budget=vf.GraniteBudget())


def test_the_frame_is_spoken_before_the_first_surviving_line(asana):
    facts, spans = asana
    v = framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]),
                ("Asana's migration cost about $12,000.", ["f2"])])
    out = verify(v, facts, spans)
    assert out.sentences[0].text == FRAME + " Asana removed Enzyme in two weeks with Codex."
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
        out = verify(v, facts, spans, scores={first: 0.01}, repair=[gateway.BadJSON("x", "{")])
    finally:
        REFUTED.clear()
    assert out.sentences[0].deleted and out.sentences[1].text == FRAME + " Asana's migration cost about $12,000."


def test_under_the_frame_a_publisher_line_may_say_who_believes_it(asana):
    """Read bare, "Asana believes" over OpenAI's narration is the swap the
    publisher-voice rule exists for; with OpenAI's credit in force (the
    frame) it is the customer's view inside that credit, as fix6 reads
    "OpenAI says ... Asana believes"."""
    facts, spans = asana
    line = "The experience changed which projects Asana believes are practical to take on."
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


def test_an_allegation_said_as_fact_is_not_rescued_by_granite(asana):
    facts, spans = asana
    facts = {**facts, "f5": Fact("f5", "OpenAI said Contoso copied the migration code.", "claim",
                                 [1], voice="publisher", attribution="OpenAI", role="allegation")}
    said = Sentence(0, "Contoso copied the migration code.", "fact", ["f5"])
    got = vf._spoken_defects(said, facts)
    assert [(d.check, d.blocking) for d in got] == [("allegation_uncredited", False)]
    assert "allegation_uncredited" in vf._NO_RESCUE_CHECKS
    for ok in ("OpenAI says Contoso copied the migration code.",
               "Contoso allegedly copied the migration code."):
        assert vf._spoken_defects(Sentence(0, ok, "fact", ["f5"]), facts) == []


def test_a_response_deleted_after_the_writer_gave_it_is_recorded(asana):
    facts, spans = asana
    facts = {**facts, "f1": replace(facts["f1"], role="allegation"),
             "f2": replace(facts["f2"], role="response")}
    answer = "Asana's migration cost about $12,000."
    v = framed([("Asana removed Enzyme in two weeks with Codex.", ["f1"]), (answer, ["f2"])])
    assert "response_missing" not in json.loads(verify(v, facts, spans).detail)
    REFUTED.add(answer)
    try:
        out = verify(v, facts, spans, scores={answer: 0.01}, repair=[gateway.BadJSON("x", "{")])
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
DATED = "Asana's migration cost about $12,000 in March."


def reply(sentences, headline="Asana removed Enzyme, OpenAI says"):
    return {"headline": headline, "bullets": [],
            "sentences": [{"text": x, "type": "fact", "fact_ids": ids} for x, ids in sentences]}


@pytest.fixture
def dated(asana):
    """The migration's month is in the source, and in the fact."""
    facts, spans = asana
    spans = {**spans, 2: Span(2, "Asana's migration cost about $12,000 in March.")}
    f2 = replace(facts["f2"], text="Asana's migration cost about $12,000 in March.")
    return {**facts, "f2": f2}, spans


def is_advised(s):
    return [d["blocking"] for d in s.verdicts["deterministic"] if d["check"] == "deictic_time"]


def test_a_line_is_never_lost_for_a_deictic_time(dated):
    facts, spans = dated
    v = framed([(OPENED, ["f1"]), (TIMED, ["f2"])])
    # The repair fails, returns the line unchanged, drops it, loses part of
    # it, or gives a date no fact has: the line ships, with the advisory.
    for r in (gateway.BadJSON("x", "{"), reply([(OPENED, ["f1"]), (TIMED, ["f2"])]),
              reply([(OPENED, ["f1"])]),
              reply([(OPENED, ["f1"]), ("The migration was cheap.", ["f2"])]),
              reply([(OPENED, ["f1"]), ("Asana's migration cost about $12,000 in May.", ["f2"])])):
        out = verify(v, facts, spans, repair=[r])
        assert [s.text for s in out.sentences][1] == TIMED and not out.sentences[1].deleted
        assert out.sentences[1].verdicts["final"] == "pass" and is_advised(out.sentences[1]) == [False]
        assert json.loads(out.detail)["repair"]["accepted"] is False


def test_a_repair_for_a_time_takes_the_dated_line_and_nothing_else(dated):
    facts, spans = dated
    v = framed([(OPENED, ["f1"]), (TIMED, ["f2"])])
    r = reply([("Asana dropped Enzyme.", ["f1"]), (DATED, ["f2"])], headline="Asana moves on")
    out = verify(v, facts, spans, repair=[r])
    assert [s.text for s in out.sentences] == [FRAME + " " + OPENED, DATED]
    assert out.headline == v.headline and out.sentences[1].repaired
    # The dated line fails where the line that passed did not: nothing changes.
    REFUTED.add(DATED)
    try:
        out = verify(v, facts, spans, scores={DATED: 0.01}, repair=[r])
    finally:
        REFUTED.clear()
    assert out.sentences[1].text == TIMED and not out.sentences[1].deleted
    assert json.loads(out.detail)["repair"]["accepted"] is False


def test_a_repair_for_another_defect_does_not_cost_a_timed_line(dated):
    facts, spans = dated
    bad = "Asana removed Enzyme in nine weeks with Codex."
    v = framed([(bad, ["f1"]), (TIMED, ["f2"]), ("Ada Moss said the team moved fast.", ["f4"])])
    moss = ("Ada Moss said the team moved fast.", ["f4"])
    for changed in ([], [("The migration was cheap for Asana.", ["f2"])],
                    [("Asana's migration cost about $12,000 in May.", ["f2"])]):
        out = verify(v, facts, spans, repair=[reply([(OPENED, ["f1"]), *changed, moss])])
        assert [s.text for s in out.sentences if not s.deleted][:2] == [FRAME + " " + OPENED, TIMED]
        assert out.sentences[2].text == moss[0] and [s.idx for s in out.sentences] == [0, 1, 2]
    good = reply([(OPENED, ["f1"]), (DATED, ["f2"]), moss])
    out = verify(v, facts, spans, repair=[good])
    assert out.sentences[1].text == DATED and not out.sentences[1].deleted
    REFUTED.add(DATED)
    try:
        out = verify(v, facts, spans, scores={DATED: 0.01}, repair=[good])
    finally:
        REFUTED.clear()
    assert out.sentences[1].text == TIMED and not out.sentences[1].deleted
    assert json.loads(out.detail)["repair"]["time_undone"][0]["text"] == DATED


def test_a_headline_with_a_time_survives_a_repair_for_something_else(dated):
    facts, spans = dated
    v = framed([("Asana removed Enzyme in nine weeks with Codex.", ["f1"]), (DATED, ["f2"])])
    v.headline = "Asana's $12,000 migration ended last week, OpenAI says"
    good = [(OPENED, ["f1"]), (DATED, ["f2"])]
    out = verify(v, facts, spans, repair=[reply(good, headline="Asana's migration ended")])
    assert out.headline == v.headline
    assert json.loads(out.detail)["repair"]["time_rejected"][0]["where"] == "headline"
    new = "Asana's $12,000 migration ended in March, OpenAI says"
    assert verify(v, facts, spans, repair=[reply(good, headline=new)]).headline == new
    REFUTED.add(new)
    try:
        out = verify(v, facts, spans, scores={new: 0.01}, repair=[reply(good, headline=new)])
    finally:
        REFUTED.clear()
    assert out.headline == v.headline and json.loads(out.detail)["headline"]["final"] == "pass"


def test_a_habit_asks_for_no_repair(asana):
    facts, spans = asana
    line = "Asana's team reads last night's messages with Codex."
    facts = {**facts, "f2": replace(facts["f2"], text=line, figures=[])}
    spans = {**spans, 2: Span(2, line)}
    out = verify(framed([(OPENED, ["f1"]), (line, ["f2"])]), facts, spans)   # no repair to pop
    assert json.loads(out.detail)["repair"] == {"attempted": False}
    assert not out.sentences[1].deleted and is_advised(out.sentences[1]) == [False]


def test_the_writer_keeps_a_timed_line_unless_the_rewrite_is_the_same_line_dated():
    facts = [Fact("f2", "The vote on the hospital sale is on Thursday.", "event", [2])]
    line = "The vote on the hospital sale is tomorrow."
    for new, used in (("The vote on the hospital sale is on Thursday.", True),
                      ("The vote is on Thursday.", False),
                      ("The vote on the hospital sale is on Friday.", False),
                      ("The vote on the hospital sale is coming.", False)):
        stub = Stub(draft([(line, ["f2"])], headline="Vote due"),
                    {"sentences": [{"index": 0, "text": new}]})
        v = wr.write_variant("s1", "full", facts, title="t", call=stub, source=NEWS)
        assert v.sentences[0].text == (new if used else line), new
        assert ("tomorrow" in v.detail) is not used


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
