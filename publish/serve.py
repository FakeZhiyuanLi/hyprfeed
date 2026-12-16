"""Serve finished episodes over HTTP, at the URL the feed already promises.

A Prefect artifact that links `file:///.../narration.mp3` renders as a link
and does nothing when clicked: browsers refuse to navigate from an http page
to a file:// URL, and the Prefect UI is http. The bytes have to come over
HTTP to be playable in a browser.

The URL SHAPE is not new. publish/feed.py already tells every podcast client
that an episode lives at {AUDIO_BASE_URL}/{niche}/{run_id}.mp3, so this
serves exactly that and nothing else — one convention, so the same server can
back the RSS feed rather than becoming a second, divergent way to reach the
same file.

IT ALSO SERVES THE FEED ITSELF, at /{niche}.xml. Until it did, "RSS is the
interface" was true of `publish/feed.py` and false of everything a listener
could reach: the document existed only on stdout behind `run.py --feed`, so
no podcast client could subscribe to it and the interface the design named
was the one thing not on the network.

Read-only, loopback-only, and it resolves a request through storage/runs.py
rather than mapping a URL onto the filesystem: a static file server rooted at
the project would happily hand out .env.
"""

import functools
import http.server
import os
import re
import socketserver

import niches
from publish import feed
from storage import runs

# {niche}/{run_id}.mp3 and nothing else. The run id shape is `runN`, which is
# also what rejects "..", "latest" and any path with a separator in it.
_EPISODE = re.compile(r"^/(?P<niche>[a-z0-9][a-z0-9-]*)/(?P<run_id>run\d+)\.mp3$")
# The same niche shape, one level up: /tech.xml. Distinct from the episode
# pattern by extension, so neither can ever match the other's URL.
_FEED = re.compile(r"^/(?P<niche>[a-z0-9][a-z0-9-]*)\.xml$")

DEFAULT_PORT = 8321
AUDIO_FILENAME = "narration.mp3"


def audio_url(niche_slug: str, run_id: str, *, port: int = DEFAULT_PORT) -> str:
    """Where this episode can be fetched.

    The deployed base wins when it is set — the same environment variable the
    feed reads, so a hosted episode and a local one are never two URLs.
    """
    base = os.environ.get("PODCAST_AUDIO_BASE_URL") or f"http://127.0.0.1:{port}"
    return f"{base.rstrip('/')}/{niche_slug}/{run_id}.mp3"


def feed_url(niche_slug: str, *, port: int = DEFAULT_PORT) -> str:
    """Where this niche's RSS document can be fetched.

    Mirrors `audio_url`: the deployed base wins when set, so the <atom:link
    rel="self"> a client stores when it subscribes is the hosted URL and not
    a loopback address it will never reach again.
    """
    base = os.environ.get("PODCAST_FEED_BASE_URL") or f"http://127.0.0.1:{port}"
    return f"{base.rstrip('/')}/{niche_slug}.xml"


def resolve_feed(path: str) -> str | None:
    """The NICHE this request asks for, or None.

    Validated against the niche registry rather than the pattern alone: the
    regex only proves the shape is a slug, and building a feed for a subject
    nobody publishes should 404 rather than return an empty channel a client
    would then poll for ever.
    """
    match = _FEED.match(path or "")
    if not match:
        return None
    slug = match["niche"]
    return slug if slug in niches.slugs() else None


def feed_xml(niche_slug: str, *, port: int = DEFAULT_PORT) -> str:
    """This niche's RSS, built from whatever has actually shipped."""
    return feed.build(niche_slug, feed.episodes_for(niche_slug),
                      audio_base_url=(os.environ.get("PODCAST_AUDIO_BASE_URL")
                                      or f"http://127.0.0.1:{port}"),
                      feed_url=feed_url(niche_slug, port=port))


def resolve(path: str) -> str | None:
    """The RUN this request asks for, or None.

    Returns a run id, never a filesystem path: this module may not open a
    file, so handing back a path would invite the caller to do what the
    layer rules forbid.

    Never joins the URL onto a directory. The run id is matched against a
    strict pattern, handed to runs.py, and the answer is a path that module
    built — so `/tech/../../.env` is not a traversal to defend against, it is
    simply not an episode.
    """
    match = _EPISODE.match(path or "")
    if not match:
        return None
    run_id, niche_slug = match["run_id"], match["niche"]
    if runs.run_number(run_id) is None:
        return None
    try:
        run = runs.Run.resume(run_id)
    except Exception:
        return None
    # The niche in the path is a claim about which show this belongs to.
    # Serving a tech episode under /finance/ would file it in the wrong feed.
    try:
        if niches.for_run(run).slug != niche_slug:
            return None
    except Exception:
        return None
    if run.file_size(AUDIO_FILENAME) is None:
        return None
    return run_id


def episodes() -> list[dict]:
    """Every run that produced audio, newest first."""
    found = []
    for run_id in reversed(runs.all_run_ids()):
        try:
            run = runs.Run.resume(run_id)
            niche = niches.for_run(run).slug
        except Exception:
            continue
        size = run.file_size(AUDIO_FILENAME)
        if niche and size:
            found.append({"run_id": run_id, "niche": niche, "bytes": size})
    return found


def index_html() -> str:
    rows = "".join(
        f'<li><a href="/{e["niche"]}/{e["run_id"]}.mp3">'
        f'{e["niche"]} — {e["run_id"]}</a> '
        f'({e["bytes"] / 1_000_000:.1f} MB)</li>'
        for e in episodes())
    feeds = "".join(f'<li><a href="/{slug}.xml">{slug}.xml</a></li>'
                    for slug in niches.slugs())
    return ("<!doctype html><meta charset=utf-8><title>HyperFeed episodes</title>"
            f"<h1>Episodes</h1><ul>{rows or '<li>none yet</li>'}</ul>"
            f"<h2>Feeds</h2><ul>{feeds}</ul>")


# A byte range that cannot be satisfied. Distinct from None, which means the
# client asked for the whole file: one answers 416, the other answers 200.
UNSATISFIABLE = object()


def parse_range(header: str | None, size: int):
    """`(start, end)` inclusive, None for the whole file, or UNSATISFIABLE.

    A podcast client SCRUBS, and scrubbing is a range request. Answering
    `Accept-Ranges: none` — as this server used to — makes a 15-minute episode
    seekable only by downloading all of it first, which AVPlayer and Apple
    Podcasts both handle by refusing to start until the whole file is in.

    Only `bytes` and only ONE range: a multipart response is a different
    content type and no audio client asks for one.
    """
    if not header:
        return None
    units, _, spec = header.partition("=")
    if units.strip().lower() != "bytes" or "," in spec:
        return None
    first, _, last = spec.strip().partition("-")
    try:
        if not first:
            # `bytes=-500` is the LAST 500 bytes, not "up to byte 500".
            length = int(last)
            if length <= 0:
                return UNSATISFIABLE
            return (max(0, size - length), size - 1)
        start = int(first)
        end = int(last) if last else size - 1
    except ValueError:
        return None
    if start >= size or start > end:
        return UNSATISFIABLE
    return (start, min(end, size - 1))


class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "HyperFeed"

    def _port(self) -> int:
        """The port this server is actually listening on."""
        return self.server.server_address[1]

    def do_GET(self):  # noqa: N802 - http.server's interface
        if self.path in ("/", "/index.html"):
            body = index_html().encode()
            self._respond(200, "text/html; charset=utf-8", body)
            return

        niche_slug = resolve_feed(self.path)
        if niche_slug:
            try:
                # THE PORT ACTUALLY BOUND, not the default. `make serve
                # PORT=9000` served a feed on :9000 in which every enclosure
                # URL and the atom self-link pointed at :8321 — a reachable
                # feed advertising unreachable episodes — and the Makefile
                # exposes PORT precisely so it can be overridden.
                body = feed_xml(niche_slug, port=self._port()).encode()
            except Exception as e:  # noqa: BLE001 - a bad run must not 500 the feed
                print(f"serve: could not build the {niche_slug} feed: {e}")
                self._respond(500, "text/plain", b"could not build the feed\n")
                return
            self._respond(200, "application/rss+xml; charset=utf-8", body)
            return

        run_id = resolve(self.path)
        body = (runs.Run.resume(run_id).read_file_bytes(AUDIO_FILENAME)
                if run_id else None)
        if body is None:
            self._respond(404, "text/plain", b"no such episode\n")
            return
        self._respond_audio(body)

    def do_HEAD(self):  # noqa: N802 - http.server's interface
        """Clients probe size and range support before they play.

        Without this, `http.server` answers 501 and a client that probes first
        concludes the episode is unplayable rather than falling back to GET.
        """
        # ANSWER FOR THE DOCUMENT THAT GET WOULD RETURN. One branch served
        # both the index and a feed, so HEAD / claimed application/rss+xml for
        # a page GET sends as HTML, and both reported Content-Length: 0 —
        # a client sizing a document by HEAD was told every feed was empty.
        niche_slug = resolve_feed(self.path)
        if niche_slug or self.path in ("/", "/index.html"):
            try:
                body = (feed_xml(niche_slug, port=self._port()) if niche_slug
                        else index_html()).encode()
            except Exception as e:  # noqa: BLE001 - a bad run must not 500 HEAD
                print(f"serve: could not build the {niche_slug} feed: {e}")
                self._respond(500, "text/plain", b"", body_is_empty=True)
                return
            self._respond(200,
                          "application/rss+xml; charset=utf-8" if niche_slug
                          else "text/html; charset=utf-8",
                          body, body_is_empty=True)
            return
        run_id = resolve(self.path)
        size = (runs.Run.resume(run_id).file_size(AUDIO_FILENAME)
                if run_id else None)
        if size is None:
            self._respond(404, "text/plain", b"", body_is_empty=True)
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def _respond_audio(self, body: bytes) -> None:
        """Whole file, or the slice the client asked for."""
        span = parse_range(self.headers.get("Range"), len(body))
        if span is UNSATISFIABLE:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(body)}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # inline, so a click PLAYS the episode rather than downloading it
        headers = {"Content-Disposition": "inline", "Accept-Ranges": "bytes"}
        if span is None:
            self._respond(200, "audio/mpeg", body, extra=headers)
            return
        start, end = span
        headers["Content-Range"] = f"bytes {start}-{end}/{len(body)}"
        self._respond(206, "audio/mpeg", body[start:end + 1], extra=headers)

    def _respond(self, status: int, content_type: str, body: bytes,
                 extra: dict | None = None,
                 body_is_empty: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not body_is_empty:
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        # flush=True for the reason CLAUDE.md already records about the
        # pipeline's logs: `python -m publish.serve > log &` writes ZERO bytes
        # until the block fills, so the request log — the only way to see what
        # a podcast client actually asked for — is empty exactly when it is
        # being read.
        print(f"serve: {fmt % args}", flush=True)


class _Server(socketserver.ThreadingTCPServer):
    """The address is reused, and that has to be declared BEFORE the bind.

    `allow_reuse_address` was set on the INSTANCE, which the constructor has
    already finished with by then: `server_bind` reads the flag while binding,
    so the assignment did nothing and a restart inside TIME_WAIT failed with
    "Address already in use" — right after `make stop`, which is exactly when
    this server gets restarted.

    Daemon threads with it: an in-flight range request must not hold the
    process open after ctrl-c.
    """

    allow_reuse_address = True
    daemon_threads = True


def serve_forever(port: int = DEFAULT_PORT) -> None:
    """Loopback only. These are local files, not a public endpoint."""
    with _Server(("127.0.0.1", port), _Handler) as httpd:
        print(f"episodes on http://127.0.0.1:{port}/  (ctrl-c to stop)")
        httpd.serve_forever()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    for episode in episodes():
        print(f"  {episode['niche']}/{episode['run_id']}.mp3 "
              f"({episode['bytes'] / 1_000_000:.1f} MB)")
    serve_forever(args.port)
