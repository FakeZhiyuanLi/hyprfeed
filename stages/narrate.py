"""narrate: synthesize the script. Writes the narration artifact and an mp3.

Narration is ~97% of marginal cost at roughly one credit per character, and a
110-second script costs about four times a short one. So: cache on a hash of
everything that affects the audio, never synthesize a script that failed
checking, and log the character count and credit estimate BEFORE each call.

ONE REQUEST FOR THE WHOLE SCRIPT. Chunking per sentence and stitching would
break prosody across sentence boundaries, lose the cross-sentence timing that
makes subtitles land, and v3 is measurably less stable on very short inputs.

TAG OFFSETS. The alignment indexes against tts_text, which contains audio
tags, and the API aligns those tag characters as if they were text — a
[pause] occupies real seconds in the timeline while corresponding to nothing
in script_text. Word timings are therefore built by walking the alignment
with an index map from tts_text positions to script_text positions, skipping
tag spans while keeping the time they consume.
"""

import hashlib
import datetime as _dt
import json
import logging
import re

import config
from storage import runs
from providers import audio
from providers import tts
from checks import sentences as sentence_checks

log = logging.getLogger(__name__)

# The run's own copy of the narration. Fixed, not hash-named: inside a run
# directory there is exactly one, and a stable name is what makes a run
# directory browsable by hand.
AUDIO_FILENAME = "narration.mp3"

_BRACKET_RE = re.compile(r"\[[^\]]*\]")

# Running total for the session, so a bench or a retry loop shows cumulative
# spend rather than a series of unrelated line items.
_session_characters = 0
_session_credits = 0.0

NarrationError = tts.TTSError


# --- cache -----------------------------------------------------------------

def cache_key(tts_text: str, voice_id: str) -> str:
    """SHA-256 of everything that changes the audio. v3 is non-deterministic,
    so identical inputs must reuse the recorded take rather than re-rolling
    it."""
    payload = json.dumps({
        "text": tts_text,
        "voice_id": voice_id,
        "model_id": config.TTS_MODEL_ID,
        "output_format": config.TTS_OUTPUT_FORMAT,
        "settings": config.TTS_VOICE_SETTINGS,
    }, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


# --- alignment -------------------------------------------------------------

def tag_spans(tts_text: str) -> list[tuple[int, int]]:
    """(start, end) of every bracketed span in tts_text."""
    return [(m.start(), m.end()) for m in _BRACKET_RE.finditer(tts_text)]


def build_index_map(tts_text: str, script_text: str) -> list[int]:
    """Map each tts_text position to a script_text position, or -1 for
    characters that exist only in tts_text (tags and the whitespace they
    leave behind).

    Built by walking both strings rather than by arithmetic on tag lengths:
    stripping a tag collapses the spaces around it, so positional arithmetic
    drifts by one for every tag in the script.
    """
    index_map = [-1] * len(tts_text)
    spans = tag_spans(tts_text)
    in_tag = [False] * len(tts_text)
    for start, end in spans:
        for i in range(start, end):
            in_tag[i] = True

    script_pos = 0
    for i, char in enumerate(tts_text):
        if in_tag[i]:
            continue
        # Skip whitespace in script_text that the tag stripping collapsed.
        while script_pos < len(script_text) and \
                script_text[script_pos] != char and script_text[script_pos].isspace():
            script_pos += 1
        if script_pos < len(script_text) and script_text[script_pos] == char:
            index_map[i] = script_pos
            script_pos += 1
    return index_map


def words_from_alignment(alignment, tts_text: str, script_text: str) -> list[dict]:
    """Per-word timings, indexed against script_text.

    Real per-word timings come from the alignment. Never estimate them from
    character counts — that was a bug in the previous build.
    """
    characters, starts, ends = alignment.characters, alignment.starts, alignment.ends
    index_map = build_index_map(tts_text, script_text)
    words: list[dict] = []
    current: dict | None = None
    for i, char in enumerate(characters):
        if i >= len(index_map) or index_map[i] < 0:
            continue  # inside a tag: its time is real, but it is not a word
        if char.isspace():
            current = None
            continue
        if current is None:
            current = {"text": "", "start_seconds": round(starts[i], 3),
                       "end_seconds": round(ends[i], 3),
                       "script_start": index_map[i]}
            words.append(current)
        current["text"] += char
        current["end_seconds"] = round(ends[i], 3)
    return words


def _assign_to_lines(words: list[dict], script_text: str) -> list[dict]:
    """Group word timings onto the script's sentences."""
    lines = []
    cursor = 0
    for sentence in sentence_checks.split(script_text):
        start = script_text.find(sentence, cursor)
        if start < 0:
            start = cursor
        end = start + len(sentence)
        cursor = end
        owned = [w for w in words if start <= w["script_start"] < end]
        if not owned:
            continue
        lines.append({
            "text": sentence,
            "start_seconds": owned[0]["start_seconds"],
            "duration_seconds": round(owned[-1]["end_seconds"]
                                      - owned[0]["start_seconds"], 3),
            "words": [{"text": w["text"], "start_seconds": w["start_seconds"],
                       "end_seconds": w["end_seconds"]} for w in owned],
        })
    return lines


# --- synthesis -------------------------------------------------------------

def _synthesize(tts_text: str, voice_id: str):
    """One request for the entire script. Returns (audio, alignment, path)."""
    global _session_characters, _session_credits
    characters = len(tts_text)
    credits = characters * config.CREDITS_PER_CHARACTER
    _session_characters += characters
    _session_credits += credits
    log.info("synthesizing %d characters ≈ %.0f credits "
             "(session total: %d characters ≈ %.0f credits)",
             characters, credits, _session_characters, _session_credits)

    audio, alignment, path = tts.synthesize(tts_text, voice_id)
    log.info("path: %s", path)
    return audio, alignment, path


def chunk_passages(passages: list[dict]) -> list[str]:
    """Group consecutive passages into the fewest readings the API allows.

    ONE READING IS BEST and the API will not give it: it refuses more than
    5,000 characters. So pack. v3 builds prosody across whatever text it is
    handed, which means every boundary is a place the voice restarts — and a
    one-second passage read on its own has no context at all to be expressive
    with. Packing absorbs those fragments into the speech around them.

    A passage too large to pack gets its own reading rather than being split
    mid-thought or dropped.
    """
    chunks, current = [], ""
    for passage in passages:
        text = (passage.get("text") or "").strip()
        if not text:
            continue
        if not current:
            current = text
        elif len(current) + 1 + len(text) <= config.TTS_MAX_CHARS:
            current = f"{current} {text}"
        else:
            chunks.append(current)
            current = text
    if current:
        chunks.append(current)
    return chunks


def _narrate_passages(script: dict, run, *, force: bool) -> dict:
    """One request per passage, in one voice, stitched into the episode.

    The split is not cosmetic. It keeps each request small enough to be
    reliable on a long episode, and it caches per passage — a rewritten story
    re-buys only its own audio and the rest of the show is free.

    THE OFFSET IS THE WHOLE TRICK. Every alignment starts its clock at zero,
    so a passage's timings mean nothing until everything before it is added
    on, silences included.
    """
    readings = chunk_passages(script["passages"])
    takes, words = [], []
    voice = tts.voice_id()
    elapsed, spent, cached = 0.0, 0, 0
    # Where this reading starts inside script_text, in characters.
    text_offset = 0
    spoken = []

    for index, text in enumerate(readings, 1):
        key = cache_key(text, voice)
        take = None if force else runs.cached_bytes(config.AUDIO_DIR, f"{key}.mp3")
        alignment_json = (None if force else
                          runs.cached_bytes(config.AUDIO_DIR, f"{key}.align.json"))
        if take is not None and alignment_json:
            payload = json.loads(alignment_json)
            alignment = tts.Alignment(payload["characters"],
                                      payload["starts"], payload["ends"])
            cached += 1
        else:
            take, alignment, _path = tts.synthesize(text, voice)
            runs.write_cached_bytes(config.AUDIO_DIR, f"{key}.mp3", take)
            runs.write_cached_bytes(config.AUDIO_DIR, f"{key}.align.json",
                                    json.dumps({
                                        "characters": list(alignment.characters),
                                        "starts": list(alignment.starts),
                                        "ends": list(alignment.ends)}).encode())
            spent += len(text)

        # TWO OFFSETS, NOT ONE. `script_start` comes back indexed against THIS
        # reading, exactly as the timings do — and only the timings were being
        # rebased. `_assign_to_lines` then read those positions as offsets into
        # the whole script, so every word of reading 2 landed inside sentence
        # one and the real final sentence owned no words and dropped out of
        # `lines` entirely. Two readings is the normal length for an episode,
        # and `lines` is what subtitles and show notes are built from.
        for word in words_from_alignment(alignment, text, text):
            words.append({**word,
                          "script_start": word["script_start"] + text_offset,
                          "start_seconds": round(word["start_seconds"] + elapsed, 3),
                          "end_seconds": round(word["end_seconds"] + elapsed, 3)})
        # The readings are this script's passages packed in order and joined
        # with one space — the same join `build` used to make script_text — so
        # the next reading begins one space past the end of this one.
        text_offset += len(text) + 1
        duration = (alignment.ends[-1] if alignment.ends else 0.0)
        spoken.append({"text": text, "start_seconds": round(elapsed, 3),
                       "duration_seconds": round(duration, 3)})
        elapsed += duration
        # The breath between passages is real time and belongs in the
        # timeline; ignoring it drifts every later word earlier.
        if index < len(readings):
            elapsed += config.PASSAGE_GAP_SECONDS
        takes.append(take)
        log.info("reading %d/%d: %d chars, %.1fs", index, len(readings),
                 len(text), duration)

    if not words:
        raise NarrationError(
            "no word timings came back for any reading — duration and the "
            "timeline both depend on these, so this is a hard failure")

    # DECODED AND RE-ENCODED, never byte-joined: an MP3 per take means a
    # header per take, and a strict player stops at the first one, reporting
    # an eight-minute episode as eighteen seconds.
    joined = audio.stitch(takes, gap_seconds=config.PASSAGE_GAP_SECONDS)
    key = cache_key(script["tts_text"], voice)
    path = runs.write_cached_bytes(config.AUDIO_DIR, f"{key}.mp3", joined)
    return {
        "voice_id": voice,
        "voice_name": config.VOICE_NAME,
        "model_id": config.TTS_MODEL_ID,
        "output_format": config.TTS_OUTPUT_FORMAT,
        "settings": config.TTS_VOICE_SETTINGS,
        "cache_key": key,
        "characters": len(script["tts_text"]),
        "estimated_credits": spent * config.CREDITS_PER_CHARACTER,
        "duration_seconds": round(elapsed, 3),
        "passages": spoken,
        "passage_count": len(readings),
        "cached_passages": cached,
        "cached": cached == len(readings),
        "audio_path": path,
        "lines": _assign_to_lines(words, script["script_text"]),
        "words": words,
    }


def narrate(script: dict, run, *, force: bool = False) -> dict:
    """Synthesize the script, reusing a cached take when nothing changed."""
    if not script.get("passed", False):
        raise NarrationError(
            "refusing to narrate a script that failed checking — narration is "
            "~97% of marginal cost and a failed script is not worth a credit")
    # Passing the gates is not the same as having the claims verified, and the
    # difference is worth saying out loud every time rather than hiding in an
    # artifact field. Entailment checking was REMOVED from the pipeline by
    # decision, not left unfinished: what the presenter says is now grounded
    # by the report extraction and the segment's own gates, and by nothing
    # else. Every episode is narrated unverified, so this says so every time.
    if not script.get("claims_verified", True):
        log.warning("NARRATING UNVERIFIED COPY: no entailment check runs over "
                    "what the presenter says. Grounding is the report "
                    "extraction and the segment gates only.")

    # A conversation is many takes; the per-story `script` bench still writes
    # is one. Route on the CONTRACT, not on an artifact name.
    if script.get("passages"):
        return _narrate_passages(script, run, force=force)

    tts_text, script_text = script["tts_text"], script["script_text"]
    voice_id = tts.voice_id()
    key = cache_key(tts_text, voice_id)
    filename = f"{key}.mp3"

    audio = None if force else runs.cached_bytes(config.AUDIO_DIR, filename)
    if audio is not None and not force:
        cached_meta = runs.cached_bytes(config.AUDIO_DIR, f"{key}.json")
        if cached_meta:
            log.info("cache hit %s — no credits spent", key)
            meta = json.loads(cached_meta)
            meta["cached"] = True
            meta["audio_path"] = runs.write_cached_bytes(
                config.AUDIO_DIR, filename, audio)
            return meta
        audio = None  # audio without its alignment is not a usable hit

    if force:
        log.info("--force-tts: bypassing the cache for %s", key)

    audio, alignment, path = _synthesize(tts_text, voice_id)
    words = words_from_alignment(alignment, tts_text, script_text)
    lines = _assign_to_lines(words, script_text)
    if not lines:
        raise NarrationError(
            "alignment produced no word timings — subtitles and duration both "
            "depend on these, so this is a hard failure")

    # Duration comes from the REAL audio, never from an estimate: a 20.9s
    # video was once rendered over 24.5s of narration and silently truncated
    # the final sentence.
    duration = round(max(w["end_seconds"] for w in words), 3)
    meta = {
        "voice_id": voice_id,
        "voice_name": config.VOICE_NAME,
        "model_id": config.TTS_MODEL_ID,
        "output_format": config.TTS_OUTPUT_FORMAT,
        "settings": config.TTS_VOICE_SETTINGS,
        "cache_key": key,
        "alignment_path": path,
        "characters": len(tts_text),
        "estimated_credits": len(tts_text) * config.CREDITS_PER_CHARACTER,
        "duration_seconds": duration,
        "estimated_seconds": script.get("estimated_seconds"),
        "lines": lines,
        "cached": False,
    }
    audio_path = runs.write_cached_bytes(config.AUDIO_DIR, filename, audio)
    runs.write_cached_bytes(config.AUDIO_DIR, f"{key}.json",
                            json.dumps(meta, indent=2).encode("utf-8"))
    meta["audio_path"] = audio_path

    estimate = script.get("estimated_seconds")
    if estimate:
        log.info("duration %.1fs (word-count estimate was %.1fs, %+.0f%%)",
                 duration, estimate, 100 * (duration - estimate) / estimate)
    return meta


def _verification_state(run) -> bool | None:
    """True/False if this run carries a verification artifact, None if not.

    Since the verify stage was removed, new runs never write one and this
    returns None. It stays because RUNS ON DISK from before the removal do
    carry it, and reporting an old run's real verdict beats pretending the
    artifact was never there.
    """
    if run.exists("verification"):
        return bool(run.read("verification").get("passed", False))
    return None


def narratable(run) -> dict:
    """The finished spoken text for this run, whichever path produced it.

    Two producers write one shape: `segment` is the briefing (many stories),
    `script` is the per-story path that bench still uses. Both carry
    script_text, tts_text and `passed`, so narration reads the CONTRACT and
    not an artifact name — matching on the name is what made the podcast
    pipeline crash here, with a MissingArtifactError for `script` on a run
    that had produced a perfectly good `segment`.
    """
    name = "segment" if run.exists("segment") else "script"
    return run.read(name)


def run(run, *, force: bool = False) -> None:
    script = narratable(run)
    # NARRATION IS DOWNSTREAM OF THE VERDICT. The segment's own `passed` means
    # it cleared the writing gates; it says nothing about whether the claims
    # hold. Refusing here as well as in verify.py is deliberate: this is the
    # step that spends money and puts words in a listener's ear, so it does
    # not take the previous stage's word for it.
    verified = _verification_state(run)
    if verified is False:
        raise NarrationError(
            "refusing to narrate a briefing whose claims were refuted — see "
            "the verification artifact")
    if verified is None:
        log.warning("no verification artifact for this run: narrating copy "
                    "that has never been checked against its sources")
    meta = narrate(script, run, force=force)
    # The cache keeps the bytes under a content hash, shared across runs. The
    # run directory keeps THIS run's copy, so a run is self-contained and
    # "what did it sound like" is answerable without reversing a hash.
    meta["run_audio_path"] = run.attach_file(AUDIO_FILENAME, meta["audio_path"])
    # The podcast <enclosure> needs a byte length and the <item> a pubDate.
    # Both are facts about THIS narration; feed.py used to default them at
    # read time, which silently published every episode undated and unsized.
    meta["narrated_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(
        timespec="seconds")
    meta["audio_bytes"] = run.file_size(AUDIO_FILENAME)
    run.write("narration", meta)
    log.info("%s: %.1fs, %d lines, %d words, %s",
             meta["audio_path"], meta["duration_seconds"], len(meta["lines"]),
             sum(len(line["words"]) for line in meta["lines"]),
             "cached" if meta["cached"] else
             f"{meta['estimated_credits']:.0f} credits")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="run the narrate stage standalone")
    parser.add_argument("--run-id", help="run to narrate (default: latest)")
    parser.add_argument("--force-tts", action="store_true",
                        help="bypass the audio cache and re-synthesize")
    parser.add_argument("--resolve-voice", action="store_true",
                        help="look up the configured voice by name and print its id")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")

    if args.resolve_voice:
        print(f"searching for {config.VOICE_NAME!r}")
        for voice_id, name in tts.find_voices():
            marker = "  <-- this one" if name == config.VOICE_NAME else ""
            print(f"  {voice_id}  {name}{marker}")
        print(f"\nPaste the id into .env as {config.VOICE_ID_ENV}=<id>")
        raise SystemExit(0)

    # The index map is the subtle part; exercise it without spending credits.
    tts = "[excited] It shipped. Prices fell 30%. [pause] But only in the U.S."
    clean = "It shipped. Prices fell 30%. But only in the U.S."
    mapping = build_index_map(tts, clean)
    recovered = "".join(tts[i] for i, p in enumerate(mapping) if p >= 0)
    assert recovered == clean, f"index map lost characters: {recovered!r}"
    positions = [p for p in mapping if p >= 0]
    assert positions == sorted(positions) and len(set(positions)) == len(positions)
    assert all(mapping[i] == -1 for i in range(0, 9)), "tag not skipped"
    print(f"index map OK: {len(tts)} tts chars -> {len(positions)} script chars")

    runs.load_env()
    current = runs.Run.resume(args.run_id) if args.run_id else runs.Run.latest()
    print(f"run {current.run_id}")
    if not current.exists("narration") or args.force_tts:
        run(current, force=args.force_tts)
    narration = current.read("narration")
    print(f"\nvoice {narration['voice_name']} ({narration['voice_id']})")
    print(f"{narration['duration_seconds']}s via {narration['alignment_path']}"
          f"{' [cached]' if narration['cached'] else ''}")
    for line in narration["lines"]:
        print(f"  {line['start_seconds']:6.2f} +{line['duration_seconds']:5.2f}  "
              f"{line['text'][:64]}")
