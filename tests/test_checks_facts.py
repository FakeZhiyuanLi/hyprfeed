"""hyperfeed.checks.facts: a fact is checked against its cited SOURCE spans."""

from __future__ import annotations

import pytest

from hyperfeed.checks.facts import BLOCKING_FACT_CHECKS, check_fact
from hyperfeed.records import Fact, Figure, Span

SPANS = {s.id: s for s in [
    Span(1, "Gemini Robotics 2 includes three models."),
    Span(2, "Gemini Robotics ER 2 identifies key moments with almost 90 percent accuracy."),
    Span(3, "Google notes that ER 2 can classify video frames with almost 60 percent accuracy."),
    Span(4, "Nvidia calls the Vera Rubin platform extreme-codesigned."),
    Span(5, "“We are shipping it now,” said Jensen Huang, Nvidia’s chief executive."),
    Span(6, "He added that it is in full production."),
    Span(7, "Apple shipped macOS 26.2 last December."),
    Span(8, "Over 5,000 labs applied and 278 were selected, at a cost of $5B."),
    Span(9, "Apple reportedly plans to launch a foldable iPhone next year."),
    Span(10, "OpenAI Chief Executive Sam Altman said OpenAI Codex now resolves 90% of issues."),
]}


def fact(text, span_ids, **kw):
    kw.setdefault("kind", "claim")
    return check_fact(Fact("f1", text, span_ids=span_ids, **kw), SPANS)


def failed(f):
    return {k for k, v in f.checks.items() if not v["ok"]}


def test_every_check_is_recorded_with_ok_and_detail():
    f = fact("Over 5,000 labs applied.", [8], kind="figure")
    assert set(BLOCKING_FACT_CHECKS) <= set(f.checks)
    for v in f.checks.values():
        assert isinstance(v["ok"], bool) and isinstance(v["detail"], str)
    assert f.ok


def test_a_clean_figure_fact_passes():
    f = fact("Gemini Robotics ER 2 identifies key moments with almost 90% accuracy.", [2],
             kind="figure", figures=[Figure("90%", "%", "Gemini Robotics ER 2")],
             names=["Gemini Robotics ER 2"])
    assert f.ok, f.checks


@pytest.mark.parametrize("span_ids, problem", [
    ([], "citations"),
    ([99], "citations"),
    ([2, 99], "citations"),
])
def test_citations_must_exist(span_ids, problem):
    f = fact("Gemini Robotics ER 2 hits 90%.", span_ids)
    assert problem in failed(f) and not f.ok


def test_shape():
    assert "shape" in failed(fact("", [2]))
    assert "shape" in failed(fact("x", [2], kind="opinion"))
    assert "shape" in failed(fact("x", [2], status="launched"))


def test_a_figure_absent_from_the_cited_spans_fails():
    f = fact("Over 5,000 labs applied.", [7], kind="figure")
    assert "figures" in failed(f)
    assert "uncited span 8" in f.checks["figures"]["detail"]


def test_an_invented_figure_in_the_figures_list_fails():
    f = fact("Labs applied.", [8], kind="figure", figures=[Figure("6,000")])
    assert "figures" in failed(f)


def test_a_rounded_figure_passes_but_a_more_precise_one_does_not():
    assert fact("About 5,000 labs applied.", [8]).ok
    assert "figures" in failed(fact("Exactly 5,012 labs applied.", [8]))


def test_figure_units_and_scales():
    assert fact("It cost $5 billion.", [8], figures=[Figure("$5 billion", "USD")]).ok
    assert "figures" in failed(fact("It cost 5 billion.", [8], figures=[Figure("5", "%")]))


def test_run6_name_figure_misattribution_fails_binding():
    f = fact("Gemini Robotics 2 identifies key moments with almost 90% accuracy.", [2],
             figures=[Figure("90%", "%", "Gemini Robotics 2")])
    assert {"binding", "near_miss"} <= failed(f)
    assert "Gemini Robotics ER 2" in f.checks["binding"]["detail"]


def test_shorthand_in_the_source_still_binds_the_full_name():
    assert fact("Gemini Robotics ER 2 classifies video frames with almost 60% accuracy.",
                [3], figures=[Figure("60%", "%", "Gemini Robotics ER 2")]).ok


def test_a_title_between_names_does_not_refute():
    assert fact("OpenAI Codex resolves 90% of issues.", [10],
                figures=[Figure("90%", "%", "OpenAI Codex")]).ok


def test_a_name_the_spans_do_not_use_is_advisory_unless_a_near_miss():
    f = fact("Alphabet's Gemini Robotics ER 2 identifies key moments.", [2],
             names=["Alphabet"])
    assert f.ok and not f.checks["names_unsourced"]["ok"]


def test_quote_must_be_verbatim_in_a_cited_span():
    good = fact("Huang said they are shipping it now.", [5], kind="quote",
                quote="We are shipping it now", speaker="Jensen Huang", status="shipped")
    assert good.ok, good.checks
    changed = fact("Huang said it ships now.", [5], kind="quote",
                   quote="We are shipping all of it now", speaker="Jensen Huang")
    assert "quote" in failed(changed)
    uncited = fact("Huang said it ships.", [6], kind="quote",
                   quote="We are shipping it now", speaker="Jensen Huang")
    assert "quote" in failed(uncited)


def test_curly_apostrophe_quote_passes():
    spans = {1: Span(1, "“There’s a lot going on,” said Hassan Shahidi.")}
    f = check_fact(Fact("f1", "Shahidi said a lot is going on.", "quote", [1],
                        quote="There's a lot going on.", speaker="Hassan Shahidi"), spans)
    assert f.ok, f.checks


def test_quote_speaker_may_be_named_in_the_neighbouring_span():
    spans = {1: Span(1, "Hassan Shahidi runs the lab."),
             2: Span(2, "“There’s a lot going on,” he said.")}
    f = check_fact(Fact("f1", "Shahidi said a lot is going on.", "quote", [2],
                        quote="There's a lot going on", speaker="Hassan Shahidi"), spans)
    assert f.ok, f.checks
    f = check_fact(Fact("f1", "Someone said a lot is going on.", "quote", [2],
                        quote="There's a lot going on", speaker="Sam Altman"), spans)
    assert "quote" in failed(f)


def test_a_quotation_broken_to_name_its_speaker_is_verbatim():
    """A senator's own denial was withheld in every baseline 9 sample."""
    spans = {1: Span(1, "\u201cThe claims are false."),
             2: Span(2, "Contoso follows every law,\u201d said Ada Moss, its spokesperson."),
             3: Span(3, "\u201cAt no point did it pay anyone.\u201d"),
             4: Span(4, "\u201cIt will say so in court.\u201d")}
    def quoted(quote, cited):
        return failed(check_fact(Fact("f1", "Ada Moss said the claims are false.", "quote", cited,
                                      quote=quote, speaker="Ada Moss"), spans))
    whole = "The claims are false. Contoso follows every law. At no point did it pay anyone."
    assert "quote" not in quoted(whole, [1, 2, 3])
    for wrong in ("The claims are false. At no point did it pay anyone.",         # a sentence left out
                  "At no point did it pay anyone. The claims are false.",         # out of order
                  "Contoso follows every law. At no point did it pay a bribe."):  # a changed word
        assert "quote" in quoted(wrong, [1, 2, 3])
    # The end of a longer sentence is not a sentence of its own.
    spans[2] = Span(2, "\u201cI would not say the threat is over,\u201d Moss said.")
    assert "quote" in quoted("The claims are false. The threat is over.", [1, 2])


def test_quote_without_speaker_or_words_fails():
    assert "quote" in failed(fact("Huang spoke.", [5], kind="quote",
                                  quote="We are shipping it now"))
    assert "quote" in failed(fact("Huang spoke.", [5], kind="quote"))


def test_status_conflict_fails_the_fact():
    f = fact("macOS 26.2 is arriving in December.", [7], kind="event", status="announced")
    assert "status" in failed(f)
    assert fact("Apple shipped macOS 26.2 last December.", [7], kind="event",
                status="shipped").ok


def test_rumor_stated_as_fact_fails():
    f = fact("Apple plans to launch a foldable iPhone next year.", [9], kind="event",
             status="announced")
    assert "status" in failed(f)
    assert fact("Apple reportedly plans to launch a foldable iPhone next year.", [9],
                kind="event", status="rumored").ok


@pytest.mark.parametrize("text", [
    "Nvidia says Vera Rubin is extreme-codesigned.",
    "The platform is revolutionary and best-in-class.",
    "Nvidia calls Vera Rubin an industry-leading, cutting-edge platform.",
])
def test_marketing_only_claims_fail(text):
    f = fact(text, [4])
    assert "marketing" in failed(f) and not f.ok


@pytest.mark.parametrize("text, span_ids", [
    ("Nvidia's Vera Rubin, which it calls revolutionary, delivers 50 petaflops.", [4]),
    ("Gemini Robotics ER 2 identifies key moments, a breakthrough for robot training "
     "on household tasks.", [2]),
    ("Apple shipped macOS 26.2 last December.", [7]),
])
def test_claims_with_checkable_content_are_not_marketing(text, span_ids):
    assert "marketing" not in failed(fact(text, span_ids))


def test_a_quoted_superlative_is_not_marketing():
    f = check_fact(Fact("f1", "Huang called it revolutionary.", "quote", [1],
                        quote="revolutionary", speaker="Jensen Huang"),
                   {1: Span(1, "“It is revolutionary,” said Jensen Huang.")})
    assert "marketing" not in failed(f)


def test_recheck_replaces_old_results():
    f = Fact("f1", "Over 5,000 labs applied.", "figure", [7])
    check_fact(f, SPANS)
    assert not f.ok
    f.span_ids = [8]
    check_fact(f, SPANS)
    assert f.ok, f.checks


# ------------------------------------------------------------ quote speakers
# Baseline 4 withheld 15 of 80 quotes, most because the speaker was named one
# or more sentences away from the quoted words.
from hyperfeed.checks.facts import speaker_in_reach  # noqa: E402


def _sp(*texts):
    return {i: Span(i, t) for i, t in enumerate(texts, 1)}


def test_speaker_in_reach_multi_sentence_quote_named_where_it_closes():
    sp = _sp("The NTSB issued 50 recommendations.",
             '"It is frustrating for us.',
             'It is heartbreaking for the families," said Jennifer Homendy.')
    assert speaker_in_reach("Jennifer Homendy", sp, 2)


def test_speaker_in_reach_pronoun_after_the_nearest_name():
    sp = _sp('Lisa Nandy said: "All of us benefit from the BBC."',
             "She warned that the BBC faced a shortfall.",
             '"This institution will die," she said.')
    assert speaker_in_reach("Lisa Nandy", sp, 3)


def test_speaker_in_reach_refuses_a_name_further_back_than_another():
    sp = _sp("Lisa Nandy set out the plan.",
             "Kemi Badenoch called it the worst of all worlds.",
             '"It will not survive a year," she said.')
    assert not speaker_in_reach("Lisa Nandy", sp, 3)
    assert speaker_in_reach("Kemi Badenoch", sp, 3)


def test_speaker_in_reach_needs_an_attribution_to_reach_back():
    sp = _sp("Lisa Nandy set out the plan.", "The fee is 150 pounds.",
             '"It will not survive a year."')
    assert not speaker_in_reach("Lisa Nandy", sp, 3)


# ------------------------------------------------------------- voice

from hyperfeed.checks import facts as fact_checks  # noqa: E402

VOICE_SPANS = {s.id: s for s in [
    Span(0, "This article was published by Ars Technica."),
    Span(1, "Today, Apple announced two new chips: the M6, and the M5 Ultra, now the most "
            "powerful chip in the lineup for most things."),
    Span(2, "Apple claims the M6 is up to 40 percent faster than the M4."),
    Span(3, "Bill Sweeney, the chief executive of the RFU, spoke on Monday."),
    Span(4, "He said the talks would take months."),
    Span(5, "Prices rose 3.6%, the ONS said."),
    Span(6, "The Office for National Statistics (ONS) publishes the figures monthly."),
    Span(7, "The experience changed which projects the company believes are practical."),
    Span(8, "Asana completed the work in two weeks."),
    Span(9, "A spokesperson for Meta said the ads were removed."),
]}


def voiced(text, span_ids, voice, attribution, first_party=False, **kw):
    kw.setdefault("kind", "claim")
    return check_fact(Fact("f1", text, span_ids=span_ids, voice=voice,
                           attribution=attribution, **kw), VOICE_SPANS, first_party=first_party)


def test_a_party_named_in_the_sentence_but_not_speaking_fails_voice():
    # Baseline 6 shipped "Apple says" for Ars Technica's own appositive in
    # every sample: announcing the chips is not ranking them.
    f = voiced("Apple says the M5 Ultra is the most powerful chip in the lineup.", [1],
               "speech", "Apple")
    assert not f.checks["voice"]["ok"]
    assert f.ok, "voice is advisory: it sends the fact back, it never withholds it"


@pytest.mark.parametrize("text, ids, party", [
    ("Apple claims the M6 is up to 40 percent faster.", [2], "Apple"),
    ("Bill Sweeney said the talks would take months.", [4], "Bill Sweeney"),   # he said
    ("The Office for National Statistics says prices rose 3.6%.", [5],
     "Office for National Statistics"),                                       # acronym
    ("Meta said the ads were removed.", [9], "Meta"),                         # spokesperson for
])
def test_a_party_shown_speaking_passes_voice(text, ids, party):
    assert voiced(text, ids, "speech", party).checks["voice"]["ok"]


def test_in_a_first_party_post_the_company_is_not_a_customer_speaking():
    # OpenAI's narration of "the company believes" credited to Asana.
    f = voiced("Asana believes the projects are practical.", [7], "speech", "Asana",
               first_party=True)
    assert not f.checks["voice"]["ok"]
    # In a news article the same words refer back to whoever was named.
    spans = dict(VOICE_SPANS)
    spans[6] = Span(6, "Asana completed the work in two weeks.")
    assert fact_checks.party_speaks("Asana", spans, [7], first_party=False)
    assert not fact_checks.party_speaks("Asana", spans, [7], first_party=True)


def test_voice_must_agree_with_the_attribution():
    assert not voiced("Prices rose 3.6%.", [5], "none", "ONS").checks["voice"]["ok"]
    assert not voiced("Prices rose 3.6%.", [5], "speech", "").checks["voice"]["ok"]
    # The publisher's own voice in a first-party post belongs to the publisher.
    assert not voiced("Asana completed the work in two weeks.", [8], "publisher", "Asana",
                      first_party=True).checks["voice"]["ok"]
    assert voiced("Asana completed the work in two weeks.", [8], "publisher", "Ars Technica",
                  first_party=True).checks["voice"]["ok"]


def test_a_fact_stored_before_voice_existed_is_not_voice_checked():
    f = voiced("Apple says the M5 Ultra is the most powerful chip in the lineup.", [1], "", "Apple")
    assert "voice" not in f.checks


# ------------------------------------------------------------- references

@pytest.mark.parametrize("text", [
    "That claim was later changed, quite quietly.",
    "Researchers praised the work, and those figures were later revised.",
    "After the piece was published, Higgsfield said the creators were paid.",
    "At the time the post went live, Grok continued to leak the data.",
    "They know, but they won't say.",
    "Trump claimed China was ripping us off.",
])
def test_a_fact_that_leans_on_something_outside_it_is_withheld(text):
    f = fact(text, [8])
    assert "references" in failed(f) and not f.ok


@pytest.mark.parametrize("text, kw", [
    ("It is unclear how many attempts it took to get the 10 results.", {}),
    ("Kimmel quoted Trump saying China was 'raping our country'.", {}),
    ("Ada Moss said: we are shipping it now.", {"quote": "we are shipping it now",
                                               "kind": "quote"}),
    ("Universal produced series including That's My Jam.", {}),
    # A roman numeral or an initial is not a speaker.
    ("The DEA proposed moving marijuana from Schedule I to Schedule III.", {}),
    ("In a Phase I trial involving 60 patients, the drug cut relapse rates by 40%.", {}),
    ("Type I interferons rise sharply after infection, the researchers found.", {}),
    ("The memorial honours soldiers who fought in World War I and World War II.", {}),
    ("Charles I was executed in 1649 outside the Banqueting House.", {}),
    ("Title I schools will receive an extra $2 billion next year under the plan.", {}),
    ("Patients with type I diabetes were excluded from part I of the study.", {}),
    # The referent is inside the fact.
    ("UK inflation held at 3.8% in September, and that figure is nearly double the "
     "2% target.", {}),
    ("OpenAI said Astra solved ten open problems and later revised that claim to eight.", {}),
    # An episode or an interview is often the news itself.
    ("The episode was released on Netflix on Friday, two years after the last.", {}),
])
def test_a_fact_that_stands_alone_passes_references(text, kw):
    assert fact(text, [8], **kw).checks["references"]["ok"]


def test_references_is_blocking_but_not_required_of_stored_facts():
    from hyperfeed.checks.facts import BLOCKING_FACT_CHECKS, LATER_BLOCKING_FACT_CHECKS
    assert "references" in LATER_BLOCKING_FACT_CHECKS
    assert "references" not in BLOCKING_FACT_CHECKS


@pytest.mark.parametrize("text", [
    "I think the market will turn next year.",
    "The founder said that in 2019 I was wrong about the chips.",
    "Looking back, I wanted the arm to be cheaper.",
])
def test_a_first_person_i_before_a_verb_is_still_withheld(text):
    assert "references" in failed(fact(text, [8]))


# ------------------------------------------------------- credit_dropped

def test_a_redraft_may_not_drop_a_credit_the_source_still_shows():
    from hyperfeed.checks.facts import credit_dropped
    spans = {0: Span(0, "This article was published by Quanta."),
             1: Span(1, "The piece quotes James Maynard, who has won the Fields Medal, the highest "
                        "prize in mathematics, who said he has been soul-searching.")}
    old = Fact("f1", "James Maynard said he has been soul-searching.", "claim", [1],
               voice="speech", attribution="James Maynard")
    gone = Fact("f1", "Fields Medal winner James Maynard has been soul-searching.", "claim", [1],
                voice="none")
    assert credit_dropped(old, gone, spans)
    still = Fact("f1", "Robert Hart believes the field will change.", "claim", [1], voice="none")
    assert credit_dropped(Fact("f1", "x", "claim", [1], voice="speech",
                               attribution="Robert Hart"), still, spans)
    # Ars Technica's own appositive, credited to Apple: dropping it is the fix.
    ars = {1: Span(1, "Today, Apple announced two new chips: the M6, and the M5 Ultra, now the "
                      "most powerful chip in the lineup.")}
    was = Fact("f2", "Apple says the M5 Ultra is the most powerful chip.", "claim", [1],
               voice="speech", attribution="Apple")
    now = Fact("f2", "The M5 Ultra is the most powerful chip in the lineup.", "claim", [1],
               voice="none")
    assert credit_dropped(was, now, ars) is None
    moved = Fact("f2", "The M5 Ultra is the most powerful chip.", "claim", [1],
                 voice="publisher", attribution="Ars Technica")
    assert credit_dropped(was, moved, ars) is None
