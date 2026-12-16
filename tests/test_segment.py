"""The podcast segment gates.

Every case here is a defect a real free-model briefing actually produced, not
a hypothetical: the URL in the link field, the transition that names something
unheard, one story eating the briefing, the notes read aloud.
"""

import pytest

import config
from stages import segment

REPORTS = [
    {"story": {"title": "Chrome ships faster updates", "url": "u1"},
     "slots": {"lede": "Google is piloting twice-weekly Chrome updates that "
                       "need no restart.",
               "so_what": None, "numbers": ["1,072 bugs fixed in two releases"],
               "scale_anchor": None, "quote": None,
               "tension": "The no-restart path is macOS only."}},
    {"story": {"title": "Apple hints at a paid AI tier", "url": "u2"},
     "slots": {"lede": "Apple may charge for extra AI usage through iCloud "
                       "Plus.",
               "so_what": None, "numbers": [], "scale_anchor": None,
               "quote": None, "tension": None}},
]


def _segment(**overrides):
    base = {
        "title": "Morning Briefing",
        "intro": "Two stories: Chrome updates, and what Apple may charge for.",
        "items": [
            {"story_index": 0, "body": "Chrome will update twice a week without making you "
                     "restart it."},
            {"story_index": 1, "body": "Apple may start charging for heavier AI use."},
        ],
        "outro": "Back tomorrow.",
    }
    base.update(overrides)
    return base


# --- unspeakable text ------------------------------------------------------


def test_a_url_in_a_body_is_rejected():
    bad = _segment(items=[
        {"story_index": 0, "body": "Chrome updates faster. See https://example.org/chrome"},
        {"story_index": 1, "body": "Apple may charge for AI."},
    ])
    assert segment.unspeakable_problems(bad)


def test_clean_spoken_text_passes():
    assert segment.unspeakable_problems(_segment()) == []


# --- links -----------------------------------------------------------------




# --- share -----------------------------------------------------------------

def test_the_share_ceiling_is_never_tighter_than_an_even_split():
    """A flat 40% is unsatisfiable for two stories, where each item is 50% by
    arithmetic — the gate fired on a briefing with nothing wrong with it."""
    even = _segment(items=[
        {"story_index": 0, "body": "one two three four five"},
        {"story_index": 1, "body": "six seven eight nine ten"},
    ])
    assert segment.share_problems(even, REPORTS) == []


def test_one_story_swallowing_the_briefing_is_rejected():
    lopsided = _segment(items=[
        {"story_index": 0, "body": " ".join(["word"] * 200)},
        {"story_index": 1, "body": "short one here"},
    ])
    assert segment.share_problems(lopsided, REPORTS)


# --- coverage --------------------------------------------------------------

def test_a_dropped_story_is_rejected():
    bad = _segment(items=[_segment()["items"][0]])
    assert any("dropped" in p for p in segment.coverage_problems(bad, REPORTS))


def test_a_repeated_story_is_rejected():
    bad = _segment(items=[
        {"story_index": 0, "body": "a"},
        {"story_index": 0, "body": "b"},
        {"story_index": 1, "body": "c"},
    ])
    assert any("2 times" in p for p in segment.coverage_problems(bad, REPORTS))


# --- passthrough -----------------------------------------------------------

def test_reading_the_notes_aloud_is_rejected():
    """A real free-model briefing lifted 17 consecutive words from its notes.

    The run is scored by CONTENT words — not names, figures or stopwords — so
    the copied span has to be substantial before it counts. A short sentence
    that happens to echo the notes is not passthrough, which is why this
    fixture reproduces the length that actually shipped.
    """
    notes = REPORTS[0]["slots"]["lede"]
    lifted = dict(REPORTS[0], slots=dict(
        REPORTS[0]["slots"],
        lede="OpenAI disbanded its preparedness team, shifting safety "
             "responsibilities to existing teams as the company moves toward "
             "an IPO."))
    reports = [lifted, REPORTS[1]]
    bad = _segment(items=[
        {"story_index": 0, "body": "OpenAI disbanded its preparedness team, shifting safety "
                 "responsibilities to existing teams as the company moves "
                 "toward an IPO."},
        {"story_index": 1, "body": "Apple may charge for heavier use."},
    ])
    problems = segment.passthrough_problems(bad, reports)
    assert problems, f"a verbatim lift of the notes must be caught ({notes!r})"


def test_a_short_echo_of_the_notes_is_not_passthrough():
    """The gate must not fire on a sentence that merely shares a few words —
    that would make every retelling undraftable."""
    ok = _segment(items=[
        {"story_index": 0, "body": "Chrome will update twice a week, and you will not have to "
                 "restart it."},
        {"story_index": 1, "body": "Apple may charge for heavier use."},
    ])
    assert segment.passthrough_problems(ok, REPORTS) == []


# --- assembly --------------------------------------------------------------

def test_spoken_text_is_intro_bodies_outro_in_order():
    """The turn between stories now lives inside the body, so spoken_text is
    simply intro, each body in order, outro."""
    spoken = segment.spoken_text(_segment())
    assert spoken.startswith("Two stories")
    assert "Chrome will update twice a week" in spoken
    assert spoken.rstrip().endswith("Back tomorrow.")

def test_build_measures_rather_than_targets():
    built = segment.build(_segment(), REPORTS)
    assert built["story_count"] == 2
    assert built["word_count"] == len(built["spoken_text"].split())
    assert built["estimated_seconds"] == pytest.approx(
        built["word_count"] / config.WORDS_PER_SECOND, abs=0.05)


def test_a_thin_news_day_fails_loudly_rather_than_padding():
    """No model call: a briefing that cannot be made is a real outcome."""
    with pytest.raises(segment.SegmentRejected):
        segment.generate(REPORTS[:1], run=None)



def test_an_internal_slash_is_still_speakable():
    """"24/7" and "and/or" are ordinary speech; only a LEADING slash is a path."""
    ok = _segment(items=[
        {"story_index": 0, "body": "It runs 24/7 and/or on demand."},
        {"story_index": 1, "body": "Apple may charge for AI."},
    ])
    assert segment.unspeakable_problems(ok) == []



def test_the_two_text_fields_agree():
    """script_text is the source of truth; stripping tags from tts_text must
    yield it exactly. They are identical while the briefing carries no audio
    tags — this test is what will catch the first tag that breaks the round
    trip."""
    built = segment.build(_segment(), REPORTS)
    assert built["script_text"] == built["spoken_text"]
    assert built["tts_text"] == built["script_text"]
    assert "[" not in built["tts_text"]


def test_a_story_is_labelled_by_its_position_not_by_the_model(monkeypatch):
    """Misfiling is structurally impossible, which is why no gate looks for it.

    A `misassignment_problems` gate used to compare each body's names and
    figures against every story's notes and reject the briefing when another
    story matched better. It was built when ONE call wrote the whole episode
    and returned its own `story_index` values, which it once returned shifted
    by one. The writer now gets one call per story and never sees the index at
    all — `generate` stamps it from the loop — so the gate could no longer
    catch anything, and run44 died on its false positive: a correctly filed
    Grok passage whose only extractable token was the digit "4", scored 1
    against another story and 0 against its own. Pin the property that
    replaced it instead.
    """
    # POSITION -> TITLE, not a sequence. Stories are written in parallel, so
    # completion order is not input order; what must hold is that each call
    # was handed the story its position points at.
    written = {}

    def fake_write(report, position, total, run, *, label, passages=None):
        written[position] = report["story"]["title"]
        first = f"Story {position} of {total}."
        second = (f"A second passage for story {position}, distinct from the "
                  f"others so repetition has nothing to catch.")
        return [{"sentences": [first], "text": first},
                {"sentences": [second], "text": second}]

    monkeypatch.setattr(segment, "_write_story", fake_write)
    monkeypatch.setattr(segment, "_write_framing", lambda *a, **kw: {
        "title": "Three things", "intro": "Morning.", "outro": "Back tomorrow."})

    reports = [REPORTS[0], REPORTS[1], REPORTS[0]]
    result = segment.generate(reports, run=None)

    assert [item["story_index"] for item in result["items"]] == [0, 1, 2]
    assert written == {i + 1: r["story"]["title"] for i, r in enumerate(reports)}, \
        "each call must be handed the story its position points at"


def test_a_share_overrun_of_one_point_is_not_a_defect():
    """A real briefing came in at 51% against a 50% ceiling and was thrown
    away. That is the caption-cap mistake: a gate overrun by one is a gate set
    too low."""
    three = [REPORTS[0], REPORTS[1], REPORTS[1]]
    items = [
        {"story_index": 0, "body": " ".join(["word"] * 51)},
        {"story_index": 1, "body": " ".join(["word"] * 25)},
        {"story_index": 2, "body": " ".join(["word"] * 24)},
    ]
    assert segment.share_problems(_segment(items=items), three) == []


def test_a_story_that_genuinely_dominates_is_still_caught():
    three = [REPORTS[0], REPORTS[1], REPORTS[1]]
    items = [
        {"story_index": 0, "body": " ".join(["word"] * 75)},
        {"story_index": 1, "body": " ".join(["word"] * 13)},
        {"story_index": 2, "body": " ".join(["word"] * 12)},
    ]
    assert segment.share_problems(_segment(items=items), three)


def test_a_body_that_stops_mid_clause_is_rejected():
    truncated = _segment(items=[
        {"story_index": 0, "body": "Chrome will update twice a week without "
                                   "making you restart it."},
        {"story_index": 1, "body": "Apple may charge for heavier AI use — "
                                   "the tier appears only for Free and Go plan —"},
    ])
    problems = segment.truncation_problems(truncated)
    assert problems, "an em-dash ending is the observed truncation"
    assert "item 2" in problems[0]


def test_a_body_that_stops_on_a_bare_word_is_rejected():
    truncated = _segment(items=[
        {"story_index": 0, "body": "Chrome updates twice weekly now."},
        {"story_index": 1, "body": "Four model sizes match higher"},
    ])
    assert segment.truncation_problems(truncated)


def test_a_truncated_intro_or_outro_is_rejected():
    assert segment.truncation_problems(_segment(intro="Two stories today and"))
    assert segment.truncation_problems(_segment(outro="Back tomorrow with"))


def test_finished_sentences_pass():
    assert segment.truncation_problems(_segment()) == []


def test_a_span_ending_in_a_quotation_passes():
    # Closing punctuation legitimately sits outside the terminal mark.
    quoted = _segment(outro='He called it "a complete rewrite."')
    assert segment.truncation_problems(quoted) == []


def test_an_abbreviation_or_ellipsis_ending_passes():
    assert segment.truncation_problems(_segment(outro="Back tomorrow, 6 a.m.")) == []
    assert segment.truncation_problems(_segment(outro="More on that Monday!")) == []


def test_truncation_is_caught_before_the_semantic_gates():
    # A body the writer never finished must be named as unfinished — judging
    # incomplete text for share or passthrough sends the writer off fixing
    # something it did not do wrong.
    truncated = _segment(items=[
        {"story_index": 0, "body": "Chrome updates twice weekly now."},
        {"story_index": 1, "body": "Apple may charge for heavier AI use and"},
    ])
    with pytest.raises(segment.SegmentRejected) as excinfo:
        segment.evaluate(truncated, REPORTS)
    assert "finish" in str(excinfo.value).lower()


# --- truncated repairs -----------------------------------------------------
# The repair path does not go through `evaluate`, so a rewrite that stops
# mid-sentence would ship exactly the audio the gate above exists to prevent.

def test_a_truncated_rewrite_is_asked_again(monkeypatch):
    calls = []

    def fake(purpose, prompt, schema, **kw):
        calls.append(kw.get("label"))
        if len(calls) == 1:
            return {"sentences": ["Apple may charge for heavier AI use and"]}
        return {"sentences": ["Apple may charge for heavier AI use."]}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    body = segment.rewrite_item("old body", REPORTS[1], ["a problem"], None,
                                label="rewrite-item2")
    assert body == "Apple may charge for heavier AI use."
    assert len(calls) == 2, "the writer gets one more attempt"
    assert calls[1] != calls[0], "the retry needs its own log entry"


def test_a_rewrite_truncated_twice_fails_loudly(monkeypatch):
    monkeypatch.setattr(
        segment.llm, "json_call",
        lambda *a, **kw: {"sentences": ["Apple may charge for heavier AI use and"]})
    with pytest.raises(segment.SegmentRejected):
        segment.rewrite_item("old body", REPORTS[1], ["a problem"], None,
                             label="rewrite-item2")


def test_a_truncated_reframe_is_asked_again(monkeypatch):
    calls = []

    def fake(purpose, prompt, schema, **kw):
        calls.append(kw.get("label"))
        return ({"sentences": ["Two stories today and"]} if len(calls) == 1
                else {"sentences": ["Two stories today."]})

    monkeypatch.setattr(segment.llm, "json_call", fake)
    text = segment.reframe("intro", "old intro", ["a title"], ["a problem"],
                           None, label="reframe-intro")
    assert text == "Two stories today."
    assert len(calls) == 2


def test_a_complete_repair_costs_one_call(monkeypatch):
    calls = []

    def fake(purpose, prompt, schema, **kw):
        calls.append(1)
        return {"sentences": ["Apple may charge for heavier AI use."]}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    segment.rewrite_item("old body", REPORTS[1], ["a problem"], None,
                         label="rewrite-item2")
    assert len(calls) == 1, "a good repair must not pay for a second call"


# --- the nested-string ceiling ---------------------------------------------
# Free Nemotron Ultra caps a string nested inside the items array at 256
# characters: across ten generations at temperature 0.9 no body ever exceeded
# it, including a request that explicitly asked for 120+ words. Top-level
# strings are not capped (one returned 2,586 characters), which is why intro
# and outro always arrived whole. An array of sentences keeps every string far
# under the ceiling, and measured 955 and 994 characters per item.

def test_the_schema_asks_for_sentences_not_one_long_string():
    # Now one level deeper: a story is TURNS, and each turn's spoken span is
    # an array of sentences. The reason is unchanged — a string nested here
    # comes back capped at 256 characters.
    passage = segment._STORY_SCHEMA["properties"]["passages"]["items"]
    assert passage["properties"]["sentences"]["type"] == "array"
    assert "body" not in segment._STORY_SCHEMA["properties"]
    assert "passages" in segment._STORY_SCHEMA["required"]


def test_sentences_are_joined_into_a_body_at_the_boundary():
    raw = {"items": [{"story_index": 0, "passages": [
        {"sentences": ["Chrome updates twice weekly."]},
        {"sentences": ["No restart is needed."]}]}]}
    normalised = segment.join_sentences(raw)
    assert normalised["items"][0]["body"] == (
        "Chrome updates twice weekly. No restart is needed.")
    assert "passages" in normalised["items"][0]


def test_joining_does_not_mutate_the_model_response():
    raw = {"items": [{"story_index": 0, "passages": [
        {"sentences": ["One.", "Two."]}]}]}
    segment.join_sentences(raw)
    assert raw["items"][0]["passages"][0]["sentences"] == ["One.", "Two."], \
        "raw is evidence"


def test_blank_sentences_are_dropped_rather_than_doubling_spaces():
    raw = {"items": [{"story_index": 0, "passages": [
        {"sentences": ["One.", "  ", "Two."]}]}]}
    assert segment.join_sentences(raw)["items"][0]["body"] == "One. Two."


def test_a_joined_body_still_reaches_every_gate():
    # The internal contract stays `body`, so the gates need no special case.
    raw = {"title": "Morning Briefing",
           "intro": "Two stories: Chrome updates, and what Apple may charge for.",
           "items": [{"story_index": 0, "passages": [
                        {"sentences": ["Chrome updates weekly."]}]},
                     {"story_index": 1, "passages": [
                        {"sentences": ["Apple may charge more and"]}]}],
           "outro": "Back tomorrow."}
    with pytest.raises(segment.SegmentRejected):
        segment.evaluate(segment.join_sentences(raw), REPORTS)


# --- the repair path uses the shape that is not capped ---------------------
# run15: `rewrite_item` asked for one `body` string and got exactly 256
# characters twice running, cut mid-word, and the run died. The segment
# writer had already stopped truncating once its item became an array of
# sentences, so the repair path takes the same shape.

def test_the_rewrite_schema_asks_for_sentences():
    props = segment._REWRITE_SCHEMA["properties"]
    assert "sentences" in props and props["sentences"]["type"] == "array"
    assert "body" not in props


def test_the_reframe_schema_asks_for_sentences():
    props = segment._REFRAME_SCHEMA["properties"]
    assert "sentences" in props and props["sentences"]["type"] == "array"


def test_a_rewrite_joins_its_sentences(monkeypatch):
    monkeypatch.setattr(segment.llm, "json_call", lambda *a, **kw: {
        "sentences": ["Apple may charge for heavier AI use.",
                      "The tier arrives in spring."]})
    body = segment.rewrite_item("old", REPORTS[1], ["a problem"], None,
                                label="rewrite-item2")
    assert body == ("Apple may charge for heavier AI use. "
                    "The tier arrives in spring.")


def test_a_reframe_joins_its_sentences(monkeypatch):
    monkeypatch.setattr(segment.llm, "json_call", lambda *a, **kw: {
        "sentences": ["Two stories today.", "Both about pricing."]})
    text = segment.reframe("intro", "old", ["t"], ["a problem"], None,
                           label="reframe-intro")
    assert text == "Two stories today. Both about pricing."


def test_a_truncated_sentence_in_a_repair_is_still_caught(monkeypatch):
    monkeypatch.setattr(segment.llm, "json_call", lambda *a, **kw: {
        "sentences": ["Apple may charge more.", "The sizes are one point two"]})
    with pytest.raises(segment.SegmentRejected):
        segment.rewrite_item("old", REPORTS[1], ["a problem"], None,
                             label="rewrite-item2")
