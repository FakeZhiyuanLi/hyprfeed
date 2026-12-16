"""One call per story, not one call per episode.

Asked for five stories at five passages each in a single structured call, the
writer spent its whole budget on story one — 82%, then 87%, then 91% of the
episode — and filled the rest with empty passages or one block copied five
times. Five of twelve calls came back with empty bodies. The episode-sized
request was simply too big.

A story is the unit everywhere else in this pipeline; it is the unit here
too. Each story is written against its own notes alone, which makes
cross-story repetition impossible by construction and lets one bad story be
rewritten without disturbing four good ones.
"""

import pytest

import config
from stages import segment

REPORTS = [
    {"story": {"title": "Chrome ships faster updates", "url": "u1"},
     "slots": {"lede": "Google is piloting twice-weekly Chrome updates.",
               "so_what": None, "numbers": ["1,072 bugs fixed"],
               "scale_anchor": None, "quote": None, "tension": None}},
    {"story": {"title": "Apple hints at a paid AI tier", "url": "u2"},
     "slots": {"lede": "Apple may charge for extra AI usage.",
               "so_what": None, "numbers": [], "scale_anchor": None,
               "quote": None, "tension": None}},
    {"story": {"title": "Liquid AI speeds up inference", "url": "u3"},
     "slots": {"lede": "Draft models cut latency.", "so_what": None,
               "numbers": ["3.2x faster"], "scale_anchor": None,
               "quote": None, "tension": None}},
]


def _passages(*texts):
    return [{"sentences": [t]} for t in texts]


# Each story opens on its OWN subject, as the prompt requires. A stub that
# returns one body for every story trips the opening-turn gate — correctly,
# since that is exactly the run45 defect — so the label varies the opening.
def _passages_for(label):
    which = label.split("story")[-1].split("-")[0] or "x"
    return _passages(
        f"Turning to the {which} story, here is what happened.",
        f"The mechanism behind story {which}, explained at some length.",
        f"The number that matters most in story {which} is a large one.",
        f"An objection a sceptical listener would raise about story {which}.",
        f"What to watch next, now that story {which} has landed.")


def test_each_story_gets_its_own_call(monkeypatch):
    seen = []

    def fake(purpose, prompt, schema, **kw):
        seen.append(kw.get("label"))
        if "framing" in (kw.get("label") or ""):
            return {"title": "Morning Briefing", "intro": "Morning. Three things.",
                    "outro": "That's your morning."}
        return {"passages": _passages_for(kw.get("label") or "")}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    built = segment.generate(REPORTS, None)
    story_calls = [s for s in seen if "story" in (s or "")]
    assert len(story_calls) == len(REPORTS), "one call per story"
    assert any("framing" in (s or "") for s in seen), "intro and outro are their own call"
    assert built["story_count"] == 3


def test_a_story_only_ever_sees_its_own_notes(monkeypatch):
    prompts = {}

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        prompts[label] = prompt
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        return {"passages": _passages("A.", "B.", "C.", "D.", "E.")}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    segment.generate(REPORTS, None)
    story_prompts = [p for label, p in prompts.items() if "story" in label]
    first = story_prompts[0]
    assert "Chrome" in first
    assert "Apple" not in first, "another story's notes cannot leak in"
    assert "Liquid" not in first


def test_one_bad_story_is_rewritten_alone(monkeypatch):
    attempts = []

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        attempts.append(label)
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        # story 2 stops mid-sentence the first time it is asked.
        if "story2" in label and label.count("retry") == 0:
            return {"passages": _passages("A.", "B.", "C.", "D.", "Cut off and")}
        return {"passages": _passages("A.", "B.", "C.", "D.", "E.")}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    segment.generate(REPORTS, None)
    retried = [a for a in attempts if "retry" in a]
    assert retried, "the broken story is asked again"
    assert all("story2" in a for a in retried), \
        "only the broken story is rewritten, never the whole episode"


def test_a_runaway_story_is_rewritten_alone(monkeypatch):
    """run48 wrote story 2 at 2,260 words while its neighbours ran ~270. The
    share gate caught it at 73% of the briefing and failed the whole EPISODE,
    throwing away three good stories. Length is a per-story defect, so it is
    one retry of the story that ran away."""
    attempts = []

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        attempts.append(label)
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        if "story2" in label and "retry" not in label:
            long_one = " ".join(f"Word{i} runs on and on here." for i in range(200))
            return {"passages": _passages(f"Turning to the second story. {long_one}",
                                          "Then the mechanism.", "Then a number.",
                                          "Then an objection.", "Then what is next.")}
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    segment.generate(REPORTS, None)
    retried = [a for a in attempts if "retry" in a]
    assert retried, "the runaway story is asked again"
    assert all("story2" in a for a in retried), \
        "only the runaway story is rewritten, never the whole episode"


def test_a_story_of_ordinary_length_is_not_flagged():
    """The brief asks for 250-400 words; the ceiling must leave real headroom
    so a story at the top of that range is never rejected for it."""
    body = " ".join(f"Sentence number {i} of ordinary length." for i in range(70))
    passages = [{"sentences": [body], "text": body}]
    problems = segment._story_problems(passages, REPORTS[0], 1)
    assert not [p for p in problems if "words" in p and "past" in p], problems


def test_a_story_that_never_comes_good_fails_the_run(monkeypatch):
    def fake(purpose, prompt, schema, **kw):
        if "framing" in (kw.get("label") or ""):
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        return {"passages": _passages("A.", "B.", "C.", "D.", "Never ends and")}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    with pytest.raises(segment.SegmentRejected):
        segment.generate(REPORTS, None)


def test_every_story_appears_exactly_once(monkeypatch):
    def fake(purpose, prompt, schema, **kw):
        if "framing" in (kw.get("label") or ""):
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        return {"passages": _passages("A.", "B.", "C.", "D.", "E.")}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    built = segment.generate(REPORTS, None)
    indices = [i["story_index"] for i in built["items"]]
    assert sorted(indices) == list(range(len(REPORTS))), \
        "coverage is now structural, not a gate the writer can fail"


# --- a story no model will write -------------------------------------------
# run36 died on a story about Grok exfiltrating user data through encrypted
# prompt-injection payloads: the fallback's provider refused the prompt with a
# bare 400 while the primary accepted the same text. The refusal was retried
# five times — it can never succeed — and then killed a run that had three
# finished stories in hand.

def test_a_story_the_models_refuse_is_dropped_not_fatal(monkeypatch):
    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        if "story2" in label:
            raise segment.llm.LLMError("provider refused this prompt (400)")
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    four = REPORTS + [{"story": {"title": "A fourth story", "url": "u4"},
                       "slots": {"lede": "Something happened.", "so_what": None,
                                 "numbers": [], "scale_anchor": None,
                                 "quote": None, "tension": None}}]
    built = segment.generate(four, None)
    assert built["story_count"] == 3, "the refused story is dropped, the rest ship"
    # story_index is positional against the stories that SURVIVED, so the
    # dropped one is identified by what it was about, not by its old number.
    titles = [i["title"] for i in built["items"]]
    assert "Apple hints at a paid AI tier" not in titles
    assert [i["story_index"] for i in built["items"]] == [0, 1, 2], \
        "the surviving stories are renumbered without gaps"


def test_dropping_below_the_minimum_still_fails(monkeypatch):
    def fake(purpose, prompt, schema, **kw):
        if "framing" in (kw.get("label") or ""):
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        raise segment.llm.LLMError("provider refused this prompt (400)")

    monkeypatch.setattr(segment.llm, "json_call", fake)
    with pytest.raises(segment.SegmentRejected):
        segment.generate(REPORTS, None)


# --- the opening ------------------------------------------------------------
# The first version opened "Morning." and fired three headlines with their
# figures, which is exhausting at seven in the morning and leaves the stories
# with nothing to deliver when they arrive.

def test_the_date_reaches_the_writer_already_spoken():
    # "20 August" is read aloud as "twenty August".
    assert segment._spoken_ordinal(1) == "first"
    assert segment._spoken_ordinal(20) == "twentieth"
    assert segment._spoken_ordinal(23) == "twenty-third"
    assert segment._spoken_ordinal(31) == "thirty-first"


def test_the_opening_is_written_at_its_own_temperature():
    # It has a required shape; at the writer's temperature one generation gave
    # phrases and the next gave headlines.
    import config
    assert config.FRAMING_TEMPERATURE < config.DRAFT_TEMPERATURE


def test_the_framing_call_is_told_the_day_and_the_length(monkeypatch):
    seen = {}

    def fake(purpose, prompt, schema, **kw):
        seen["prompt"] = prompt
        return {"title": "T", "intro": "Morning.", "outro": "Done."}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    segment._write_framing(REPORTS, [0, 1, 2], None, label=None, minutes=7.0)
    assert "7 minutes" in seen["prompt"], "they need to know if it fits the walk"
    assert "day" in seen["prompt"] or "Today is" in seen["prompt"]


def test_a_provider_refusal_that_is_not_an_llmerror_still_drops(monkeypatch):
    """run40 died where run36's fix should have caught it.

    The refusal arrives as the SDK's own BadRequestError, not as LLMError, so
    it sailed past `except (SegmentRejected, llm.LLMError)` and killed a run
    with four reports already paid for — the same failure the fix was written
    for, one exception type to the left.
    """
    class _BadRequest(Exception):
        status_code = 400

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        if "story2" in label:
            raise _BadRequest("Provider returned error")
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    four = REPORTS + [{"story": {"title": "A fourth story", "url": "u4"},
                       "slots": {"lede": "Something happened.", "so_what": None,
                                 "numbers": [], "scale_anchor": None,
                                 "quote": None, "tension": None}}]
    built = segment.generate(four, None)
    assert built["story_count"] == 3


def test_a_bug_in_the_writer_is_never_swallowed(monkeypatch):
    """Dropping every exception would turn a typo into a quietly shorter
    briefing. A programming error must still reach the operator."""
    def fake(purpose, prompt, schema, **kw):
        if "framing" in (kw.get("label") or ""):
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        raise AttributeError("'NoneType' object has no attribute 'strip'")

    monkeypatch.setattr(segment.llm, "json_call", fake)
    with pytest.raises(AttributeError):
        segment.generate(REPORTS, None)


def test_the_runtime_told_to_the_framing_covers_the_whole_episode(monkeypatch):
    """run50 announced "about six minutes" over 7.6 minutes of audio.

    The estimate ran over the story bodies alone. The intro and outro come
    back from the very call being told the number, so they cannot be counted,
    and narration leaves a gap between every passage that no word count holds.
    The runtime is the one claim in the opening a listener can check.
    """
    told = {}

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            told["prompt"] = prompt
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    built = segment.generate(REPORTS, None)

    import re
    match = re.search(r"runs about ([\d.]+) minutes", told["prompt"])
    assert match, told["prompt"][:400]
    announced = float(match.group(1))

    bodies = sum(len(i["body"].split()) for i in built["items"])
    story_only = bodies / config.WORDS_PER_SECOND / 60
    assert announced > story_only, \
        "the framing's own words and the passage gaps must be in the estimate"


# --- runtime target ---------------------------------------------------------
# run51 asked for nine stories, kept six, and ran 17.2 minutes against a
# 15-minute target. A FIXED passage floor cannot hold a runtime steady: the
# writer takes whatever floor it is given, and how many stories survive is not
# known until reporting has finished dropping them.

def test_the_briefing_holds_its_length_however_many_stories_survive():
    for stories in range(4, config.MAX_STORIES_PER_SEGMENT + 1):
        per_story = segment.passages_per_story(stories)
        passages = stories * per_story
        words = passages * config.WORDS_PER_PASSAGE + config.FRAMING_WORDS_ALLOWANCE
        minutes = (words / config.WORDS_PER_SECOND
                   + (passages - 1) * config.PASSAGE_GAP_SECONDS) / 60
        assert abs(minutes - config.SEGMENT_TARGET_MINUTES) <= 2, (
            f"{stories} stories x {per_story} passages projects {minutes:.1f} "
            f"min, more than two off the {config.SEGMENT_TARGET_MINUTES} target")


def test_a_story_is_never_shorter_or_longer_than_a_story_can_be():
    """The target divides, but a story still has to be tellable: five
    movements is the least it can be told in, ten the most before it stops
    being a briefing."""
    for stories in range(1, 40):
        per_story = segment.passages_per_story(stories)
        assert config.MIN_PASSAGES_PER_STORY <= per_story <= config.MAX_PASSAGES_PER_STORY


def test_the_passage_count_is_enforced_by_the_schema_not_the_prose():
    """A count asked for in prose is a count the writer may ignore; in
    minItems it is part of what constrained decoding enforces."""
    schema = segment.story_schema(7)
    assert schema["properties"]["passages"]["minItems"] == 7
    # and the template is untouched, or one run's count carries into the next
    segment.story_schema(9)
    assert "minItems" not in segment._STORY_SCHEMA["properties"]["passages"] or \
        segment._STORY_SCHEMA["properties"]["passages"]["minItems"] \
        == config.MIN_PASSAGES_PER_STORY


def test_each_story_is_asked_for_the_derived_count(monkeypatch):
    asked = []

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        asked.append(schema["properties"]["passages"]["minItems"])
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    segment.generate(REPORTS, None)
    expected = segment.passages_per_story(len(REPORTS))
    assert asked and set(asked) == {expected}, \
        "every story is asked for the count the target implies"


# --- why a story is missing --------------------------------------------------
# run54 kept six reports and shipped four. The two that vanished left nothing
# in any artifact: one was a provider declining the content, one was an
# endpoint returning nothing, and telling them apart meant grepping a log that
# scrolls away. They are the same hole in the running order and they want
# opposite responses.

def test_a_dropped_story_reaches_the_artifact_with_its_reason(monkeypatch):
    import outcomes

    class _Empty(Exception):
        pass

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        if "story2" in label:
            raise _Empty("model returned an empty body for 'segment'")
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    four = REPORTS + [{"story": {"title": "A fourth story", "url": "u4"},
                       "slots": {"lede": "Something happened.", "so_what": None,
                                 "numbers": [], "scale_anchor": None,
                                 "quote": None, "tension": None}}]
    built = segment.generate(four, None)

    assert len(built["dropped"]) == 1, built["dropped"]
    dropped = built["dropped"][0]
    assert dropped["title"] == four[1]["story"]["title"]
    assert dropped["kind"] == "unavailable", \
        "an endpoint that answered nothing is not a story nobody would write"
    assert dropped["detail"], "an operator needs the message, not just the kind"


def test_a_content_refusal_is_a_different_kind_from_an_outage(monkeypatch):
    """The two drops that killed run54 must not read the same afterwards."""
    class _BadRequest(Exception):
        status_code = 400

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        if "story2" in label:
            raise _BadRequest("Provider returned error")
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    four = REPORTS + [{"story": {"title": "A fourth story", "url": "u4"},
                       "slots": {"lede": "Something happened.", "so_what": None,
                                 "numbers": [], "scale_anchor": None,
                                 "quote": None, "tension": None}}]
    built = segment.generate(four, None)
    assert built["dropped"][0]["kind"] == "refused"


def test_a_clean_run_records_no_drops(monkeypatch):
    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    assert segment.generate(REPORTS, None)["dropped"] == []


# --- a story padded with empty passages --------------------------------------
# run55 shipped a two-passage story. Its model call returned TEN passages and
# minItems was enforced — eight of them held an empty string. The count was
# satisfied structurally and not semantically, the blank ones were filtered
# out without comment, and what reached the audio was a third of a story.

def test_a_story_padded_with_blanks_is_rewritten_not_shipped(monkeypatch):
    asked = segment.passages_per_story(len(REPORTS))
    attempts = []

    def fake(purpose, prompt, schema, **kw):
        label = kw.get("label") or ""
        if "framing" in label:
            return {"title": "T", "intro": "Morning.", "outro": "Done."}
        attempts.append(label)
        if "story2" in label and "retry" not in label:
            # Two real passages, the rest blank — exactly run55's shape.
            real = [{"sentences": ["The first movement of the telling."]},
                    {"sentences": ["The second movement, which differs."]}]
            return {"passages": real + [{"sentences": [""]}] * (asked - 2)}
        return {"passages": _passages_for(label)}

    monkeypatch.setattr(segment.llm, "json_call", fake)
    built = segment.generate(REPORTS, None)

    assert any("story2" in a and "retry" in a for a in attempts), \
        "a story padded with blanks must be asked again, not quietly shortened"
    for item in built["items"]:
        assert len(item["passages"]) >= config.MIN_PASSAGES_PER_STORY, \
            f"{item['title']} shipped {len(item['passages'])} passages"


def test_the_blank_count_is_named_in_the_retry():
    """The retry is shown the defect; 'write more' is not a defect."""
    drafted = [{"text": "A real movement."}, {"text": ""}, {"text": ""}]
    report = {"story": {"title": "A story", "url": "u"},
              "slots": {"lede": "It happened.", "so_what": None,
                        "tension": None, "numbers": [], "quote": None,
                        "scale_anchor": None}}
    problems = segment._blank_passage_problems(drafted, asked=5)
    assert problems and "empty" in problems[0].lower(), problems
