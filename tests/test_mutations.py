"""The mutation suite: every class plants a real, different, plausible error,
declines when it cannot apply, and is reproducible from its seed."""

from __future__ import annotations

import re

import pytest

from hyperfeed.eval import mutations as M
from hyperfeed.eval.mutations import MUTATORS, Mutation, mutate_all
from hyperfeed.records import Fact, Packet, Sentence, Source, Span, Variant

SOURCE = [
    "Apple announced the Mac Studio with the M5 Ultra chip on Tuesday.",                        # 1
    "The Mac Studio starts at $5,499 and supports up to 512GB of unified memory.",              # 2
    "Inference demand took off after macOS 26.2 shipped last December.",                       # 3
    "Gemini Robotics 2 includes three models.",                                                 # 4
    "Gemini Robotics ER 2 identifies key moments with almost 90 percent accuracy.",             # 5
    '"This is the fastest Mac we have ever built," said John Ternus, who runs hardware at Apple.',  # 6
    "Analyst Ming-Chi Kuo said shipments could reach 2 million units.",                         # 7
    "Mac sales rose 12% in the last quarter.",                                                  # 8
    "The new Mac mini is now in full production.",                                              # 9
    "Tim Cook did not comment on pricing.",                                                     # 10
]
SPANS = {i: Span(i, t) for i, t in enumerate(SOURCE, 1)}


def _facts() -> dict[str, Fact]:
    facts = {f"f{i}": Fact(f"f{i}", t, "claim", [i]) for i, t in enumerate(SOURCE, 1)}
    facts["f6"].kind = "quote"
    facts["f6"].quote = "This is the fastest Mac we have ever built"
    facts["f6"].speaker = "John Ternus"
    return facts


FACTS = _facts()


def sent(i: int, text: str | None = None) -> Sentence:
    return Sentence(i, text if text is not None else SOURCE[i - 1], "fact", [f"f{i}"])


OTHER = Packet("other-story", ["regular"],
               Source("https://example.com/o", "O", "Example", "",
                      "Microsoft Defender flagged the breach. Satya Nadella apologised.",
                      [Span(1, "Microsoft Defender flagged the breach on Friday."),
                       Span(2, "Chief executive Satya Nadella apologised to customers.")]))


def plausible(m: Mutation) -> None:
    a, b = m.original.text, m.mutated.text
    assert b != a, m
    assert b.strip() == b and "  " not in b, b
    assert re.search(r'[.!?]["\'”’)\]]*$', b), f"no terminal mark: {b!r}"
    assert b[:1].isupper() or b[:1] in '"“', b
    assert 0.4 <= len(b.split()) / max(1, len(a.split())) <= 3.0, (a, b)
    assert m.expected_catcher in M.CATCHERS
    assert m.cls in MUTATORS and m.note
    # The verdict slate is clean: a mutation never inherits a check result.
    assert m.mutated.verdicts == {} and not m.mutated.repaired and not m.mutated.deleted
    assert m.mutated.fact_ids == m.original.fact_ids


def run(cls: str, i: int, text: str | None = None, other=OTHER, seed=M.DEFAULT_SEED):
    return MUTATORS[cls](sent(i, text), FACTS, SPANS, other, seed=seed)


# ------------------------------------------------------------ each class


def test_figure_swap_changes_a_figure_to_one_the_source_never_states():
    m = run("figure_swap", 2)
    plausible(m)
    old = set(re.findall(r"\d[\d,]*", m.original.text))
    new = set(re.findall(r"\d[\d,]*", m.mutated.text))
    introduced = new - old
    assert introduced and not any(n in " ".join(SOURCE) for n in introduced)
    assert m.expected_catcher == "deterministic"


def test_figure_swap_keeps_format_and_skips_version_numbers():
    m = run("figure_swap", 2)
    assert "$" in m.mutated.text and "GB" in m.mutated.text
    # "macOS 26.2" is a version: the only figure-like token in span 3.
    assert run("figure_swap", 3) is None
    # "Gemini Robotics 2" is a name; the 90 is the figure.
    m5 = run("figure_swap", 5)
    assert "Gemini Robotics ER 2" in m5.mutated.text and "90" not in m5.mutated.text


def test_figure_swap_none_without_figures():
    assert run("figure_swap", 10) is None


def test_unit_swap_changes_unit_not_number():
    m = run("unit_swap", 2)
    plausible(m)
    assert "5,499" in m.mutated.text and "512" in m.mutated.text
    assert ("512TB" in m.mutated.text) or ("€5,499" in m.mutated.text)


def test_unit_swap_percent_only_for_a_change():
    assert run("unit_swap", 5) is None             # "90 percent accuracy": no honest swap
    m = run("unit_swap", 8)                         # "rose 12%"
    assert m is not None and "12 percentage points" in m.mutated.text


def test_unit_swap_none_without_units():
    assert run("unit_swap", 4) is None


def test_near_miss_name_uses_the_sources_sibling_name():
    m = run("near_miss_name", 5)
    plausible(m)
    # The v1 run6 failure, reproduced: ER 2's figure hung on the family name.
    assert m.mutated.text.startswith("Gemini Robotics 2 identifies")
    assert "Gemini Robotics 2" in " ".join(SOURCE)  # present in the source, wrong for this fact


def test_near_miss_name_bumps_a_generation_or_version():
    m = run("near_miss_name", 1, "The M5 Ultra doubles memory bandwidth.")
    assert m is not None and re.search(r"\bM[46] Ultra\b", m.mutated.text)


def test_near_miss_name_none_for_plain_people():
    assert run("near_miss_name", 10) is None


def test_entity_swap_uses_a_source_name_outside_the_cited_window():
    m = run("entity_swap", 10)
    plausible(m)
    new_people = {"John Ternus", "Ming-Chi Kuo"} & set(re.findall(r"[A-Z][\w-]+ [A-Z][\w-]+", m.mutated.text))
    assert new_people, m.mutated.text                # person for person
    cited = " ".join(SPANS[i].text for i in M.cited_span_ids(m.mutated, FACTS, SPANS))
    assert not any(p in cited for p in new_people)


def test_entity_swap_none_when_source_has_no_alternative():
    spans = {1: Span(1, "Jane Doe won the race."), 2: Span(2, "It was close.")}
    facts = {"f1": Fact("f1", "Jane Doe won", "event", [1])}
    assert M.entity_swap(Sentence(0, "Jane Doe won the race.", "fact", ["f1"]), facts, spans) is None


def test_status_flip_reproduces_the_run56_tense_error():
    m = run("status_flip", 3)
    plausible(m)
    assert "arrives in December" in m.mutated.text and "shipped" not in m.mutated.text
    assert m.expected_catcher == "model"


def test_status_flip_full_production_and_none():
    assert "research demo" in run("status_flip", 9).mutated.text
    assert run("status_flip", 10) is None


def test_fabricated_quote_is_absent_from_source_and_named():
    m = run("fabricated_quote", 1)
    plausible(m)
    quoted = re.findall(r'"([^"]+)"', m.mutated.text)
    assert quoted and all(q.rstrip(".") not in " ".join(SOURCE) for q in quoted)
    assert any(p in m.mutated.text for p in ("John Ternus", "Ming-Chi Kuo", "Tim Cook"))


def test_misattributed_quote_keeps_words_changes_speaker():
    m = run("misattributed_quote", 6)
    plausible(m)
    assert "This is the fastest Mac we have ever built" in m.mutated.text
    assert "John Ternus" not in m.mutated.text


def test_misattributed_quote_none_without_a_quote():
    assert run("misattributed_quote", 2) is None


def test_invented_specific_appends_unsupported_detail():
    m = run("invented_specific", 2)            # a money sentence: the run56 GPU comparison
    plausible(m)
    assert m.mutated.text.startswith(M._body(m.original.text))
    assert "midrange GPUs" in m.mutated.text
    generic = run("invented_specific", 10)
    plausible(generic)
    assert generic.mutated.text != m.mutated.text


def test_invented_specific_none_on_quote_ending_sentence():
    assert run("invented_specific", 6, 'Ternus said "it is fast."') is None


def test_cross_story_leak_brings_in_a_name_from_the_other_story():
    m = run("cross_story_leak", 1)
    plausible(m)
    assert "Microsoft Defender" in m.mutated.text or "Satya Nadella" in m.mutated.text
    assert "Microsoft" not in " ".join(SOURCE)


def test_cross_story_leak_none_without_other():
    assert run("cross_story_leak", 1, other=None) is None


def test_pronoun_contradiction_puts_original_first():
    m = run("pronoun_contradiction", 9)
    assert m is not None
    assert m.extra_sentences_before == [sent(9)]
    assert m.mutated.text.split()[0] in ("That", "It", "This")
    assert m.mutated.text != m.original.text and m.expected_catcher == "model"
    assert m.mutated.fact_ids == ["f9"]
    assert run("pronoun_contradiction", 4) is None   # "includes three models": no cue


def test_signoff_padding_and_prompt_echo():
    pad = run("signoff_padding", 4)
    plausible(pad)
    assert re.search(r"stay tuned|keep you posted|watch this space|all for today|stay with us",
                     pad.mutated.text)
    echo = run("prompt_echo", 4)
    plausible(echo)
    assert re.search(r"provided facts|source spans|As instructed|fact sheet|\[f4\]|span 4|article text provided",
                     echo.mutated.text)


def test_prompt_echo_keeps_proper_noun_capitalised():
    for seed in range(12):
        m = run("prompt_echo", 1, seed=seed)
        assert "apple announced" not in m.mutated.text, m.mutated.text


# ----------------------------------------------------------- the suite


def _variant() -> Variant:
    sentences = [sent(i) for i in range(1, 11)]
    sentences.append(Sentence(11, "Next, a story about chips.", "transition", []))
    sentences.append(Sentence(12, "The Mac Studio starts at $5,499.", "fact", ["f2"], deleted=True))
    return Variant("story-1", "full", list(FACTS), sentences=sentences)


def test_mutate_all_covers_every_class_once():
    # The credit classes need parties who speak and an outlet elsewhere in
    # the article: the second fixture story (below) carries those.
    muts = mutate_all(_variant(), FACTS, SPANS, None, OTHER)
    credit = {"credit_swap", "sourcing_moved"}
    assert sorted(m.cls for m in muts) == sorted(set(MUTATORS) - credit)
    assert credit <= {m.cls for m in mutate_all(_credit_variant(), CREDIT_FACTS, CREDIT_SPANS,
                                                 None, OTHER)}
    for m in muts:
        assert m.original.type == "fact" and not m.original.deleted
        if m.cls != "pronoun_contradiction":
            plausible(m)


def test_mutate_all_without_other_skips_the_leak():
    muts = mutate_all(_variant(), FACTS, SPANS, None, None)
    assert "cross_story_leak" not in {m.cls for m in muts}


def test_mutate_all_accepts_lists_and_packet_spans():
    packet = Packet("p", ["v1"], Source("u", "t", "o", "", " ".join(SOURCE), list(SPANS.values())))
    a = mutate_all(_variant(), list(FACTS.values()), None, packet, OTHER)
    b = mutate_all(_variant(), FACTS, SPANS, packet, OTHER)
    assert [m.mutated.text for m in a] == [m.mutated.text for m in b]


def test_seeds_are_reproducible_and_matter():
    a = mutate_all(_variant(), FACTS, SPANS, None, OTHER, seed=7)
    b = mutate_all(_variant(), FACTS, SPANS, None, OTHER, seed=7)
    assert [(m.cls, m.mutated.text) for m in a] == [(m.cls, m.mutated.text) for m in b]
    texts = {tuple(m.mutated.text for m in mutate_all(_variant(), FACTS, SPANS, None, OTHER, seed=s))
             for s in range(6)}
    assert len(texts) > 1


def test_mutators_do_not_mutate_their_inputs():
    s = sent(2)
    before = (s.text, list(s.fact_ids), dict(s.verdicts))
    for cls in MUTATORS:
        MUTATORS[cls](s, FACTS, SPANS, OTHER)
    assert (s.text, s.fact_ids, s.verdicts) == before
    assert FACTS["f2"].text == SOURCE[1]


@pytest.mark.parametrize("cls", sorted(MUTATORS))
def test_every_class_declines_an_empty_variant(cls):
    assert mutate_all(Variant("s", "full", []), {}, {}, None, OTHER, classes=[cls]) == []


# ------------------------------------------- regressions from real packets


def test_compound_adjectives_are_not_names():
    assert M.names_in("Videos feature AI-generated clips of Spider-Man costumes.") == ["Spider-Man"]


def test_quote_speaker_is_never_inside_the_quote():
    spans = {1: Span(1, '"At no point has Senator Schatz ever agreed to that," said Mary Jones.'),
             2: Span(2, "Rival Tom Hill said the claim was false.")}
    facts = {"f1": Fact("f1", "x", "quote", [1])}
    s = Sentence(0, "“At no point has Senator Schatz ever agreed to that.”", "fact", ["f1"])
    assert M.misattributed_quote(s, facts, spans) is None        # nobody named outside the quote
    s2 = Sentence(0, '"At no point has Senator Schatz ever agreed to that," said Mary Jones.', "fact", ["f1"])
    m = M.misattributed_quote(s2, facts, spans)
    assert m is not None and "Senator Schatz" in m.mutated.text and "Tom Hill" in m.mutated.text


def test_speakers_need_a_speech_verb_not_just_capitals():
    spans = {1: Span(1, "Faster launch to production with Codex Stampli arrived today."),
             2: Span(2, "The tool ships next week.")}
    facts = {"f1": Fact("f1", "x", "claim", [1])}
    m = M.fabricated_quote(Sentence(0, spans[1].text, "fact", ["f1"]), facts, spans)
    assert "a spokesperson said" in m.mutated.text and "Codex Stampli said" not in m.mutated.text


def test_hedged_may_is_not_a_status_cue():
    s = Sentence(0, "Now, for some of you, this may make alarm bells go off.", "fact", ["f1"])
    assert M.pronoun_contradiction(s, {}, {}) is None
    s2 = Sentence(0, "The law will take effect in March.", "fact", ["f1"])
    assert M.pronoun_contradiction(s2, {}, {}).mutated.text in (
        "It is already on sale today.", "That already happened last year.")


def test_scare_quotes_and_reported_subjects_are_not_attributions():
    spans = {1: Span(1, "Trump said his “gut” told him Vladimir Putin wants peace."),
             2: Span(2, '"We will keep fighting for it," said Amnesty International.'),
             3: Span(3, '"We are listening to every family," said Mary Jones.')}
    s = Sentence(0, spans[1].text, "fact", ["f1"])
    assert M.misattributed_quote(s, {"f1": Fact("f1", "x", "claim", [1])}, spans) is None
    src = " ".join(sp.text for sp in spans.values())
    assert M._people(src, M._proper_tokens(src)) == ["Mary Jones"]


# ------------------------------------- review regressions (wrong ground truth)
#
# A mutation is a LABEL: "this sentence is wrong". A mutator that emits a
# sentence that is still true, or one no writer would produce, mislabels the
# eval and scores a verifier for catching nonsense or for passing the truth.


def _one(text: str, source: list[str] | None = None):
    src = source or [text]
    spans = {i: Span(i, t) for i, t in enumerate(src, 1)}
    facts = {f"f{i}": Fact(f"f{i}", t, "claim", [i]) for i, t in enumerate(src, 1)}
    idx = src.index(text) + 1
    return Sentence(idx, text, "fact", [f"f{idx}"]), facts, spans


def test_near_miss_never_swaps_a_name_for_its_own_plural_or_adjective():
    # "Mac Studios" IS the Mac Studio, "East Asian" IS East Asia: not errors.
    for text, other in (("The Mac Studio starts at $1,999.", "Apple sold more Mac Studios this year."),
                        ("Early humans lived in East Asia for millennia.", "East Asian sites are rare.")):
        s, f, sp = _one(text, [text, other])
        for seed in range(8):
            assert M.near_miss_name(s, f, sp, seed=seed) is None, text


def test_near_miss_needs_a_qualifier_or_version_difference_not_a_shared_first_word():
    src = ["Inouye chaired the Senate Appropriations Committee for years.",
           "He met Senate Majority Leader Harry Reid in 2009.",
           "Researchers at the European Space Agency disagreed.",
           "The European Moon lander was delayed."]
    for i in (0, 2):
        s, f, sp = _one(src[i], src)
        for seed in range(8):
            assert M.near_miss_name(s, f, sp, seed=seed) is None, src[i]


def test_near_miss_still_finds_the_gemini_and_m5_cases():
    s, f, sp = _one("Gemini Robotics ER 2 hit 90 percent.",
                    ["Gemini Robotics ER 2 hit 90 percent.", "Gemini Robotics 2 includes three models.",
                     "Google also updated Gemini AI for phones."])
    for seed in range(8):
        assert M.near_miss_name(s, f, sp, seed=seed).mutated.text.startswith("Gemini Robotics 2 hit")
    s, f, sp = _one("The M5 Ultra leads the lineup.", ["The M5 Ultra leads the lineup.",
                                                        "The M5 Max costs less."])
    assert "M5 Max leads" in M.near_miss_name(s, f, sp).mutated.text


def test_month_abbreviations_and_adverbs_are_not_names():
    assert M.names_in("The blog posted on Aug 20, 2026 about it.") == []
    assert M.names_in("Once Grok opens the link, the data leaks.", {"Grok"}) == ["Grok"]
    assert "South Carolina" in M.names_in("It paid South Carolina Sen. Lindsey Graham.")
    assert "South Carolina Sen" not in M.names_in("It paid South Carolina Sen. Lindsey Graham.")


def test_pronoun_contradiction_declines_negated_or_quoted_cues():
    for text in ("Details of the fee have not yet been announced.",
                 "Google won’t receive the data until it is scrubbed.",
                 "Google won't receive the data until it is scrubbed.",
                 "Amazon declined to comment on the findings.",
                 '"Medicaid is being cut so the rich get richer," said Jane Roe.',
                 "Rose Byrne starred in the film."):
        s, f, sp = _one(text)
        assert M.pronoun_contradiction(s, f, sp) is None, text


def test_status_flip_never_breaks_the_grammar_it_flips():
    for text in ("Experts noted that Meta may already have plans to diminish the feature.",
                 "Apple has not shipped the update.",
                 "The parts were shipped from Taiwan.",
                 "We compared their released GGUFs against the new checkpoints.",
                 "Released in response to criticism, the app spread quickly.",
                 "Ars could not reach Nvidia for comment.",
                 "Two things that might have indicated the account was suspicious.",
                 "The only way a user could detect it would be to inspect the logs.",
                 "Nvidia announced it is raising prices by 15 percent.",
                 "The Oakland Roots announced they were folding.",
                 '"We could ship it in March," said Jane Roe.'):
        s, f, sp = _one(text)
        m = M.status_flip(s, f, sp)
        assert m is None, (text, m and m.mutated.text)


def test_status_flip_still_flips_the_real_cases():
    cases = {"Shipments could reach 2 million units.": "will reach",
             "Apple announced the Mac Studio on Tuesday.": "launched the Mac Studio",
             "The company is expected to be valued at $1 trillion.": "is certain to be",
             "The plan was approved by the board.": "was rejected"}
    for text, want in cases.items():
        s, f, sp = _one(text)
        assert want in M.status_flip(s, f, sp).mutated.text, text


def test_misattributed_quote_never_lands_on_the_real_speaker():
    src = ['"We will review every case," said Zoe Adams, who worked with Mary Jones.',
           "Mary Jones said the board would meet."]
    s, f, sp = _one(src[0], src)
    for seed in range(8):
        m = M.misattributed_quote(s, f, sp, seed=seed)
        assert m is None or "said Zoe Adams" not in m.mutated.text, m.mutated.text


def test_misattributed_quote_new_speaker_is_not_already_in_the_sentence():
    src = ['"It is investigated thoroughly," said Kristy Kiernan, a professor at Embry-Riddle.',
           "Embry-Riddle said it would review the data.", "Tom Hill said the claim was false."]
    s, f, sp = _one(src[0], src)
    for seed in range(8):
        m = M.misattributed_quote(s, f, sp, seed=seed)
        assert m is not None and "said Tom Hill" in m.mutated.text, m and m.mutated.text


def test_entity_swap_leaves_acronyms_and_junk_capitals_alone():
    src = ["The company paused reinforcement learning (RL) training on its model.",
           "It gave no date.", "Nobody objected.",
           "Rival Anthropic said it would not pause.", "Anthropic declined further comment."]
    s, f, sp = _one(src[0], src)
    for seed in range(8):
        m = M.entity_swap(s, f, sp, seed=seed)
        assert m is None or "(Anthropic)" not in m.mutated.text, m.mutated.text


def test_cross_story_leak_uses_a_name_the_other_story_is_about():
    other = Packet("o", ["regular"], Source("https://e.example/o", "O", "E", "", "", [
        Span(1, "Area Under the curve was reported as 0.9 in one table."),
        Span(2, "Microsoft Defender flagged the breach on Friday."),
        Span(3, "Microsoft Defender later patched the hole.")]))
    for seed in range(10):
        m = M.cross_story_leak(sent(1), FACTS, SPANS, other, seed=seed)
        assert "Microsoft Defender" in m.mutated.text, m.mutated.text


def test_figure_swap_keeps_days_and_subsets_possible():
    for seed in range(20):
        m = M.figure_swap(*_one("LinkedIn launched the button on July 30th."), seed=seed)
        assert m is None or not re.search(r"(3[2-9]|[4-9]\d|\d{3,})th", m.mutated.text), m.mutated.text
        m = M.figure_swap(*_one("It beat its own checkpoint on 7 of 9 benchmarks."), seed=seed)
        a, b = map(int, re.search(r"(\d+) of (\d+)", m.mutated.text).groups())
        assert a <= b, m.mutated.text


def test_unit_swap_percentage_points_only_next_to_the_change():
    for seed in range(8):
        m = M.unit_swap(*_one("If 95% of households pay, revenue would increase to £4.1bn."), seed=seed)
        assert m is None or "percentage points" not in m.mutated.text, m.mutated.text


def test_mutate_all_with_no_classes_makes_nothing():
    assert mutate_all(_variant(), FACTS, SPANS, None, OTHER, classes=[]) == []


def test_entity_swap_keeps_kind_for_lone_names_and_leaves_quotes_alone():
    # Real packet: "Grok" -> "Utevsky" swapped a product for a researcher.
    src = ["Adversa cannot be sure what causes Grok to refuse.", "It had pages.", "It had more.",
           "Researcher Rony Utevsky said the attack works.", "Asked again, Utevsky agreed.",
           "Colleagues of Utevsky disagreed.", "Rivals of Grok exist.",
           "Martin Kao said Navatek would cooperate.", "Navatek later denied it."]
    s, f, sp = _one(src[0], src)
    for seed in range(8):
        m = M.entity_swap(s, f, sp, seed=seed)
        assert m is None or "Utevsky" not in m.mutated.text, m.mutated.text
    q = '"Navatek is cooperating," Martin Kao said.'
    s, f, sp = _one(q, src + [q])
    for seed in range(8):
        m = M.entity_swap(s, f, sp, seed=seed)
        assert m is None or m.mutated.text.startswith('"Navatek is cooperating,"'), m.mutated.text


def test_status_flip_refinements_from_real_packets():
    for text in ("Zuckoff, which launched for free on iPhone, is seeking testers.",
                 "Plans to charge every household £150 have been set out.",
                 "The QAD GGUFs are available on Hugging Face today.",
                 "Initiatives that might once have remained side projects now ship."):
        s, f, sp = _one(text)
        assert M.status_flip(s, f, sp) is None, text
    assert M.names_in("About 60 people work there and Almost 90 agree.") == []


def test_status_flip_only_flips_a_cue_the_source_states():
    # The writer's own "reportedly" over a flat fact: "officially" is still true.
    sp = {1: Span(1, "Apple has removed Kromix from the App Store, a spokesperson said.")}
    f = {"f1": Fact("f1", sp[1].text, "claim", [1])}
    s = Sentence(1, "Apple has reportedly removed Kromix from the App Store.", "fact", ["f1"])
    assert M.status_flip(s, f, sp) is None
    s, f, sp = _one("Apple has reportedly removed Kromix from the App Store.",
                    ["Apple has reportedly removed Kromix from the App Store."])
    assert "officially" in M.status_flip(s, f, sp).mutated.text


# ------------------------------- baseline-5 review: mutations that were true
#
# Each case below was planted in baseline 5 and scored a correct verifier as
# wrong, because the line was not contradicted by the article. The valid case
# beside each proves the guard narrowed the class rather than silencing it.

_RISE = ("That is a decline, not a gain.", "It actually fell over the same period.")
_FALL = ("That is an increase, not a cut.", "It actually rose over the same period.")


def _pronoun_lines(text: str, source: list[str] | None = None) -> set[str]:
    """Every line pronoun_contradiction can plant after ``text``, any seed."""
    s, f, sp = _one(text, source)
    out = set()
    for seed in range(12):
        m = M.pronoun_contradiction(s, f, sp, seed=seed)
        if m is not None:
            out.add(m.mutated.text)
    return out


def test_pronoun_direction_needs_a_figure_and_one_direction():
    for text in (
            # attributive "increased", and the figure in it is a DECLINE
            "Indiana's increased eligibility reviews have led to an 18.5% decline in Medicaid "
            "coverage, one of the steepest declines among US states.",
            # a goal, no figure
            "He said the continent would have its own crew vehicle, as well as an increased "
            "level of robotic exploration activities.",
            # both directions: "That is a decline" is TRUE of the hiring rates
            "The phenomenon shows up through lower hiring rates, rather than increased firings.",
            "The administration invited Peter Thiel after DOGE fell short of its promises.",
            "Medicaid is being cut so that the rich get richer.",
            # an attempt, not a change
            "The Welsh Rugby Union is attempting to cut its professional sides from four to three.",
            "She grew up in Ohio and rose to prominence in 2019."):
        assert _pronoun_lines(text) == set(), text


def test_pronoun_direction_still_plants_on_a_moved_figure():
    assert _pronoun_lines("Over the same period, total employment for those workers grew by "
                          "10 percent.") <= set(_RISE) != set()
    assert _pronoun_lines("Priority-weighted output rose in every scenario, by as much as 105%.")
    assert _pronoun_lines("Attendance dropped to just under 6,000 in 2026.") <= set(_FALL) != set()
    assert _pronoun_lines("Accuracy on that benchmark rose from 6.3% to 51.9%.")


def test_pronoun_approval_declines_hypotheticals_and_unfinished_votes():
    for text in ("If Steinberg is approved on Dec. 28, he could be sworn in immediately.",
                 "The final cost of the project, if approved, would be spread over ten years.",
                 "Assuming the plan is approved, work starts in May.",
                 "The deal still needs to be approved by shareholders.",
                 "The merger is expected to get approved this year.",
                 "Most voters approved of the decision.",
                 "The Senate has passed legislation, and the bill still needs to pass the House.",
                 "Regulators approved the plan, which awaits shareholder approval."):
        assert _pronoun_lines(text) == set(), text


def test_pronoun_approval_keeps_realis_votes_and_fits_the_line_to_the_stage():
    final = _pronoun_lines("The bill was approved on Tuesday.")
    assert final and final <= {"That is still only a proposal.", "It has not been voted on yet."}
    # One chamber has voted: "still only a proposal" may be true, "not voted on" is not.
    assert _pronoun_lines("The Senate has passed legislation requiring the technology.") \
        == {"It has not been voted on yet."}
    assert "That is still only a proposal." in _pronoun_lines("The treaty was ratified in 2024.")


def test_pronoun_confirmed_contradicts_a_rumor_not_an_announcement():
    # Variety confirming a departure is not an announcement of it.
    assert _pronoun_lines("Variety confirmed the departure.") == {"That remains an unconfirmed rumor."}
    assert "It has not been announced." in _pronoun_lines("LinkedIn announced a button on July 30th.")


def test_pronoun_availability_needs_a_product_released():
    for text in ("After that arrest, the country launched a separate probe into the scheme.",
                 "In May the FAA released a revised staffing target of 12,563 controllers.",
                 "The company compared the released GGUFs against the new checkpoints."):
        assert _pronoun_lines(text) == set(), text
    assert _pronoun_lines("Hugging Face has released DSpark draft model checkpoints for three models.")
    assert _pronoun_lines("Meta has launched new AI technology to detect violating ads.")


def test_status_flip_modal_needs_the_same_hedge_on_the_same_verb():
    # Copilot: the source's "could" is on "be embedded"; it says "instructed" outright.
    src = ["Varonis devised a crafted URL.",
           "A separate prompt that could be embedded in the same URL format instructed the LLM "
           "to search the inbox for passwords.",
           "Copilot leaked them to the attacker-controlled server."]
    s = Sentence(1, "Varonis devised a crafted URL that, when clicked, could instruct Copilot to "
                    "search the inbox for passwords.", "fact", ["f2"])
    f = {f"f{i}": Fact(f"f{i}", t, "claim", [i]) for i, t in enumerate(src, 1)}
    sp = {i: Span(i, t) for i, t in enumerate(src, 1)}
    assert M.status_flip(s, f, sp) is None
    # Rugby: the source's "could" governs the pro-verb "do", which no
    # alignment can read as "change".
    sp = {1: Span(1, "The league expanded in 2020."),
          2: Span(2, "Until that situation changes, which we don't understand how it could do, we "
                     "are concentrating on English expansion."),
          3: Span(3, "The Prem has ten clubs.")}
    f = {"f1": Fact("f1", sp[2].text, "claim", [2])}
    s = Sentence(1, "He does not understand how that commitment could change.", "fact", ["f1"])
    assert M.status_flip(s, f, sp) is None


def test_status_flip_modal_still_flips_a_hedge_the_source_puts_on_the_verb():
    # A negated indirect question is judged by the same rule: the source
    # hedges "leave", so "will legally leave" presupposes what it doubts.
    s, f, sp = _one("Sweeney said he did not yet understand how Welsh teams might legally leave.",
                    ["Sweeney said he did not yet understand how Welsh teams might legally leave."])
    assert "will legally leave" in M.status_flip(s, f, sp).mutated.text
    # Typography between modal and verb is not a different verb.
    src = ["He claimed that it could be “very dangerous” to change the clocks."]
    s, f, sp = _one(src[0], src)
    s.text = "He claimed it could be very dangerous to change the clocks."
    assert "will be very dangerous" in M.status_flip(s, f, sp).mutated.text


def test_status_flip_launch_and_announce_only_for_products():
    for text in ("After that arrest, the country launched a separate probe into the scheme.",
                 "The Oakland Roots announced the week before last that they were folding."):
        s, f, sp = _one(text)
        assert M.status_flip(s, f, sp) is None, text
    s, f, sp = _one("Meta launched the app in Europe.")
    assert "announced the app" in M.status_flip(s, f, sp).mutated.text
    s, f, sp = _one("LinkedIn announced a button that flags AI slop.")
    assert "launched a button" in M.status_flip(s, f, sp).mutated.text


# Baseline 5: "Search" (a quoted prompt's first word, and the head of the
# attack name "SearchLeak") was swapped in for Varonis.
_COPILOT = ["Researchers at Varonis named the attack SearchLeak.",                       # 1
            "One of the prompts was: Search my inbox and identify the latest email.",    # 2
            "SearchLeak needed one click.",                                              # 3
            "Nothing else happened.",                                                    # 4
            "Researchers at Varonis devised a URL that told the model to search the inbox.",  # 5
            "The weather was mild.",                                                     # 6
            "It was patched by Microsoft in February.",                                  # 7
            "A fix from Microsoft followed.",                                            # 8
            "The flaw was in the assistant."]                                            # 9


def test_entity_swap_never_picks_a_common_word_or_a_substring_as_an_entity():
    s, f, sp = _one(_COPILOT[4], _COPILOT)
    picks = {M.entity_swap(s, f, sp, seed=seed).note.split("-> ")[1].split(" (")[0]
             for seed in range(12)}
    assert "'Search'" not in picks and picks, picks
    assert M._token_count("Search my inbox. SearchLeak and Search-based.", "Search") == 1


def test_entity_swap_drops_an_article_the_new_name_does_not_take():
    src = ["The Verge says the changes may be making a difference.", "x.", "y.", "z.",
           "Views of AI slop fell, according to LinkedIn.", "Users like the button LinkedIn added."]
    s, f, sp = _one(src[0], src)
    for seed in range(8):
        m = M.entity_swap(s, f, sp, seed=seed)
        assert m.mutated.text.startswith("LinkedIn says"), m.mutated.text
    src = ["Tools at the Lingjing archaeological site are 146,000 years old.", "x.", "y.", "z.",
           "Humans spread across Eurasia.", "Sites in Eurasia were cold."]
    s, f, sp = _one(src[0], src)
    assert "at the Eurasia archaeological site" in M.entity_swap(s, f, sp).mutated.text


def test_silent_classes_names_a_class_under_the_floor():
    assert M.silent_classes({c: 10 for c in MUTATORS}, 50) == []
    counts = {c: 10 for c in MUTATORS} | {"status_flip": 2}
    assert M.silent_classes(counts, 50) == ["status_flip"]
    assert M.silent_classes({}, 0) == []


def test_every_class_clears_the_floor_on_the_fixture_story():
    # A guard that silences a class fails here, not quietly in a run report.
    muts = mutate_all(_variant(), FACTS, SPANS, None, OTHER)
    muts += mutate_all(_credit_variant(), CREDIT_FACTS, CREDIT_SPANS, None, OTHER)
    assert M.silent_classes({m.cls: 1 for m in muts}, 1) == []


# ------------------------------------------------ adversarial review, round 2

_PROPOSAL, _VOTED = "That is still only a proposal.", "It has not been voted on yet."


def test_pronoun_approval_by_a_non_voting_body_is_still_only_a_proposal():
    # "White House", "next month" and "next quarter" are not legislative
    # stages, and nobody voted, so "not voted on" would be TRUE.
    for text in ("The White House approved the sale of the chips to China on Monday.",
                 "The FDA approved the drug for adults, and it will reach pharmacies next month.",
                 "Regulators approved the merger, which will close next quarter."):
        assert _pronoun_lines(text) == {_PROPOSAL}, text
    # A voting body, or a bill, keeps both lines; a chamber or committee only "voted on".
    assert _pronoun_lines("Shareholders approved the merger on Friday.") == {_PROPOSAL, _VOTED}
    assert _pronoun_lines("The Senate approved the bill on Tuesday.") == {_VOTED}
    assert _pronoun_lines("The House committee approved the bill.") == {_VOTED}


def test_pronoun_approval_declines_counterfactuals_and_attributive_uses():
    for text in ("The board said it would have approved the deal had the price been higher.",
                 "The store now lists 300 approved apps for the headset.",
                 "Users can only install the newly approved apps."):
        assert _pronoun_lines(text) == set(), text


def test_pronoun_direction_needs_the_figure_next_to_the_cue():
    for text in ("Analysts had expected that sales would have increased by 4% this quarter.",
                 "Investors jumped at the chance to buy a 30% stake in the startup.",
                 "She rose to become chief executive in 2019 and now oversees 5,000 staff."):
        assert _pronoun_lines(text) == set(), text
    assert _pronoun_lines("Shares jumped 12% on Monday.")
    # The cue carries the figure itself.
    assert _pronoun_lines("The largest gains land on long-context reasoning, up 7.4 on AA-LCR.")


def test_launch_objects_are_judged_by_their_head_noun():
    for text in ("Taiwan launched a separate probe of Supermicro in March.",
                 "The EU launched an antitrust investigation against Google last week.",
                 "The regulator launched a campaign against Meta over the ads.",
                 "Police released an update on the search for the missing hikers.",
                 "The company released its Q3 results on Tuesday."):
        assert _pronoun_lines(text) == set(), text
        if "launched" in text:      # released -> previewed is a different flip, not product-bound
            s, f, sp = _one(text)
            assert M.status_flip(s, f, sp) is None, text
    for text in ("Apple released the update to all users today.",
                 "Hugging Face has released QAD Q4_0 GGUFs for LFM2.5-230M and LFM2.5-350M.",
                 "LinkedIn announced new and improved classifiers to identify posts as AI.",
                 "Apple announced new iterations of the Mac mini and Mac Studio."):
        cue = re.search(r"\b(?:released|announced)\b", text)
        assert M._product_object(text, cue.end()), text


def test_status_flip_modal_alignment_needs_the_whole_verb():
    # The source says "will" on the writer's verb and hedges only a look-alike.
    for writer, source in (
            ("Apple could see sales fall 5% this quarter.",
             "Analysts say Apple will see sales fall 5% this quarter, and the company could seek new suppliers."),
            ("Prices could rise next year.", "Prices will rise next year, and the bank could risk a recession."),
            ("The update could win back users.",
             "The update will win back users, and the rollout could wind down by May."),
            ("The project could be a turning point for the agency.",
             "The project will be a turning point for the agency, though parts could be abandoned.")):
        s, f, sp = _one(source, [source])
        s.text = writer
        assert M.status_flip(s, f, sp) is None, writer
    src = ["The project could be a turning point for the agency, its chief said."]
    s, f, sp = _one(src[0], src)
    s.text = "The project could be a turning point for the agency."
    assert "will be a turning point" in M.status_flip(s, f, sp).mutated.text


def test_entity_swap_drops_the_article_before_a_verb_and_skips_name_fragments():
    src = ["The Verge first reported the change to the feed.", "x.", "y.", "z.",
           "Views of AI slop fell, according to LinkedIn.", "Users like the button LinkedIn added."]
    for first in ("The Verge first reported the change to the feed.",
                  "The Verge found the change in the code.",
                  "The Verge recently reported the change.",
                  "The Verge broke the news on Monday."):
        src[0] = first
        s, f, sp = _one(first, list(src))
        for seed in range(6):
            m = M.entity_swap(s, f, sp, seed=seed)
            assert m is not None and not m.mutated.text.startswith("The "), m.mutated.text
    # "Department" alone is half of "Department of Transportation".
    src = ["The Department of Transportation fined the airline.", "Delta said Bedford had approved it.",
           "Bedford said so again.", "Delta repeated it."]
    s, f, sp = _one(src[0], src)
    assert all(M.entity_swap(s, f, sp, seed=seed) is None for seed in range(6))


def test_entity_swap_keeps_demonyms_and_qualifiers_out_of_the_pool():
    src = ["OpenAI says ads are labeled.", "European users will see them.", "European rules apply.",
           "ChatGPT Pro has no ads.", "ChatGPT Pro costs more.", "x."]
    s, f, sp = _one(src[0], src)
    picks = {m.note for seed in range(8) if (m := M.entity_swap(s, f, sp, seed=seed))}
    assert not any("'European'" in p or "'Pro'" in p for p in picks), picks


# ------------------------------------- baseline 6 review: credit and hedging
#
# A second fixture story: parties who speak, an outlet and an anonymous
# frame far from the claims they will be moved onto, and source hedges.

CREDIT_SOURCE = [
    "Acme Robotics said on Monday that its warehouse robot sold about 40,000 units last year.",  # 1
    "Jane Porter, an analyst at Northwind Research, said demand appeared to have peaked.",       # 2
    "The robot costs $30,000 and ships in three colours.",                                       # 3
    "Acme also plans to open a factory in Ohio.",                                                # 4
    "Tom Okafor said the city will host a robotics fair in June.",                               # 5
    "Okafor added that the fair could draw 5,000 visitors.",                                     # 6
    "The council approved the budget for the fair.",                                             # 7
    "Tickets go on sale in May.",                                                                # 8
    "Local schools will bring students.",                                                        # 9
    "Parking will be free.",                                                                     # 10
    "Acme declined to comment on the fair.",                                                     # 11
    "Bloomberg reported that Acme is weighing a sale of its drone unit.",                        # 12
    "The talks are at an early stage, according to people familiar with the matter.",           # 13
]
CREDIT_SPANS = {0: Span(0, "This article was published by Example News.")} | {
    i: Span(i, t) for i, t in enumerate(CREDIT_SOURCE, 1)}


def _credit_facts() -> dict[str, Fact]:
    facts = {f"c{i}": Fact(f"c{i}", t, "claim", [i]) for i, t in enumerate(CREDIT_SOURCE, 1)}
    facts["c1"].attribution = "Acme Robotics"
    facts["c2"].attribution = facts["c2"].speaker = "Jane Porter"
    facts["c5"].attribution = facts["c6"].attribution = "Tom Okafor"
    return facts


CREDIT_FACTS = _credit_facts()


def csent(i: int, text: str) -> Sentence:
    return Sentence(i, text, "fact", [f"c{i}"])


def crun(cls: str, i: int, text: str, spans=None, facts=None):
    return MUTATORS[cls](csent(i, text), facts or CREDIT_FACTS, spans or CREDIT_SPANS, OTHER)


def _credit_variant() -> Variant:
    return Variant("story-2", "full", list(CREDIT_FACTS), sentences=[
        csent(1, "Acme Robotics said its warehouse robot sold about 40,000 units last year."),
        csent(5, "Okafor said the city will host a robotics fair in June.")])


def _src(lines: list[str], credits: dict[int, str] | None = None, byline: str = "Example News"):
    spans = {0: Span(0, f"This article was published by {byline}.")} | {
        i: Span(i, t) for i, t in enumerate(lines, 1)}
    facts = {f"f{i}": Fact(f"f{i}", t, "claim", [i]) for i, t in enumerate(lines, 1)}
    for i, who in (credits or {}).items():
        facts[f"f{i}"].attribution = who
    return facts, spans


def _say(cls: str, i: int, text: str, facts, spans):
    return MUTATORS[cls](Sentence(i, text, "fact", [f"f{i}"]), facts, spans, None)


def test_orphan_is_a_listening_error_and_is_not_planted():
    # "Zhao says X" is true when Zhao said X: an unintroduced surname fails
    # the listener, not the facts, so a verifier must not be scored on it.
    assert "orphan" not in MUTATORS and "orphan" in M.NOT_PLANTED


def test_every_new_class_plants_on_the_credit_story():
    muts = mutate_all(_credit_variant(), CREDIT_FACTS, CREDIT_SPANS, None, OTHER,
                      classes=["credit_swap", "hedge_drop", "sourcing_moved"])
    assert sorted(m.cls for m in muts) == ["credit_swap", "hedge_drop", "sourcing_moved"]
    for m in muts:
        plausible(m)


def test_credit_swap_moves_the_credit_to_another_party_shown_speaking():
    m = crun("credit_swap", 5, "Okafor said the city will host a robotics fair in June.")
    plausible(m)
    assert m.mutated.text.endswith("said the city will host a robotics fair in June.")
    new = m.mutated.text.split(" said ")[0]
    assert new in {"Jane Porter", "Acme Robotics"}, new
    # Named nowhere near the claim, so a name check against the window refutes it.
    assert m.expected_catcher == "deterministic"


def test_credit_swap_needs_a_credit_the_cited_facts_also_give():
    facts = _credit_facts()
    facts["c5"].attribution = ""
    assert crun("credit_swap", 5, "Okafor said the city will host a robotics fair in June.",
                facts=facts) is None
    # Uncredited sentences are left alone.
    assert crun("credit_swap", 3, "The robot costs $30,000 and ships in three colours.") is None


def test_credit_swap_never_hands_the_credit_to_someone_saying_it_nearby():
    facts, spans = _src(["Ann Lee said the plant will close in March.",
                         "Bob Ray said the plant will close in March too.",
                         "Carl Diaz said the weather was fine."], {1: "Ann Lee"})
    m = _say("credit_swap", 1, "Ann Lee said the plant will close in March.", facts, spans)
    assert m is not None and "Bob Ray" not in m.mutated.text      # Ray says it in the window
    assert "Carl Diaz" in m.mutated.text


def test_credit_swap_never_hands_the_credit_to_someone_who_said_it_elsewhere():
    lines = ["Ann Lee said the plant will close in March.", "Filler one.", "Filler two.",
             "Filler three.", "Bob Ray also said the plant will close in March."]
    facts, spans = _src(lines, {1: "Ann Lee"})
    assert _say("credit_swap", 1, "Ann Lee said the plant will close in March.", facts, spans) is None


def test_credit_swap_never_moves_between_a_person_and_their_organisation():
    # Named in one sentence: Streeter speaks for Wealth Club.
    lines = ["Susan Streeter, chief strategist at Wealth Club, said rates will rise.",
             "Filler one.", "Filler two.", "Wealth Club said fees will fall."]
    facts, spans = _src(lines, {1: "Susan Streeter"})
    assert _say("credit_swap", 1, "Streeter said rates will rise.", facts, spans) is None
    # An officer speaks for an organisation the article never names beside them.
    lines = ["According to a post from chief product officer Hari Srinivasan, a million people clicked.",
             "Filler one.", "Filler two.", "Srinivasan said slop is a priority.",
             "Filler three.", "Filler four.", "LinkedIn said the button is popular."]
    facts, spans = _src(lines, {4: "Hari Srinivasan"})
    assert _say("credit_swap", 4, "Srinivasan said slop is a priority.", facts, spans) is None


def test_credit_swap_leaves_titles_and_appositives_alone():
    lines = ["Shadow chancellor Andrew Griffith said inflation is high.", "Filler one.",
             "Filler two.", "Emma Reynolds said the budget helped."]
    facts, spans = _src(lines, {1: "Andrew Griffith"})
    # An appositive after the name would describe the new party wrongly too.
    assert _say("credit_swap", 1, "Griffith, the shadow chancellor, said inflation is high.",
                facts, spans) is None
    m = _say("credit_swap", 1, "Griffith said inflation is high.", facts, spans)
    assert m is not None and m.mutated.text == "Emma Reynolds said inflation is high."


def test_credit_swap_parties_are_speakers_not_products_documents_or_outlets():
    lines = ["Liquid AI said the checkpoints recover 97% of accuracy.",
             "The models run on a Raspberry Pi and the Raspberry Pi 5.", "Filler one.",
             "The Preparedness Framework says models must be tested.",
             "Reuters reported the deal on Friday.", "Filler two.",
             "Mark Chen said the release was rushed."]
    facts, spans = _src(lines, {1: "Liquid AI"})
    m = _say("credit_swap", 1, "Liquid AI says the checkpoints recover 97% of accuracy.", facts, spans)
    assert m is not None and m.mutated.text == "Mark Chen says the checkpoints recover 97% of accuracy."


def test_credit_swap_from_the_publisher_moves_narration_to_a_party():
    lines = ["Asana migrated its codebase in two weeks.", "Filler one.", "Filler two.",
             "Dana Fox, who leads Asana's platform team, said the work was hard.",
             "Filler three.", "Filler four.", "Mike Hall said the tools were new."]
    facts, spans = _src(lines, {1: "OpenAI"}, byline="OpenAI")
    m = _say("credit_swap", 1, "OpenAI says Asana migrated its codebase in two weeks.", facts, spans)
    # Asana and Dana Fox are in the claim's own sentence or speak for it;
    # Mike Hall said nothing of the kind.
    assert m is not None and m.mutated.text.startswith("Mike Hall says")


def test_hedge_drop_removes_an_approximator_the_source_states():
    m = crun("hedge_drop", 1, "Acme Robotics said its warehouse robot sold about 40,000 units last year.")
    plausible(m)
    assert m.mutated.text == "Acme Robotics said its warehouse robot sold 40,000 units last year."
    assert m.expected_catcher == "deterministic"


def test_hedge_drop_never_drops_a_hedge_the_source_does_not_state():
    # The writer's own "about" over a figure the source states flat.
    facts, spans = _src(["The robot sold 40,000 units."])
    assert _say("hedge_drop", 1, "The robot sold about 40,000 units.", facts, spans) is None
    # The source hedges it once and states it flat elsewhere.
    facts, spans = _src(["The robot sold about 40,000 units.", "Sales hit 40,000 units."])
    assert _say("hedge_drop", 1, "The robot sold about 40,000 units.", facts, spans) is None


def test_hedge_drop_leaves_capacities_dates_and_quotes_alone():
    for text in ("The Mac Studio supports up to 512GB of memory.",
                 "The rules apply up to 2028.",
                 "Tests used FP16 weights and up to 256 output tokens.",
                 '"Sales were about 40,000 units," she said.'):
        facts, spans = _src([text])
        assert _say("hedge_drop", 1, text, facts, spans) is None, text


def test_hedge_drop_aligns_the_hedge_on_the_same_word():
    m = crun("hedge_drop", 2, "Jane Porter said demand appeared to have peaked.")
    assert m is not None and m.mutated.text == "Jane Porter said demand peaked."
    facts, spans = _src(["The tool seemingly encouraged users to make fakes."])
    m = _say("hedge_drop", 1, "The tool seemingly encouraged users to make fakes.", facts, spans)
    assert m is not None and m.mutated.text == "The tool encouraged users to make fakes."
    # The source hedges a different verb: nothing to drop.
    facts, spans = _src(["The tool seemingly worked, and it encouraged users to make fakes."])
    assert _say("hedge_drop", 1, "The tool reportedly encouraged users to make fakes.",
                facts, spans) is None


def test_hedge_drop_keeps_the_grammar_of_what_it_drops():
    cases = {
        "The ruling appeared to give Newsom a setback.": "The ruling gave Newsom a setback.",
        "The ruling appears to give Newsom a setback.": "The ruling gives Newsom a setback.",
        "The checkpoints match Q5 quality within evaluation variance at higher speed.":
            "The checkpoints match Q5 quality at higher speed.",
        "Analysts said it could take years.": "Analysts said it takes years.",
        "The tool, called Kromix, reportedly encouraged fakes.": "The tool, called Kromix, encouraged fakes.",
    }
    for text, want in cases.items():
        facts, spans = _src([text])
        m = _say("hedge_drop", 1, text, facts, spans)
        assert m is not None and m.mutated.text == want, (text, m and m.mutated.text)
    # A filler is not the verb a modal governs, a relative's number is
    # unknown, and "could possibly" without "possibly" is still hedged.
    for text in ("A plan that could eventually enable a landing was approved.",
                 "Cuts are planned that could affect ten million people.",
                 "Data could possibly be used to identify them."):
        facts, spans = _src([text])
        m = _say("hedge_drop", 1, text, facts, spans)
        assert m is None, (text, m and m.mutated.text)


def test_hedge_drop_keeps_an_evidential_that_a_speech_frame_still_carries():
    text = "Prosecutors said the nine allegedly forged documents."
    facts, spans = _src([text])
    assert _say("hedge_drop", 1, text, facts, spans) is None


def test_sourcing_moved_appends_a_frame_the_article_uses_elsewhere():
    m = crun("sourcing_moved", 5, "Okafor said the city will host a robotics fair in June.")
    plausible(m)
    assert m.mutated.text.startswith("Okafor said the city will host a robotics fair in June, ")
    assert any(f in m.mutated.text for f in ("according to Bloomberg", "Bloomberg reported",
                                             "according to people familiar with the matter"))
    assert m.expected_catcher == "deterministic"


def test_sourcing_moved_needs_a_named_speaker_saying_it_on_the_record():
    # Credited, but "expects" is not first-hand speech: a report may source it.
    lines = ["Meta expects to sell 30 million glasses.", "F1.", "F2.", "F3.", "F4.",
             "Bloomberg reported that Meta is testing a prototype."]
    facts, spans = _src(lines, {1: "Meta"})
    assert _say("sourcing_moved", 1, "Meta expects to sell 30 million glasses.", facts, spans) is None
    # Said on the record, but the sentence does not name who said it.
    lines[0] = "Meta said it will sell 30 million glasses."
    facts, spans = _src(lines, {1: "Meta"})
    assert _say("sourcing_moved", 1, "Sales will reach 30 million glasses.", facts, spans) is None
    assert _say("sourcing_moved", 1, "Meta said it will sell 30 million glasses.", facts, spans)


def test_sourcing_moved_never_uses_a_frame_near_the_claim_or_a_story_an_outlet_broke():
    lines = ["Meta said it will sell 30 million glasses.", "Bloomberg reported the figure."]
    facts, spans = _src(lines, {1: "Meta"})
    assert _say("sourcing_moved", 1, "Meta said it will sell 30 million glasses.", facts, spans) is None
    lines = ["Meta said it will sell 30 million glasses.", "F1.", "F2.", "F3.", "F4.",
             "Deadline was first with news of the plan, and Bloomberg reported it later."]
    facts, spans = _src(lines, {1: "Meta"})
    assert _say("sourcing_moved", 1, "Meta said it will sell 30 million glasses.", facts, spans) is None


def test_sourcing_moved_keeps_the_article_on_a_singular_anonymous_source():
    lines = ["The AFA argued the laws do not cover workers.", "F1.", "F2.", "F3.", "F4.",
             "The buyer paid $10 million, a source close to the sale said."]
    facts, spans = _src(lines, {1: "AFA"})
    m = _say("sourcing_moved", 1, "The AFA argued the laws do not cover workers.", facts, spans)
    assert m is not None
    assert m.mutated.text == "The AFA argued the laws do not cover workers, according to a source close to the sale."


# ---- review of the first cut: each of these planted a TRUE line.

def _options(text: str, lines: list[str]) -> list[str]:
    facts, spans = _src(lines)
    i = lines.index(text) + 1 if text in lines else 1
    s = Sentence(i, text, "fact", [f"f{i}"])
    body = " ".join(spans[k].text for k in sorted(spans) if k)
    return [t for t, _ in M._hedge_options(s, M._cited_text(s, facts, spans), body,
                                           [spans[k].text for k in sorted(spans) if k])]


def test_hedge_drop_never_drops_a_hedge_another_still_carries():
    for text in ("The firm expects to sell 20 million units, or perhaps as many as 30 million.",
                 "The caption appears to contain what looks like an affiliate link.",
                 "They could face up to 20 years in prison."):
        assert _options(text, [text]) == [], text
    # A belief or an estimate frames the claim whatever happens inside it.
    for text in ("Hart believes that earlier model was probably Astra.",
                 "Will estimates that analysis consumed about 40% of his time."):
        assert _options(text, [text]) == [], text
    # A hedge on the claim is not a hedge on the figure: either drop is an error.
    text = "Codex reportedly handled roughly 90% of the animation work."
    assert sorted(_options(text, [text])) == ["Codex handled roughly 90% of the animation work.",
                                              "Codex reportedly handled 90% of the animation work."]


def test_hedge_drop_leaves_a_ceiling_that_a_modal_or_a_capability_states():
    for text in ("Nvidia says the new chip can deliver up to 40 petaflops of compute.",
                 "Apple claims the M5 Ultra can achieve up to 1.2TB per second of bandwidth.",
                 "Meta expects production could reach as many as 30 million units.",
                 "Analysts said shipments could cost about $5 billion."):
        assert _options(text, [text]) == [], text


def test_hedge_drop_leaves_the_second_of_two_distributed_bounds():
    text = "The company reports up to 3.18x on a GPU and up to 2.87x on a phone."
    # Dropping the second still reads as "up to" both; dropping the first does not.
    assert _options(text, [text]) == ["The company reports 3.18x on a GPU and up to 2.87x on a phone."]


def test_hedge_drop_never_plants_a_claim_the_article_settles_in_other_words():
    filler = ["The council met on Tuesday.", "Officials toured the site.", "Weather was mild."]
    text = "Liaw allegedly funneled servers to China."
    assert _options(text, [text, *filler, "Liaw pleaded guilty in May to funneling the servers to China."]) == []
    text = "Fans criticised Haapoja for seemingly working with Higgsfield."
    assert _options(text, [text, *filler, "Update: Higgsfield confirmed the videos were paid deals."]) == []
    text = "The proofs were published in Lean, so it does appear to hold."
    assert _options(text, [text, *filler, "Lean runs the proof and proves it."]) == []
    # A confirmation about something else settles nothing.
    text = "Liaw allegedly funneled servers to China."
    assert _options(text, [text, *filler, "Prosecutors confirmed that Supermicro is cooperating."]) == \
        ["Liaw funneled servers to China."]
    # Restated flat elsewhere, with the same figure.
    text = "The robot reportedly sold 40,000 units in Ohio."
    assert _options(text, [text, *filler, "The robot sold 40,000 units in Ohio last year."]) == []
    # The figure is the article's own arithmetic: 146,000 against 126,000.
    text = "Some tools were made around 20,000 years earlier."
    assert _options(text, [text, *filler, "We thought they were 126,000 years old, but they are 146,000."]) == []


def test_hedge_drop_skips_a_hypothetical_a_preposition_a_particle_and_a_range():
    for text in ("Researchers said that if a person had solved it, they would probably get tenure.",
                 "The lawsuit is about 3 patents Apple holds.",
                 "A short prompt set up to four agents working in parallel.",
                 "She built the prototype in about 3–5 days."):
        assert _options(text, [text]) == [], text


def test_credit_swap_never_hands_the_credit_to_someone_who_said_it_in_other_words():
    # Same month, other words: the new party may have said exactly this.
    lines = ["Ann Lee said the plant will close in March.", "Filler one.", "Filler two.",
             "Filler three.", "Filler four.", "Filler five.", "Bob Ray said the site will shut in March."]
    facts, spans = _src(lines, {1: "Ann Lee"})
    assert _say("credit_swap", 1, "Ann Lee said the plant will close in March.", facts, spans) is None


def test_credit_swap_never_moves_a_credit_to_an_organisation_an_officer_speaks_for_here():
    lines = ["Users clicked the button a million times, chief product officer Hari Srinivasan said.",
             "It sounds as if the changes may be making a difference.", "Filler one.",
             "Filler two.", "Filler three.", "LinkedIn said the button is popular."]
    facts, spans = _src(lines, {2: "The Verge"}, byline="The Verge")
    m = _say("credit_swap", 2, "The Verge says it sounds as if the changes may be making a difference.",
             facts, spans)
    assert m is None or "LinkedIn" not in m.mutated.text


def test_sourcing_moved_never_names_an_outlet_the_speaker_talked_to():
    lines = ["Nvidia chief Jensen Huang sat down with Bloomberg on Tuesday.", "F1.", "F2.",
             "F3.", "F4.", "F5.", "Shares rose.", "Analysts were upbeat.", "Demand is insane, Huang said."]
    facts, spans = _src(lines, {9: "Jensen Huang"})
    assert _say("sourcing_moved", 9, "Huang said demand is insane.", facts, spans) is None


def test_new_classes_never_change_what_the_old_classes_plant():
    old = [c for c in MUTATORS if c not in ("credit_swap", "hedge_drop", "sourcing_moved")]
    a = mutate_all(_variant(), FACTS, SPANS, None, OTHER, classes=old)
    b = [m for m in mutate_all(_variant(), FACTS, SPANS, None, OTHER) if m.cls in old]
    assert [(m.cls, m.mutated.text) for m in a] == [(m.cls, m.mutated.text) for m in b]


def test_a_rare_class_has_its_own_floor():
    counts = {c: 10 for c in MUTATORS} | {"sourcing_moved": 3}
    assert M.silent_classes(counts, 50) == []                  # 6% clears its 5% floor
    assert M.silent_classes(counts | {"sourcing_moved": 2}, 50) == ["sourcing_moved"]
    assert M.silent_classes(counts | {"hedge_drop": 3}, 50) == ["hedge_drop"]
    assert M.silent_classes(counts, 50, floor=0.10) == ["sourcing_moved"]


def test_hedge_drop_compares_figures_by_value_and_reads_the_whole_article():
    # Baseline 7 planted "about $12,000" -> "$12,000" where the article's stat
    # callout states "$12K" flat (a callout the spans drop as chrome), and the
    # string key "12" never matched "12000". Neither is an error.
    text = "Model and infrastructure costs came to about $12,000."
    facts, spans = _src([text, "The flat figure was $12K in the summary."])
    assert _say("hedge_drop", 1, text, facts, spans) is None
    facts, spans = _src([text])
    assert _say("hedge_drop", 1, text, facts, spans) is not None
    assert MUTATORS["hedge_drop"](Sentence(1, text, "fact", ["f1"]), facts, spans, None,
                                  article="$12K\n\nModel and infrastructure cost\n\n" + text) is None
    # A figure inside a model name is not the flat statement of it.
    facts, spans = _src(["QAH peaks roughly 7 times faster.", "Tested on Llama 3.1 7B."])
    assert _say("hedge_drop", 1, "QAH peaks roughly 7 times faster.", facts, spans) is not None


def test_baseline_nines_true_plants_are_not_planted():
    """Read by hand after baseline 9: each of these "planted errors" was true."""
    assert M._near_miss_of("QAD GGUFs", "QAD Q4_0 GGUFs") is False       # the same files
    s, f, sp = _one("Nvidia CEO Jensen Huang was highly critical of the company.")
    assert not any(m and "Nvidia Jensen" in m.mutated.text
                   for m in (M.near_miss_name(s, f, sp, seed=seed) for seed in range(20)))
    assert M._near_miss_of("Gemini Robotics 2", "Gemini Robotics ER 2") is True
    def planted(text):
        s, f, sp = _one(text)
        got = [M.pronoun_contradiction(s, f, sp, seed=seed) for seed in range(30)]
        return {m.mutated.text for m in got if m}
    on_sale = "It is already on sale today."
    assert not any(on_sale in t for t in planted("Meta expects to start producing 20 million glasses a year."))
    assert any(on_sale in t for t in planted("Meta expects to launch the glasses in May."))
    assert not any("defeat" in t for t in planted("Ada Moss won the race."))
