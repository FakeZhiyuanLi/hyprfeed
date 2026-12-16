"""Takes become one episode, and the episode reports its true length.

Byte-concatenated MP3s played correctly in ffmpeg and stopped after the first
take everywhere else: an 8m41s episode showed as 18s, which is exactly the
first take. The join is now PCM, which carries no headers.
"""

import pytest

import config
from providers import audio
from stages import narrate


def test_silence_is_the_right_number_of_samples():
    assert len(audio.silence(1.0)) == config.PCM_SAMPLE_RATE * 2
    assert audio.silence(0) == b""


def test_stitching_nothing_is_an_error():
    with pytest.raises(audio.AudioError):
        audio.stitch([])


def test_a_missing_ffmpeg_refuses_rather_than_falling_back(monkeypatch):
    # The fallback would be byte concatenation, which is the silent breakage
    # this module exists to prevent. Refusing is the safer failure.
    monkeypatch.setattr(audio, "available", lambda: False)
    with pytest.raises(audio.AudioError) as e:
        audio.stitch([b"take"])
    assert "ffmpeg" in str(e.value)


def test_the_gap_between_turns_is_counted_in_the_timeline(monkeypatch):
    """A beat of silence is real time. If the timeline ignores it, every word
    after turn one drifts earlier by the accumulated gaps."""
    class _Alignment:
        def __init__(self, text):
            self.characters = list(text)
            self.starts = [i * 0.1 for i in range(len(text))]
            self.ends = [(i + 1) * 0.1 for i in range(len(text))]

    monkeypatch.setattr(narrate.tts, "synthesize",
                        lambda text, voice: (b"x", _Alignment(text), "f"))
    monkeypatch.setattr(narrate.runs, "cached_bytes", lambda *a, **k: None)
    monkeypatch.setattr(narrate.runs, "write_cached_bytes", lambda d, f, b: f)
    monkeypatch.setattr(narrate.audio, "stitch", lambda takes, **kw: b"joined")
    monkeypatch.setenv(config.VOICE_ID_ENV, "v")

    # Two passages too large to pack, so there IS a boundary between them.
    big = "y" * (config.TTS_MAX_CHARS - 10)
    script = {"passed": True, "claims_verified": False,
              "script_text": "x", "tts_text": "x",
              "passages": [{"text": big}, {"text": big}]}
    meta = narrate.narrate(script, None)
    first = meta["passages"][0]["duration_seconds"]
    assert meta["passages"][1]["start_seconds"] == pytest.approx(
        first + config.PASSAGE_GAP_SECONDS, abs=.01)
    spoken = sum(p["duration_seconds"] for p in meta["passages"])
    assert meta["duration_seconds"] == pytest.approx(
        spoken + config.PASSAGE_GAP_SECONDS, abs=.02), \
        "the episode is the readings plus the breath between them"


def test_the_episode_is_stitched_not_concatenated(monkeypatch):
    seen = {}
    class _Alignment:
        characters, starts, ends = ["a"], [0.0], [0.5]
    monkeypatch.setattr(narrate.tts, "synthesize",
                        lambda text, voice: (f"TAKE:{text}".encode(), _Alignment(), "f"))
    monkeypatch.setattr(narrate.runs, "cached_bytes", lambda *a, **k: None)
    monkeypatch.setattr(narrate.runs, "write_cached_bytes", lambda d, f, b: f)
    monkeypatch.setattr(narrate.audio, "stitch",
                        lambda takes, **kw: seen.update(takes=takes, kw=kw) or b"ok")
    monkeypatch.setenv(config.VOICE_ID_ENV, "v")
    narrate.narrate({"passed": True, "claims_verified": False,
                     "script_text": "x", "tts_text": "x",
                     "passages": [{"text": "one"}, {"text": "two"}]}, None)
    # packed into one reading, which is the point
    assert seen["takes"] == [b"TAKE:one two"]
    assert seen["kw"]["gap_seconds"] == config.PASSAGE_GAP_SECONDS
