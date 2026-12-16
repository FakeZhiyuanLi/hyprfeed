# HyperFeed

A daily audio news briefing. Every morning it finds the day's stories for a
niche, extracts reporting notes from each source article, writes them into one
spoken ~15-minute briefing, narrates it, and publishes the episode to a
podcast feed.

One episode per niche per morning. `tech` is the only niche today; adding a
second is data, not code.

---

## Requirements

- Python 3.11+ (developed on 3.14)
- An OpenRouter API key — every model call runs on a **free** endpoint
- An ElevenLabs API key and voice id — narration is the only real cost

No Node, no ffmpeg. The video renderer this used to carry is gone.

```sh
make install              # .venv, pinned dependencies, and a .env to fill in
```

`make` on its own lists every command. Nothing below needs the virtualenv
activated — each target calls `.venv/bin/python` itself.

---

## Running it

Start the dashboard and leave it running; every command below reports into it:

```sh
make run                  # http://127.0.0.1:4200
```

Then trigger a briefing by hand:

```sh
make briefing
```

Start with a dry run — it does everything except spend ElevenLabs credit, and
leaves the finished script in `runs/<run>/segment.json` to read before you pay
to hear it:

```sh
make dry
```

Every model call upstream of narration is on a free endpoint, so a dry run
costs nothing. `make briefing` is the only command here that spends money.

```sh
make briefing NICHE=tech
make all-niches           # one episode per registered niche
```

`make briefing` wraps the flow in `caffeinate` on macOS: a run takes minutes,
and a laptop that sleeps mid-flight kills it.

There is no "Run" button in the dashboard yet — that needs a deployment and a
worker, which is deliberately not set up. The dashboard shows runs; the
terminal starts them.

### Listening

The episode is an MP3 in the run directory. To play one in a browser, serve
it — a Prefect artifact linking `file://` renders but will not open, because
browsers refuse to follow file:// from an http page:

```sh
make serve                # http://127.0.0.1:8321, leave it running
make listen               # opens the newest episode
```

Both servers run in the foreground, so ctrl-c stops them. `make stop` is for
the ones you started in a background shell and forgot — a stray episode
server holds port 8321 and the next `make serve` fails on it:

```sh
make status               # what is running
make stop                 # stop the dashboard and the episode server
```

The URL shape is the one `publish/feed.py` promises podcast clients,
`{base}/{niche}/{run_id}.mp3`, so hosting later changes the base and nothing
else.

### Without the orchestrator

`run.py` drives the same stages with no Prefect involved — useful for
debugging one step:

```sh
.venv/bin/python run.py                            # the full pipeline
.venv/bin/python run.py --stage report --run-id run3
make resume                                        # continue the latest run
make costs                                         # spend per purpose per run
make feed                                          # podcast RSS to stdout
make selftest                                      # fixtures, zero API calls
```

### Monitoring

Runs execute locally and print; nothing above needs a server. For the Prefect
dashboard:

```sh
make run                                # http://127.0.0.1:4200
```

Each flow run carries two artifacts naming what it produced: `run-outputs`
(every file, with sizes, and a link to the audio) and `model-calls` (every
model call, with tokens and cost). The flow run is renamed to `<niche>-<run>`
so the dashboard entry and the run directory read the same.

`make deploy` registers a `morning-briefing/dev` deployment and waits for
triggers. That is what lets the API — and so the phone tool — start a run;
it blocks, like the dashboard does. A **schedule** is still not set up: the
deployment runs what you ask for, not what the morning asks for.

### From a phone

`make devtool` builds and launches the pipeline dev tool in the simulator: run
history, per-stage progress live, logs, artifacts, and playback of the
finished episode. It starts runs through the deployment above and reads
everything else from Prefect's own API, so nothing here exposes a new
endpoint to serve it.

`make app` builds **HyperFeed** itself — today's digest, the running order
with a link per story, and the audio, with lock-screen controls. It reads the
podcast feed and nothing else, so it needs only `make serve`. Details and the
physical-device caveat: `ios/README.md`.

---

## The pipeline

`find → pick → report → segment → narrate`. Each stage takes a `Run` and reads
and writes artifacts under `runs/<run>/`.

### find
Pulls the niche's feeds — the feed list comes from `sources.json`, filtered by
its `niche` field — plus Hacker News for a signal score. Writes `candidates`.

### pick
Filters by age FIRST (a gate, not a score), drops anything the ledger has
already covered, then ranks what is left by the niche's own standard for what
matters. Takes the stories scoring at least `MIN_STORY_SCORE`, up to
`MAX_STORIES_PER_SEGMENT`. A quiet morning is a short briefing, not a padded
one: below `MIN_STORIES_PER_SEGMENT` the run fails rather than pad. Writes
`stories`.

### report
Fetches each story's article and extracts reporting notes — lede, so_what,
ranked numbers, a scale anchor, a verbatim quote, the tension — with null a
correct answer for any slot the article does not support. One story per model
call, fanned out concurrently. A story that cannot be fetched is DROPPED, not
fatal; one paywalled article must not cost the morning its episode. Writes
`reports`, including what was dropped and why.

### segment
Writes the briefing: an intro, one item per story in a running order it
chooses, spoken hand-offs between them, and a sign-off. Six gates, each
rejecting the draft and naming one defect for the retry:

- **coverage** — every story appears exactly once
- **unspeakable** — no URLs or paths; this is audio, and every character is read aloud
- **hand-offs** — a transition may only use names and figures already spoken
- **share** — no single story dominates the briefing
- **misassignment** — each item's words match the story it claims to be
- **passthrough** — no item reads its own notes aloud

Writes `segment`.

### narrate
One ElevenLabs request for the whole briefing, cached on a hash of the exact
text so an unchanged script never buys a second take. Word timings come from
the real alignment, never estimated; duration comes from the real audio.
Writes `narration` and `narration.mp3` into the run directory.

### The per-story path
`draft` and `check` write and verify a single story's script. They are no
longer pipeline stages — the segment writes all the stories at once — but both
are live: `bench.py` iterates on writing with them, and `check` is what will
verify the segment's claims.

---

## The podcast feed

`publish/serve.py` serves it at `/{niche}.xml`, and the episode audio at the
`/{niche}/{run}.mp3` the feed's `<enclosure>` promises — with byte ranges, so
a client can scrub without downloading the whole episode first.

`publish/feed.py` builds one RSS feed per niche. RSS is the interface deliberately: an
iPhone app can read it, and so can Apple Podcasts and every other client — so
the app never becomes the only way to listen, and shipping it is not a
prerequisite for the pipeline being useful.

Each `<item>`'s guid is the run id, so a client that wants the running order,
the source URLs or the verified claims can fetch that run's artifacts and show
them under the player.

Set `PODCAST_AUDIO_BASE_URL` and `PODCAST_FEED_BASE_URL`; episodes are
addressed as `{audio_base}/{niche}/{run_id}.mp3`.

---

## Layout

```
run.py            CLI: stages, selftest, costs, feed  <- start here
bench.py          iterate on the writing over existing reports
flows/daily.py    Prefect: morning_briefing(niche) · every_niche()

config.py         every constant
niches.py         the niche registry

providers/        the SDK boundary — nothing else may import a vendor SDK
  llm.py            all model calls
  tts.py            narration
storage/          everything that touches the filesystem
  runs.py           run directories and all artifact IO
  sources.py        what may be fetched: a safety floor, then a
                    per-domain reputation verdict from a model
  ledger.py         what has already been covered
publish/
  feed.py           podcast RSS
  serve.py          the feed AND the episode audio over HTTP, loopback only

stages/           find · pick · report · segment · narrate
  legacy/           draft · check — per-story, kept for bench.py
checks/           prose · entities · claims · quotes · numbers · sentences · style

ios/              two iPhone apps, simulator only. See ios/README.md.
  HyperFeed/        the listening app — reads the podcast feed, nothing else
  HyperFeedDev/     the dev tool — reads Prefect's REST API
```

---

## Models

Every call goes through OpenRouter on a **free** endpoint.
`tests/test_free_tier.py` fails if a purpose is ever re-pointed at a paid slug.

| purpose | model |
| --- | --- |
| `rank` · `report` · `draft` · `segment` | Dots3-Note Preview |
| `check` | Nemotron 3 Ultra |

`check` judges the writer's output and re-queries the source, so it must share
priors with neither — a free NVIDIA endpoint exists for the writer and is
deliberately not used.

Two things about free endpoints, both learned the hard way: their advertised
capabilities can be wrong in **both** directions (Nemotron Ultra lists no
`response_format` and enforces a strict schema anyway), and they report
failures in the **body**, not the status — an empty message, or thousands of
characters of whitespace, arriving as HTTP 200. `providers/llm.py` detects and retries
both. They are also rate limited per **day**, so a 429 is a spent quota no
backoff clears.

Stages pass a purpose string to `llm.json_call`, never a model name.

---

## Layer rules

Five rules, enforced by `tests/test_architecture.py`, which AST-walks the
source and fails naming the file and line:

1. Only `providers/llm.py` imports a model SDK (and `providers/tts.py` the
   narration one) — which is why `providers/` is a directory: the rule is
   visible in the tree, not only in a document
2. Only `storage/runs.py` touches the filesystem
3. Only `storage/sources.py` decides whether a URL may be fetched
4. Stages never import each other (one exception: `check` → `draft`)
5. The orchestrator imports the domain; the domain never imports the
   orchestrator — nothing under `stages/` or `checks/` may import Prefect

Artifacts are immutable: `run.write` raises if one already exists.

---

## Testing

```sh
make test                              # 220 tests, no network
make selftest                          # the pipeline on fixtures, zero API calls
.venv/bin/python -m pytest -m live     # real API calls; costs money
```

Every module has a `__main__` block that exercises it standalone. Modules
inside a package run with `-m`, because a file run directly does not put the
project root on `sys.path`:

```sh
.venv/bin/python config.py                 # root modules run either way
.venv/bin/python -m storage.runs
.venv/bin/python -m providers.llm
.venv/bin/python -m publish.feed
.venv/bin/python -m checks.entities
.venv/bin/python -m stages.segment
```

---

## Status

Honest about what has and has not run:

- The test suite and `--selftest` pass, but both replay fixtures.
- `pick` and `report` became multi-story in the podcast refactor, and the full
  path has **not** completed a live end-to-end run. Use `--no-narrate` first.
- Nothing verifies the segment's claims: the `verify` stage was removed. The
  per-story machinery
  exists; nothing calls it from `segment`. Until it does, a briefing's factual
  verification is the report extraction only.
- No scheduled Prefect deployment yet.
