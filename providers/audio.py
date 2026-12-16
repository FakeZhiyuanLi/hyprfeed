"""Joining separately synthesised takes into one playable episode.

CONCATENATING MP3 BYTES DOES NOT WORK, and it fails in the worst way: the
file plays correctly in ffmpeg and stops after the first take in everything
else. Each take arrives as a complete MP3 with its own header, so a joined
file carries a header per take. A lenient decoder walks past them; a strict
one reads the first header as the whole truth and reports an eight-minute
episode as eighteen seconds. Nothing about the file looks wrong until someone
presses play.

So the takes are decoded to raw PCM — which has no headers and concatenates
by definition — joined, and encoded ONCE. The cost is a single re-encode
generation, which is inaudible against a voice model's own artefacts.

ffmpeg is required, not optional. Falling back to byte concatenation would
reintroduce exactly the silent breakage this module exists to prevent.
"""

import logging
import shutil
import subprocess

import config

log = logging.getLogger(__name__)


class AudioError(RuntimeError):
    pass


_PCM = ("-f", "s16le", "-ar", str(config.PCM_SAMPLE_RATE), "-ac", "1")


def available() -> bool:
    return shutil.which("ffmpeg") is not None


def _run(args: list[str], payload: bytes, what: str) -> bytes:
    if not available():
        raise AudioError(
            "ffmpeg is not installed, and the episode cannot be assembled "
            "without it. Joining MP3 takes by hand produces a file that plays "
            "only its first take in most players. Install it with "
            "`brew install ffmpeg`.")
    done = subprocess.run(args, input=payload, capture_output=True)
    if done.returncode != 0 or not done.stdout:
        raise AudioError(
            f"ffmpeg failed to {what}: "
            f"{done.stderr.decode('utf-8', 'replace')[:300]}")
    return done.stdout


def _decode(mp3: bytes) -> bytes:
    return _run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                 "-i", "pipe:0", *_PCM, "pipe:1"], mp3, "decode a take")


def _encode(pcm: bytes) -> bytes:
    return _run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                 *_PCM, "-i", "pipe:0",
                 "-c:a", "libmp3lame", "-b:a", config.MP3_BITRATE,
                 "-f", "mp3", "pipe:1"], pcm, "encode the episode")


def silence(seconds: float) -> bytes:
    """PCM silence. Two people talking leave a beat between turns; without one
    the next speaker starts on the last syllable of the previous."""
    samples = int(seconds * config.PCM_SAMPLE_RATE)
    return b"\x00\x00" * samples


def stitch(takes: list[bytes], *, gap_seconds: float = 0.0) -> bytes:
    """One episode from many takes, with an optional beat between each."""
    if not takes:
        raise AudioError("no takes to stitch")
    pause = silence(gap_seconds) if gap_seconds else b""
    pcm = pause.join(_decode(take) for take in takes)
    return _encode(pcm)
