"""hyperfeed.checks.prose: the mechanical defects run56 shipped."""

from __future__ import annotations

import pytest

from hyperfeed.checks import prose

from hyperfeed.checks.prose import (BANNED_FORMS, META_PATTERNS, SIGNOFF_PATTERNS, Defect,
                                    is_signoff, sentence_problems, story_problems)
from hyperfeed.records import Sentence


def checks(text, **kw):
    return {d.check for d in sentence_problems(text, **kw)}


def blocking(text, **kw):
    return {d.check for d in sentence_problems(text, **kw) if d.blocking}


def test_constants_exist():
    assert BANNED_FORMS and SIGNOFF_PATTERNS and META_PATTERNS


@pytest.mark.parametrize("text, check", [
    (".", "punctuation_only"),
    (" ... ", "punctuation_only"),
    ("—", "punctuation_only"),
    ("", "blank"),
    ("Today we look at three new chips.", "first_person_plural"),
    ("Let's start with Apple.", "first_person_plural"),
    ("Let’s start with Apple.", "first_person_plural"),
    ("Our first story is about Nvidia.", "first_person_plural"),
    ("Nvidia told us the chip is late.", "first_person_plural"),
    ("Dear listeners, Apple shipped the M5.", "direct_address_audience"),
    ("As an AI, I cannot verify that.", "as_an_ai"),
    ("This draft keeps the figures.", "this_draft"),
    ("According to the notes, the chip shipped.", "the_notes"),
    ("It was rejected for this, and only this.", "prompt_echo"),
    ("Fix exactly that and keep every other word as it is.", "prompt_echo"),
    ("The rest passed, so only this sentence changed.", "prompt_echo"),
    ("Apple shipped the M5 (f3).", "prompt_echo"),
    ("The fact_ids field lists f1 and f2.", "prompt_echo"),
    ("Here is the revised sentence: Apple shipped it.", "prompt_echo"),
    ("Read more at https://example.com/story.", "unspeakable"),
    ("Visit www.example.com for details.", "unspeakable"),
    ("Logs live in /var/log/app.", "unspeakable"),
    ("Email press@example.com for comment.", "unspeakable"),
    ("**Apple** shipped the M5.", "markup"),
    ("[pause] Apple shipped the M5.", "markup"),
    ("Apple shipped {product}.", "markup"),
    ("Apple shipped the TODO chip.", "prompt_echo"),
])
def test_sentence_problems_fire(text, check):
    assert check in checks(text)


@pytest.mark.parametrize("text", [
    "Prices in the US fell 5% as U.S. demand cooled.",          # US is not "us"
    'Huang said "we will ship it before our rivals" in March.',  # quoted speech
    "Huang said “we are not done” on Tuesday.",
    "Nvidia’s Blackwell outsold Hopper.",
    "The API returns structured output.",
    "Shipping runs 24/7 and supports TCP/IP and and/or logic.",
    "B200. torch.compile lifts speed by 30%.",
    "npm install now pulls the patched package.",
    "Users should take care to update their routers.",
    "Thanks to its new chip, Apple cut power use by 30%.",
    "OpenAI positioned itself as an AI company first.",
    "The weather service warned of floods.",
    "Spotify said its users streamed more podcasts.",
    "Character.ai raised money from investors.",
    'The editor added "[sic]" to the quote: "they was right".',
])
def test_sentence_problems_do_not_fire_on_look_alikes(text):
    assert not blocking(text), sentence_problems(text)


def test_listeners_and_audience_are_logged_not_blocking():
    defects = sentence_problems("Spotify listeners and the Netflix audience grew.")
    assert {d.check for d in defects} == {"listeners", "audience"}
    assert not any(d.blocking for d in defects)


def test_meta_words_the_source_uses_are_not_echoes():
    src = "The new API returns JSON that matches a developer-supplied schema."
    assert "prompt_echo" not in checks("The API now returns JSON.", source_text=src)
    assert "prompt_echo" not in checks("It enforces the schema.", source_text=src)
    assert "prompt_echo" in checks("It enforces the schema.")


def test_a_draft_bill_is_not_this_draft():
    assert "this_draft" not in checks("This draft bill would require audits.")
    assert "this_draft" not in checks("The draft rules were published.")


def test_worked_example_copied_verbatim_is_caught():
    examples = ["Then, to the breach at Microsoft.", "Staying with OpenAI for a moment."]
    assert "worked_example" in checks("Then, to the breach at Microsoft.", examples=examples)
    assert "worked_example" in checks("then to the breach at microsoft — and Grok",
                                      examples=examples)
    assert "worked_example" not in checks("Then, to the breach at Okta.", examples=examples)


# ------------------------------------------------------------------ sign-offs

@pytest.mark.parametrize("text", [
    "Thanks for listening.", "Thank you for tuning in.", "Goodbye.", "Good bye!",
    "See you next time.", "See you tomorrow.", "Take care.", "Signing off.",
    "That's the story.", "That’s all for today.", "Until next time.",
    "Thanks for listening, and see you tomorrow.", "Stay tuned.",
    "Have a great day.", "That's a wrap.", "Thanks, everyone.",
])
def test_is_signoff(text):
    assert is_signoff(text)


@pytest.mark.parametrize("text", [
    "Take care to update your router today.",
    "Thanks to its new chip, Apple cut power use.",
    "That's the story of how Nvidia won the data center.",
    "See you in court, the lawsuit says, is Musk's reply.",
    "Apple said goodbye to Intel chips in 2020.",
    "",
    ".",
])
def test_is_not_signoff(text):
    assert not is_signoff(text)


def _story(*texts, start=0):
    return [Sentence(i, t, "fact" if i == start else "transition", ["f1"] if i == start else [])
            for i, t in enumerate(texts, start=start)]


RUN56 = ["Apple shipped the M5 in October.", "Thanks for listening.", "Goodbye.",
         "See you next time.", "Take care.", "Signing off.", "That's the story.",
         "Until next time.", "Stay tuned.", "Have a great day."]


def test_run56_nine_signoffs_inside_a_story():
    defects = story_problems(_story(*RUN56))
    assert sum(d.check == "signoff" for d in defects) == 9
    assert all(d.blocking for d in defects if d.check == "signoff")


def test_one_signoff_closing_the_episode_is_allowed():
    story = _story("Apple shipped the M5 in October.", "Thanks for listening.")
    assert not [d for d in story_problems(story, episode_end=True) if d.check == "signoff"]
    assert [d.idx for d in story_problems(story) if d.check == "signoff"] == [1]
    defects = story_problems(_story(*RUN56), episode_end=True)
    assert sum(d.check == "signoff" for d in defects) == 8
    assert 9 not in [d.idx for d in defects if d.check == "signoff"]


def test_blank_sentences_are_counted_before_filtering():
    story = _story("Apple shipped the M5.", "", "  ", "The M5 is fast.", "")
    blank = [d for d in story_problems(story) if d.check == "blank_sentences"]
    assert len(blank) == 1 and blank[0].blocking and "3 of 5" in blank[0].detail


def test_a_dot_passage_is_caught():
    defects = story_problems(_story("Apple shipped the M5.", "."))
    assert [(d.check, d.idx) for d in defects] == [("punctuation_only", 1)]


def test_run55_repeated_transition_is_caught_at_any_length():
    story = _story("Apple shipped the M5.", *["Then, to Quantization-Aware Healing."] * 5)
    dups = [d for d in story_problems(story) if d.check == "duplicate"]
    assert len(dups) == 4 and all(d.blocking for d in dups)


def test_near_duplicates_and_shared_openings():
    texts = ("The M5 chip runs local models twice as fast as the M4.",
             "The M5 chip runs local models twice as fast as the M4 did.",
             "The M5 chip runs local apps on every new MacBook Pro this year.")
    story = [Sentence(i, t, "fact", ["f1"]) for i, t in enumerate(texts)]
    found = {(d.check, d.idx, d.blocking) for d in story_problems(story)}
    assert ("near_duplicate", 1, True) in found
    # A shared subject and verb is how two facts about one chip read.
    assert ("shared_opening", 2, False) in found
    assert not [d for d in story_problems(story) if d.check == "repeated_opening"]
    # Two TRANSITIONS opening alike are a stuck writer, names or not
    # (run55 said "Staying with Quantization-Aware Healing" four times).
    found = {(d.check, d.idx, d.blocking) for d in story_problems(_story(*texts))}
    assert ("repeated_opening", 2, True) in found


def _typed(*pairs):
    return [Sentence(i, t, ty, ["f1"] if ty == "fact" else []) for i, (ty, t) in enumerate(pairs)]


def _openings(story):
    return [(d.check, d.idx, d.blocking) for d in story_problems(story)
            if d.check in ("repeated_opening", "shared_opening")]


# Baseline 5: every one of these second sentences is true and was deleted
# for repeated_opening after repair kept the opening.
BASELINE5_SHARED = [
    ("The M6 has a 12-core CPU that includes two of what Apple calls super cores.",
     "The M6 has a 12-core GPU, which is two cores more than its immediate predecessors."),
    ("The Welsh Rugby Union is attempting to cut its number of professional sides "
     "from four to three.",
     "The Welsh Rugby Union is contractually committed to providing four teams to the "
     "United Rugby Championship until the end of 2027-28."),
    ("The Guardian argues that the demise of the Oakland Roots is instructive for the "
     "larger forces in modern American sports.",
     "The Guardian argues that the Roots folding, along with four other USL teams going "
     "under this winter, isn't so much an issue of upward mobility in professional soccer."),
    ("404 Media reported that the Airtag was tracked to an Amazon AI training facility "
     "in Las Vegas.",
     "404 Media reported that the ISBN-scanning practice gives further credence to "
     "booksellers' theory."),
    ("Hugging Face reports that for LFM2.5-2.6B, speedup on the MacBook pushes the "
     "interactivity level far beyond most proprietary cloud models.",
     "Hugging Face reports that for LFM2.5-8B-A1B the acceptance rate increases compared "
     "to two dense models."),
    ("OpenAI says ads in ChatGPT will be shown only to users on the Free and Go plans.",
     "OpenAI says ads in ChatGPT are always clearly labeled and separate from "
     "ChatGPT's answers."),
    ("According to the Financial Times, OpenAI disbanded its preparedness team at the "
     "end of last month.",
     "According to the Financial Times, responsibility for the preparedness team's work "
     "has been divided up for specific areas."),
]


@pytest.mark.parametrize("first,second", BASELINE5_SHARED)
def test_baseline5_shared_subject_or_attribution_is_advisory(first, second):
    story = _typed(("fact", "Apple shipped the M5 in October."), ("fact", first),
                   ("fact", "Nvidia cut prices on the RTX 5090."), ("fact", second))
    assert _openings(story) == [("shared_opening", 3, False)]
    assert not [d for d in story_problems(story) if d.blocking]


def test_parallel_list_items_about_one_subject_are_advisory():
    story = _typed(("fact", "The M6 has a 12-core CPU."), ("fact", "The M6 has a 12-core GPU."),
                   ("fact", "Google notes that Gemini Robotics ER 2 can classify video "
                            "frames with almost 60 percent accuracy."),
                   ("fact", "Google notes that Gemini Robotics ER 2 identifies key "
                            "moments with almost 90 percent accuracy."),
                   ("fact", "The new model is available to all paid users today."),
                   ("fact", "The new model is available to all free users today."))
    assert _openings(story) == [("shared_opening", 1, False), ("shared_opening", 3, False),
                                ("shared_opening", 5, False)]


def test_run45_a_turn_said_twice_blocks():
    story = _typed(("transition", "Unrelated, and worth a few minutes."),
                   ("fact", "Apple shipped the M5 in October."),
                   ("transition", "Unrelated, and worth a few minutes: a cheaper chip."))
    assert _openings(story) == [("repeated_opening", 2, True)]


def test_a_transition_reused_as_a_facts_lead_in_blocks_the_transition():
    # The defect goes on the turn whatever the order: a fact is never
    # deleted for repeating a turn, the turn is.
    fact = "Then, to the other half of the deal, Apple sold 4 million units."
    story = _typed(("transition", "Then, to the other half of the deal."),
                   ("fact", "Apple shipped the M5 in October."), ("fact", fact))
    assert _openings(story) == [("repeated_opening", 0, True)]
    story = _typed(("fact", fact), ("fact", "Apple shipped the M5 in October."),
                   ("transition", "Then, to the other half of the deal."))
    assert _openings(story) == [("repeated_opening", 2, True)]


@pytest.mark.parametrize("turn,fact", [
    ("OpenAI says it will not stop there.",
     "OpenAI says it will not show ads to Plus or Pro users."),
    ("Google said it is not done yet.",
     "Google said it is not raising Workspace prices this year."),
    ("404 Media reported that the case is not closed.",
     "404 Media reported that the Airtag was tracked to a facility in Las Vegas."),
])
def test_a_one_word_subject_opening_a_sentence_is_a_name(turn, fact):
    # The first word is capitalised either way, but a subject there is still
    # a name: a turn sharing only it and an attribution frame is advisory.
    for story in (_typed(("transition", turn), ("fact", fact)),
                  _typed(("fact", fact), ("transition", turn))):
        assert _openings(story) == [("shared_opening", 1, False)]


@pytest.mark.parametrize("first,second", [
    ("Unrelated, and worth a few minutes: a cheaper chip.",
     "Unrelated, and worth a few minutes: a new lawsuit."),
    ("Here is a look at the new pricing.", "Here is a look at the new chip."),
])
def test_a_turn_typed_as_context_said_twice_blocks(first, second):
    # The writer types the same frame as transition and as context.
    story = _typed(("context", first), ("fact", "Apple shipped the M5 in October."),
                   ("context", second))
    assert _openings(story) == [("repeated_opening", 2, True)]
    story = _typed(("transition", first), ("fact", "Apple shipped the M5 in October."),
                   ("context", second))
    assert _openings(story) == [("repeated_opening", 2, True)]


def test_context_lines_sharing_a_named_subject_are_advisory():
    # Context lines carry names; two about one subject are not a stuck turn.
    story = _typed(("context", "American air travel has faced a series of accidents."),
                   ("fact", "The FAA grounded 40 aircraft in March."),
                   ("context", "American air travel has faced growing safety challenges."))
    assert _openings(story) == [("shared_opening", 2, False)]


def test_two_turns_repeating_each_other_block_after_a_fact_held_the_opening():
    # run55's shape with varied tails. Each sentence is judged against every
    # earlier one with its opening, not only the first.
    story = _typed(("fact", "Staying with Nvidia for a moment, its revenue rose 10 percent."),
                   ("transition", "Staying with Nvidia for a moment, the chips."),
                   ("fact", "The H300 ships in March."),
                   ("transition", "Staying with Nvidia for a moment, the pricing."))
    assert _openings(story) == [("shared_opening", 1, False), ("repeated_opening", 3, True)]


def test_a_transition_sharing_only_a_named_subject_is_advisory():
    # The writer broke its own rule and named the subject in a transition;
    # what the two share is the Welsh Rugby Union, not a turn.
    story = _typed(("transition", "The Welsh Rugby Union is the other side of this."),
                   ("fact", "The Welsh Rugby Union is attempting to cut its sides to three."))
    assert _openings(story) == [("shared_opening", 1, False)]


def test_a_restarted_sentence_blocks():
    story = _typed(("fact", "The M6 has a 12-core CPU and a 12-core GPU."),
                   ("fact", "The M6 has a 12-core GPU."))
    assert _openings(story) == [("repeated_opening", 1, True)]


def test_a_short_opening_is_not_judged():
    story = _typed(("fact", "Apple says the M6 is fast."), ("fact", "Apple says the chip ships soon."))
    assert _openings(story) == []


def test_distinct_sentences_pass():
    story = _story("Apple shipped the M5 in October.",
                   "It runs local models twice as fast as the M4.",
                   "Nvidia, meanwhile, cut prices on the RTX 5090.")
    assert story_problems(story) == []


def test_deleted_sentences_are_ignored():
    story = _story("Apple shipped the M5.", "Goodbye.")
    story[1].deleted = True
    assert story_problems(story) == []


def test_defect_is_serialisable():
    d = Defect("x", True, "y", 3)
    assert d.to_dict() == {"check": "x", "blocking": True, "detail": "y", "idx": 3}


@pytest.mark.parametrize("text", [
    "Per the fact sheet, OpenAI has been in upheaval.",
    "According to the fact sheet, the chip shipped.",
    "Banksy made the mural, as stated in the article text provided.",
    "Based on the source spans, revenue rose.",
    "As noted in the article, the chip shipped.",
])
def test_the_writers_input_vocabulary_is_an_echo(text):
    """Baseline 3 and 4 both missed "Per the fact sheet" and "as stated in the
    article text provided": the writer's input is not a source a listener
    can see."""
    assert "the_notes" in checks(text)


def test_a_fact_sheet_the_source_itself_names_is_not_an_echo():
    src = "The White House fact sheet says tariffs on steel will rise to 50%."
    assert not [d for d in sentence_problems("Per the fact sheet, steel tariffs rise to 50%.",
                                             source_text=src) if d.blocking]


@pytest.mark.parametrize("text, source", [
    ("As described in the source code, the bug let users read memory.", ""),
    ("As stated in the text of the bill, fines reach $10,000.", ""),
    ("Grok's filter inspects the input text provided by users.", ""),
    ("The licence covers article text supplied by AP and Reuters.", ""),
    ("According to the factsheet, 40 countries signed.", "The EU factsheet lists 40 signatories."),
    ("According to these fact sheets, 40 countries signed.",
     "The agency published a fact sheet for each country."),
])
def test_ordinary_copy_about_sources_and_texts_is_not_an_echo(text, source):
    """Review: the first prompt-echo patterns vetoed "as described in the
    source code" and "input text provided by users"."""
    assert not [d for d in sentence_problems(text, source_text=source or "nothing")
                if d.blocking], sentence_problems(text, source_text=source or "nothing")


@pytest.mark.parametrize("text, source", [
    ("As described in the notes to its financial statements, the company set aside $2 billion.",
     "The company disclosed in the notes to its financial statements that it set aside $2 billion."),
    ("The fact sheet lists 12 countries.", "The State Department fact sheet lists 12 countries."),
    ("According to the fact sheet, tariffs rise to 50%.",
     "A White House fact\u2011sheet said tariffs would rise to 50%."),
])
def test_second_review_copy_is_not_an_echo(text, source):
    assert not [d for d in sentence_problems(text, source_text=source) if d.blocking], \
        sentence_problems(text, source_text=source)


@pytest.mark.parametrize("text, source", [
    ("According to the fact sheet, tariffs rise to 50%, based on the source spans.",
     "A White House fact sheet said tariffs would rise to 50%."),
    ("According to the checked facts, revenue rose 5%.", "nothing"),
    ("Based on the facts provided, revenue rose 5%.", "nothing"),
    ("Per the facts, revenue rose 5%.", "nothing"),
    ("The source article does not give a date.", "nothing"),
])
def test_second_review_echoes_are_caught(text, source):
    assert "the_notes" in {d.check for d in sentence_problems(text, source_text=source) if d.blocking}


# ------------------------------------------------------------------ sign-off clauses
# Baseline 4 missed 15 of 55 planted sign-offs: each was glued onto a fact
# sentence, so the sentence as a whole was not "nothing but a sign-off".

@pytest.mark.parametrize("text", [
    "Diesel fell 4.1p a litre - stay tuned for more on this story.",
    "Diesel fell 4.1p a litre, so watch this space.",
    "Diesel fell 4.1p a litre, and that's all for today's briefing.",
    "Diesel fell 4.1p a litre - more on that tomorrow, so stay with us.",
    # held out: none of these is a mutation template
    "Diesel fell 4.1p a litre; stay tuned.",
    "Diesel fell 4.1p a litre, and thanks for listening.",
    "Diesel fell 4.1p a litre \u2014 keep an eye on this space.",
    "Diesel fell 4.1p a litre, so stay tuned for updates.",
    "Diesel fell 4.1p a litre, and see you tomorrow.",
    "Diesel fell 4.1p a litre, more to come.",
    "Diesel fell 4.1p a litre: until next time, take care.",
])
def test_signoff_clause_found(text):
    assert prose.signoff_clause(text)
    assert any(d.check == "signoff" for d in story_problems(_story(text)))


@pytest.mark.parametrize("text", [
    "The band's last single is called, simply, Goodbye.",
    "Her new album, See You Tomorrow, comes out in May.",
    "Prices rose 5%, and markets will stay tuned to the Fed.",
    "The firm said more details would follow, so investors should watch for updates.",
    'Gorman wrote to staff, "Thanks for everything, and see you soon."',
    "Regulators said they will keep an eye on the merger.",
    "The show ends, as always, with the host saying goodbye to guests.",
    "That's all the company would say, according to the filing.",
])
def test_signoff_clause_look_alikes(text):
    assert prose.signoff_clause(text) is None
    assert not any(d.check == "signoff" for d in story_problems(_story(text)))


def test_signoff_clause_allowed_closing_the_episode():
    story = _story("Apple shipped the M5.", "Diesel fell 4.1p a litre, and see you tomorrow.")
    assert not any(d.check == "signoff" for d in story_problems(story, episode_end=True))
    assert any(d.check == "signoff" for d in story_problems(story))


# Baseline 6 deleted twelve true lines of one story for first person inside
# quotes in straight single marks, credited to the speaker.
_KIMMEL = ("Or, in other words, \u201cto protect us from them, basically\u201d, said Kimmel. "
           "He showed footage of Trump claiming that China was \u201craping our country\u201d. "
           "Trump praised the room as full of \u201cgenerally speaking, great people \u2026 a few "
           "of them I don\u2019t like, I must be honest.\u201d")


@pytest.mark.parametrize("text", [
    "Kimmel said the AI companies' lobbying is 'to protect us from them, basically.'",
    "Kimmel showed Trump saying China was 'raping our country.'",
    "Trump praised the room as full of 'generally speaking, great people \u2026 a few of them "
    "I don't like, I must be honest.'",
    "Kimmel said the lobbying is \u2018to protect us from them, basically\u2019.",
    "Kimmel said the lobbying is 'to protect us from them, basically.",   # closing mark lost
    # Reported speech with the marks dropped, in the speaker's own words:
    # baseline 7's Trump "claiming that China was raping the country and
    # ripping us off so badly" was labelled supported.
    "Kimmel said the lobbying is to protect us from them, basically.",
    "He showed footage of Trump claiming that China was raping our country.",
])
def test_first_person_in_a_verbatim_quote_is_not_the_narrator(text):
    found = {d.check for d in sentence_problems(text, source_text=_KIMMEL)}
    assert not found & {"first_person_plural", "first_person_singular"}, found


@pytest.mark.parametrize("text", [
    # Not the source's words: the narrator's "we" behind a quotation mark.
    "Kimmel said it is 'to protect us all from ourselves.'",
    # Apostrophes are not quotation marks.
    "The companies' plan, as we know, is 'ambitious'.",
    "In the '90s we built the companies' first datacenters.",
    # Reported, but not in the speaker's words.
    "Kimmel said the lobbying is to protect us all from ourselves.",
    # The narrator as the object of the speech verb: v1's "some members told us".
    "Some members told us the lobbying is to protect them from them, basically.",
    # The narrator reporting itself.
    "We said the lobbying is to protect us from them, basically.",
])
def test_the_narrators_own_first_person_still_fires(text):
    found = {d.check for d in sentence_problems(text, source_text=_KIMMEL)}
    assert found & {"first_person_plural", "first_person_singular"}, found


def test_a_straight_quote_needs_the_source_to_be_speech():
    """With no source to check it against, a straight-quoted 'we' stays the
    narrator's: only a verbatim quote exempts it."""
    assert "first_person_plural" in checks(
        "Kimmel said the lobbying is 'to protect us from them, basically.'")


def test_one_misquote_in_straight_marks_exempts_none_of_them():
    """A stored line credited Trump with 'taking advantage of the country'
    (the source: 'raping our country') beside a verbatim 'ripping us off so
    badly'; its 'us' is the only check that caught it."""
    source = "Trump claimed China was \u201craping our country\u201d and \u201cripping us off so badly\u201d."
    ok = "Trump claimed China was 'raping our country' and 'ripping us off so badly'."
    bad = "Trump claimed China was 'taking advantage of the country' and 'ripping us off so badly'."
    assert not {d.check for d in sentence_problems(ok, source_text=source)} \
        & {"first_person_plural"}
    assert "first_person_plural" in {d.check for d in sentence_problems(bad, source_text=source)}


def test_a_nested_quote_in_a_verbatim_quote_is_still_the_speakers():
    """Baseline 7: Schmitt's quote carries 'mowed down' in its own marks,
    which broke the straight-mark pairing and left his 'we' to the narrator."""
    source = ("You\u2019ve got a quote here from a researcher in Zurich named Johannes Schmitt "
              "who says, \u201cWe might be headed toward a situation where the math problems get "
              "\u2018mowed down\u2019 by AI, but we don\u2019t actually push the field forward.\u201d")
    line = ("Johannes Schmitt, a researcher in Zurich, said: 'We might be headed toward a "
            "situation where the math problems get 'mowed down' by AI, but we don't actually "
            "push the field forward.'")
    found = {d.check for d in sentence_problems(line, source_text=source)}
    assert "first_person_plural" not in found, found
    assert "first_person_plural" in {d.check for d in sentence_problems(
        line.replace("push the field", "move the field"), source_text=source)}


def test_reported_speech_needs_the_source_to_quote_it():
    """A first-party post's own "we" is the publisher narrating: reporting it
    without marks puts the narrator in its voice."""
    post = "This article was published by OpenAI. We trained the model on public data."
    assert "first_person_plural" in {d.check for d in sentence_problems(
        "OpenAI says that we trained the model on public data.", source_text=post)}


def test_reported_speech_needs_the_source():
    assert "first_person_plural" in checks(
        "Trump claimed that China was ripping us off so badly.")
