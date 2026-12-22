"""hyperfeed.checks.names: names, near misses, and figure-name binding."""

from __future__ import annotations

import pytest

from hyperfeed.checks.names import (expand, figure_binding, mentions, name_spans,
                                    names_in, near_miss)
from hyperfeed.records import Span


@pytest.mark.parametrize("text, expected", [
    ("OpenAI Chief Executive Sam Altman said OpenAI Codex resolves 90% of issues.",
     ["OpenAI", "Sam Altman", "OpenAI Codex"]),
    ("Gemini Robotics ER 2 identifies key moments.", ["Gemini Robotics ER 2"]),
    ("The model beat ARC-AGI-3 and GPT-5.6 on the set.", ["ARC-AGI-3", "GPT-5.6"]),
    ("Meta sold glasses while Grok leaked data.", ["Meta", "Grok"]),
    ("Researchers at Google DeepMind and the University of Toronto agree.",
     ["Google DeepMind", "University of Toronto"]),
    ("Investigators at Google DeepMind agree.", ["Investigators", "Google DeepMind"]),
    ("Nvidia CEO Jensen Huang spoke.", ["Nvidia", "Jensen Huang"]),
    ("Google's Gemini beat Anthropic's Claude.", ["Google", "Gemini", "Anthropic", "Claude"]),
    ("Apple updated macOS 26.2 and the iPhone 17 Pro.", ["Apple", "macOS 26.2", "iPhone 17 Pro"]),
    ("In December 2025 Apple shipped it.", ["Apple"]),
    ("AT&T and Johnson & Johnson", ["AT&T", "Johnson & Johnson"]),
])
def test_names_in(text, expected):
    assert names_in(text) == expected


@pytest.mark.parametrize("text", [
    "The update shipped. This is big. It works. That was fast.",
    "However, the chips are late. Still, they sell.",
    "AI-focused labs use torch.compile and npm.",
    "The AI runs on GPUs and the CEO approves.",
    "Today, prices fell. Meanwhile, nobody noticed.",
    "On Monday in March, nothing happened.",
])
def test_not_names(text):
    assert names_in(text) == []


def test_a_lone_sentence_initial_plain_word_is_weak():
    spans = {n.text: n.weak for n in name_spans("Critics disagree. Meta agrees with Critics.")}
    assert spans == {"Critics": False, "Meta": True}
    assert name_spans("Grok was fined.")[0].weak
    assert not name_spans("Fines hit Grok.")[-1].weak
    assert not name_spans("Microsoft's breach widened.")[0].weak


def test_mentions_is_case_and_hyphen_tolerant_but_whole_token():
    assert mentions("the arc agi 3 public set", "ARC-AGI-3")
    assert mentions("Google’s model", "Google")
    assert not mentions("Metadata is everywhere", "Meta")
    assert not mentions("Gemini Robotics ER 2", "Gemini Robotics 2")


def test_expand_shorthand():
    known = ["Gemini Robotics ER 2", "Gemini Robotics 2"]
    assert expand("ER 2", known) == "Gemini Robotics ER 2"
    assert expand("Gemini Robotics 2", known) == "Gemini Robotics 2"


# ------------------------------------------------------------------ near_miss

@pytest.mark.parametrize("name, candidates, expected", [
    ("Gemini Robotics 2", ["Gemini Robotics ER 2"], "Gemini Robotics ER 2"),
    ("GPT-5", ["GPT-5.6"], "GPT-5.6"),                     # the version is the name
    ("iPhone 16", ["iPhone 17"], "iPhone 17"),
    ("Google Gemini", ["Google DeepMind"], "Google DeepMind"),
])
def test_near_miss_fires(name, candidates, expected):
    assert near_miss(name, candidates) == expected


@pytest.mark.parametrize("name, candidates", [
    ("Gemini Robotics ER 2", ["Gemini Robotics ER 2"]),     # same
    ("gemini robotics er 2", ["Gemini Robotics ER 2"]),     # case
    ("ER 2", ["Gemini Robotics ER 2"]),                     # shorthand
    ("Google", ["Google DeepMind"]),                        # shortening
    ("Gemini Robotics", ["Gemini Robotics ER 2"]),          # family prefix
    ("Ars Technica", ["Gemini Robotics ER 2"]),             # unrelated
    ("Meta", []),
])
def test_near_miss_declines(name, candidates):
    assert near_miss(name, candidates) is None


# ------------------------------------------------------------------ binding

RUN6 = [Span(1, "Gemini Robotics 2 includes three models."),
        Span(2, "Gemini Robotics ER 2 identifies key moments with almost 90 percent accuracy."),
        Span(3, "Google notes that ER 2 can classify video frames with almost 60 percent accuracy.")]


def test_run6_misattribution_is_caught():
    problem = figure_binding("90%", "Gemini Robotics 2", RUN6)
    assert problem and "Gemini Robotics ER 2" in problem and "span 2" in problem


def test_the_true_name_passes():
    assert figure_binding("90%", "Gemini Robotics ER 2", RUN6) is None


def test_shorthand_in_the_source_is_expanded():
    """Span 3 says only "ER 2"; the claim's full name must still match, and
    the family name must still be refused."""
    assert figure_binding("60%", "Gemini Robotics ER 2", RUN6) is None
    assert figure_binding("60%", "Gemini Robotics 2", RUN6)


def test_an_unnamed_paraphrase_is_left_alone():
    assert figure_binding("90%", "the robot arm", RUN6) is None
    assert figure_binding("90%", "Ars Technica", RUN6) is None


def test_a_version_number_does_not_carry_the_figure():
    """The "2" in the family sentence is a name, so a claim about 2 of
    something is not bound to span 1."""
    assert figure_binding("2", "Gemini Robotics ER 2", RUN6) is None


def test_a_title_between_two_names_does_not_refute_a_true_claim():
    spans = [Span(1, "OpenAI Chief Executive Sam Altman said OpenAI Codex now resolves 90% of issues.")]
    assert figure_binding("90%", "OpenAI Codex", spans) is None
    assert figure_binding("90%", "OpenAI", spans) is None


def test_a_figure_no_span_carries_is_not_judged_here():
    assert figure_binding("75%", "Gemini Robotics 2", RUN6) is None


def test_binding_accepts_a_span_dict():
    assert figure_binding("90%", "Gemini Robotics 2", {s.id: s for s in RUN6})


def test_mentions_folds_typography_and_nothing_else():
    assert mentions("The GPT\u20115.6 family", "GPT-5.6")
    assert mentions("The GPT\u00a0-\u00a05.6 family", "GPT-5.6")
    assert mentions("YouTubers Mikyle \u201cN3on\u201d Rafiq", "Mikyle N3on Rafiq")
    assert mentions("Matti Haapoja and Sam \u201cKold\u201d Kolder", "Sam Kolder")
    assert mentions("the United Soccer League (USL) Championship", "USL Championship")
    assert mentions("the United Soccer League (USL) Championship",
                          "United Soccer League Championship")
    # An acronym whose capitals are not the preceding initials is not this name's.
    assert not mentions("the Premier Football League (USL) Championship", "USL Championship")
    # A quote is dropped only between two capitalised words, never a phrase.
    assert not mentions('Apple called it "the best" Pro yet', "Apple Pro")
    # En and em dashes separate clauses; they are not hyphens.
    assert not mentions("GPT \u2014 5.6 of them", "GPT-5.6")


def test_a_quoted_phrase_is_never_dropped_to_splice_a_name():
    assert not mentions('Apple called the MacBook "the best laptop" Pro users can buy.', "MacBook Pro")
    assert not mentions('Apple "the best" Pro yet', "Apple Pro")
    assert not mentions("Google calls Gemini \u201cNano Banana\u201d Pro its best yet.", "Gemini Pro")
    assert mentions("Paul \u2018Gazza\u2019 Gascoigne scored.", "Paul Gascoigne")


def test_a_non_breaking_hyphen_compound_is_not_a_name():
    assert names_in("Mistral is an AI\u2011focused company.") == names_in("Mistral is an AI-focused company.")
    assert names_in("Mistral, an Nvidia\u2011backed startup.") == names_in("Mistral, an Nvidia-backed startup.")



# ------------------------------------------- the same name, written another way
from hyperfeed.checks.names import acronym_pairs, written_as_acronym  # noqa: E402


def test_acronym_pairs_come_only_from_the_source():
    pairs = acronym_pairs(["In a filing, the Association of Flight Attendants (AFA) argued.",
                           "According to the Financial Times, it was disbanded."])
    assert pairs == [("AFA", "Association of Flight Attendants")]
    assert written_as_acronym("Association of Flight Attendants",
                              "To protect workers, the AFA asked the court.", pairs)
    assert written_as_acronym("AFA", "The Association of Flight Attendants asked.", pairs)
    # Initials the source never defined license nothing.
    assert not written_as_acronym("Financial Times", "According to FT, it was split.", pairs)
    assert not written_as_acronym("Apple Intelligence", "Google's AI now summarizes.", pairs)
    assert not written_as_acronym("Google Brain", "It ships with 80 GB of memory.", pairs)
    # A source that defines AFA as something else does not license this one.
    other = acronym_pairs(["The Air Force Association (AFA) met."])
    assert not written_as_acronym("Association of Flight Attendants",
                                  "The AFA asked the court.", other)
    # Second review: an acronym the source defines twice licenses neither.
    assert acronym_pairs(["The Air Force Association (AFA) asked the court.",
                          "The Association of Flight Attendants (AFA) argued otherwise."]) == []
    assert acronym_pairs(["Model Context Protocol (MCP) is supported.",
                          "Microsoft retired the Microsoft Certified Professional (MCP) badge."]) == []
    # ...and a two-letter or generic one licenses nothing.
    assert acronym_pairs(["Apple Intelligence (AI) summarizes notifications."]) == []
    assert acronym_pairs(["The Financial Times (FT) reported it."]) == []
    # Third review: the other order, and an undefined phrase with the same
    # initials, both make the acronym ambiguous.
    assert acronym_pairs(["The Association of Flight Attendants (AFA) backed it.",
                          "The AFA (Air Force Association) opposed it."]) == []
    assert acronym_pairs(["The Association of Flight Attendants (AFA) backed it.",
                          "The Air Force Association's lawyers objected."]) == []
    assert acronym_pairs(["The AFA (Association of Flight Attendants) backed it."]) == [
        ("AFA", "Association of Flight Attendants")]
    # An acronym inside another name is not the acronym.
    pairs = acronym_pairs(["The Alignment Research Center (ARC) evaluated GPT-4."])
    assert not written_as_acronym("Alignment Research Center",
                                  "The ARC Prize Foundation released ARC-AGI-3.", pairs)
    # A long form must keep its capitals.
    pairs = acronym_pairs(["Britain's Online Safety Act (OSA) took effect."])
    assert not written_as_acronym("OSA", "Australia passed its own online safety act.", pairs)
    assert written_as_acronym("OSA", "Britain's Online Safety Act took effect.", pairs)


def test_near_miss_is_unchanged_for_brands_that_start_with_a_place():
    """Review of the first attempt: exempting a shared place word removed the
    figure-binding guard (run6) from China Mobile / China Telecom."""
    assert near_miss("China Mobile", ["China Telecom"]) == "China Telecom"
    assert near_miss("New Glenn", ["New Shepard"]) == "New Shepard"
    assert near_miss("South Korea", ["South Africa"]) == "South Africa"


# ------------------------------------- lowercase compounds and hyphenated titles

@pytest.mark.parametrize("text, expected", [
    # Baseline 5: the tagline split at "Next-gen", so dropping "AI" was invisible.
    ("The ads ran with the tagline Unleash Next-gen AI Magic.", ["Unleash Next-gen AI Magic"]),
    ("The ads ran with the tagline \u2018Unleash Next-gen AI Magic\u2019.",
     ["Unleash Next-gen AI Magic"]),
    ("The ads ran with the tagline Unleash Next-gen Magic.", ["Unleash Next-gen Magic"]),
    ("Tesla Full Self-driving Beta rolls out.", ["Tesla Full Self-driving Beta"]),
    # A lowercase compound never starts or ends a name, nor joins across a line.
    ("Meta's next-gen AI chips ship.", ["Meta"]),
    ("Self-driving Tesla cars crashed.", ["Tesla"]),
    ("Apple sold the Vision Pro Self-driving kit.", ["Apple", "Vision Pro"]),
    ("Meta AI\nSelf-driving Tesla cars.", ["Meta AI", "Tesla"]),
    ("Spider-Man costumes sold out.", ["Spider-Man"]),
    ("Mercedes-Benz and Rolls-Royce rose.", ["Mercedes-Benz", "Rolls-Royce"]),
    # A hyphenated title splits the organisation from the person.
    ("Google Vice-president Jane Doe said so.", ["Google", "Jane Doe"]),
    ("Vogue Editor-in-chief Anna Wintour spoke.", ["Vogue", "Anna Wintour"]),
    ("UN Secretary-General Antonio Guterres spoke.", ["Antonio Guterres"]),
    ("UN Secretary-general Antonio Guterres spoke.", ["Antonio Guterres"]),
    ("Then New York Attorney-General Letitia James sued.", ["New York", "Letitia James"]),
    ("Twitter Ex-employee John Smith sued.", ["Twitter", "John Smith"]),
    ("OpenAI Co-founder Ilya Sutskever left.", ["OpenAI", "Ilya Sutskever"]),
    ("Google Vice-President Jane Doe said so.", ["Google", "Jane Doe"]),
    ("Twitter Ex-CEO Jack Dorsey left.", ["Twitter", "Jack Dorsey"]),
    # A compound opening with a title word is not a title.
    ("The EU General-Purpose AI Code of Practice applies.",
     ["EU General-Purpose AI Code of Practice"]),
    # Review: a capitalised compound ending in a title word is a product,
    # and "Ex-" before a name is part of it (both were names before the fix).
    ("Moonshot AI said Kimi-Researcher scored 26.9% on Humanity's Last Exam.",
     ["Moonshot AI", "Kimi-Researcher", "Humanity", "Last Exam"]),
    ("The GPT-Researcher project hit 20,000 stars.", ["GPT-Researcher"]),
    ("Google's AI Co-Scientist proposed new drug targets.", ["Google", "AI Co-Scientist"]),
    ("The Ex-Im Bank approved a loan.", ["Ex-Im Bank"]),
    # Review: nor does the compound join across a line break after it.
    ("Nvidia Next-gen\nBlackwell chips ship.", ["Nvidia", "Blackwell"]),
    ("The tagline was Unleash Next-gen\nAI Magic.", ["Unleash", "AI Magic"]),
])
def test_hyphen_compounds_inside_names(text, expected):
    assert names_in(text) == expected


def test_a_dropped_word_inside_a_tagline_is_a_near_miss():
    source = names_in("Meta's ad library shows the tagline 'Unleash Next-gen AI Magic'.")
    assert near_miss("Unleash Next-gen Magic", source) == "Unleash Next-gen AI Magic"
    assert near_miss("Unleash Next-gen AI Magic", source) is None


@pytest.mark.parametrize("text, name", [
    ("Doug Field led Apple's self-driving project.", "Apple Self-driving Project"),
    ("The EU\u2019s Anti-Money Laundering Authority opened.", "EU Anti-money Laundering Authority"),
    ("Moonshot's Kimi-Researcher scored 26.9%.", "Moonshot Kimi-Researcher"),
    # And a hyphen the text leaves out.
    ("Microsoft Copilot Studio adds agents.", "Microsoft Co-pilot Studio"),
])
def test_a_possessive_between_tokens_writes_the_attributive_name(text, name):
    assert mentions(text, name)


def test_a_possessive_is_only_read_between_tokens():
    assert not mentions("Apple's project on self-driving cars.", "Apple Self-driving Project")
    assert not mentions("Applesauce self-driving project.", "Apple Self-driving Project")
    assert not mentions("Apple self-drivingproject.", "Apple Self-driving Project")


def test_a_shared_place_word_is_not_a_shared_name():
    from hyperfeed.checks.names import place_led
    assert place_led("California Supreme Court", "California Anti-Death Penalty Coalition")
    assert place_led("English Rugby Football Union", "English Prem")
    # Sharing more than the place is sharing a name.
    assert not place_led("New York Times", "New York Post")
    assert not place_led("China Mobile Hong Kong", "China Mobile")
    assert not place_led("Gemini Robotics 2", "Gemini Robotics ER 2")
