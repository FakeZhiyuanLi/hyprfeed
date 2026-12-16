"""Synthesis is chunked as little as the API allows.

The two-voice format needed one request per turn, because a request carries
one voice. Reverting to a single narrator left that chunking in place, so a
seven-minute episode was 22 separate readings — seven of them under six
seconds, one of them 1.0s — each starting cold with no prosodic context and
stitched together with a gap. tts.py had warned about exactly this: "chunking
per sentence would break prosody across boundaries and v3 is less stable on
very short inputs".

The API refuses more than 5,000 characters, so the episode cannot be one
request. It can be two.
"""

import config
from stages import narrate


def _passages(*sizes):
    return [{"text": "x" * n} for n in sizes]


def test_passages_are_packed_into_as_few_requests_as_possible():
    chunks = narrate.chunk_passages(_passages(1000, 1000, 1000, 1000))
    assert len(chunks) == 1, "four small passages are one reading"


def test_a_chunk_never_exceeds_what_the_api_accepts():
    chunks = narrate.chunk_passages(_passages(*([1200] * 10)))
    for chunk in chunks:
        assert len(chunk) <= config.TTS_MAX_CHARS
    assert len(chunks) < 10, "packing, not one request per passage"


def test_a_real_episode_becomes_a_couple_of_readings():
    # run38: 22 passages, 6,556 characters.
    sizes = [359, 194, 230, 211, 15, 10, 701, 236, 174, 86, 162,
             906, 137, 45, 33, 21, 327, 185, 198, 51, 132, 40]
    chunks = narrate.chunk_passages(_passages(*sizes))
    assert len(chunks) <= 3, f"22 passages should not stay 22 readings: {len(chunks)}"


def test_a_fragment_is_absorbed_by_its_neighbours():
    # A one-second passage read alone is the flattest thing in the episode.
    chunks = narrate.chunk_passages(_passages(2000, 12, 2000))
    assert len(chunks) == 1
    assert "x" * 12 in chunks[0]


def test_passages_keep_their_order_and_every_word():
    passages = [{"text": "One."}, {"text": "Two."}, {"text": "Three."}]
    assert " ".join(narrate.chunk_passages(passages)) == "One. Two. Three."


def test_an_oversized_passage_still_gets_its_own_request():
    chunks = narrate.chunk_passages(_passages(config.TTS_MAX_CHARS + 500, 100))
    assert len(chunks) == 2, "it cannot be packed, but it must not be dropped"
