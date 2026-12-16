# HyperFeed on iPhone

Two apps, one simulator, sharing nothing but the phone.

| | `HyperFeed` | `HyperFeedDev` |
| --- | --- | --- |
| For | listening | watching the pipeline |
| Reads | the podcast RSS feed | Prefect's REST API |
| Launch | `make app` | `make devtool` |
| Needs | `make serve` | `make run` (+ `make deploy` to start runs) |

---

# HyperFeed — the listening app

The morning briefing on a phone: today's digest, its running order, and the
audio.

## It reads the podcast feed, and nothing else

CLAUDE.md rules out a private JSON API for the phone app *because* the RSS
feed is the interface. This app takes that literally — one `GET /tech.xml`,
then the `<enclosure>` URL the feed itself supplies. It builds no address of
its own, which is why pointing it at a hosted feed on a real domain needs no
code change, and why Apple Podcasts subscribed to the same URL shows the same
episodes.

What the digest is made of, all of it from one document:

| On screen | Feed element |
| --- | --- |
| Edition date | `pubDate` (RFC 2822) |
| Headline | `title` |
| Summary paragraph | `description` |
| "3 stories", running order | `content:encoded`, `itunes:summary` |
| Story links | the `<a href>` in `content:encoded` |
| Length | `itunes:duration` |
| Audio | `enclosure/@url` |
| Episode identity | `guid` — `{niche}/{run_id}` |

## What the pipeline needed before this could exist

Two real gaps, both in the interface rather than the app:

- **The feed was never served.** `publish/feed.py` could build the document
  and only `run.py --feed` could show it — on stdout. "RSS is the interface"
  was true of the file and false of the network: nothing a listener owns
  could subscribe. `publish/serve.py` now serves `/{niche}.xml`.
- **The server refused byte ranges.** It answered `Accept-Ranges: none`, so a
  client could not scrub without downloading the whole episode first. AVPlayer
  issues range requests; verified in the log, playback is three `206 Partial
  Content` responses, not one 200.

And one thing the feed was already collecting and dropping: `episode_from_run`
has always gathered each story's source URL and `build` never emitted it, so
the running order reached listeners as bare titles — in a NEWS feed, where the
article is the point. Now in `content:encoded`, which every podcast client
renders.

## Playback

AVPlayer, streaming. Lock-screen and Control Centre transport via
`MPNowPlayingInfoCenter`, background audio via `UIBackgroundModes`, skip
15/30, scrub, and 0.8×–2× speed. A briefing is listened to with the phone in
a pocket, so stopping at screen-lock would have made it useless.

## Running it

```sh
make serve   # the episode server AND the feed, on :8321
make app     # build + launch in the simulator
```

Default feed: `http://127.0.0.1:8321/tech.xml`, editable in Settings.

## Things learned building it, that cost a build or a wrong screen each

- **The `narrate` parameter is a request, not an outcome** — see the dev tool
  section below; the same distinction bit twice.
- **`XMLParser` must be told about namespaces.** `itunes:summary` and the
  channel's own `description` collide on local name alone, and the show's
  blurb ends up attributed to the first episode.
- **RFC 2822 dates need a POSIX locale.** The month abbreviation in the
  document is English whatever the phone is set to; a device in another
  language parses every `pubDate` to nil and sorts every episode as undated.
- **CDATA arrives through `foundCDATA`, not `foundCharacters`.** Show notes
  written as CDATA by any other generator would parse as empty and silently
  fall back to unlinked titles.
- **Binding a slider straight to the playback clock fights the user.** The
  periodic time observer overwrites the thumb between frames and it snaps back
  under their finger; drag against a local value and seek on release.
- **Setting `AVPlayer.rate` is what starts playback.** Changing speed on a
  paused player resumes it.
- **A redirected `print` buffers.** `publish/serve.py`'s request log wrote
  zero bytes to a file — the exact pitfall CLAUDE.md already records for the
  pipeline's logger, in a module that had not applied it.

## Not in this iteration

Offline download; a niche picker (the feed is one show, and a second niche is
a second feed URL); notification when the morning's episode lands; the
transcript — `script_text` is in the run directory and no server exposes it.

---

# HyperFeedDev — the pipeline dev tool

An iPhone dev tool for watching the pipeline run. Simulator only.

It answers, from a phone, the question `flows/daily.py` says Prefect is for —
*did this morning's episode ship, and if not where did it stop* — and adds the
two things a laptop-free morning needs: start a run, and hear the result.

## It adds no endpoint to the pipeline

CLAUDE.md rules out *"a private JSON API for the phone app"*. This app honours
that literally: **every byte it reads comes from a server that already
existed.**

| What it shows | Where it comes from |
| --- | --- |
| Run history, states, timings | Prefect REST — `POST /api/flow_runs/filter` |
| Per-stage progress | Prefect REST — `POST /api/task_runs/filter` |
| Logs | Prefect REST — `POST /api/logs/filter` |
| Files written, model calls, cost | Prefect artifacts, written by `_publish_provenance` |
| Episode audio | `publish/serve.py`, at the URL `publish/feed.py` already promises |
| Starting a run | Prefect deployment — `POST /api/deployments/{id}/create_flow_run` |

No Python module was written to serve this app. The one Python change is a
`--serve` flag on `flows/daily.py`, which registers the deployment Prefect
needs before its API can start anything — Prefect's own mechanism, at the
Prefect edge, where the layer rules already put it.

## Running it

Three server processes, each independent and each separately startable:

```sh
make run       # Prefect API on :4200   — required, this is the data source
make deploy    # registers morning-briefing/dev — required only to START runs
make serve     # episodes on :8321      — required only to PLAY audio
make devtool   # build + launch in the simulator
```

`make status` says which are up. The app degrades honestly: with only `make
run` you get full history and no start button, and it tells you which target
to run.

## Why simulator only

The simulator shares the Mac's network stack, so `127.0.0.1` in the app is
`127.0.0.1` on the Mac and nothing needs rebinding.

A physical iPhone needs more than an address change. `publish/serve.py` binds
`127.0.0.1` on purpose — *"these are local files, not a public endpoint"* — so
reaching it from a real device means deciding to expose it, which is a
security decision and not a config tweak. Prefect's API would need the same.
Both addresses are editable in Settings for when that decision gets made.

## Layout

```
HyperFeedDev/
  Prefect/    the API client, its models, and the JSON literal type
  Stores/     @Observable state + the poll loops
  Views/      screens
  Audio/      episode playback
  Support/    settings, formatting
```

`HyperFeedDev.xcodeproj` uses a **filesystem-synchronized group**: a new
`.swift` file anywhere under `HyperFeedDev/` is picked up with no project
edit, so the `.pbxproj` stays a file nobody has to merge.

## Things learned building it, that cost a build each

- **A dictionary literal in Swift is one type.** Prefect's filter bodies mix
  string, int, bool and two levels of nesting in one object, so they do not
  compile as literals at all. `Prefect/JSONBody.swift` exists to give them
  somewhere to land without falling back to `[String: Any]`.
- **`.convertFromSnakeCase` runs before `CodingKeys` match.** Spelling
  `"niche_slug"` in a `CodingKey` misses, because the key is already
  `nicheSlug` by then.
- **Prefect reports `total_run_time: 0` for a running run.** Trusting it
  showed every in-flight run as `0s` for its whole life; a live duration has
  to be measured from `start_time`.
- **The `narrate` parameter is a REQUEST, not an outcome.** run21 asked for
  narration, died at segment, and the first build of this app labelled it
  "narrated" and offered a play button for an episode that does not exist.
  Read the narrate TASK's state instead.
- **A flow run is not named `tech-runN` at birth.** `_adopt_run_id` renames it
  from inside the flow body, so a run triggered from the app is
  `overjoyed-starling` for its first seconds. Nil run id is a normal early
  state, not an error.

## Not in this iteration

Physical device support; artifact JSON beyond what Prefect stores (the script,
`reports.json`, per-story detail all live in the run directory, which no
server exposes); niche picker driven by `niches.py`; push when a run finishes.
