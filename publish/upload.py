"""Putting a finished episode where the feed says it is.

THE FEED WAS LYING. It was built from local run directories, so it advertised
every episode the laptop had ever produced while the bucket held two of them —
ten permanently-404 entries in any client that subscribed. Nothing caught it
because "does the audio exist" was answered by looking at the wrong disk.

So publication is a FACT recorded on the run: `published` is written only
after the bytes are somewhere a listener can reach, and publish/feed.py
refuses to list an episode without it. A feed can still be wrong about the
world, but it can no longer be wrong about its own uploads.

The copy shells out to `mc`, the MinIO client, the same way providers/audio.py
shells out to ffmpeg — and for the same reason: the alternative is another
SDK and another credential path for something one command already does.
"""

import datetime as _dt
import logging
import os
import shutil
import subprocess

import config
import niches
from storage import runs

log = logging.getLogger(__name__)

AUDIO_FILENAME = "narration.mp3"


class PublishError(RuntimeError):
    pass


def available() -> bool:
    return shutil.which("mc") is not None


def _alias() -> str:
    return os.environ.get(config.MC_ALIAS_ENV, config.MC_ALIAS_DEFAULT)


def _bucket() -> str:
    return os.environ.get(config.S3_BUCKET_ENV, config.S3_BUCKET_DEFAULT)


def _copy(source: str, target: str) -> None:
    done = subprocess.run(["mc", "cp", "--quiet", source, target],
                          capture_output=True)
    if done.returncode != 0:
        raise PublishError(
            f"mc could not copy to {target}: "
            f"{done.stderr.decode('utf-8', 'replace')[:300]}")


def publish_run(run) -> dict:
    """Upload this run's audio and record where it went.

    The key is `{niche}/{run_id}.mp3` — exactly what publish/feed.py builds
    its enclosure URLs from and what publish/serve.py parses locally, so a
    hosted episode and a local one are the same episode.
    """
    if not available():
        raise PublishError(
            "mc (the MinIO client) is not installed, so the episode cannot be "
            "published. `brew install minio-mc`, then set up the alias — see "
            "MINIO_SETUP.md. Refusing rather than skipping: a skipped upload "
            "leaves the feed advertising a file nobody sent.")
    size = run.file_size(AUDIO_FILENAME)
    if not size:
        raise PublishError(
            f"{run.run_id} has no {AUDIO_FILENAME} to publish")

    # niches.for_run owns the "which show is this" lookup, including the
    # default for runs older than the registry. Re-reading the artifact here
    # hardcoded "tech", which is DEFAULT_NICHE spelled a second way.
    niche = niches.for_run(run).slug
    key = f"{niche}/{run.run_id}.mp3"
    target = f"{_alias()}/{_bucket()}/{key}"
    _copy(runs.absolute_path(f"{runs.run_dir_path(run.run_id)}/{AUDIO_FILENAME}"),
          target)

    base = os.environ.get("PODCAST_AUDIO_BASE_URL", "").rstrip("/")
    marker = {
        "at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "key": key,
        "url": f"{base}/{key}" if base else key,
        "bytes": size,
    }
    run.write("published", marker)
    log.info("published %s (%.1f MB) to %s", key, size / 1_000_000, target)
    return marker


def publish_feed(niche_slug: str) -> str:
    """Rebuild the feed and put it beside the episodes.

    Written AFTER the audio, always: a feed naming a file that has not landed
    yet is the same lie in a smaller window.
    """
    from publish import feed

    # default_urls appends /{niche}.xml, which this call did not: the stored
    # <atom:link rel="self"> read as the bucket root, which is how clients
    # dedupe feeds — so a second niche would have advertised the same self URL
    # as the first. Every other caller already went through this helper.
    audio_base_url, feed_url = feed.default_urls(niche_slug)
    document = feed.build(niche_slug, feed.episodes_for(niche_slug),
                          audio_base_url=audio_base_url, feed_url=feed_url)
    path = runs.write_text_file(config.FEED_DIR, f"{niche_slug}.xml", document)
    target = f"{_alias()}/{_bucket()}/{niche_slug}.xml"
    _copy(runs.absolute_path(path), target)
    log.info("published the %s feed to %s", niche_slug, target)
    return target
