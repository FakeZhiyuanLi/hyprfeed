"""report: turn the picked story's page into reporting notes. Writes report.json.

This is the stage that decides whether any of this is worth watching;
everything downstream is plumbing. One "report" model call extracts REPORTING
notes, not a spec sheet: every slot is drawn only from the source text, null
where unsupported — and null is a correct answer. There is no fixed item
count; numbers may hold one entry or twelve, ranked by consequence because
the script truncates from the bottom at MAX_SECONDS.

The full source text is retained in report.json — check.py re-queries it
later. The quote slot is verified verbatim (substring search, in Python)
right here, since this is the moment we hold both the quote and the text.

Every fetch — article and image alike — is gated by sources.is_allowed.
"""

import datetime as _dt
from concurrent.futures import ThreadPoolExecutor
import logging
import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import config
import outcomes
from providers import llm
from storage import sources
from checks import numbers as number_checks
from checks import quotes as quote_checks

log = logging.getLogger(__name__)

_REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "lede": {"type": ["string", "null"]},
        "so_what": {"type": ["string", "null"]},
        "numbers": {"type": "array", "items": {"type": "string"}},
        "scale_anchor": {
            "type": ["object", "null"],
            "properties": {
                "statement": {"type": "string"},
                "anchor_math": {"type": "string"},
                "reference_key": {"type": "string",
                                  "enum": sorted(config.REFERENCE_SCALES)},
            },
            "required": ["statement", "anchor_math", "reference_key"],
        },
        "quote": {
            "type": ["object", "null"],
            "properties": {
                "text": {"type": "string"},
                "name": {"type": "string"},
                "role": {"type": "string"},
            },
            "required": ["text", "name", "role"],
        },
        "tension": {"type": ["string", "null"]},
    },
    "required": ["lede", "so_what", "numbers", "scale_anchor", "quote", "tension"],
}

_PROMPT = """\
You are a reporter compiling notes from ONE article for a short news video.
These are reporting notes, not a spec sheet. Every slot must be drawn only
from the article text below. Where the article does not support a slot,
return null — null is a correct answer, not a failure.

Slots:
- lede: the single most consequential or surprising thing in the article, one
  sentence, plain language. Not the headline restated.
- so_what: why this matters, AS THE ARTICLE STATES IT. Press releases always
  explain this somewhere — find that passage and strip the adjectives.
- numbers: metrics, prices, benchmarks, dates. Ranked by consequence, most
  consequential first. Include a number only if it changes what someone can
  do, or is surprising. Ten routine version bumps are one entry, not ten.
  There is no target count — one entry and twelve are both correct answers
  when that is what the article supports, and ZERO is a correct answer for an
  article that carries no meaningful numbers.
  Every entry carries the unit and what it measures, not just the figure: a
  bare "1.1" is a fragment, and it invites the writer to invent a meaning for
  it. Keep each entry under ten words, and do not write it as finished
  narration — the writer turns these into spoken lines, and an entry that
  already reads as a line comes back unchanged. An entry with no figure in it
  at all is not a number. Drop it rather than emit it.
- scale_anchor: ONE of the numbers restated in human terms using one of the
  reference values listed below, and nothing else. The RESULT must be a
  number a person can picture — roughly 0.1 to 1,000 of the reference unit.
  "$5 billion is 75,075 average salaries" is not a human scale, it is a
  second incomprehensible number; return null instead.
  anchor_math must be a
  checkable arithmetic expression over the article's number and the reference
  value, e.g. "490 / 500". Null if nothing anchors cleanly.
- quote: a verbatim quote from a NAMED person, copied character-for-character
  from the article text, with their name and role. Null if no named person is
  quoted.
- tension: a caveat, limitation, unshipped date, or unsupported platform the
  article itself states. Null if none.

Strip vendor marketing everywhere: superlatives, coined compound adjectives,
"industry-leading", "first-ever". A claim that is only an adjective with no
number behind it gets dropped.

Reference values for scale_anchor (maintained by hand — use ONLY these):
{scales}
{update_context}
Title: {title}

Article text:
{text}
"""

_UPDATE_CONTEXT = """
This story UPDATES prior coverage. Slots already covered before: {prior_slots}.
A contrast the article itself supports ("the third such commitment this
year") is reporting, not opinion — and it is the one thing a single press
release cannot contain. Prefer such angles; do not re-lead with what was
already covered.
"""


# --- article body ----------------------------------------------------------

def _gated_get(url: str, run=None, *, stream: bool = False,
               extra_headers: dict | None = None) -> requests.Response:
    """GET, with EVERY hop gated.

    THE GATE ONLY EVER SAW THE FIRST ADDRESS. `requests` follows redirects
    itself, so a page that passed `is_allowed` could answer 302 and send the
    fetch anywhere — `http://169.254.169.254/latest/meta-data/` included —
    with nothing in the pipeline judging the address it actually reached.
    Every URL here comes from a page nobody in this project controls, which
    is exactly the material that gets to choose a Location header.

    So redirects are followed BY HAND: one hop at a time, each new address
    through `sources.is_allowed` before a socket is opened for it.

    `run` only so a first-time reputation verdict is written into this run's
    transcript beside the calls that produced the episode.
    """
    headers = {"User-Agent": config.HTTP_USER_AGENT, **(extra_headers or {})}
    current = url
    for _ in range(config.MAX_REDIRECTS + 1):
        if not sources.is_allowed(current, run=run):
            raise RuntimeError(
                f"refusing to fetch non-allowlisted URL: {current}"
                + ("" if current == url else f" (redirected from {url})"))
        resp = requests.get(current, timeout=config.FETCH_TIMEOUT_SECONDS,
                            headers=headers, stream=stream,
                            allow_redirects=False)
        if not resp.is_redirect and not resp.is_permanent_redirect:
            return resp
        location = resp.headers.get("Location")
        resp.close()
        # Relative Locations are the common case, and joining them against
        # the hop they came from is what keeps the next gate honest.
        current = urljoin(current, location or "")
    raise RuntimeError(f"too many redirects fetching {url}")


def _capped_text(resp: requests.Response) -> str:
    """The body, read in chunks and cut at config.MAX_ARTICLE_BYTES.

    `resp.text` holds whatever the origin sends, and these fetches run
    several to a thread pool. The cap costs a truncated article at worst —
    and an article that long has said what it came to say well before it.
    """
    chunks, total = [], 0
    for chunk in resp.iter_content(8192):
        chunks.append(chunk)
        total += len(chunk)
        if total >= config.MAX_ARTICLE_BYTES:
            log.warning("body exceeded %d bytes; reading no further",
                        config.MAX_ARTICLE_BYTES)
            break
    body = b"".join(chunks)[:config.MAX_ARTICLE_BYTES]
    # `apparent_encoding` would pull the WHOLE body through chardet, which is
    # the thing being avoided here.
    return body.decode(resp.encoding or "utf-8", errors="replace")


def _fetch(url: str, run=None) -> str:
    """One article's HTML, gated at every hop and capped."""
    resp = _gated_get(url, run=run, stream=True)
    resp.raise_for_status()
    try:
        return _capped_text(resp)
    finally:
        resp.close()


def _article_body(soup: BeautifulSoup):
    """The tightest container that still holds essentially all paragraph text.

    Scored on text length, never 'first match': parents outscore their
    children only by the junk they add, so among containers within 95% of the
    top score the deepest one is the article body."""
    candidates = soup.find_all(["article", "main", "section", "div"]) or [soup]
    scores = [(sum(len(p.get_text(" ", strip=True)) for p in el.find_all("p")), el)
              for el in candidates]
    best = max(score for score, _ in scores)
    if best == 0:
        return soup.body or soup
    finalists = [el for score, el in scores if score >= 0.95 * best]
    return max(finalists, key=lambda el: len(list(el.parents)))


def _body_text(body) -> str:
    for tag in body.find_all(["script", "style", "noscript", "nav",
                              "footer", "form", "aside"]):
        tag.decompose()
    blocks = []
    for el in body.find_all(["p", "h2", "h3", "li"]):
        if el.name == "li" and el.find("p"):
            continue  # its paragraphs are captured on their own
        text = el.get_text(" ", strip=True)
        if text:
            blocks.append(text)
    return "\n\n".join(blocks)


# --- images ----------------------------------------------------------------

def _parse_image_dimensions(data: bytes) -> tuple[int, int] | None:
    """Pixel dimensions from the file's own header bytes (PNG/GIF/JPEG/WebP).
    HTTP headers do not carry dimensions; the image header does."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return (int.from_bytes(data[16:20]), int.from_bytes(data[20:24]))
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return (int.from_bytes(data[6:8], "little"),
                int.from_bytes(data[8:10], "little"))
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X":
            return (int.from_bytes(data[24:27], "little") + 1,
                    int.from_bytes(data[27:30], "little") + 1)
        if chunk == b"VP8 ":
            return (int.from_bytes(data[26:28], "little") & 0x3FFF,
                    int.from_bytes(data[28:30], "little") & 0x3FFF)
        if chunk == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if data[:2] == b"\xff\xd8":  # JPEG: scan for a start-of-frame marker
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                break
            marker = data[i + 1]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return (int.from_bytes(data[i + 7:i + 9]),
                        int.from_bytes(data[i + 5:i + 7]))
            i += 2 + int.from_bytes(data[i + 2:i + 4])
    return None


def _int_attr(el, name: str) -> int | None:
    value = el.get(name) or ""
    return int(value) if re.fullmatch(r"\d+", value.strip()) else None


def _largest_srcset_url(el) -> str | None:
    entries = []
    for part in (el.get("srcset") or "").split(","):
        tokens = part.split()
        if tokens:
            width = int(tokens[1][:-1]) if len(tokens) > 1 \
                and re.fullmatch(r"\d+w", tokens[1]) else 0
            entries.append((width, tokens[0]))
    return max(entries)[1] if entries else None


def _fetched_dimensions(url: str, run=None) -> tuple[int, int] | None:
    # Gated per hop like the article fetch: an image URL is chosen by the
    # same page, and a redirecting <img src> reaches an address nobody judged
    # just as easily as a redirecting link does.
    resp = _gated_get(
        url, run=run, stream=True,
        extra_headers={"Range": f"bytes=0-{config.IMAGE_DIM_FETCH_BYTES - 1}"})
    resp.raise_for_status()
    data = resp.raw.read(config.IMAGE_DIM_FETCH_BYTES)
    resp.close()
    return _parse_image_dimensions(data)


def _collect_images(body, base_url: str,
                    run=None) -> tuple[list[dict], list[dict]]:
    kept, rejected = [], []
    seen = set()
    fetches = 0
    for img in body.find_all("img"):
        src = _largest_srcset_url(img) or img.get("src") or img.get("data-src")
        if not src or src.startswith("data:"):
            continue
        url = urljoin(base_url, src)
        if url in seen:
            continue
        seen.add(url)

        def reject(reason):
            rejected.append({"url": url, "reason": reason})

        path = url.split("?")[0].lower()
        pattern = next((p for p in config.IMAGE_REJECT_PATTERNS if p in path), None)
        if pattern:
            reject(f"chrome pattern {pattern!r}")
            continue

        width, height = _int_attr(img, "width"), _int_attr(img, "height")
        if width is None or height is None:
            # dimensions absent from markup: fetch the image's own header
            if not sources.is_allowed(url, run=run):
                reject("dimensions absent and host not allowlisted")
                continue
            if fetches >= config.MAX_IMAGE_DIM_FETCHES:
                reject("dimensions absent and fetch budget exhausted")
                continue
            fetches += 1
            try:
                dims = _fetched_dimensions(url, run=run)
            except (requests.RequestException, RuntimeError) as e:
                # RuntimeError is _gated_get refusing a hop: a redirecting
                # image costs that image, never the story.
                reject(f"dimension fetch failed: {e.__class__.__name__}")
                continue
            if dims is None:
                reject("dimensions undeterminable from image header")
                continue
            width, height = dims
        if min(width, height) < config.MIN_IMAGE_DIM_PX:
            reject(f"too small: {width}x{height}")
            continue
        kept.append({"url": url, "width": width, "height": height,
                     "alt": (img.get("alt") or "").strip()})
    return kept, rejected


# --- slots -----------------------------------------------------------------

def _extract_slots(story: dict, source_text: str, run, *,
                   label: str | None = None) -> dict:
    scales = "\n".join(
        f"- {key}: {s['value']} {s['unit']} ({s['source']}, as of {s['as_of']})"
        for key, s in config.REFERENCE_SCALES.items())
    update_context = ""
    if story.get("is_update"):
        update_context = _UPDATE_CONTEXT.format(
            prior_slots=", ".join(story["prior_slots"]) or "unknown")
    prompt = _PROMPT.format(scales=scales, update_context=update_context,
                            title=story["title"], text=source_text)
    # label keeps one story's transcript apart from the next when a run
    # reports on several — without it they overwrite by purpose name.
    slots = llm.json_call("report", prompt, _REPORT_SCHEMA, run=run,
                          label=label)

    quote = slots.get("quote")
    if quote and quote["text"] not in source_text:
        log.warning("quote is not verbatim in the source; dropping it: %r",
                    quote["text"])
        slots["quote"] = None
        quote = None
    if quote:
        # Quotes lifted from '"...constructed," she says' arrive with the
        # dangling comma attached. Asking the writer to reproduce a fragment
        # ending mid-punctuation is asking for text nobody would write.
        trimmed = quote_checks.trim_dangling(quote["text"])
        if trimmed != quote["text"]:
            log.info("trimmed dangling punctuation from quote")
            quote["text"] = trimmed

    # An anchor only helps if the result is a number a person can picture.
    # "$5bn is 75,075 average salaries" is a second incomprehensible number,
    # so emit null rather than a failing anchor.
    ok, reason = number_checks.anchor_is_useful(slots.get("scale_anchor"))
    if slots.get("scale_anchor") and not ok:
        log.warning("dropping scale anchor: %s", reason)
        slots["scale_anchor"] = None
    return slots


def report_one(story: dict, run, *, label: str | None = None) -> dict:
    """Fetch and extract ONE story. Returns the report; writes nothing.

    Separate from `run` so the orchestrator can fan these out. They are
    independent by construction: each report comes from exactly one article
    and is verified against that same article later.
    """
    log.info("reporting on: %s", story["url"])
    html = _fetch(story["url"], run=run)
    soup = BeautifulSoup(html, "html.parser")
    body = _article_body(soup)
    images, rejected_images = _collect_images(body, base_url=story["url"],
                                              run=run)
    source_text = _body_text(body)
    if len(source_text) < config.MIN_ARTICLE_CHARS:
        raise RuntimeError(
            f"extracted only {len(source_text)} chars from {story['url']} — "
            "that is an extraction failure, not a short article")
    log.info("extracted %d chars, %d images kept, %d rejected",
             len(source_text), len(images), len(rejected_images))

    slots = _extract_slots(story, source_text, run, label=label)
    populated = [s for s in config.REPORT_SLOTS if slots.get(s)]
    log.info("populated slots: %s", ", ".join(populated) or "none")

    return {
        "story": {"title": story["title"], "url": story["url"],
                  "is_update": story.get("is_update", False),
                  "prior_slots": story.get("prior_slots", [])},
        "fetched_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "source_text": source_text,
        "images": images,
        "rejected_images": rejected_images,
        "slots": slots,
    }


def collect(stories: list[dict], results: list, run) -> dict:
    """Turn per-story outcomes into the `reports` artifact, and write it.

    THE ONE PLACE THAT DECIDES WHAT A DROPPED STORY MEANS. The orchestrator
    fans these out as Prefect tasks and the CLI fans them out over a thread
    pool, but both hand their results here — otherwise the drop rule, the
    minimum and the artifact shape exist twice and drift, which they already
    had begun to (one path named the dropped stories in its error, the other
    did not).

    `results` is positional against `stories`: a report dict, or the
    exception that killed it. A story that cannot be fetched or extracted is
    DROPPED, not fatal — one paywalled article must not cost the morning its
    episode — and the minimum is enforced afterwards, because a briefing needs
    one either way.
    """
    reports, dropped = [], []
    for i, (story, result) in enumerate(zip(stories, results), 1):
        if isinstance(result, Exception):
            log.warning("dropping story %d/%d (%s): %s", i, len(stories),
                        story["title"][:48], result)
            dropped.append({"title": story["title"], "url": story["url"],
                            "error": f"{type(result).__name__}: {result}"})
        else:
            reports.append(result)

    if len(reports) < config.MIN_STORIES_PER_SEGMENT:
        raise outcomes.ThinNewsDay(
            f"only {len(reports)} of {len(stories)} stories survived "
            f"extraction; a briefing needs {config.MIN_STORIES_PER_SEGMENT}. "
            f"Dropped: {dropped}")

    log.info("reported %d of %d stories", len(reports), len(stories))
    artifact = {"reports": reports, "dropped": dropped}
    run.write("reports", artifact)
    return artifact


def run(run) -> None:
    """Report every picked story into one `reports` artifact.

    Fanned out over a thread pool: each story is an HTTP fetch plus one model
    call, both IO-bound, and running eight of them in series made the CLI take
    several times as long as the same work under the orchestrator.
    """
    stories = run.read("stories")["stories"]

    def attempt(indexed):
        i, story = indexed
        try:
            return report_one(story, run, label=f"report-{i}")
        except (TypeError, AttributeError, KeyError, NameError):
            # A BUG, not a dropped story — the same inversion segment.py uses.
            # A renamed key raises KeyError for EVERY story at once, each one
            # logs as "dropping story N", and `collect` then refuses the run as
            # a THIN NEWS DAY: an editorial outcome that "will happen again
            # next week and there is nothing to fix". The operator gets told
            # the news was quiet when the code is broken.
            raise
        except Exception as e:  # collect() decides what a drop means
            return e

    with ThreadPoolExecutor(max_workers=config.REPORT_CONCURRENCY) as pool:
        results = list(pool.map(attempt, enumerate(stories, 1)))
    collect(stories, results, run)


# --- standalone ------------------------------------------------------------

def _print_report(report: dict) -> None:
    slots = report["slots"]
    print(f"story: {report['story']['title']}")
    if report["story"]["is_update"]:
        print(f"  update — prior slots: {', '.join(report['story']['prior_slots'])}")
    for name in ("lede", "so_what"):
        print(f"{name}: {slots[name] or '— null'}")
    numbers = slots["numbers"]
    print(f"numbers ({len(numbers)}):" if numbers else "numbers: — none")
    for i, n in enumerate(numbers, 1):
        print(f"  {i}. {n}")
    anchor = slots["scale_anchor"]
    print(f"scale_anchor: {anchor['statement']}  [{anchor['anchor_math']}, "
          f"{anchor['reference_key']}]" if anchor else "scale_anchor: — null")
    quote = slots["quote"]
    print(f'quote: "{quote["text"]}" — {quote["name"]}, {quote["role"]}'
          if quote else "quote: — null (no named person survived verification)")
    print(f"tension: {slots['tension'] or '— null'}")
    print(f"images: {len(report['images'])} kept, "
          f"{len(report['rejected_images'])} rejected")
    for img in report["rejected_images"]:
        print(f"  rejected ({img['reason']}): {img['url'][:90]}")


def _print_null_slot_trend() -> None:
    """quote/tension coming back null across most sources is a finding about
    the source list, and it should be impossible to miss."""
    from storage import runs
    totals = {"quote": 0, "tension": 0}
    reports = 0
    for run_id in runs.all_run_ids():
        prior = runs.Run.resume(run_id)
        # `reports`, plural: the artifact holds every story's report now, so
        # this scanned zero runs and the finding could never fire again.
        if prior.exists("reports"):
            for report in prior.read("reports")["reports"]:
                reports += 1
                for name in totals:
                    totals[name] += report["slots"][name] is None
    if reports >= 3:
        for name, nulls in totals.items():
            if nulls / reports > 0.5:
                print(f"\nFINDING: {name} was null in {nulls}/{reports} reports "
                      "so far — the source list may not carry this slot")


if __name__ == "__main__":
    import argparse

    from storage import runs

    parser = argparse.ArgumentParser(description="run the report stage standalone")
    parser.add_argument("--run-id", help="run to report within (default: latest)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")

    runs.load_env()
    current = runs.Run.resume(args.run_id) if args.run_id else runs.Run.latest()
    print(f"run {current.run_id}")
    if not current.exists("reports"):
        run(current)
    for report in current.read("reports")["reports"]:
        _print_report(report)
    _print_null_slot_trend()
