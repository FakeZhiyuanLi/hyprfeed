"""A story is told in passages, by one narrator.

Two voices were tried and reverted: switching every few seconds read as
choppy, because synthetic voices never overlap or interrupt, so every swap
lands as a hard cut. What survived the experiment is the SPLIT — building a
story in movements is what let the writer go deep without padding, and it
means each piece is synthesised and cached on its own.
"""

import pytest

import config
from stages import narrate, segment

REPORTS = [
    {"story": {"title": "Chrome ships faster updates", "url": "u1"},
     "slots": {"lede": "Google is piloting twice-weekly Chrome updates.",
               "so_what": None, "numbers": ["1,072 bugs fixed"],
               "scale_anchor": None, "quote": None, "tension": None}},
    {"story": {"title": "Apple hints at a paid AI tier", "url": "u2"},
     "slots": {"lede": "Apple may charge for extra AI usage.",
               "so_what": None, "numbers": [], "scale_anchor": None,
               "quote": None, "tension": None}},
]

RAW = {
    "title": "Morning Briefing",
    "intro": "Two things today, and the second one surprised me.",
    "items": [
        {"story_index": 0, "passages": [
            {"sentences": ["Chrome is updating twice a week now."]},
            {"sentences": ["That is a real shift.",
                           "They fixed 1,072 bugs across two releases."]},
            {"sentences": ["No restart needed, which is the interesting part."]},
        ]},
        {"story_index": 1, "passages": [
            {"sentences": ["Then, to Apple."]},
            {"sentences": ["They may start charging for heavier AI use."]},
            {"sentences": ["Whether anyone pays is another question."]},
        ]},
    ],
    "outro": "Back tomorrow.",
}


def test_passages_flatten_into_the_body_every_gate_reads():
    got = segment.join_sentences(RAW)
    assert got["items"][0]["body"] == (
        "Chrome is updating twice a week now. That is a real shift. "
        "They fixed 1,072 bugs across two releases. "
        "No restart needed, which is the interesting part.")


def test_the_order_survives_for_narration():
    got = segment.join_sentences(RAW)
    texts = [p["text"] for p in got["items"][0]["passages"]]
    assert texts[1] == ("That is a real shift. "
                        "They fixed 1,072 bugs across two releases.")


def test_no_speaker_is_recorded_anywhere():
    # One narrator. A speaker field would be the two-voice format leaking
    # back in, and narrate would have nothing to do with it.
    built = segment.build(segment.join_sentences(RAW), REPORTS)
    assert all("speaker" not in p for p in built["passages"])
    assert "speaker_counts" not in built


def test_the_running_order_is_intro_then_stories_then_outro():
    built = segment.build(segment.join_sentences(RAW), REPORTS)
    assert built["passages"][0]["text"] == RAW["intro"]
    assert built["passages"][-1]["text"] == RAW["outro"]
    assert built["script_text"] == " ".join(p["text"] for p in built["passages"])


def test_a_passage_that_stops_mid_sentence_is_caught():
    broken = {**RAW, "items": [RAW["items"][0],
              {"story_index": 1, "passages": [
                  {"sentences": ["Then, to Apple."]},
                  {"sentences": ["They may charge for heavier use and"]},
                  {"sentences": ["Right."]}]}]}
    problems = segment.truncation_problems(segment.join_sentences(broken))
    assert problems and "passage 2" in problems[0]


def test_the_schema_asks_for_several_passages():
    passages = segment._STORY_SCHEMA["properties"]["passages"]
    assert passages["minItems"] == config.MIN_PASSAGES_PER_STORY
    assert "speaker" not in passages["items"]["properties"]


# --- narration -------------------------------------------------------------

class _Alignment:
    def __init__(self, text):
        self.characters = list(text)
        self.starts = [i * 0.1 for i in range(len(text))]
        self.ends = [(i + 1) * 0.1 for i in range(len(text))]


@pytest.fixture
def spoken(monkeypatch):
    calls = []
    monkeypatch.setattr(narrate.tts, "synthesize",
                        lambda text, voice: (calls.append((text, voice))
                                             or (f"TAKE:{text}".encode(),
                                                 _Alignment(text), "f")))
    monkeypatch.setattr(narrate.runs, "cached_bytes", lambda *a, **k: None)
    monkeypatch.setattr(narrate.runs, "write_cached_bytes", lambda d, f, b: f)
    monkeypatch.setenv(config.VOICE_ID_ENV, "voice-one")
    return calls


SCRIPT = {"passed": True, "claims_verified": False,
          "script_text": "Aaa. Bbb. Ccc.", "tts_text": "Aaa. Bbb. Ccc.",
          "passages": [{"text": "Aaa."}, {"text": "Bbb."}, {"text": "Ccc."}]}


def test_short_passages_become_ONE_request_in_the_one_voice(spoken, monkeypatch):
    # Packed, not one request each: every extra boundary is a place the voice
    # restarts, and 22 readings of one episode is what "robotic" sounded like.
    monkeypatch.setattr(narrate.audio, "stitch", lambda takes, **kw: b"x")
    narrate.narrate(SCRIPT, None)
    assert [t for t, _ in spoken] == ["Aaa. Bbb. Ccc."]
    assert {v for _, v in spoken} == {"voice-one"}


def test_the_takes_are_stitched_in_order(spoken, monkeypatch):
    handed = {}
    monkeypatch.setattr(narrate.audio, "stitch",
                        lambda takes, **kw: handed.setdefault("t", takes) and b"x" or b"x")
    narrate.narrate(SCRIPT, None)
    assert handed["t"] == [b"TAKE:Aaa. Bbb. Ccc."], "one packed reading"


def test_timings_carry_the_gap_between_readings(spoken, monkeypatch):
    """A gap exists only where a reading boundary does — and a boundary only
    appears when the text will not fit in one request."""
    monkeypatch.setattr(narrate.audio, "stitch", lambda takes, **kw: b"x")
    big = "y" * (config.TTS_MAX_CHARS - 10)
    script = {**SCRIPT, "script_text": "x", "tts_text": "x",
              "passages": [{"text": big}, {"text": big}]}
    meta = narrate.narrate(script, None)
    assert len(meta["passages"]) == 2, "too big to pack into one"
    first = meta["passages"][0]["duration_seconds"]
    assert meta["passages"][1]["start_seconds"] == pytest.approx(
        first + config.PASSAGE_GAP_SECONDS, abs=.01)


# --- repetition -------------------------------------------------------------
# run27 died undraftable after five attempts. Items 2, 3 and 4 all opened with
# the same sentence — the writer had got stuck and repeated one story's
# passage across three others. The gates downstream all caught it and all
# named it something else, so every retry went off fixing a label while the
# real defect sat untouched.

def test_a_passage_repeated_across_stories_is_named_as_repetition():
    stuck = {
        "intro": "Three things today.",
        "items": [
            {"story_index": 0, "passages": [
                {"sentences": ["Asana's migration is the one that lingers."]},
                {"sentences": ["Twelve thousand dollars against six million."]}]},
            {"story_index": 1, "passages": [
                {"sentences": ["Asana's migration is the one that lingers."]},
                {"sentences": ["Something else entirely."]}]},
        ],
        "outro": "Back tomorrow.",
    }
    problems = segment.repetition_problems(segment.join_sentences(stuck))
    assert problems, "the same passage in two stories is repetition"
    assert "repeat" in problems[0].lower() or "same" in problems[0].lower()


def test_repetition_is_caught_before_share(monkeypatch):
    # Both gates fire on a stuck draft: repeating one story's passage across
    # the others also makes that story look dominant. The retry is shown ONE
    # defect, so it must be the one that is actually wrong.
    import inspect
    source = inspect.getsource(segment.evaluate)
    assert source.index("repetition_problems") < source.index("share_problems"), \
        "repetition must be named before the gates that mislabel it"


def test_an_example_from_the_brief_spoken_verbatim_is_caught():
    """run46 opened its Grok story "Then, to the breach at Microsoft." — the
    prompt's own example, naming a company absent from the story. It reads as
    an ordinary transition, so nothing checking SHAPE would question it, and
    with verification gone a wrong name would have been spoken aloud."""
    copied = {
        "intro": "Two things today.",
        "items": [
            {"story_index": 0, "passages": [
                {"sentences": ["LinkedIn added a button on July 30."]}]},
            {"story_index": 1, "passages": [
                {"sentences": ["Then, to the breach at Microsoft.",
                               "Researchers got past Grok's guardrails."]}]},
        ],
        "outro": "Back tomorrow.",
    }
    problems = segment.worked_example_problems(segment.join_sentences(copied))
    assert len(problems) == 1, problems
    assert "Microsoft" in problems[0]


def test_a_turn_written_in_the_writers_own_words_passes():
    fine = {
        "intro": "Two things today.",
        "items": [
            {"story_index": 0, "passages": [
                {"sentences": ["LinkedIn added a button on July 30."]}]},
            {"story_index": 1, "passages": [
                {"sentences": ["Then, to Grok, which leaks user data."]}]},
        ],
        "outro": "Back tomorrow.",
    }
    assert segment.worked_example_problems(segment.join_sentences(fine)) == []


def test_a_copied_example_is_named_before_the_turn_repeats():
    # A copied example is a WRONG NAME, not a stylistic repeat. The retry is
    # shown one defect, so it must not be told to vary a false sentence.
    import inspect
    source = inspect.getsource(segment.evaluate)
    assert source.index("worked_example_problems") < source.index("repetition_problems"), \
        "a fabricated name outranks how the turns vary"


def test_the_same_turn_into_two_stories_is_repetition():
    """run45 shipped three stories opening "Unrelated, and worth a few
    minutes." Each story is written by its own call and cannot see the others,
    so a transition that fits any story is the one every story picks. It sat
    under REPETITION_MIN_CHARS and the whole-passage comparison never saw it.
    """
    same_turn = {
        "intro": "Three things today.",
        "items": [
            {"story_index": 0, "passages": [
                {"sentences": ["LinkedIn added a button on July 30."]}]},
            {"story_index": 1, "passages": [
                {"sentences": ["Unrelated, and worth a few minutes."]},
                {"sentences": ["Stampli cut its launch hours by two thirds."]}]},
            # THE SAME WORDS, run into a colon: a different sentence, an
            # identical turn. Whole-sentence matching sees only the first two.
            {"story_index": 2, "passages": [
                {"sentences": ["Unrelated, and worth a few minutes: Grok "
                               "leaks user data."]}]},
        ],
        "outro": "Back tomorrow.",
    }
    problems = segment.repetition_problems(segment.join_sentences(same_turn))
    # Item 3 is the colon variant — the one whole-sentence matching missed.
    assert len(problems) == 1, problems
    assert "item 3 opens with the same words as item 2" in problems[0]


def test_turns_that_name_their_own_subject_are_not_repetition():
    """The fix is that the turn names the subject, which differs per story —
    that is what makes independent calls diverge without seeing each other."""
    named = {
        "intro": "Three things today.",
        "items": [
            {"story_index": 0, "passages": [
                {"sentences": ["LinkedIn added a button on July 30."]}]},
            {"story_index": 1, "passages": [
                {"sentences": ["Then, to Stampli, which cut its launch "
                               "hours by two thirds."]}]},
            {"story_index": 2, "passages": [
                {"sentences": ["Staying with security for a moment: Grok "
                               "leaks user data."]}]},
        ],
        "outro": "Back tomorrow.",
    }
    assert segment.repetition_problems(segment.join_sentences(named)) == []


def test_a_story_reusing_its_own_phrase_is_not_repetition():
    # Within ONE story, echoing a phrase is ordinary spoken emphasis.
    fine = {
        "intro": "One thing today.",
        "items": [{"story_index": 0, "passages": [
            {"sentences": ["Twelve thousand dollars."]},
            {"sentences": ["Twelve thousand dollars, against a six million estimate."]}]}],
        "outro": "Back tomorrow.",
    }
    assert segment.repetition_problems(segment.join_sentences(fine)) == []


def test_distinct_stories_pass():
    clean = {
        "intro": "Two things today.",
        "items": [
            {"story_index": 0, "passages": [{"sentences": ["Chrome updates weekly now."]}]},
            {"story_index": 1, "passages": [{"sentences": ["Apple may charge for AI."]}]},
        ],
        "outro": "Back tomorrow.",
    }
    assert segment.repetition_problems(segment.join_sentences(clean)) == []


# --- a story repeating itself ------------------------------------------------
# run55 SHIPPED AUDIO of story 2 saying "Then, to Quantization-Aware Healing."
# five times and "Staying with Quantization-Aware Healing for a moment." four
# times: ten passages, three distinct. `repetition_problems` looked ACROSS
# stories only, on the reasoning that a repeated phrase inside one story is
# ordinary spoken emphasis. That is true of a PHRASE inside a sentence and
# false of a whole passage, which is a movement of the telling and is never
# said twice on purpose. The 40-character floor hid it twice over: the
# transition is 36 characters.

def test_a_story_that_repeats_a_whole_passage_is_caught():
    stuck = [{"sentences": ["Then, to Quantization-Aware Healing."],
              "text": "Then, to Quantization-Aware Healing."},
             {"sentences": ["A four-bit model beat its own teacher."],
              "text": "A four-bit model beat its own teacher."},
             {"sentences": ["Then, to Quantization-Aware Healing."],
              "text": "Then, to Quantization-Aware Healing."}]
    report = {"story": {"title": "Quantization-Aware Healing", "url": "u"},
              "slots": {"lede": "A compressed model beat its source.",
                        "so_what": None, "tension": None, "numbers": [],
                        "quote": None, "scale_anchor": None}}
    problems = segment._story_problems(stuck, report, 1)
    assert any("repeat" in p.lower() or "twice" in p.lower() for p in problems), problems


def test_a_short_repeated_passage_is_caught_too():
    """The floor exists so short lines may recur ACROSS stories. Inside one
    story there is no length at which saying the same movement again is
    intended — and the line that shipped was under the floor."""
    stuck = [{"sentences": ["Right."], "text": "Right."},
             {"sentences": ["Something happened today."],
              "text": "Something happened today."},
             {"sentences": ["Right."], "text": "Right."}]
    report = {"story": {"title": "A story", "url": "u"},
              "slots": {"lede": "It happened.", "so_what": None,
                        "tension": None, "numbers": [], "quote": None,
                        "scale_anchor": None}}
    assert segment._story_problems(stuck, report, 1)


def test_a_story_whose_passages_all_differ_passes():
    fine = [{"sentences": [f"Movement number {i} of the telling."],
             "text": f"Movement number {i} of the telling."} for i in range(5)]
    report = {"story": {"title": "A story", "url": "u"},
              "slots": {"lede": "It happened.", "so_what": None,
                        "tension": None, "numbers": [], "quote": None,
                        "scale_anchor": None}}
    assert [p for p in segment._story_problems(fine, report, 1)
            if "repeat" in p.lower()] == []
