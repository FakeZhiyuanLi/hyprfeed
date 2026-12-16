"""Regressions for the review that found them. Each test fails on the old code.

These are gathered in one file on purpose: they are the defects a full-suite
green missed entirely, and what they have in common is more instructive than
which module each one lives in. Four of the six are a rename or a rebind that
every test still passed straight through.
"""

import json

import pytest

import config
from checks import entities
from providers import llm
from stages import narrate, segment


# --- the retry that could never happen --------------------------------------
# `_write_story` took the passage COUNT as `passages` and then wrote the
# drafted passages back over it. Attempt 2 called story_schema() with a list of
# dicts, which landed in minItems: an invalid schema carrying the whole
# previous draft, refused by the provider for every remaining attempt. The
# story dropped through generate's catch-all, so a story that failed one gate
# could never be retried at all.

class _Run:
    run_id = "runtest"

    def __init__(self):
        self.calls = []

    def write_llm_log(self, label, payload):
        return "path"


def _story(title="A story"):
    return {"story": {"title": title, "url": "https://example.test/a"},
            "slots": {"lede": "Something happened.", "so_what": None,
                      "numbers": [], "scale_anchor": None, "quote": None,
                      "tension": None}}


def test_a_rejected_story_is_retried_with_a_valid_schema(monkeypatch):
    seen_schemas = []
    bodies = [
        # first attempt: a passage that ends mid-sentence, so a gate rejects it
        {"passages": [{"sentences": ["It shipped today and"]}]},
        {"passages": [{"sentences": ["It shipped today."]}]},
    ]

    def fake_call(purpose, prompt, schema, **kw):
        seen_schemas.append(schema)
        return bodies[min(len(seen_schemas) - 1, len(bodies) - 1)]

    monkeypatch.setattr(segment.llm, "json_call", fake_call)
    monkeypatch.setattr(config, "MIN_PASSAGES_PER_STORY", 1)

    passages = segment._write_story(_story(), 1, 1, _Run(), label="s", passages=1)

    assert len(seen_schemas) == 2, "the story must get a second attempt"
    for schema in seen_schemas:
        min_items = schema["properties"]["passages"]["minItems"]
        assert isinstance(min_items, int), \
            f"minItems must stay a count, got {type(min_items).__name__}"
        # json_schema goes over the wire; a list of dicts here is a 400.
        json.dumps(schema)
    assert passages == [{"text": "It shipped today."}]


def test_the_retry_shows_the_writer_its_own_draft(monkeypatch):
    """"Keep everything else you wrote" is a lie unless it can see it."""
    prompts = []
    bodies = [{"passages": [{"sentences": ["It shipped today and"]}]},
              {"passages": [{"sentences": ["It shipped today."]}]}]

    def fake_call(purpose, prompt, schema, **kw):
        prompts.append(prompt)
        return bodies[min(len(prompts) - 1, len(bodies) - 1)]

    monkeypatch.setattr(segment.llm, "json_call", fake_call)
    monkeypatch.setattr(config, "MIN_PASSAGES_PER_STORY", 1)
    segment._write_story(_story(), 1, 1, _Run(), label="s", passages=1)

    assert "It shipped today and" in prompts[1], \
        "the retry must carry the draft it is being asked to keep"


# --- a spoken span is never one string --------------------------------------

def test_every_spoken_span_is_asked_for_as_sentences():
    """A nested string caps at 256 characters on these endpoints.

    The framing schema was the last one asking for a bare string, and the
    intro is the longest single span in the episode.
    """
    for field in ("intro", "outro"):
        spec = segment._FRAMING_SCHEMA["properties"][field]
        assert spec["type"] == "array", \
            f"{field} is a spoken span and must come back as sentences"
        assert spec["items"]["type"] == "string"


def test_framing_accepts_either_shape():
    # A transcript recorded before the schema changed still replays.
    assert segment._spoken_span(["One. ", "Two."]) == "One. Two."
    assert segment._spoken_span("Already a string.") == "Already a string."
    assert segment._spoken_span(None) == ""


# --- a null message is not an AttributeError --------------------------------

def test_a_null_message_raises_EmptyResponse_not_AttributeError(monkeypatch):
    """HTTP 200, finish_reason "error", message: null.

    The SDK builds responses without validating them, so `.message` itself
    comes back None — and reading `.content` off it raised AttributeError,
    which segment.py re-raises as a code bug. The briefing died on the exact
    fault the fallback exists to absorb.
    """
    class _Choice:
        message = None
        finish_reason = "error"

    class _Response:
        choices = [_Choice()]
        usage = None

    class _Completions:
        def create(self, **kw):
            return _Response()

    monkeypatch.setitem(config.MODELS, "probe", ("only/model:free", "low"))
    monkeypatch.delitem(config.FALLBACKS, "probe", raising=False)
    monkeypatch.setitem(config.MAX_TOKENS, "probe", 1024)
    monkeypatch.setattr(llm, "_client", lambda: type(
        "C", (), {"chat": type("Ch", (), {"completions": _Completions()})()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    with pytest.raises(llm.EmptyResponse):
        llm.json_call("probe", "p", {"type": "object"}, run=_Run())


# --- word timings are indexed against the whole script ----------------------

def test_word_offsets_are_rebased_onto_the_whole_script(monkeypatch):
    """Each reading's alignment starts at character zero and second zero.

    Only the seconds were being rebased, so every word of reading 2 pointed
    into sentence one and the final sentence owned no words at all — it
    dropped out of `lines`, which is what subtitles are built from.

    monkeypatch, not assignment: patching narrate's module-level names by hand
    and restoring them in a finally missed two, and the leak failed a
    stitching test three files away.
    """
    class _Alignment:
        def __init__(self, text, start=0.0):
            self.characters = list(text)
            self.starts = [start + i * 0.1 for i in range(len(text))]
            self.ends = [start + (i + 1) * 0.1 for i in range(len(text))]

    first, second = "Alpha beta gamma.", "Delta epsilon zeta."
    script_text = f"{first} {second}"
    script = {"passages": [{"text": first}, {"text": second}],
              "script_text": script_text, "tts_text": script_text,
              "passed": True}
    takes = {first: _Alignment(first), second: _Alignment(second)}

    monkeypatch.setattr(narrate.tts, "synthesize",
                        lambda text, voice: (b"mp3", takes[text], "path"))
    monkeypatch.setattr(narrate.tts, "voice_id", lambda: "voice")
    monkeypatch.setattr(narrate.audio, "stitch", lambda takes, **kw: b"mp3")
    monkeypatch.setattr(narrate.runs, "cached_bytes", lambda *a, **kw: None)
    monkeypatch.setattr(narrate.runs, "write_cached_bytes", lambda *a, **kw: "path")
    # one reading per passage, so the offsets have to be assembled
    monkeypatch.setattr(narrate, "chunk_passages", lambda passages: [first, second])

    meta = narrate._narrate_passages(script, _Run(), force=True)

    assert [line["text"] for line in meta["lines"]] == [first, second], \
        "both sentences must own their own words"
    starts = [w["script_start"] for w in meta["words"]]
    assert starts == sorted(starts), "offsets must increase across readings"
    assert max(starts) < len(script_text)


# --- a deterministic veto has to be right every time ------------------------

def test_a_title_between_two_names_does_not_refute_a_true_claim():
    """names_in absorbed the title, so the source's own subject vanished.

    `misattribution` runs before the model and nothing can overrule it, so a
    false refutation kills a sentence that was correct.
    """
    source = ("OpenAI Chief Executive Sam Altman said OpenAI Codex now "
              "resolves 90% of issues.")
    claim = "OpenAI Codex resolves 90% of issues."
    assert entities.misattribution(claim, source) is None


def test_the_real_near_miss_is_still_refuted():
    source = ("Gemini Robotics 2 includes three models. Gemini Robotics ER 2 "
              "identifies key moments with almost 90 percent accuracy.")
    shipped = "Gemini Robotics 2 identifies the key moments with almost 90% accuracy."
    assert entities.misattribution(shipped, source)


def test_a_version_number_is_not_a_figure_across_a_line_break():
    """The mask was a string replace, and scraped article text is wrapped.

    names_in rebuilds a name with single spaces; the pattern matched it across
    a newline, so replace() found nothing, masked nothing, and handed back the
    version number as a measurement.
    """
    wrapped = "Gemini Robotics 2 includes\nthree models."
    assert "2" not in entities.figures_in(wrapped)
