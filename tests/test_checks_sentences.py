"""hyperfeed.checks.sentences: a written sentence goes back to the source."""

from __future__ import annotations

import pytest

from hyperfeed import config
from hyperfeed.checks import sentences
from hyperfeed.checks.facts import check_fact
from hyperfeed.checks.sentences import Defect, check_sentence, quoted_in
from hyperfeed.records import Fact, Figure, Sentence, Span

SPANS = {s.id: s for s in [
    Span(1, "Apple released macOS 26.2 last December."),
    Span(2, "The update speeds up local inference by 30% on M5 Macs."),
    Span(3, "Apple engineer Ada Park said the work took two years."),
    Span(4, "“It’s the fastest path we’ve shipped,” Park said."),
    Span(5, "Separately, Gemini Robotics 2 includes three models."),
    Span(6, "Gemini Robotics ER 2 identifies key moments with almost 90 percent accuracy."),
    Span(7, "B200. torch.compile lifts throughput by 18%."),
    Span(8, "Nvidia said demand for its chips remains strong."),
    Span(9, "Analysts expect 40% growth for Nvidia next year."),
]}


def _facts():
    raw = [
        Fact("f1", "Apple released macOS 26.2 last December.", "event", [1],
             status="available", names=["Apple", "macOS 26.2"]),
        Fact("f2", "The update speeds up local inference by 30% on M5 Macs.", "figure",
             [2], figures=[Figure("30%", "%")]),
        Fact("f3", "Ada Park said the work was the fastest path Apple has shipped.",
             "quote", [4], quote="It’s the fastest path we’ve shipped", speaker="Ada Park"),
        Fact("f4", "Gemini Robotics ER 2 identifies key moments with almost 90% accuracy.",
             "figure", [6], figures=[Figure("90%", "%", "Gemini Robotics ER 2")]),
        Fact("f5", "torch.compile lifts throughput by 18% on B200.", "figure", [7]),
        Fact("f6", "Over 9,000 labs applied.", "figure", [2]),         # fails its checks
        Fact("f7", "Nvidia said demand for its chips remains strong.", "claim", [8]),
    ]
    return {f.id: check_fact(f, SPANS) for f in raw}


FACTS = _facts()


def s(text, fact_ids=(), type_="fact", idx=0):
    return Sentence(idx, text, type_, list(fact_ids))


def found(sentence, **kw):
    return {(d.check, d.blocking) for d in check_sentence(sentence, FACTS, SPANS, **kw)}


def blocking(sentence, **kw):
    return [d for d in check_sentence(sentence, FACTS, SPANS, **kw) if d.blocking]


def test_fixture_facts():
    assert all(FACTS[k].ok for k in ("f1", "f2", "f3", "f4", "f5", "f7")), \
        {k: f.checks for k, f in FACTS.items() if not f.ok}
    assert not FACTS["f6"].ok


def test_defect_is_reexported():
    assert sentences.Defect is Defect


def test_a_clean_fact_sentence_has_no_blocking_defect():
    sent = s("Apple's macOS 26.2 speeds up local inference by 30%.", ["f1", "f2"])
    assert not blocking(sent), check_sentence(sent, FACTS, SPANS)


def test_citation_problems():
    assert ("no_citation", True) in found(s("Apple shipped it."))
    assert ("unknown_fact", True) in found(s("Apple shipped it.", ["f99"]))
    assert ("failed_fact", True) in found(s("Over 9,000 labs applied.", ["f6"]))


# ------------------------------------------------------------------ v1 regressions

def test_v1_arriving_in_december():
    assert ("status_conflict", True) in found(s("macOS 26.2 is arriving in December.", ["f1"]))


def test_v1_roughly_ten_midrange_gpus_is_an_invented_figure():
    d = found(s("That is roughly ten midrange GPUs of speedup.", ["f2"]))
    assert ("figure_unsourced", True) in d


def test_v1_gemini_robotics_near_miss():
    d = found(s("Gemini Robotics 2 identifies key moments with almost 90% accuracy.", ["f4"]))
    assert ("figure_binding", True) in d
    # The family name IS in neighbouring span 5, so presence alone would pass
    # it; only the binding sees that span 6 gives 90% to another name.
    assert ("right_claim_wrong_citation", False) in d


def test_the_true_gemini_name_passes():
    assert not blocking(s("Gemini Robotics ER 2 spots key moments with almost 90% accuracy.",
                          ["f4"]))


def test_torch_compile_sentences():
    sent = s("On the B200, torch.compile lifts throughput by 18%.", ["f5"])
    assert not blocking(sent), check_sentence(sent, FACTS, SPANS)
    assert ("figure_unsourced", True) in found(s("torch.compile lifts throughput by 28%.",
                                                 ["f5"]))


def test_curly_apostrophe_quote_matches_straight():
    sent = s('Park called it "the fastest path we\'ve shipped."', ["f3"])
    assert not blocking(sent), check_sentence(sent, FACTS, SPANS)


def test_an_altered_quote_is_blocking():
    sent = s('Park called it "the fastest path anyone has shipped."', ["f3"])
    assert ("quote_unsourced", True) in found(sent)


# ------------------------------------------------------------------ citation window

def test_hit_in_a_neighbouring_span_is_non_blocking():
    # f1 cites span 1; "two years" ... the figure 30% lives in span 2, one away.
    d = found(s("Apple's macOS 26.2 speeds up local inference by 30%.", ["f1"]))
    assert ("right_claim_wrong_citation", False) in d
    assert not [x for x in d if x[1]]


def test_hit_outside_the_window_is_blocking_for_figures():
    d = found(s("Gemini Robotics ER 2 speeds up inference by 30%.", ["f4"]))
    assert ("figure_outside_citation", True) in d


def test_window_zero_turns_a_neighbour_into_outside():
    d = found(s("Apple's macOS 26.2 speeds up local inference by 30%.", ["f1"]), window=0)
    assert ("figure_outside_citation", True) in d


def test_default_window_is_config():
    assert check_sentence.__kwdefaults__["window"] == config.CITATION_WINDOW


def test_a_name_from_elsewhere_that_no_cited_fact_carries_is_blocking():
    """Apple is named in span 1, far from the cited span 6, and f4 says
    nothing about Apple: the sentence borrowed the name."""
    d = found(s("Gemini Robotics ER 2, unlike Apple's work, hits almost 90% accuracy.",
                ["f4"]))
    assert ("name_from_elsewhere", True) in d


def test_a_name_from_elsewhere_that_a_cited_fact_carries_is_advisory():
    """The fact resolved Apple from an earlier span (check_fact records
    names_unsourced); the sentence may then say it, with a warning."""
    facts = dict(FACTS)
    facts["fa"] = check_fact(Fact("fa", "Apple's update speeds up local inference by 30%.",
                                  "figure", [2], names=["Apple"]), SPANS)
    assert facts["fa"].ok, facts["fa"].checks
    d = {(x.check, x.blocking) for x in check_sentence(
        s("Apple's update speeds up local inference by 30%.", ["fa"]), facts, SPANS,
        window=0)}
    assert ("name_from_elsewhere", False) in d
    assert not [x for x in d if x[1]], d


PUB_SPANS = {0: Span(0, "This article was published by Liquid AI."),
             1: Span(1, "We release the DSpark draft checkpoints."),
             2: Span(2, "They are available as Safetensors and in GGUF format."),
             3: Span(3, "The release follows LFM2.5."),
             4: Span(4, "Google hosts a mirror."),
             5: Span(5, "Training took a week.")}


def _pub_fact(attribution: str = "Liquid AI", ok: bool = True) -> dict:
    fact = check_fact(Fact("f1", "The DSpark draft checkpoints are available as "
                                 "Safetensors and in GGUF format.", "event", [2],
                           attribution=attribution), PUB_SPANS)
    fact.checks["attribution"] = {"ok": ok, "detail": "ok" if ok else "not named"}
    assert fact.ok, fact.checks
    return {"f1": fact}


def _pub_defects(text: str, facts: dict) -> set:
    return {(x.check, x.blocking) for x in check_sentence(s(text, ["f1"]), facts,
                                                          PUB_SPANS, window=0)}


def test_crediting_the_publisher_the_byline_names_is_advisory():
    """A post whose text never names its publisher (only the byline, span 0,
    does) gave the true "Liquid AI says ..." a blocking name from elsewhere,
    because the fact's text left the name out."""
    said = "Liquid AI says the DSpark draft checkpoints are available in GGUF format."
    d = _pub_defects(said, _pub_fact())
    assert ("name_from_elsewhere", False) in d and not [x for x in d if x[1]], d
    d = _pub_defects("According to Liquid AI, the DSpark draft checkpoints are "
                     "available in GGUF format.", _pub_fact())
    assert not [x for x in d if x[1]], d


def test_the_publisher_licenses_only_a_credit_it_was_checked_to_give():
    # Not in the crediting position: the name became the subject.
    d = _pub_defects("In Liquid AI, the DSpark draft checkpoints are available in GGUF "
                     "format.", _pub_fact())
    assert ("name_from_elsewhere", True) in d, d
    # An attribution check_fact could not find is the extractor's guess.
    d = _pub_defects("Liquid AI says the DSpark draft checkpoints are available in GGUF "
                     "format.", _pub_fact(ok=False))
    assert ("name_from_elsewhere", True) in d, d
    # Not the publisher: a name the article's text gives is checked against
    # that text, however the fact is credited.
    d = _pub_defects("Google says the DSpark draft checkpoints are available in GGUF "
                     "format.", _pub_fact("Google"))
    assert ("name_from_elsewhere", True) in d, d


def test_a_name_absent_from_the_source_is_blocking():
    d = found(s("Microsoft's macOS 26.2 speeds up local inference by 30%.", ["f1", "f2"]))
    assert ("name_unsourced", True) in d


def test_a_weak_sentence_initial_name_absent_from_the_source_is_advisory():
    d = found(s("Critics say macOS 26.2 speeds up local inference by 30%.", ["f1", "f2"]))
    assert not [x for x in d if x[1]], d


def test_status_against_the_facts():
    d = found(s("Gemini Robotics ER 2 is now available, at almost 90% accuracy.", ["f4"]))
    assert not [x for x in d if x[0] == "status_vs_fact"]   # f4 has no status
    spans = {**SPANS, 10: Span(10, "Nvidia announced its new chips on Monday.")}
    facts = dict(FACTS)
    facts["r1"] = check_fact(Fact("r1", "Nvidia announced its new chips on Monday.",
                                  "event", [10], status="announced"), spans)
    d = {(x.check, x.blocking) for x in check_sentence(
        s("Nvidia's new chips are now available.", ["r1"]), facts, spans, window=0)}
    assert ("status_vs_fact", True) in d


def test_a_fact_status_the_cited_source_does_not_say_never_blocks():
    """Baseline 2: every session of the darts championship "live until
    January 3" was filed as announced by the extractor, and the source says
    nothing of the kind. The fact's status alone deleted a true sentence."""
    spans = {**SPANS, 10: Span(10, "Every session is live until January 3 on Sky Sports.")}
    facts = dict(FACTS)
    facts["d1"] = check_fact(Fact("d1", "Every session is live until January 3 on Sky Sports.",
                                  "event", [10], status="announced"), spans)
    d = {(x.check, x.blocking) for x in check_sentence(
        s("Every session is live until January 3 on Sky Sports.", ["d1"]), facts, spans, window=0)}
    assert not [x for x in d if x[0].startswith("status")], d


def test_a_status_cue_in_a_neighbouring_span_is_not_the_claims():
    """Baseline 2: "prosecutors will go on to charge" in the NEXT span made
    "Trump delivered the longest State of the Union" a claim of shipping
    against an announcement."""
    spans = {1: Span(1, "In December, prosecutors will go on to charge an agent."),
             2: Span(2, "Trump delivers the longest-ever State of the Union address."),
             3: Span(3, "On 28 February, strikes begin.")}
    facts = {"t1": check_fact(Fact("t1", "Trump delivers the longest-ever State of the Union address.",
                                   "event", [2]), spans)}
    d = {(x.check, x.blocking) for x in check_sentence(
        s("Trump delivered the longest-ever State of the Union address.", ["t1"]), facts, spans,
        window=1)}
    assert not [x for x in d if x[0].startswith("status")], d
    # The cited span itself still counts: a future source against a claim of release.
    spans[2] = Span(2, "The State of the Union app will launch next month.")
    facts = {"t1": check_fact(Fact("t1", "The State of the Union app will launch next month.",
                                   "event", [2]), spans)}
    d = {(x.check, x.blocking) for x in check_sentence(
        s("The State of the Union app launched.", ["t1"]), facts, spans, window=1)}
    assert ("status_conflict", True) in d


def test_names_written_with_other_typography_are_found():
    """Baseline 2 deleted verbatim sentences as naming what the source never
    does: a non-breaking hyphen, a quoted nickname, an acronym's long form,
    and a name the span splitter broke across two spans."""
    spans = {1: Span(1, "The GPT\u20115.6 model family is now in Kiro."),
             2: Span(2, "Creators including Matti Haapoja and Sam \u201cKold\u201d"),
             3: Span(3, "Kolder have posted videos."),
             4: Span(4, "In the United Soccer League (USL) Championship, the Roots drew 8,000 fans."),
             5: Span(5, "GPT \u2011 5.6 delivers more useful work from every token.")}
    facts = {f"n{i}": check_fact(Fact(f"n{i}", spans[i].text, "event", [i]), spans) for i in spans}
    cases = [("The GPT-5.6 model family is now in Kiro.", ["n1"]),
             ("Creators including Matti Haapoja and Sam Kolder posted videos.", ["n2", "n3"]),
             ("In the USL Championship, the Roots drew 8,000 fans.", ["n4"]),
             ("GPT-5.6 delivers more useful work from every token.", ["n5"])]
    for text, fids in cases:
        d = {(x.check, x.blocking) for x in check_sentence(s(text, fids), facts, spans, window=0)}
        assert not [x for x in d if x[0] in ("name_unsourced", "near_miss_name")], (text, d)
    d = {(x.check, x.blocking) for x in check_sentence(
        s("In the UFL Championship, the Roots drew 8,000 fans.", ["n4"]), facts, spans, window=0)}
    assert ("name_unsourced", True) in d


def test_year_absent_from_the_source_is_blocking():
    d = found(s("Apple released macOS 26.2 in 2023.", ["f1"]))
    assert ("year_unsourced", True) in d


# ------------------------------------------------------------------ bridges

def test_transition_that_names_another_company_is_blocking():
    """run46: the worked example "Then, to the breach at Microsoft." in a
    story that had nothing to do with Microsoft."""
    d = found(s("Then, to the breach at Microsoft.", type_="transition"))
    assert ("name_not_in_story", True) in d


def test_transition_naming_the_story_subject_passes():
    assert not blocking(s("Now, to Gemini Robotics ER 2.", type_="transition"))
    assert not blocking(s("Staying with Apple for a moment.", type_="transition"))


@pytest.mark.parametrize("text, check", [
    ("Apple also saw 40% growth.", "figure_in_transition"),
    ('Park called it "the fastest path."', "quote_in_transition"),
])
def test_transition_carries_no_figures_or_quotes(text, check):
    assert (check, True) in found(s(text, type_="transition"))


def test_context_sentence_rules():
    assert not blocking(s("Local inference has been a priority for Apple.", type_="context"))
    assert ("figure_in_context", True) in found(s("Apple has 2 billion devices.",
                                                  type_="context"))
    assert ("name_not_in_story", True) in found(s("OpenAI has pushed the same idea.",
                                                  type_="context"))


def test_prose_problems_are_included():
    assert ("first_person_plural", True) in found(
        s("We think macOS 26.2 speeds up local inference by 30%.", ["f1", "f2"]))
    assert ("punctuation_only", True) in found(s(".", ["f1"]))
    assert ("worked_example", True) in found(
        s("Then, to the breach at Microsoft.", type_="transition"),
        examples=["Then, to the breach at Microsoft."])


def test_prompt_echo_of_a_word_the_source_uses_is_not_flagged():
    assert ("prompt_echo", True) not in found(
        s("On the B200, torch.compile lifts throughput by 18%.", ["f5"]))


def test_bad_type_and_deleted():
    assert ("bad_type", True) in found(s("Apple shipped it.", ["f1"], type_="opinion"))
    sent = s("Goodbye.", ["f1"])
    sent.deleted = True
    assert check_sentence(sent, FACTS, SPANS) == []


def test_quoted_in():
    assert quoted_in('He said "one" and “two” and ‘three’.') == ["one", "two", "three"]
    assert quoted_in("It’s Apple’s chip.") == []


@pytest.mark.parametrize("cited_text, neighbour, status_, claim", [
    # v1's "arriving in December" with the release stated next door.
    ("The release adds a redesigned Control Center.", "Apple shipped macOS 26.2 last December.",
     "shipped", "macOS 26.2 is arriving in December with a redesigned Control Center."),
    ("The device has a 7.8-inch inner display.",
     "Apple is reportedly working on a foldable iPhone, according to Bloomberg.",
     "rumored", "Apple launched a foldable iPhone with a 7.8-inch inner display."),
    ("Apple's M5 chip has a 10-core CPU.", "It will ship to customers next month.",
     "announced", "The M5 chip is now available with a 10-core CPU."),
    ("Labs face fines of $10 million per violation.", "The bill would require labs to report incidents.",
     "proposed", "AI labs can now be fined $10 million per violation."),
])
def test_a_status_stated_next_door_still_counts_when_the_cited_span_is_silent(
        cited_text, neighbour, status_, claim):
    spans = {1: Span(1, neighbour), 2: Span(2, cited_text)}
    facts = {"x": check_fact(Fact("x", cited_text, "event", [2], status=status_), spans)}
    d = {(x.check, x.blocking) for x in check_sentence(s(claim, ["x"]), facts, spans, window=1)}
    assert {c for c, b in d if b} & {"status_vs_fact", "status_conflict"}, d


def test_a_future_claim_against_a_first_person_release_is_caught():
    """Baseline 3: the fix that judged cues on the cited span alone lost
    this status flip, because "Today, we release" read as no status."""
    spans = {1: Span(1, "Today, we release QAD Q4_0 GGUFs.")}
    facts = {"q": check_fact(Fact("q", "QAD Q4_0 GGUFs have been released.", "event", [1],
                                  status="available"), spans)}
    claim = "Quantization-aware checkpoints for the LFM2.5 family will be available later this year."
    d = {(x.check, x.blocking) for x in check_sentence(s(claim, ["q"]), facts, spans, window=0)}
    assert {c for c, b in d if b} & {"status_vs_fact", "status_conflict"}, d
    ok = "Quantization-aware checkpoints for the LFM2.5 family are now available."
    d = {(x.check, x.blocking) for x in check_sentence(s(ok, ["q"]), facts, spans, window=0)}
    assert not [c for c, b in d if b and c.startswith("status")], d


def test_a_heading_joined_to_the_next_paragraph_names_nothing():
    spans = {1: Span(1, "What is new in OpenAI's GPT-5"),
             2: Span(2, "Pro subscribers get unlimited access starting today.")}
    facts = {"h": check_fact(Fact("h", spans[2].text, "event", [2]), spans)}
    d = {(x.check, x.blocking) for x in check_sentence(
        s("GPT-5 Pro subscribers get unlimited access starting today.", ["h"]), facts, spans, window=0)}
    assert {c for c, b in d if b} & {"name_unsourced", "near_miss_name", "name_from_elsewhere"}, d



# ------------------------------------------- the same name, written another way

def _one(span_text, claim, *, more=(), names=(), fact_text=None):
    spans = {1: Span(1, span_text), **{i + 4: Span(i + 4, t) for i, t in enumerate(more)}}
    facts = {"x": check_fact(Fact("x", fact_text or span_text, "event", [1],
                                  names=list(names)), spans)}
    return {(d.check, d.blocking) for d in check_sentence(s(claim, ["x"]), facts, spans)}


def _name_blocks(d):
    return {c for c, b in d if b and c in {"name_from_elsewhere", "name_unsourced",
                                           "near_miss_name", "failed_fact"}}


@pytest.mark.parametrize("cited, more, claim, names", [
    # Baseline 3: an acronym the source defines in another span.
    ("To protect workers, the AFA asked the court to deny approval of the sale.",
     ["In a court filing, the Association of Flight Attendants (AFA) argued otherwise."],
     "The Association of Flight Attendants asked the court to deny approval of the sale.", ()),
])
def test_a_name_the_cited_span_writes_another_way_is_not_borrowed(cited, more, claim, names):
    d = _one(cited, claim, more=more, names=names)
    assert not _name_blocks(d), d
    assert ("name_written_otherwise", False) in d, d


@pytest.mark.parametrize("cited, more, claim, names", [
    # Review of the first attempt, every one blocked at HEAD and passed by it.
    ("Google's AI now summarizes notifications on Pixel phones.",
     ["Apple Intelligence offered notification summaries last year."],
     "Apple Intelligence now summarizes notifications on Pixel phones.", ()),
    ("The H100 ships with 80 GB of memory, Nvidia said.", [],
     "The H100 ships with 80 GB of memory, Google Brain said.", ()),
    ("According to Fox Television, the team was disbanded in May.", [],
     "According to the FT, the team was disbanded in May.", ()),
    ("Newsom suffered a setback when the state Supreme Court did not ratify his commutations.",
     ["A similar fight played out in Texas last year."],
     "The Texas Supreme Court did not ratify Newsom's commutations.", ()),
    ("Newsom suffered a setback when the state Supreme Court did not ratify his commutations.",
     ["The families told us they were relieved."],
     "The US Supreme Court did not ratify Newsom's commutations.", ()),
    ("The ruling came after the Texas state Supreme Court refused to ratify the commutations.",
     ["Governor Newsom made the case in California."],
     "The California Supreme Court refused to ratify the commutations.",
     ("California Supreme Court",)),
    ("Lt. Gov. Eleni Kounalakis signed the order.", [],
     "Governor Eleni Kounalakis signed the order.", ()),
    ("Gov. Gavin Newsom signed the order.", [],
     "Mayor Gavin Newsom signed the order.", ()),
    ("The iPhone 6s sold out in a day.", ["Apple also sells the iPhone 6."],
     "The iPhone 6 sold out in a day.", ()),
    ("We tested two models on the benchmark.", ["Codex and Model were both run."],
     "We tested Model on the benchmark.", ()),
    # The near miss v1 shipped, which no rule here may excuse.
    ("Gemini Robotics ER 2 identifies key moments with almost 90 percent accuracy.",
     ["Gemini Robotics 2 is the family name for three models."],
     "Gemini Robotics 2 identifies key moments with almost 90 percent accuracy.", ()),
    # Second review: an acronym defined for another entity, even by the cited span.
    ("The Air Force Association (AFA) asked the court to deny approval of the sale.",
     ["In a court filing, the Association of Flight Attendants (AFA) argued otherwise."],
     "The Association of Flight Attendants asked the court to deny approval of the sale.", ()),
    ("Google's AI now summarizes notifications on Pixel phones.",
     ["Apple Intelligence (AI) offered notification summaries last year."],
     "Apple Intelligence now summarizes notifications on Pixel phones.", ()),
    # Second review: a common-noun plural names no organisation.
    ("Several NFL GMs were fired this week after the playoffs.", [],
     "GM fired several executives this week after the playoffs.", ()),
    # Second review: the title rule could give the title to anyone who shared a
    # surname with a governor, so titles are not read as another spelling.
    ("Mayor Eric Adams endorsed the congestion plan on Monday.",
     ["The governor praised Adams for the move."],
     "Governor Adams endorsed the congestion plan on Monday.", ()),
    ("Mayor Byron Brown signed the order on Monday.", ["Gov. Kate Brown of Oregon praised it."],
     "Governor Brown signed the order on Monday.", ()),
    # Decided, not missed: without the state rule these true sentences stay
    # deleted (baseline 3's "California Supreme Court" over "the state Supreme
    # Court", baseline 1's "Governor Newsom"). The extractor carrying the full
    # name is not evidence; the source is.
    ("Newsom suffered a setback when the state Supreme Court did not ratify his commutations.",
     ["The families of several California murder victims attended."],
     "The California Supreme Court did not ratify the commutations.",
     ("California Supreme Court",)),
    ("Newsom suffered a setback when the state Supreme Court did not ratify his commutations.",
     ["The case began in West Virginia last year."],
     "The Virginia Supreme Court did not ratify the commutations.", ("Virginia Supreme Court",)),
    # Decided too: an acronym's plural is not read as the acronym, because the
    # true case ("QAD Q4_0 GGUFs") and the false one ("NFL GMs") look alike.
    ("Today, we release QAD Q4_0 GGUFs.", ["Download the GGUF from the hub."],
     "QAD Q4_0 GGUF checkpoints have been released.", ()),
    ("Several NFL GMs were fired this week after the playoffs.",
     ["GM is the league's official vehicle sponsor."],
     "GM fired several executives this week after the playoffs.", ()),
    # Third review: a long form without its capitals, an acronym inside another
    # name, and an acronym whose initials another phrase in the source shares.
    ("Australia passed its own online safety act in 2021.",
     ["Britain's Online Safety Act (OSA) took effect this week."],
     "Australia passed the OSA in 2021.", ()),
    ("The ARC Prize Foundation released ARC-AGI-3 on Tuesday.",
     ["The Alignment Research Center (ARC) evaluated GPT-4 before launch."],
     "The Alignment Research Center released ARC-AGI-3 on Tuesday.", ()),
    ("WGA East members voted against the contract.",
     ["The Writers Guild of America (WGA) ratified the deal."],
     "Writers Guild of America members voted against the contract.", ()),
    ("The Air Force Association's lawyers said the AFA asked the court to delay the sale.",
     ["In a court filing, the Association of Flight Attendants (AFA) argued otherwise."],
     "The Association of Flight Attendants asked the court to delay the sale.", ()),
    ("The AFA asked the court to delay the sale.",
     ["The Association of Flight Attendants (AFA) backed the sale.",
      "The AFA (Air Force Association) opposed it."],
     "The Association of Flight Attendants asked the court to delay the sale.", ()),
])
def test_a_borrowed_or_wrong_name_still_blocks(cited, more, claim, names):
    d = _one(cited, claim, more=more, names=names)
    assert _name_blocks(d) or {c for c, b in d if b} & {"figure_binding"}, d


def test_figure_binding_still_catches_a_brand_that_starts_with_a_place():
    """Review of the first attempt: run6's wrong family member, by place word."""
    spans = {1: Span(1, "China Telecom said its profit rose 12 percent."),
             4: Span(4, "China Mobile and China Telecom both reported results on Thursday.")}
    fact = check_fact(Fact("x", "China Mobile's profit rose 12 percent.", "figure", [1],
                           names=["China Mobile"]), spans)
    assert not fact.ok, fact.checks


def test_a_borrowed_name_says_which_fact_gives_it():
    """The repair sees facts, never spans: the problem must name the fact to
    cite, or the repair cannot do anything but delete."""
    d = [x for x in check_sentence(
        s("Ada Park said the update speeds up local inference by 30% on M5 Macs.", ["f2"]),
        FACTS, SPANS, window=0) if x.check == "name_from_elsewhere"]
    assert d and d[0].blocking, d
    assert "f3 names it: cite it, or leave the name out" in d[0].detail, d[0].detail
    d = [x for x in check_sentence(
        s("Nvidia said the update speeds up local inference by 30% on M5 Macs.", ["f2"]),
        FACTS, SPANS, window=0) if x.check == "name_from_elsewhere"]
    assert d and "f7 names it" in d[0].detail, d
    # Review: never point the repair at a fact it may not cite (an update
    # variant is offered only the new facts).
    d = [x for x in check_sentence(
        s("Ada Park said the update speeds up local inference by 30% on M5 Macs.", ["f2"]),
        FACTS, SPANS, window=0, offered=["f1", "f2"]) if x.check == "name_from_elsewhere"]
    assert d and "f3" not in d[0].detail and "leave it out" in d[0].detail, d[0].detail



# ------------------------------------------------------ invented specifics
# Baseline 5 shipped thirteen appended tails ("..., the company said in a
# statement on Monday.", "..., according to three people familiar with the
# matter.") that FactCG failed and Granite called grounded. These checks veto
# without a model, so the false-positive cases below matter as much as the
# catches.

def _frame(text, source, published="", type_="fact"):
    spans = {i: Span(i, t) for i, t in enumerate(source, 1)}
    fact = check_fact(Fact("f1", source[0], "event", [1]), spans)
    return {(d.check, d.blocking) for d in check_sentence(
        s(text, ["f1"] if type_ == "fact" else [], type_), {"f1": fact}, spans,
        published=published)}


_PLAIN = ["Mistral released an agentic search model for enterprise documents.",
          "Financial statements and contracts are among the documents it reads."]


@pytest.mark.parametrize("claim", [
    "Mistral released the model on Monday.",
    "Mistral released the model last Friday.",
    "On Tuesday, Mistral released the model.",
    "Mistral released the model Thursday evening.",
    "Mistral released the model by Sunday.",
])
def test_an_invented_weekday_blocks(claim):
    assert ("date_unsourced", True) in _frame(claim, _PLAIN)


@pytest.mark.parametrize("claim", [
    "Analysts call it a Monday-morning problem for Mistral.",
    "Mistral released the model in time for Cyber Monday.",
    "Mistral told the Mail on Sunday it released the model.",
    "Mistral released a model trained on Saturday Night Live transcripts.",
    "Mistral released a model that, one tester said, 'keeps thinking it is Monday'.",
    "Mistral released a model whose Monday's launch event drew crowds.",
])
def test_a_weekday_that_is_no_date_passes(claim):
    assert ("date_unsourced", True) not in _frame(claim, _PLAIN)


@pytest.mark.parametrize("claim", [
    "On Monday Apple released the model.",
    "Late Friday Mistral released the model.",
    "Mistral said Monday it released the model.",
])
def test_an_invented_weekday_before_a_name_or_after_said_blocks(claim):
    assert ("date_unsourced", True) in _frame(claim, _PLAIN)


@pytest.mark.parametrize("evidence, claim", [
    ("On Tuesday Mistral announced the model.", "On Tuesday, Mistral announced the model."),
    ("Late Friday Mistral said the outage was over.", "Mistral said late Friday that it "
                                                       "was over."),
    ("The patch shipped Thursday ET, the company said.", "The patch shipped on Thursday."),
    ("Mistral will hold its event Tue., at 10 a.m. Pacific.", "Mistral will hold the event "
                                                               "on Tuesday."),
])
def test_a_dated_weekday_before_a_capitalised_word_licenses_its_day(evidence, claim):
    """Masking 'a weekday before any capitalised word' as a name hid these
    real dates in the source, and blocked the true sentence."""
    assert ("date_unsourced", True) not in _frame(claim, _PLAIN + [evidence])


def test_a_weekday_the_source_gives_passes():
    source = _PLAIN + ["The company announced it on Wednesday afternoon."]
    assert ("date_unsourced", True) not in _frame("Mistral released it on Wednesday.", source)
    assert ("date_unsourced", True) in _frame("Mistral released it on Thursday.", source)


def test_a_weekday_inside_a_name_licenses_nothing():
    """Variety's article says 'Saturday Night Live UK'; a space article says
    'the Sun'. Neither gives a day."""
    source = _PLAIN + ["His team helped launch Saturday Night Live UK.",
                       "The probe measured the Sun and sat in orbit; Black Friday sales rose."]
    assert ("date_unsourced", True) in _frame("Mistral released it on Saturday.", source)
    assert ("date_unsourced", True) in _frame("Mistral released it on Sunday.", source)
    assert ("date_unsourced", True) in _frame("Mistral released it on Friday.", source)


def test_a_weekday_derived_from_a_full_date_passes():
    source = _PLAIN + ["The model shipped on 16 December 2026."]   # a Wednesday
    assert ("date_unsourced", True) not in _frame("Mistral shipped it on Wednesday.", source)
    assert ("date_unsourced", True) in _frame("Mistral shipped it on Thursday.", source)
    source = _PLAIN + ["The model shipped on Dec. 16, 2026."]
    assert ("date_unsourced", True) not in _frame("Mistral shipped it on Wednesday.", source)
    # A date with no year gives no weekday.
    source = _PLAIN + ["The model shipped on December 16."]
    assert ("date_unsourced", True) in _frame("Mistral shipped it on Wednesday.", source)


def test_the_publication_date_gives_its_weekday():
    assert ("date_unsourced", True) not in _frame("Mistral released it on Wednesday.", _PLAIN,
                                                  published="2026-12-16T09:00:00Z")
    assert ("date_unsourced", True) in _frame("Mistral released it on Monday.", _PLAIN,
                                              published="2026-12-16")


def test_an_invented_weekday_blocks_in_a_context_sentence_too():
    assert ("date_unsourced", True) in _frame("That changed on Monday.", _PLAIN,
                                              type_="context")


@pytest.mark.parametrize("claim", [
    "Mistral released the model, according to three people familiar with the matter.",
    "Mistral released the model, according to a person familiar with the matter.",
    "A source close to the company said Mistral released the model.",
    "Mistral released the model, said two officials who spoke on condition of anonymity.",
    "Mistral released the model, according to employees with direct knowledge of the plan.",
    "Mistral released the model, according to unnamed sources.",
    "Mistral released the model, an executive who asked not to be named said.",
])
def test_invented_anonymous_sourcing_blocks(claim):
    assert ("anonymous_sourcing_unsourced", True) in _frame(claim, _PLAIN)


@pytest.mark.parametrize("claim", [
    "Employees familiar with Excel can now build agents with Mistral's model.",
    "Employees who spoke out against the contract were fired, Mistral said.",
    "People who asked Mistral's model about the election were redirected.",
    "Employees who declined to relocate lost their jobs, Mistral said.",
    "Mistral released a model that halts when a human is too close to the robot.",
    "Mistral listed the model only as an unnamed internal model.",
])
def test_ordinary_prose_is_not_anonymous_sourcing(claim):
    source = _PLAIN + ["Mistral listed it only as an unnamed internal model, "
                       "familiar file-system operations aside."]
    assert ("anonymous_sourcing_unsourced", True) not in _frame(claim, source)


@pytest.mark.parametrize("evidence, claim", [
    ("The county ordered about 2,000 people near the fire to evacuate.",
     "About 2,000 people close to the fire were told to evacuate."),
    ("Workers experienced with AI tools saved two hours a week, the study found.",
     "Employees familiar with AI tools saved two hours per week, the study found."),
])
def test_familiar_with_outside_an_attribution_is_not_sourcing(evidence, claim):
    assert ("anonymous_sourcing_unsourced", True) not in _frame(claim, [evidence])


@pytest.mark.parametrize("evidence, claim", [
    ("Meta is in talks to buy the startup, Bloomberg reported, citing unnamed people.",
     "Meta is in talks to buy the startup, according to unnamed sources."),
    ("Meta is in talks to buy the startup, according to a source.",
     "Meta is in talks to buy the startup, according to an anonymous source."),
    ("Meta is in talks to buy the startup, according to people involved in the discussions.",
     "Meta is in talks to buy the startup, according to people familiar with the talks."),
])
def test_wire_phrasings_license_anonymous_sourcing(evidence, claim):
    assert ("anonymous_sourcing_unsourced", True) not in _frame(claim, [evidence])


def test_single_words_do_not_license_anonymous_sourcing():
    source = _PLAIN + ["OpenAI listed it as an unnamed internal model.",
                       "It handles familiar file-system operations."]
    assert ("anonymous_sourcing_unsourced", True) in _frame(
        "Mistral released it, according to people familiar with the matter.", source)


@pytest.mark.parametrize("evidence", [
    "The plan was described by two people with knowledge of the talks.",
    "Sources said the launch was rushed.",
    "Officials, who spoke on condition of anonymity, confirmed it.",
])
def test_anonymous_sourcing_the_source_uses_passes(evidence):
    """In the cited span or its neighbour: a fact sentence's sourcing is
    licensed by its citation, not by the whole article (baseline 6)."""
    assert ("anonymous_sourcing_unsourced", True) not in _frame(
        "Mistral released it, according to sources familiar with the plan.",
        [_PLAIN[0], evidence] + _PLAIN[1:])
    assert ("anonymous_sourcing_unsourced", True) in _frame(
        "Mistral released it, according to sources familiar with the plan.",
        _PLAIN + ["Unrelated.", "Still unrelated.", evidence])
    # A sentence that cites nothing is still licensed by the whole article.
    assert ("anonymous_sourcing_unsourced", True) not in _frame(
        "That was rushed, according to sources familiar with the plan.",
        _PLAIN + ["Unrelated.", "Still unrelated.", evidence], type_="context")


def test_an_invented_statement_blocks():
    """'Financial statements' is a document, not something said (agentic-search)."""
    assert ("statement_unsourced", True) in _frame(
        "Mistral released the model, the company said in a statement.", _PLAIN)


@pytest.mark.parametrize("evidence", [
    "A spokesperson said in a statement to The Verge that it shipped.",
    "Mistral issued a statement on the release.",
])
def test_a_statement_the_source_reports_passes(evidence):
    assert ("statement_unsourced", True) not in _frame(
        "Mistral released the model, the company said in a statement.", _PLAIN + [evidence])


@pytest.mark.parametrize("evidence, claim", [
    ("Nvidia said in a press release that revenue rose 60%.",
     "Nvidia said in a statement that revenue rose 60%."),
    ("In an emailed comment, Meta said it disagreed with the ruling.",
     "In a statement, Meta said it disagreed with the ruling."),
    ("A Meta spokesperson told The Verge it disagreed with the ruling.",
     "In a statement, Meta said it disagreed with the ruling."),
    ("In opening arguments, the FTC argued Meta bought Instagram to kill it.",
     "In its opening statement, the FTC argued Meta bought Instagram to kill it."),
])
def test_another_channel_licenses_a_statement(evidence, claim):
    assert ("statement_unsourced", True) not in _frame(claim, [evidence])


@pytest.mark.parametrize("evidence", [
    "It is a big improvement over the 1.6 release.",
    "Most of the user comments it generated were in Russian.",
    "The team wrote launch emails and a diligence memo.",
])
def test_a_channel_word_that_is_no_channel_licenses_nothing(evidence):
    assert ("statement_unsourced", True) in _frame(
        "Mistral released the model, the company said in a statement.", _PLAIN + [evidence])


def test_a_document_called_a_statement_is_not_a_channel():
    assert ("statement_unsourced", True) not in _frame(
        "The model reads contracts and the figures in its financial statements.", _PLAIN)


# ---------------------------------------------------------------- speakers
# Baseline 5's misattributed paraphrase: Ajit Varma's remark credited to
# Steve Truong, who speaks in the next span, with no quote marks to bind.

_TALK = {i: Span(i, t) for i, t in enumerate([
    "Mozilla is adding an AI window to Firefox.",
    "Ajit Varma leads the Firefox product team.",
    "“We are looking at making sure there is a possibility for digital sovereignty, "
    "so users can choose local AIs,” Varma said.",
    "Steve Truong said the models all run under zero-data-retention contracts.",
    "He added that Mozilla never sells user data.",
], 1)}


def _talk_facts():
    raw = [
        Fact("fq", "Ajit Varma said Mozilla is looking at making sure there is a possibility "
             "for digital sovereignty, so users can choose local AIs.", "quote", [3],
             quote="We are looking at making sure there is a possibility for digital "
                   "sovereignty, so users can choose local AIs",
             speaker="Ajit Varma", attribution="Ajit Varma", names=["Ajit Varma", "Mozilla"]),
        Fact("fz", "The models all run under zero-data-retention contracts.", "claim", [4],
             speaker="Steve Truong", attribution="Steve Truong", names=["Steve Truong"]),
        Fact("fn", "Mozilla is adding an AI window to Firefox.", "event", [1],
             names=["Mozilla", "Firefox"]),
    ]
    return {f.id: check_fact(f, _TALK) for f in raw}


def _talk(text, fact_ids):
    facts = _talk_facts()
    return {(d.check, d.blocking) for d in check_sentence(s(text, fact_ids), facts, _TALK)}


@pytest.mark.parametrize("claim", [
    "Steve Truong said Mozilla is looking at making sure there is a possibility for digital "
    "sovereignty.",
    "Truong said Mozilla wants a possibility for digital sovereignty so users can choose "
    "local AIs.",
    "According to Steve Truong, Mozilla is looking at a possibility for digital sovereignty.",
    "Steve Truong, who works on Firefox, argued that users should choose local AIs for "
    "digital sovereignty.",
])
def test_a_paraphrase_credited_to_the_wrong_speaker_blocks(claim):
    assert ("speaker_swap", True) in _talk(claim, ["fq"])


@pytest.mark.parametrize("claim, fact_ids", [
    ("Ajit Varma said Mozilla is looking at a possibility for digital sovereignty.", ["fq"]),
    ("Varma said users should be able to choose local AIs.", ["fq"]),
    # The neighbour's claim cited one span off is drift, not a swap: advisory.
    ("Steve Truong said the models all run under zero-data-retention contracts.", ["fq"]),
    # The cited facts credit no one: nothing to swap.
    ("Steve Truong said Mozilla is adding an AI window to Firefox.", ["fn"]),
    # An actor, not a speaker.
    ("Steve Truong gave Mozilla a possibility for digital sovereignty.", ["fq"]),
    # "Mozilla said Truong ...": Truong is the news, not the speaker.
    ("Mozilla said Steve Truong wants digital sovereignty for local AIs.", ["fq"]),
])
def test_a_speaker_the_cited_facts_allow_passes(claim, fact_ids):
    assert ("speaker_swap", True) not in _talk(claim, fact_ids)


# ------------------------------------------------------------ subject swap
# name_from_elsewhere is advisory when a cited fact carries the name, and
# "carries" ignored role: "OpenAI should not use romantic language" passed
# because the fact says "OpenAI's updated spec".

_SPEC = {i: Span(i, t) for i, t in enumerate([
    "Will Daney built the workflows.",
    "OpenAI updated its model spec for users under 18.",
    "Parents will get new controls.",
    "Under the spec, ChatGPT should not use romantic language or imply that it has feelings.",
    "Colleagues have received his ChatGPT workflows and customized them for local needs.",
    "The changes follow months of criticism.",
], 1)}


def _spec(text, fact_id):
    facts = {f.id: check_fact(f, _SPEC) for f in [
        Fact("f9", "Under OpenAI's updated spec, ChatGPT should not use romantic language "
             "or imply that it has feelings.", "claim", [4], names=["OpenAI", "ChatGPT"]),
        Fact("f6", "Colleagues have received Will Daney's ChatGPT workflows and customized "
             "them for local needs.", "event", [5], names=["Will Daney", "ChatGPT"]),
    ]}
    return {(d.check, d.blocking) for d in check_sentence(s(text, [fact_id]), facts, _SPEC)}


def test_a_name_put_in_another_names_role_is_flagged_not_blocked():
    """Advisory: the same relation is true as often as not (next test)."""
    d = _spec("Under that spec, OpenAI should not use romantic language.", "f9")
    assert ("subject_swap", False) in d, d
    assert ("subject_swap", True) not in d, d
    assert ("name_from_elsewhere", False) in d, d


@pytest.mark.parametrize("source, fact, claim", [
    (["Meta reported strong quarterly earnings.", "Advertising revenue rose 22%.",
      "Analysts expect growth to continue.",
      "Separately, Threads will start showing ads to all users in the US next month."],
     "Meta's Threads will begin showing ads to all US users next month.",
     "Meta will start showing ads to all Threads users in the US next month."),
    (["Alphabet reported quarterly revenue of $96 billion.", "Cloud revenue grew 34%.",
      "Search advertising also rose.",
      "Google will spend $75 billion on capital expenditures this year, mostly on servers."],
     "Alphabet expects $75 billion in capital expenditures this year.",
     "Alphabet will spend $75 billion on capital expenditures this year."),
])
def test_a_maker_for_its_product_never_blocks(source, fact, claim):
    spans = {i: Span(i, t) for i, t in enumerate(source, 1)}
    facts = {"f1": check_fact(Fact("f1", fact, "event", [4]), spans)}
    assert ("subject_swap", True) not in {
        (d.check, d.blocking) for d in check_sentence(s(claim, ["f1"]), facts, spans)}


@pytest.mark.parametrize("claim, fact_id", [
    ("Under that spec, ChatGPT should not use romantic language.", "f9"),
    ("OpenAI's spec says ChatGPT should not use romantic language.", "f9"),
    # A possessor is not a subject: "his ChatGPT workflows" names no owner.
    ("Colleagues have received Daney's workflows and customized them for local needs.", "f6"),
])
def test_a_name_in_its_own_role_passes(claim, fact_id):
    assert ("subject_swap", True) not in _spec(claim, fact_id)


_VERGE = {i: Span(i, t) for i, t in enumerate([
    "This article was published by The Verge.",
    "LinkedIn added a button that flags AI slop.",
    "Chief product officer Hari Srinivasan said over a million people have clicked it.",
    "Those views fell 40 percent in a few weeks.",
    "It sounds as if the platform's changes may be making a difference.",
])}


def _verge(text, span_text=None):
    spans = dict(_VERGE)
    if span_text:
        spans[4] = Span(4, span_text)
    fact = check_fact(Fact("f11", "It sounds as if LinkedIn's changes may be making a "
                           "difference.", "claim", [4], names=["LinkedIn"],
                           attribution="The Verge"), spans)
    return {(d.check, d.blocking) for d in check_sentence(s(text, ["f11"]), {"f11": fact},
                                                          spans)}


def test_the_publishers_own_voice_credited_to_someone_else_blocks():
    """Baseline 5: 'The Verge says' became 'LinkedIn says' over the
    reporter's own hedge, and FactCG scored it 0.51."""
    assert ("speaker_swap", True) in _verge(
        "LinkedIn says it sounds as if the changes may be making a difference.")
    assert ("speaker_swap", True) in _verge(
        "Srinivasan says the changes may be making a difference.")
    assert ("speaker_swap", True) not in _verge(
        "The Verge says it sounds as if the changes may be making a difference.")
    assert ("speaker_swap", True) not in _verge(
        "It sounds as if LinkedIn's changes may be making a difference.")
    # The cited span shows the named person speaking, or speech by a
    # pronoun: the outlet attribution may be the extractor's misreading.
    assert ("speaker_swap", True) not in _verge(
        "Srinivasan says the changes may be making a difference.",
        "Srinivasan said the changes may be making a difference.")
    assert ("speaker_swap", True) not in _verge(
        "Srinivasan says the changes may be making a difference.",
        "The changes may be making a difference, he said.")
    # Any mention in the cited span, however the verb is dressed.
    for verb in ("has said", "also said", "previously said"):
        assert ("speaker_swap", True) not in _verge(
            "Srinivasan says the changes may be making a difference.",
            f"Hari Srinivasan {verb} the changes may be making a difference.")
    # The real span: speech by Srinivasan, then the reporter's own hedge.
    assert ("speaker_swap", True) in _verge(
        "LinkedIn says it sounds as if the changes may be making a difference.",
        "Srinivasan said at the time, and it sounds as if the platform's changes may be "
        "making a difference.")


def test_a_blog_author_may_say_the_publishers_words():
    spans = {i: Span(i, t) for i, t in enumerate([
        "This article was published by Google.",
        "Posted by Sundar Pichai, CEO of Google and Alphabet, who wrote this update.",
        "Today we are introducing Gemini 3, our most intelligent model yet.",
        "Gemini 3 is rolling out in the Gemini app starting today.",
    ])}
    facts = {"f1": check_fact(Fact("f1", "Gemini 3 is Google's most intelligent model yet.",
                                   "claim", [2], attribution="Google"), spans)}
    for claim in ("Sundar Pichai said Gemini 3 is Google's most intelligent model yet.",
                  "Google said Gemini 3 is its most intelligent model yet, Sundar Pichai wrote."):
        assert ("speaker_swap", True) not in {
            (d.check, d.blocking) for d in check_sentence(s(claim, ["f1"]), facts, spans)}


@pytest.mark.parametrize("later, credit", [
    ("He said GPT-6 would be free for students through June.", "OpenAI"),
    ("The OpenAI chief executive said GPT-6 would be free for students through June.",
     "OpenAI chief executive"),
])
def test_a_later_reference_to_the_speaker_is_no_swap(later, credit):
    """The fact credits the organisation or the title the source gives the
    named speaker; the span that says so is two spans away from his words,
    out of the content gate's sight."""
    spans = {i: Span(i, t) for i, t in enumerate([
        "OpenAI announced GPT-6 on its website.",
        "Sam Altman, OpenAI's chief executive, said the model was trained on far more "
        "compute than before.",
        "Sam Altman has led OpenAI since 2019 and returned after a brief ouster.",
        later,
    ], 1)}
    facts = {"f1": check_fact(Fact("f1", "GPT-6 will be free for students through June.",
                                   "claim", [4], attribution=credit), spans)}
    got = {(d.check, d.blocking) for d in check_sentence(
        s("Sam Altman said GPT-6 will be free for students through June.", ["f1"]), facts, spans)}
    assert ("speaker_swap", True) not in got, got
# ----------------------------- a hyphen compound inside a name (baseline 5)

_TAGLINE = ("The ads were exclusively targeted to male users with the tagline "
            "'Unleash Next-gen AI Magic', according to Meta's ad library.")


def test_a_word_dropped_from_a_tagline_is_a_near_miss_name():
    """Baseline 5 missed this in all three samples: the run split at
    "Next-gen", and "Unleash" and "Magic" were each found in the source."""
    d = _one(_TAGLINE, "The ads targeted male users with the tagline Unleash Next-gen Magic.")
    assert ("near_miss_name", True) in d, d
    assert not _name_blocks(_one(
        _TAGLINE, "The ads targeted male users with the tagline Unleash Next-gen AI Magic."))


@pytest.mark.parametrize("cited, claim", [
    # Review of the fix: a hyphenated title joined into the run would make one
    # name the source never writes, and delete a true sentence.
    ("Jane Doe, a vice president at Google, said the rollout was paused.",
     "Google Vice-president Jane Doe said the rollout was paused."),
    ("Anna Wintour, the editor in chief of Vogue, said the issue sold out.",
     "Vogue Editor-in-chief Anna Wintour said the issue sold out."),
    ("Antonio Guterres, the UN secretary general, said the talks had stalled.",
     "UN Secretary-general Antonio Guterres said the talks had stalled."),
    ("Antonio Guterres, the UN secretary general, said the talks had stalled.",
     "UN Secretary-General Antonio Guterres said the talks had stalled."),
    ("Meta's next-gen AI chips ship next year, the company said.",
     "Meta's next-gen AI chips ship next year."),
])
def test_a_hyphenated_title_does_not_join_two_names(cited, claim):
    d = _one(cited, claim)
    assert not _name_blocks(d), d


@pytest.mark.parametrize("cited, claim", [
    # Review of the fix: a lowercase compound joined into a name the source
    # writes with a possessive must still be found.
    ("The EU's Anti-Money Laundering Authority opened in Frankfurt in July.",
     "The EU Anti-money Laundering Authority opened in Frankfurt in July."),
    ("Doug Field, who led Apple's self-driving project and also worked on "
     "Apple Vision Pro, left.",
     "Doug Field, who led the Apple Self-driving Project, left."),
])
def test_a_joined_compound_name_written_with_a_possessive_is_found(cited, claim):
    d = _one(cited, claim)
    assert not _name_blocks(d), d


@pytest.mark.parametrize("cited, claim, check", [
    # Review of the fix: a capitalised compound ending in a title word is a
    # product, and splitting it as a title lost these catches.
    ("Moonshot AI said Kimi K2 scored 26.9% on Humanity's Last Exam.",
     "Moonshot AI said Kimi-Researcher scored 26.9% on Humanity's Last Exam.",
     "near_miss_name"),
    ("Google said its AI Co-Scientist proposed new drug targets.",
     "Google said its AI Co-Researcher proposed new drug targets.",
     "near_miss_name"),
    ("Moonshot AI said Kimi-Researcher scored 26.9% on Humanity's Last Exam.",
     "Moonshot AI said Gemini-Researcher scored 26.9% on Humanity's Last Exam.",
     "name_unsourced"),
])
def test_a_product_ending_in_a_title_word_is_still_a_name(cited, claim, check):
    assert (check, True) in _one(cited, claim)


# ------------------------------------------------- baseline 6 false vetoes
# Each case is a true line baseline 6 (or 5) deleted on a deterministic
# check, next to the wrong line the same check must still block.

def _src(texts, facts, claim, fact_ids):
    spans = {i: Span(i, t) for i, t in enumerate(texts)}
    checked = {f.id: check_fact(f, spans) for f in facts}
    return {(d.check, d.blocking) for d in check_sentence(s(claim, fact_ids), checked, spans)}


_WEALTH = ["This article was published by BBC News.",
           "UK growth flatlined in October.",
           "''Inflation is still simmering,\" said Susannah Streeter, chief investment "
           "strategist, Wealth Club.",
           "\"But a hike still looks more likely than not,\" she said.",
           "Shares in Barclays rose 2%."]


def test_a_person_of_their_organisation_is_named_in_the_source():
    """Baseline 6 deleted 'Susannah Streeter of Wealth Club said ...' as a
    name nowhere in the source: a run of capitals joined the person to the
    affiliation the source gives in an appositive."""
    fact = Fact("f1", "Susannah Streeter said a hike still looks more likely than not.",
                "claim", [3], speaker="Susannah Streeter")
    d = _src(_WEALTH, [fact], "Susannah Streeter of Wealth Club said a hike still looks "
             "more likely than not.", ["f1"])
    assert not {c for c, b in d if b}, d
    # Two names the source never puts together are still not a name it gives.
    d = _src(_WEALTH, [fact], "Susannah Streeter of Barclays said a hike still looks "
             "more likely than not.", ["f1"])
    assert ("name_unsourced", True) in d, d


def test_a_sentence_initial_participle_is_not_part_of_a_name():
    texts = ["This article was published by CalMatters.",
             "Assuming that Steinberg is approved on Dec. 28, he could be sworn in."]
    fact = Fact("f1", "Steinberg could be sworn in if approved on Dec. 28.", "claim", [1])
    d = _src(texts, [fact], "Assuming Steinberg is approved on Dec. 28, he could be "
             "sworn in.", ["f1"])
    assert not {c for c, b in d if b}, d
    d = _src(texts, [fact], "Assuming Steinhoff is approved on Dec. 28, he could be "
             "sworn in.", ["f1"])
    assert {c for c, b in d if b} & {"name_unsourced", "near_miss_name"}, d


_ESA = ["This article was published by The Guardian.",
        "Ministers from member states of the European Space Agency (Esa) met in Rome.",
        "Nasa paused its joint programmes.",
        "Europe has never sent astronauts up independently.",
        "\u201cEurope has made a historic decision,\u201d said Josef Aschbacher, the "
        "director general of Esa.",
        "He declared the agency now had the mandate from ministers.",
        "He added: \u201cIf we stand still, we risk losing industrial opportunities.\u201d",
        "Aschbacher told ministers a programme could bring wider benefits."]
_ESA_FACT = Fact("f8", "Aschbacher said that if they stand still, they risk losing "
                 "industrial opportunities.", "claim", [6], speaker="Josef Aschbacher",
                 attribution="Josef Aschbacher")


@pytest.mark.parametrize("claim", [
    "Esa director general Josef Aschbacher warned that standing still risks losing "
    "industrial opportunities.",
    "Esa's director general warned that standing still risks losing industrial "
    "opportunities.",
    "Aschbacher warned that if Europe stands still, it risks losing industrial "
    "opportunities.",
])
def test_an_affiliation_or_a_resolved_we_is_not_a_borrowed_name(claim):
    """Baseline 5 and 6 deleted five true Aschbacher lines: 'Esa' is the
    title the source gives him, and 'Europe' is the 'we' he speaks for."""
    d = _src(_ESA, [_ESA_FACT], claim, ["f8"])
    assert not {c for c, b in d if b}, d
    assert ("name_from_elsewhere", False) in d, d


@pytest.mark.parametrize("claim", [
    "Nasa director general Josef Aschbacher warned that standing still risks losing "
    "industrial opportunities.",
    "Aschbacher warned that if Nasa falls behind, it risks losing industrial opportunities.",
])
def test_an_affiliation_or_antecedent_the_source_does_not_give_still_blocks(claim):
    d = _src(_ESA, [_ESA_FACT], claim, ["f8"])
    assert ("name_from_elsewhere", True) in d, d


def test_the_publishers_own_we_is_not_resolved_to_another_name():
    """The replay's entity swap: 'We built' in Dharma AI's own post, and
    'GPU Management' named in the span before it."""
    texts = ["This article was published by Dharma AI.",
             "The previous post said no playbook has emerged for mature GPU Management.",
             "This is ours.",
             "We built a constraint-aware GPU allocator and benchmarked it."]
    fact = Fact("f1", "Dharma AI built a constraint-aware GPU allocator.", "claim", [3],
                attribution="Dharma AI")
    d = _src(texts, [fact], "GPU Management built a constraint-aware GPU allocator.", ["f1"])
    assert ("name_from_elsewhere", True) in d, d


def test_a_name_its_neighbour_writes_as_the_defined_acronym_is_written_otherwise():
    """Baseline 6: 'They argued' cited, 'the AFA wrote' one span before."""
    texts = ["This article was published by The Verge.",
             "Its union, the Association of Flight Attendants (AFA), filed an objection.",
             "Other unions stayed quiet.", "Google declined to comment.",
             "\u201cThe risk is not speculative,\u201d the AFA wrote.",
             "They argued that a pseudonymized dataset can still disclose grievances."]
    fact = Fact("f7", "The AFA argued that a pseudonymized dataset can still disclose "
                "grievances.", "claim", [5], attribution="Association of Flight Attendants")
    d = _src(texts, [fact], "The Association of Flight Attendants argued that a "
             "pseudonymized dataset can still disclose grievances.", ["f7"])
    assert not {c for c, b in d if b}, d


_MISTRAL = ["This article was published by Mistral AI.",
            "Agentic Search builds on your existing search index using five tools.",
            "Higher accuracy.",
            "Agentic Search delivers 3x correctness on financial filings.",
            "Asana used Agentic Search to clear its backlog."]


def test_the_publisher_may_be_the_subject_of_its_own_narration():
    """Baseline 6 deleted Mistral's lede, 'Mistral AI has launched Agentic
    Search', because only the byline names Mistral AI."""
    fact = Fact("f3", "Agentic Search builds on an existing search index using five tools.",
                "claim", [1], attribution="Mistral AI")
    fact.checks["attribution"] = {"ok": True, "detail": "ok"}
    d = _src(_MISTRAL, [fact], "Mistral AI has launched Agentic Search, which builds on an "
             "existing search index using five tools.", ["f3"])
    assert ("name_from_elsewhere", True) not in d, d
    # A cited span that names another party (a customer story) is not the
    # publisher's own narration: the publisher stays blocked as its subject.
    other = Fact("f5", "Asana used Agentic Search to clear its backlog.", "claim", [4],
                 attribution="Mistral AI")
    d = _src(_MISTRAL, [other], "Mistral AI used Agentic Search to clear its backlog.", ["f5"])
    assert ("name_from_elsewhere", True) in d, d


def test_a_figure_beside_the_defined_acronym_binds_to_the_long_name():
    """Baseline 6: 'span 32 attributes 790m to European Moon', because the
    span's 'Moon' expanded to the next span's 'European Moon'."""
    texts = ["This article was published by BBC News.",
             "Ministers backed the European Space Agency (ESA) plan.",
             "ESA had contracts worth around \u20ac790m with Nasa to send three ESA "
             "astronauts to the orbiting Moon station.",
             "But the European Moon missions are now on permanent hold."]
    fact = Fact("f7", "ESA had contracts worth around \u20ac790m with Nasa.", "figure", [2])
    d = _src(texts, [fact], "The European Space Agency had contracts worth around \u20ac790m "
             "with Nasa.", ["f7"])
    assert ("figure_binding", True) not in d, d


def test_a_name_after_a_speech_verb_is_what_was_said_not_who_said_it():
    """Baseline 6: 'The company says DSpark adds a speculative decoding path'
    read as DSpark speaking, over Liquid AI's own words."""
    texts = ["This article was published by Liquid AI.",
             "Today, we release DSpark draft model checkpoints.",
             "These add a speculative decoding path that trades memory for speed."]
    fact = Fact("f2", "Liquid AI says the DSpark models add a speculative decoding path.",
                "claim", [2], attribution="Liquid AI")
    d = _src(texts, [fact], "The company says DSpark adds a speculative decoding path that "
             "trades memory for speed.", ["f2"])
    assert ("speaker_swap", True) not in d, d


def test_a_bare_multiplier_licenses_its_x():
    texts = ["This article was published by Liquid AI.",
             "These add a speculative decoding path.",
             "Faster inference: up to 3.18 throughput improvement on a GPU and up to 2.87x "
             "on-device."]
    fact = Fact("f3", "Up to 3.18 throughput improvement on a GPU.", "figure", [2])
    assert ("figure_unsourced", True) not in _src(
        texts, [fact], "Liquid AI reports up to 3.18x throughput on a GPU.", ["f3"])
    assert ("figure_unsourced", True) in _src(
        texts, [fact], "Liquid AI reports up to 3.18% more throughput on a GPU.", ["f3"])


_META = ["This article was published by Ars Technica.",
         "Experts have noted that Meta may already have plans to diminish that feature.",
         "The company is supposedly testing a prototype of super sensing AI glasses, the "
         "Financial Times reported last month.",
         "According to sources familiar with Meta's thinking, executives are planning not "
         "to activate the LED.",
         "Meta sold 7 million glasses in 2025."]


def _meta(claim, span):
    fact = Fact("f1", _META[span], "claim", [span])
    return _src(_META, [fact], claim, ["f1"])


def test_anonymous_sourcing_is_licensed_by_the_citation_not_the_article():
    """Baseline 6 shipped the FT's claim 'according to three people familiar
    with the matter', licensed by the next span's sourcing about another
    claim."""
    assert ("anonymous_sourcing_unsourced", True) in _meta(
        "The Financial Times reported last month that Meta is testing a prototype of super "
        "sensing AI glasses, according to three people familiar with the matter.", 2)
    assert ("anonymous_sourcing_unsourced", True) in _meta(
        "Meta is testing a prototype of super sensing AI glasses, according to people "
        "familiar with the matter.", 2)
    # The cited span's own sourcing licenses it.
    assert ("anonymous_sourcing_unsourced", True) not in _meta(
        "Executives are planning not to activate the LED, according to people familiar "
        "with Meta's thinking.", 3)
    # A neighbouring span's sourcing still licenses a cited span that credits nobody.
    assert ("anonymous_sourcing_unsourced", True) not in _meta(
        "Meta sold 7 million glasses in 2025, according to people familiar with the "
        "matter.", 4)


# ---------------------------------- adversarial review of the fixes above
# Each line was blocked before the baseline 6 fixes and must stay blocked.

@pytest.mark.parametrize("claim", [
    "Mozilla wants a possibility for digital sovereignty so users can choose local AIs, "
    "said Steve Truong.",
    "Mozilla wants digital sovereignty so users can choose local AIs, said Steve Truong, "
    "who works on Firefox.",
    "Mozilla wants digital sovereignty so users can choose local AIs, Steve Truong told "
    "reporters.",
])
def test_an_inverted_attribution_to_the_wrong_speaker_still_blocks(claim):
    """', said P' is P speaking: the reported-subject rule for 'The company
    says DSpark adds ...' must not swallow it."""
    assert ("speaker_swap", True) in _talk(claim, ["fq"])


_SSI = ["This article was published by The Information.",
        "Safe Superintelligence is raising money at a $32 billion valuation.",
        "\u201cWe are scaling in a different way,\u201d said Ilya Sutskever, who co-founded "
        "OpenAI, in a post on X.",
        "\u201cThis is just the beginning,\u201d said Mira Murati, OpenAI's former CTO.",
        "The company has about 20 employees."]


@pytest.mark.parametrize("claim", [
    "Ilya Sutskever of OpenAI said the company is scaling in a different way.",
    "Mira Murati of OpenAI said the company is scaling in a different way.",
])
def test_a_former_employer_is_not_an_affiliation(claim):
    """A relative clause ('who co-founded OpenAI') or a 'former' title gives
    history, not the person's current organisation."""
    fact = Fact("f1", "Ilya Sutskever said the company is scaling in a different way.",
                "quote", [2], quote="We are scaling in a different way",
                speaker="Ilya Sutskever", attribution="Ilya Sutskever", names=["Ilya Sutskever"])
    d = _src(_SSI, [fact], claim, ["f1"])
    assert ("name_unsourced", True) in d, d


@pytest.mark.parametrize("texts, claim", [
    (["Boeing chief executive Robert Ortberg said the Renton factory would reopen in March."],
     "Kelly Ortberg said the Renton factory would reopen in March."),
    (["Boeing chief executive Robert Ortberg said the Renton factory would reopen in March."],
     "Fred Ortberg said the Renton factory would reopen in March."),
    (["Netflix co-CEO Ted Sarandos and Greg Peters said the ad tier reopened in March."],
     "Sterling Peters said the ad tier reopened in March."),
])
def test_a_first_name_shaped_like_a_participle_is_still_a_name(texts, claim):
    texts = ["This article was published by Reuters."] + texts
    fact = Fact("f1", texts[1], "claim", [1])
    d = _src(texts, [fact], claim, ["f1"])
    assert {c for c, b in d if b} & {"name_unsourced", "near_miss_name"}, d


def test_a_pronoun_does_not_resolve_past_a_nearer_name():
    """'He' follows Bob Jones, not Alice Smith: crediting Alice with what
    'he' did is a subject swap, not a resolved pronoun."""
    texts = ["This article was published by Reuters.",
             "Alice Smith praised the merger at the meeting.",
             "Bob Jones, the union leader, criticised it.",
             "He resigned from the board on Tuesday."]
    fact = Fact("f1", "Bob Jones resigned from the board on Tuesday.", "event", [3],
                names=["Bob Jones"])
    d = _src(texts, [fact], "Alice Smith resigned from the board on Tuesday.", ["f1"])
    assert ("name_from_elsewhere", True) in d, d


def test_sourcing_refused_names_the_reporter_not_the_actor():
    texts = ["This article was published by The Verge.",
             "Apple is preparing a foldable iPhone, according to people familiar with the plans.",
             "Apple has told suppliers to expect orders of 10 million units, Bloomberg reported."]
    fact = Fact("f1", "Apple has told suppliers to expect orders of 10 million units.",
                "event", [2], names=["Apple"])
    spans = {i: Span(i, t) for i, t in enumerate(texts)}
    checked = {"f1": check_fact(fact, spans)}
    out = check_sentence(s("Apple has told suppliers to expect 10 million units, according "
                           "to people familiar with the plans.", ["f1"]), checked, spans)
    [d] = [d for d in out if d.check == "anonymous_sourcing_unsourced"]
    assert d.blocking and "'Bloomberg'" in d.detail, d
# --- fix6/extract-write: a publisher-voice fact may report a customer belief

def test_a_publisher_credited_fact_may_say_who_believes_it():
    """OpenAI's post says "the company believes", the company being Asana.
    The fact credits OpenAI and has Asana believe it, so a sentence saying
    the same is not a swapped speaker. A sentence that has a customer SAY
    what the cited fact never has it say is still one."""
    spans = {0: Span(0, "This article was published by OpenAI."),
             1: Span(1, "Asana removed Enzyme in two weeks."),
             2: Span(2, "The experience changed which projects the company believes are practical."),
             3: Span(3, "Stampli trimmed its launch to six weeks.")}
    f = check_fact(Fact("f1", "The experience changed which projects Asana believes are practical.",
                        "claim", [2], names=["Asana"], attribution="OpenAI", voice="publisher"),
                   spans, first_party=True)
    ok = Sentence(0, "OpenAI says the experience changed which projects Asana believes are "
                     "practical.", "fact", ["f1"])
    assert not [d for d in check_sentence(ok, {"f1": f}, spans) if d.check == "speaker_swap"]
    g = check_fact(Fact("f2", "The experience changed which projects are practical.", "claim", [2],
                        attribution="OpenAI", voice="publisher"), spans, first_party=True)
    bad = Sentence(1, "Stampli says the experience changed which projects are practical.",
                   "fact", ["f2"])
    assert [d for d in check_sentence(bad, {"f2": g}, spans) if d.check == "speaker_swap"]
    # The fact's believer may speak only beside the publisher's credit: "Asana
    # says" alone over OpenAI's narration is the audit's top wrong credit,
    # and trial 4 shipped it as a bullet when this hunk allowed it.
    for text in ("Asana says the experience changed which projects are practical.",
                 "Asana believes the experience changed which projects are practical.",
                 "Asana says the experience changed which projects it believes are practical."):
        swap = Sentence(2, text, "fact", ["f1"])
        assert [d for d in check_sentence(swap, {"f1": f}, spans)
                if d.check == "speaker_swap" and d.blocking], text


# ------------------------------------------------------------ dropped hedges

def test_a_figure_hedge_dropped_is_blocking_and_a_stat_callout_licenses_it():
    spans = {1: Span(1, "Model and infrastructure costs came to about $12,000."),
             2: Span(2, "The plan was estimated to cost roughly $6 million.")}
    facts = {"f1": check_fact(Fact("f1", "Costs came to about $12,000.", "figure", [1]), spans),
             "f2": check_fact(Fact("f2", "The plan was estimated to cost roughly $6 million.",
                                   "figure", [2]), spans)}
    line = Sentence(0, "Costs came to $12,000, against a $6 million budget.", "fact", ["f1", "f2"])
    got = {(d.check, d.blocking, "$12,000" in d.detail) for d in check_sentence(line, facts, spans)}
    assert ("figure_hedge_dropped", True, True) in got
    # The article's stat callout (dropped from the spans as chrome) states $12K flat.
    article = "$12K\n\nModel and infrastructure cost\n\n" + spans[1].text + " " + spans[2].text
    got = [d for d in check_sentence(line, facts, spans, article_text=article)
           if d.check == "figure_hedge_dropped"]
    assert len(got) == 1 and "$6 million" in got[0].detail and got[0].blocking


def test_an_epistemic_hedge_dropped_under_a_credit_is_blocking():
    spans = {1: Span(1, "The operation's immediate impact appears to have been limited.")}
    facts = {"f1": check_fact(Fact("f1", "The operation's impact appears to have been limited.",
                                   "claim", [1]), spans)}
    line = Sentence(0, "OpenAI says the operation's immediate impact has been limited.", "fact", ["f1"])
    assert ("hedge_dropped", True) in {(d.check, d.blocking)
                                       for d in check_sentence(line, facts, spans)}


@pytest.mark.parametrize("source, claim", [
    ("The program has 2,040 members.", "The program has close to 2,000 members."),
    ("About 19% to 37% of enrollees could lose coverage.",
     "Between roughly 19 and 37 percent of enrollees could lose coverage."),
    ("Plus users get up to 80 messages every three hours.",
     "Plus users are limited to 80 messages every three hours."),
    ("The strategy is built around 5 priorities, the company said.", "The strategy has 5 priorities."),
    ("Nearly half of respondents said they used the tool weekly.",
     "Fewer than half of respondents said they used the tool weekly."),
    ("The provider nearly doubled its prices last year, while the company doubled revenue to "
     "$2 billion.", "The company doubled its revenue to $2 billion."),
    ("The feature will appear to Plus subscribers first, OpenAI said.",
     "Plus subscribers will get the feature first."),
    ("The new banner appears to all users in the EU starting Monday.",
     "All users in the EU will see the new banner starting Monday."),
    ("The first attack seems to have been launched from Iran, but the second was launched "
     "from Russia.", "The second attack was launched from Russia."),
])
def test_true_lines_that_keep_or_never_had_the_hedge_pass(source, claim):
    """The adversarial review's true lines: each was blocked by the first
    version of figure_hedge_dropped / hedge_dropped, or by the bound it put
    on "close to"."""
    spans = {1: Span(1, source)}
    facts = {"f1": check_fact(Fact("f1", source, "figure" if any(ch.isdigit() for ch in source)
                                   else "claim", [1]), spans)}
    got = [d for d in check_sentence(Sentence(0, claim, "fact", ["f1"]), facts, spans,
                                     article_text=source)
           if d.blocking and d.check in ("figure_hedge_dropped", "hedge_dropped", "figure_unsourced")]
    assert not got, got
# ------------------------------------------------ fix7: false vetoes of baseline 7
# Every case below is a line baseline 7 deleted and a Claude panel labelled
# supported, cut down to the spans that decide it, beside the wrong line the
# rule must still block.

def _b7(texts, facts, claim, fact_ids=("f1",)):
    spans = {i: Span(i, t) for i, t in enumerate(texts)}
    checked = {f.id: check_fact(f, spans) for f in facts}
    return [d for d in check_sentence(s(claim, fact_ids), checked, spans)]


def _b7_blocks(texts, facts, claim, fact_ids=("f1",)):
    return {d.check for d in _b7(texts, facts, claim, fact_ids) if d.blocking}


_QAD = ["This article was published by Liquid AI.",
        "Today, we release QAD Q4_0 GGUFs.",
        "These are updated 4-bit checkpoints for LFM2.5-230M, LFM2.5-350M, "
        "LFM2.5-1.2B-Instruct, and LFM2.5-2.6B.",
        "We tested them on many benchmarks.",
        "We measured decode throughput on four targets.",
        "The 230M and 350M QAD Q4_0 checkpoints match Q5_K_M quality within evaluation "
        "variance at a 4-33% higher decode throughput."]
_QAD_FACT = Fact("f1", "Liquid AI reports that the LFM2.5-230M and LFM2.5-350M QAD Q4_0 "
                 "checkpoints match Q5_K_M quality within evaluation variance at a 4-33% "
                 "higher decode throughput.", "figure", [5],
                 names=["LFM2.5-230M", "LFM2.5-350M"], attribution="Liquid AI")


def test_a_run_of_the_articles_own_names_is_judged_name_by_name():
    """Baseline 7 deleted ten true QAD lines: the run 'LFM2.5-350M QAD Q4'
    is not in the article, and was judged a near miss of 'LFM2.5-230M'."""
    claim = ("Liquid AI reports that the LFM2.5-230M and LFM2.5-350M QAD Q4_0 checkpoints "
             "match Q5_K_M quality within evaluation variance at a 4-33% higher decode "
             "throughput.")
    assert not _b7_blocks(_QAD, [_QAD_FACT], claim)


def test_two_names_side_by_side_are_not_a_near_miss():
    texts = ["This article was published by OpenAI.",
             "Replit is introducing Free Mode for everyone.",
             "With Replit Free Mode, users get fast answers.",
             "Because Agent understands the full context of a user's projects, it can help "
             "them plan before they move into Build Mode."]
    fact = Fact("f1", "Replit Agent understands the full context of a user's projects.",
                "claim", [3], attribution="OpenAI")
    claim = ("OpenAI says Replit Agent understands the full context of a user's projects and "
             "can help users plan before they move into Build Mode.")
    assert not _b7_blocks(texts, [fact], claim)


@pytest.mark.parametrize("texts, claim", [
    # A title dropped from between two names stays blocked, as it was.
    (["Nvidia CEO Jensen Huang praised the deal.", "Nvidia shares rose."],
     "Nvidia Jensen Huang praised the deal."),
    (["\u201cThis is the very beginning,\u201d said Larry Fink, CEO of BlackRock, to CNBC.",
      "BlackRock declined to comment."],
     "BlackRock Larry Fink told CNBC this is the very beginning."),
    # The near miss itself: a known name with the same ends and another middle.
    (["Microsoft 365 Copilot leaked the password.", "Microsoft patched it.",
      "Copilot is now safe."],
     "Microsoft Copilot leaked the password."),
])
def test_a_run_that_drops_or_swaps_a_middle_word_still_blocks(texts, claim):
    texts = ["This article was published by Ars Technica."] + texts
    fact = Fact("f1", texts[1], "event", [1])
    assert _b7_blocks(texts, [fact], claim) & {"near_miss_name", "name_unsourced", "name_from_elsewhere"}, claim


def test_a_shared_place_word_is_not_a_near_miss():
    """'English Rugby Football Union' is still not in the source (blocking),
    but it is not a near miss of 'English Prem'."""
    texts = ["Welsh teams joining the English Prem is not a serious option.",
             "The WRU has approached its English counterpart to make the case.",
             "RFU chief executive Bill Sweeney said last month he did not understand it."]
    fact = Fact("f1", texts[1], "event", [1])
    d = _b7(texts, [fact], "The WRU has approached the English Rugby Football Union to make "
                           "the case.")
    assert {(x.check, x.blocking) for x in d} >= {("name_unsourced", True)}, d
    assert not [x for x in d if x.check == "near_miss_name"], d


def test_a_sentence_initial_descriptor_the_source_applies_is_not_part_of_the_name():
    texts = ["This article was published by The Verge.",
             "Content creators including Matti Haapoja posted videos.",
             "On Threads, Haapoja's video was met with pushback from fans."]
    fact = Fact("f1", texts[2], "event", [2], names=["Matti Haapoja"])
    assert not _b7_blocks(texts, [fact], "Creator Matti Haapoja's video was met with pushback "
                                         "from fans on Threads.")
    # Present but not applied to him is a title given to the wrong man.
    texts = ["This article was published by Gothamist.",
             "Mayor Eric Adams endorsed the plan on Monday.", "The governor praised Adams."]
    assert _b7_blocks(texts, [Fact("f1", texts[1], "event", [1])],
                      "Governor Adams endorsed the plan on Monday.")


_RUGBY = ["This article was published by BBC News.",
          "The WRU wants to cut its number of professional sides.",
          "The WRU has approached to its English counterpart to make the case.",
          "Massie-Taylor told BBC Sport.",
          "The Prem invited expressions of interest last month.",
          "RFU chief executive Bill Sweeney said last month that he was wary of it."]


def test_a_name_for_what_the_cited_span_only_refers_to_is_advisory():
    """'its English counterpart' is the RFU, which the article names four
    spans later: baseline 7 deleted 'The WRU has approached the RFU' as a
    name borrowed from elsewhere. The reader judges it."""
    # The extractor resolved the phrase, as it did in the stored run; the
    # sentence's "RFU" is that name's initials.
    fact = Fact("f1", "The WRU has approached the English Rugby Football Union to make the "
                "case.", "event", [2])
    d = _b7(_RUGBY, [fact], "The WRU has approached the RFU to make the case.")
    assert ("name_from_elsewhere", False) in {(x.check, x.blocking) for x in d}, d
    assert not [x for x in d if x.blocking], d


@pytest.mark.parametrize("texts, fact_text, claim", [
    # A name put INSIDE the phrase, not in its place.
    (["This article was published by Hugging Face.", "Apple makes Metal.", "Filler.",
      "Filler two.", "The resulting draft models are about 300 million parameters each."],
     "The resulting draft models are about 300 million parameters each.",
     "The resulting Metal draft models are about 300 million parameters each."),
    # A phrase inside a name: the state inference names.py declines.
    (["This article was published by CalMatters.",
      "A similar fight played out in Texas last year.", "Other news.", "More news.",
      "Newsom suffered a setback when the state Supreme Court did not ratify it."],
     "Newsom suffered a setback when the state Supreme Court did not ratify it.",
     "Newsom suffered a setback when the Texas Supreme Court did not ratify it."),
    # Different words after: not the phrase's place.
    (["This article was published by BBC News.", "Google was asked to comment.", "Filler.",
      "Filler two.", "The WRU has approached its English counterpart to make the case."],
     "The WRU has approached its English counterpart to make the case.",
     "The WRU has approached Google about a merger."),
])
def test_a_name_beside_a_reference_phrase_still_blocks(texts, fact_text, claim):
    fact = Fact("f1", fact_text, "event", [4])
    assert _b7_blocks(texts, [fact], claim), claim


def test_the_publishers_our_model_may_be_named():
    texts = ["This article was published by Harvey."] + ["Filler line."] * 3 + [
        "Introducing Harvey Tenet, our first post-trained open-weight model.",
        "Harvey Tenet is a Kimi K3 base.", "It achieves top marks on LAB.",
        "Filler again.", "Filler more.",
        "On Redline Bench our model substantially outperforms the K3 base."]
    fact = Fact("f1", "On Redline Bench Harvey's model substantially outperforms the K3 base.",
                "claim", [9], attribution="Harvey")
    assert not _b7_blocks(texts, [fact], "Harvey reports that Tenet substantially outperforms "
                                         "the K3 base on Redline Bench.")


def test_researchers_at_the_company_the_span_calls_company_researchers():
    texts = ["This article was published by Ars Technica.",
             "Rony Utevsky, a researcher at security firm Adversa, found the bypass.",
             "Filler.", "Filler two.", "Filler three.",
             "Company researchers are calling the technique cryptographic context injection."]
    fact = Fact("f1", texts[5], "claim", [5])
    assert not _b7_blocks(texts, [fact], "Researchers at Adversa have named the technique "
                                         "cryptographic context injection.")


def test_a_quoted_we_resolved_in_another_tense():
    """Aschbacher's quoted 'If we stand still, we risk ...', with Europe in
    the span before: 'if Europe stood still' reports it in the past tense."""
    texts = ["This article was published by The Guardian.",
             "Europe has never sent astronauts up independently.",
             "\u201cEurope has made a historic decision,\u201d said Josef Aschbacher.",
             "He added: \u201cIf we stand still, we risk losing strategic influence.\u201d"]
    fact = Fact("f1", "Josef Aschbacher added: \u201cIf we stand still, we risk losing strategic "
                "influence.\u201d", "quote", [3], speaker="Josef Aschbacher",
                quote="If we stand still, we risk losing strategic influence.",
                attribution="Josef Aschbacher")
    assert not _b7_blocks(texts, [fact], "Aschbacher warned that if Europe stood still, it "
                                         "risked losing strategic influence.")


_DECODER = ["This article was published by The Verge.",
            "Today on Decoder, I\u2019m talking with Robert Hart, our AI reporter, about math.",
            "This interview has been lightly edited for length and clarity.",
            "Filler.", "Filler two.",
            "That wording was later changed quite quietly."]


def test_an_interviewee_may_be_credited_with_an_unlabelled_answer():
    fact = Fact("f1", "The wording was later changed quite quietly.", "claim", [5],
                attribution="Robert Hart")
    assert not _b7_blocks(_DECODER, [fact], "That wording was later changed quite quietly, "
                                            "according to Hart.")
    # Only as the one credited: not as a name hung on the claim.
    assert "name_from_elsewhere" in _b7_blocks(_DECODER, [fact], "Hart changed that wording "
                                                                 "quite quietly.")


def test_an_affiliation_before_a_title_the_source_gives_the_speaker():
    texts = ["This article was published by Ars Technica.",
             "EFF staff technologist Cooper Quintin told Ars it could get worse.",
             "Filler.", "Filler two.",
             "The only safety feature Meta provides is nearly \u201cuseless,\u201d",
             "Quintin told Ars."]
    fact = Fact("f1", "Cooper Quintin told Ars the only safety feature Meta provides is "
                "nearly useless.", "claim", [4, 5], speaker="Cooper Quintin",
                attribution="Cooper Quintin")
    assert not _b7_blocks(texts, [fact], "EFF staff technologist Cooper Quintin told Ars that "
                                         "Meta's only safety feature is nearly useless.",
                          )


def test_the_publisher_reports_the_belief_of_the_company_it_names():
    """OpenAI's 'projects the company believes are practical' (the company
    being Asana, named in the next span), said without the credit and with
    the publisher's 'reports'."""
    spans = {0: Span(0, "This article was published by OpenAI."),
             1: Span(1, "The experience changed which projects the company believes are practical."),
             2: Span(2, "With this migration complete, Asana can test agents on other work.")}
    f = check_fact(Fact("f1", "The experience changed which projects Asana believes are "
                        "practical.", "claim", [1], names=["Asana"], attribution="OpenAI",
                        voice="publisher"), spans, first_party=True)
    for text in ("The experience changed which projects Asana believes are practical.",
                 "OpenAI reports that the experience changed which projects Asana believes "
                 "are practical."):
        d = check_sentence(Sentence(0, text, "fact", ["f1"]), {"f1": f}, spans)
        assert not [x for x in d if x.check == "speaker_swap"], (text, d)
    d = check_sentence(Sentence(0, "Asana says the experience changed which projects are "
                                   "practical.", "fact", ["f1"]), {"f1": f}, spans)
    assert [x for x in d if x.check == "speaker_swap" and x.blocking], d


# ---------------------------------------------- the review of fix7/vetoes
# Each exemption above was replayed as synthetic entity swaps over every
# kept line of baselines 5-7; these are the swaps the first version let
# through, each of which the base build blocked.


def test_a_reference_phrase_the_source_never_ties_to_the_name_still_blocks():
    # The span's phrase is unresolved, and nothing ties a Welsh region to it.
    fact = Fact("f1", "The WRU has approached its English counterpart to make the case.",
                "event", [2])
    texts = _RUGBY + ["The Ospreys and the Scarlets are the regions most at risk."]
    assert "name_from_elsewhere" in _b7_blocks(
        texts, [fact], "The WRU has approached the Ospreys to make the case.")
    # The extractor named the RFU: another name in its place is still a swap.
    fact = Fact("f1", "The WRU has approached the English Rugby Football Union to make the "
                "case.", "event", [2])
    assert "name_from_elsewhere" in _b7_blocks(
        texts, [fact], "The WRU has approached the Ospreys to make the case.")


_REF = ["This article was published by Reuters.",
        "Microsoft has invested billions in OpenAI and hosts its models on Azure.",
        "Analysts expect more deals across the sector.",
        "Investors have poured money into startups this year.",
        "Several rivals are also raising money.",
        "The company plans to raise $40 billion in a round led by SoftBank."]


def test_any_name_in_the_place_of_the_company_still_blocks():
    fact = Fact("f1", "OpenAI plans to raise $40 billion in a round led by SoftBank.", "event",
                [5], names=["OpenAI", "SoftBank"])
    assert not _b7_blocks(_REF, [fact], "OpenAI plans to raise $40 billion in a round led by "
                                        "SoftBank.")
    assert "name_from_elsewhere" in _b7_blocks(
        _REF, [fact], "Microsoft plans to raise $40 billion in a round led by SoftBank.")
    texts = _REF[:5] + ["Company researchers found the flaw in March."]
    assert "name_from_elsewhere" in _b7_blocks(
        texts, [Fact("f1", texts[5], "event", [5])],
        "Researchers at Microsoft found the flaw in March.")


def test_our_models_says_nothing_about_which_country():
    texts = ["This article was published by OpenAI.",
             "One operation ran out of China and targeted Taiwan.",
             "Filler.", "Filler two.", "Filler three.",
             "The Russian operators used VPNs to reach our models."]
    fact = Fact("f1", "The Russian operators used VPNs to reach OpenAI models.", "event", [5])
    assert "name_from_elsewhere" in _b7_blocks(
        texts, [fact], "The operators used VPNs to reach models from China.")


def test_two_peoples_names_glued_together_still_block():
    texts = ["This article was published by ProPublica.",
             "Brian Schatz won his Senate seat in 2014.",
             "Martin Kao told the FBI he helped bankroll the campaign.",
             "Kao later pleaded guilty."]
    fact = Fact("f1", texts[2], "claim", [2], speaker="Martin Kao", attribution="Martin Kao",
                names=["Martin Kao"])
    assert _b7_blocks(texts, [fact], "Brian Kao told the FBI he helped bankroll the "
                                     "campaign.") & {"near_miss_name", "name_unsourced",
                                                     "name_from_elsewhere"}


def test_a_swapped_affiliation_glued_to_a_name_still_blocks():
    texts = ["This article was published by The Verge.",
             "Sam Kolder posted a video.", "Kolder said little.",
             "Higgsfield PR manager Nuray Omarkhan said the creators were paid."]
    fact = Fact("f1", texts[3], "claim", [3], speaker="Nuray Omarkhan",
                attribution="Nuray Omarkhan", names=["Higgsfield", "Nuray Omarkhan"])
    assert _b7_blocks(texts, [fact], "Kolder PR manager Nuray Omarkhan said the creators "
                                     "were paid.")
    gl = ["This article was published by CNBC.", "Microsoft declined to comment further.",
          "Satya Nadella said Microsoft will match Google on AI spending this year."]
    fact = Fact("f1", gl[2], "claim", [2], speaker="Satya Nadella",
                attribution="Satya Nadella", names=["Satya Nadella", "Microsoft", "Google"])
    assert _b7_blocks(gl, [fact], "Google Satya Nadella said the company will match "
                                  "Microsoft on AI spending.")


_TALK_B7 = ["This article was published by The Verge.",
         "Mozilla is adding an AI window to Firefox.",
         "Ajit Varma leads the Firefox product team.",
         "\u201cWe are looking at making sure there is a possibility for digital sovereignty, "
         "so users can choose local AIs,\u201d Varma said.",
         "Steve Truong said the models all run under zero-data-retention contracts.",
         "He added that Mozilla never sells user data."]


@pytest.mark.parametrize("extra", [
    [],
    ["Steve Truong wrote in a blog post last year that local models were the future."],
    ["Steve Truong, an engineer on the team, wrote the browser's sandbox."],
])
def test_someone_who_wrote_something_is_not_the_author(extra):
    fact = Fact("f1", "Ajit Varma said Mozilla is looking at making sure there is a "
                "possibility for digital sovereignty, so users can choose local AIs.",
                "quote", [3], quote="We are looking at making sure there is a possibility for "
                "digital sovereignty, so users can choose local AIs", speaker="Ajit Varma",
                attribution="Ajit Varma", names=["Ajit Varma", "Mozilla"])
    assert "speaker_swap" in _b7_blocks(
        _TALK_B7 + extra, [fact], "Steve Truong said Mozilla is looking at making sure there is "
                               "a possibility for digital sovereignty.")


def test_by_someones_own_account_is_not_a_byline():
    texts = ["This article was published by Reuters.",
             "By Elon Musk's own account, Tesla has struggled to build the Cybercab.",
             "Analysts were not surprised.", "Margins fell in the quarter.",
             "Tesla shares slipped.",
             "Ford CEO Jim Farley said electric pickups are losing billions."]
    fact = Fact("f1", texts[5], "claim", [5], speaker="Jim Farley",
                attribution="Jim Farley", names=["Jim Farley", "Ford"])
    assert _b7_blocks(texts, [fact], "Elon Musk says electric pickups are losing billions.")


def test_the_guest_credited_with_someone_elses_words_still_blocks():
    texts = _DECODER[:5] + ["At a dinner last week, Sam Altman said OpenAI will reach "
                            "superintelligence within a decade."]
    fact = Fact("f1", "Sam Altman said OpenAI will reach superintelligence within a decade.",
                "claim", [5], speaker="Sam Altman", attribution="Sam Altman",
                names=["Sam Altman", "OpenAI"])
    assert _b7_blocks(texts, [fact], "Robert Hart says OpenAI will reach superintelligence "
                                     "within a decade.")
    texts = _DECODER[:5] + ["Johannes Schmitt, a researcher in Zurich, said math problems "
                            "may get mowed down by AI."]
    fact = Fact("f1", texts[5], "claim", [5], speaker="Johannes Schmitt",
                attribution="Johannes Schmitt", names=["Johannes Schmitt"])
    assert _b7_blocks(texts, [fact], "Math problems may get mowed down by AI, according to "
                                     "Hart.")


def test_the_company_that_also_speaks_is_still_a_swapped_speaker():
    spans = {0: Span(0, "This article was published by OpenAI."),
             1: Span(1, "The experience changed which projects the company believes are practical."),
             2: Span(2, "With this migration complete, Asana can test agents on other work.")}
    f = check_fact(Fact("f1", "The experience changed which projects Asana believes are "
                        "practical.", "claim", [1], names=["Asana"], attribution="OpenAI",
                        voice="publisher"), spans, first_party=True)
    d = check_sentence(Sentence(0, "Asana says the experience changed which projects Asana "
                                   "believes are practical.", "fact", ["f1"]), {"f1": f}, spans)
    assert [x for x in d if x.check == "speaker_swap" and x.blocking], d


def test_a_quoted_we_in_another_tense_needs_the_speakers_own_name_for_it():
    texts = ["This article was published by The Verge.",
             "LinkedIn added a button for reporting AI slop.",
             "Microsoft owns LinkedIn.", "Filler.",
             "In the post, Srinivasan said users now see \u201c40% less of what we classify as "
             "AI slop.\u201d"]
    fact = Fact("f1", "Hari Srinivasan said users now see 40% less of what LinkedIn "
                "classifies as AI slop.", "claim", [4], speaker="Hari Srinivasan",
                attribution="Hari Srinivasan", names=["LinkedIn"])
    assert "name_from_elsewhere" in _b7_blocks(
        texts, [fact], "Srinivasan said users now see 40% less of what Microsoft classifies "
                       "as AI slop.")


def test_a_first_name_glued_to_a_word_the_citation_never_names_still_blocks():
    texts = ["This article was published by ProPublica.",
             "Brian Schatz won his Senate seat in 2014.", "Brian was the favourite.",
             "The Hawaiian delegation stayed quiet.",
             "Kao said he helped bankroll Schatz\u2019s first Senate campaign."]
    fact = Fact("f1", "Martin Kao said he helped bankroll Brian Schatz's first Senate "
                "campaign.", "claim", [4], names=["Brian Schatz"])
    assert _b7_blocks(texts, [fact], "Kao said he helped bankroll Brian Hawaiian's first "
                                     "Senate campaign.")


def test_a_name_made_of_the_articles_own_words_is_an_alarm_not_a_veto():
    """The first two deleted true lines in baseline 9. The reader has the
    article and answers name_from_elsewhere; a name with a word the article
    never uses, or another number, is still refused outright."""
    texts = ["This article was published by BBC News.",
             "Suren Thiru, chief economist at ICAEW, said prices are rising.",
             "The US and Israel begin strikes on Iran.",
             "Gemini Robotics ER 2 is one of 3 models.",
             "News that the Open AI leaders were in Washington."]
    for claim, i, check in (("ICAEW Suren Thiru said prices are rising.", 1, "name_from_elsewhere"),
                            ("US and Israeli strikes on Iran begin.", 2, "name_from_elsewhere"),
                            ("ICAEW Suren Patel said prices are rising.", 1, "name_unsourced"),
                            ("OpenAI leaders were in Washington.", 4, "name_from_elsewhere"),
                            ("ER 3 is one of the models.", 3, "name_unsourced")):
        got = _b7_blocks(texts, [Fact("f1", texts[i], "event", [i])], claim)
        assert check in got, (claim, got)


# ------------------------------------------------------------ misspelt names


MISSPELT = [Span(1, "The Tech Transparency Project told Hari Srinivasan about Russia, the Germans, "
                    "Taiwan, Volodymyr Zelensky, Coach Meyer and Ana Ram\u00edrez.")]


@pytest.mark.parametrize("name, near, wrong", [
    ("Transpaerncy Project", "", ["Transpaerncy"]), ("Srinivsan", "", ["Srinivsan"]),
    ("Srinivassan", "", ["Srinivassan"]), ("Srinivazan", "", ["Srinivazan"]),
    ("Taiwain", "", ["Taiwain"]), ("Zelenskyy", "", ["Zelenskyy"]),
    ("Transparency Project", "", []), ("Russian", "", []), ("Germany", "", []),
    ("Projects", "", []), ("DOT", "", []), ("Ramirez", "", []), ("Meyers", "", []),
    ("Coach Meyers", "Coach Meyer", ["Meyers"]), ("Hari Srinivasa", "Hari Srinivasan", ["Srinivasa"]),
])
def test_a_name_one_slip_from_the_sources_is_misspelt(name, near, wrong):
    assert [w for w, _ in sentences._misspelt(name, MISSPELT, near)] == wrong
