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
