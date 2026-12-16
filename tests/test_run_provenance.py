"""Linking a run's generated files back to the Prefect run that made them.

`llm_calls` is the reader half of `write_llm_log`: the transcripts on disk are
the only record of which model produced which artifact, and until now nothing
could enumerate them.
"""

import json

import pytest

from storage import runs


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "_runs_root", lambda: tmp_path)
    return runs.Run.new()


def _call(purpose, **over):
    payload = {"purpose": purpose, "model": "m/one:free",
               "reasoning_effort": "low", "finish_reason": "stop",
               "tokens": {"input": 10, "output": 20, "total": 30},
               "cost_usd": 0.0, "prompt": "p", "response_text": "{}"}
    payload.update(over)
    return payload


def test_llm_calls_lists_every_transcript(run):
    run.write_llm_log("rank", _call("rank"))
    run.write_llm_log("segment", _call("segment"))
    calls = run.llm_calls()
    assert [c["purpose"] for c in calls] == ["rank", "segment"]
    assert calls[0]["file"] == "01-rank.json"


def test_llm_calls_sort_numerically_not_as_strings(run):
    # "10-x.json" sorts before "2-x.json" as a string. The run directories hit
    # exactly this once already; the transcript list must not repeat it.
    for i in range(1, 12):
        run.write_llm_log(f"call{i}", _call(f"call{i}"))
    seqs = [int(c["file"].split("-")[0]) for c in run.llm_calls()]
    assert seqs == sorted(seqs), "transcripts must come back in call order"


def test_llm_calls_carry_what_a_run_is_judged_on(run):
    run.write_llm_log("check", _call("check", finish_reason="length",
                                     cost_usd=0.25))
    call = run.llm_calls()[0]
    assert call["model"] == "m/one:free"
    assert call["finish_reason"] == "length"
    assert call["output_tokens"] == 20
    assert call["cost_usd"] == 0.25


def test_a_prompt_is_not_carried_into_the_summary(run):
    # The transcripts hold whole prompts and responses. A provenance listing
    # is metadata; pulling megabytes of prompt into it would make the caller
    # pay for the transcript it did not ask for.
    run.write_llm_log("rank", _call("rank", prompt="x" * 5000))
    assert "prompt" not in run.llm_calls()[0]


def test_an_unreadable_transcript_does_not_break_the_listing(run):
    run.write_llm_log("rank", _call("rank"))
    (run._dir / "llm" / "02-broken.json").write_text("{not json")
    calls = run.llm_calls()
    assert len(calls) == 2
    assert calls[1]["purpose"] is None, "unreadable, but still a call that happened"


def test_llm_calls_is_empty_before_any_model_runs(run):
    assert run.llm_calls() == []


def test_files_lists_everything_in_the_run_with_sizes(run):
    run.write("segment", {"a": 1})
    (run._dir / "narration.mp3").write_bytes(b"\x00" * 1234)
    listing = {f["name"]: f["bytes"] for f in run.files()}
    assert listing["narration.mp3"] == 1234
    assert "segment.json" in listing, "artifacts and produced files both count"


def test_files_does_not_descend_into_the_transcripts(run):
    # The llm/ directory is its own listing; folding dozens of transcripts
    # into the file table would bury the episode the run exists to produce.
    run.write_llm_log("rank", _call("rank"))
    run.write("segment", {"a": 1})
    assert [f["name"] for f in run.files()] == ["segment.json"]


# --- .env parsing -----------------------------------------------------------
# A voice id was written as `KEY=id          # host: Brian`, and the whole
# comment became part of the value. Nothing caught it because the id goes into
# a URL PATH, where `#` starts a fragment — the server received the id plus
# ten spaces and answered "invalid_uid", naming a value that looked correct
# everywhere it was printed.

def test_an_inline_comment_is_not_part_of_the_value(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("VOICE_ID=abc123          # host: Brian - Deep, Resonant\n")
    monkeypatch.setattr(runs, "_resolve", lambda name: env)
    monkeypatch.delenv("VOICE_ID", raising=False)
    runs.load_env()
    import os
    assert os.environ["VOICE_ID"] == "abc123"


def test_a_hash_inside_quotes_is_kept(tmp_path, monkeypatch):
    # A secret may legitimately contain '#'. Only an UNQUOTED comment goes.
    env = tmp_path / ".env"
    env.write_text('SECRET="p#ssw0rd"\n')
    monkeypatch.setattr(runs, "_resolve", lambda name: env)
    monkeypatch.delenv("SECRET", raising=False)
    runs.load_env()
    import os
    assert os.environ["SECRET"] == "p#ssw0rd"


def test_surrounding_whitespace_never_survives(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("KEY=   spaced   \n")
    monkeypatch.setattr(runs, "_resolve", lambda name: env)
    monkeypatch.delenv("KEY", raising=False)
    runs.load_env()
    import os
    assert os.environ["KEY"] == "spaced"
