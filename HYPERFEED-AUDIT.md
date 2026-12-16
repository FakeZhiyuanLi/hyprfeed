# HyperFeed: what the current code actually does

*Audit of the working tree on branch `prompt-11`, 2026-12-16. Read-only: nothing was run,
installed or changed. Ten parallel readers mapped the subsystems. A second agent then checked
each reader's claims against the code and the run data, and the headline findings were
spot-checked again by hand. Where the docs and the code disagree, this file follows the code.*

---

## 1. In one paragraph

HyperFeed is a Python batch pipeline. You start it by hand (`make briefing`). It collects
about 2,000 AI-news items from 5 RSS feeds and the TLDR AI newsletter, keeps the ones under
72 hours old, has a free LLM score them, and picks 3–9 stories. It fetches each source article
and extracts structured "reporting notes" (lede, why it matters, numbers, quote, caveat). It
writes one spoken script per story, plus an intro and outro, and runs each draft through a
stack of regex/heuristic gates with up to 5 retries. ElevenLabs narrates the result in one
voice, and the MP3 plus an RSS feed are uploaded to a MinIO bucket on a Hetzner VPS. Two
SwiftUI apps exist: a podcast player that reads the RSS feed and a dev console that reads
Prefect's API. Every LLM call uses an **OpenRouter free endpoint** (Nemotron 3 Ultra and Dots 3
Note). ElevenLabs is the only real cost. **Nothing in the live pipeline checks spoken facts
against the source articles**, because the claim-verification stage was removed.

There is one niche (`tech`, which is really AI news). No scheduler exists, no per-user
interests exist, and the "text" half of the audio+text idea is barely there: listeners get an
intro paragraph and a linked headline list.

---

## 2. Repo state: read this before you start over

| Fact | Why it matters |
|---|---|
| **All of the audio-podcast build is uncommitted.** `main` / GitHub (`FakeZhiyuanLi/hyprfeed`) still holds the July **short-video** build (Fireworks models + Remotion renderer). `segment.py`, `flows/`, `publish/`, `ios/`, `outcomes.py`, `checks/figures.py` and `checks/style.py` exist only in this working tree. | If this folder is lost, the podcast version is gone. Commit or archive it before the overhaul, even if you never use it again. |
| **API keys were in public git history.** Commit `1630bbf` ("prompt 1") committed a `.env` with `GEMINI_API_KEY`, `ELEVENLABS_API_KEY` and `ELEVENLABS_VOICE_ID`. GitHub's branches have since been rewritten without it: no branch on `origin` contains `.env` (checked 2026-12-16). But GitHub **still serves the old commit by its hash** (`gh api …/commits/1630bbf` answers), the repo is **PUBLIC**, and local `main`/`prompt-*` still carry the old history. | Treat those keys as leaked and rotate them, the ElevenLabs key above all. To purge the dangling commit from GitHub, contact GitHub Support. The local `.env` and `.env.backup-before-two-voice` also hold unused Gemini, Fireworks and S3 keys. |
| **Local `main` and GitHub `main` no longer share any history** (the rewrite above). | Never push local `main` or the local `prompt-*` branches: that would put the `.env` commit back on a branch. |
| `runs/`, `audio/` and `costs.jsonl` are gitignored. | The only record of what was produced and published lives on this laptop: 56 runs and 174 MB of cached TTS. |
| The LabMon project note says the current version is **"Airflow + self-hosted LLM"**. | No Airflow or self-hosted LLM code exists here, on `main`, or on any branch. The code uses Prefect + OpenRouter free models + ElevenLabs. If that version exists, it lives somewhere else. |
| The listener app's Xcode project (`ios/HyperFeed.xcodeproj`) is **missing**. | `make app` cannot build it. Only `HyperFeedDev.xcodeproj` remains. |
| Last real pipeline run: **run56, 2026-08-26**. Tests were last run on 2026-10-27. | About 4 months dormant. |

Size: about 11,000 lines of non-test Python (above the 10,775 that CLAUDE.md calls the bloated
previous build), about 5,500 lines of tests (373 test functions), and about 3,050 lines of Swift.
About 1,700 of the Python lines are dead legacy code.

---

## 3. The pipeline, stage by stage

Entry point: `make briefing` → `flows/daily.py` (Prefect 3 flow `morning-briefing`). Each
stage reads and writes immutable JSON artifacts in `runs/runN/`, and every LLM call's full
prompt and response is saved under `runs/runN/llm/`.

```
niche ─▶ find ─▶ pick ─▶ report (×N, 4 threads) ─▶ segment ─▶ narrate ─▶ publish
          │       │        │                          │           │          │
   candidates  stories  reports                   segment    narration  published + feeds/tech.xml
```

### 3.1 find: gather candidates
- **Sources** (`sources.json`): RSS from OpenAI News, Hugging Face blog, Google AI blog, Ars
  Technica AI and The Verge AI, all parsed with `feedparser`.
- **TLDR AI** (`discovery/tldr.py`): reads the newest issue and keeps only links labelled
  "(N minute read)", which filters out sponsors. Candidates point to the original publisher,
  never to TLDR.
- **Hacker News** top 60, used only for a tiebreak `signal_score`. In practice it matches
  about 0 candidates, so it does nothing.
- Output: about 2,050 candidates per run (whole feed histories, about 99% stale).

### 3.2 pick: choose stories
1. Hard **age gate**: published ≤ 72h, undated items dropped. Typically about 25–27 survive.
2. "Already covered" gate against a ledger. **Dead:** `ledger.record()` has no callers, so
   episodes repeat stories day after day. The Grok-exfiltration story is in 5 of the 7
   published episodes.
3. LLM `rank` (Nemotron) scores 0–10 in batches of 20 against the niche's editorial guidance.
4. Keep score ≥ 6, take at most 9, and fail as `ThinNewsDay` if fewer than 3 remain.

### 3.3 report: fetch each article and extract notes
- Fetch with a hand-rolled redirect follower that re-checks every hop through
  `storage/sources.py`:
  - **Deterministic SSRF floor:** scheme, port, and that DNS resolves only to public IPs.
    Gap: Tailscale CGNAT `100.64/10` addresses pass, which matters on your tailnet.
  - **LLM reputation verdict** per domain (Dots, temperature 0, cached 180 days, written back
    into `sources.json`). This gate caused 34 of the 36 dropped stories (x.com, 9to5mac and
    testingcatalog were refused, the last as a "rumor site").
- Body extraction: a BeautifulSoup heuristic (the deepest element holding ≥95% of the `<p>`
  text). It lets in navigation chrome.
- One LLM `report` call per story (Nemotron, reasoning high) returns the slots `lede`,
  `so_what`, `numbers[]`, `scale_anchor`, `quote{text,name,role}` and `tension`. Python drops
  a quote that is not an exact substring of the article. That check is cruder than the
  project's own `quotes.verify`, and it discarded 22 real quotes over curly-apostrophe
  differences. The quote slot is null 87% of the time and `scale_anchor` 82%.
- Image scraping still runs and still triggers LLM domain vets for CDNs, but nothing uses the
  images (left over from the video build).

### 3.4 segment: write the episode (`stages/segment.py`, 1,353 lines)
- **One LLM call per story** (Dots, fallback Nemotron, temperature 0.9), each seeing only that
  story's notes. A separate call writes the title, intro and outro from the story titles.
- The schema demands a **fixed number of passages** (5–10) per story, calculated so the
  episode reaches 15 minutes. That is a length target, and it causes padding.
- Python gates: blank passage, truncation, URLs/paths, copied prompt examples, exact repeated
  passage, verbatim passthrough (8+ content words copied from the notes), 700-word cap. A
  failed draft is retried up to 5 times, with the writer shown its own draft and the defect.
- A story that still fails is **dropped with a kind** (`unavailable`, `refused`,
  `undraftable`, `error`), and the episode continues if at least 3 stories survive.
- `passed: True` is **hardcoded**, so narrate's refusal gate can never fire.
  `claims_verified` is always `False`. The LLM style judge (`checks/style.py`) exists but is
  never called.

### 3.5 narrate (`stages/narrate.py`, `providers/tts.py`, `providers/audio.py`)
- ElevenLabs `eleven_v3`, voice "Max – Elearning and Documentary" (earlier runs used Liam and
  then Brian, which sounded monotone), with tuned stability, style and similarity settings.
- Passages are packed greedily into readings of ≤4,500 characters (the API limit is 5,000),
  usually 2–3 readings. Each reading is cached under a SHA-256 of text, voice, model and
  settings.
- Readings are decoded to PCM with **ffmpeg**, joined with 0.35s of silence, and encoded once
  to 128k MP3. MP3 bytes are never concatenated.
- Per-word timings from the alignment are saved to `narration.json` (about 330 KB). Nothing
  reads them since the video renderer was deleted.

### 3.6 publish (`publish/`)
- `mc cp` (MinIO CLI, alias configured outside the repo) uploads `tech/runN.mp3` to
  `s3.tetrisatuci.org/hyperfeed`, then writes a `published` marker.
- The whole RSS feed is rebuilt by **scanning the local `runs/`**. It then goes to
  `feeds/tech.xml` and the bucket. Each item carries the intro as its description, plus show
  notes listing each story's headline linked to its source.
- Risk: on a machine with an empty `runs/` (for example ms1), run IDs restart at `run1`, and
  the next publish **overwrites the remote feed without the 7 live episodes**.
- `publish/serve.py` is a loopback-only dev server with byte-range support, used by the iOS
  simulator.

### 3.7 Orchestration and plumbing
- **Prefect** wraps each stage in a thin `@task`. Retries are set per failure kind:
  deliberate refusals (`NoCandidates`, `NothingFresh`, `ThinNewsDay`, `Undraftable`) are never
  retried. There is **no schedule**: the "survives sleep at 6am" comment describes something
  never built.
- `providers/llm.py` is the only LLM entry point: `json_call(purpose, prompt, schema)`, with
  a purpose → (model, reasoning effort) map in `config.py`. SDK retries are off and the module
  runs its own backoff. It falls back to a different model family on 429 or on empty bodies,
  fails fast on 402, and detects empty or whitespace-degenerate bodies.
- `run.py` is an older second CLI entry point. It has no publish step, and `--resume` crashes
  on the first stage.
- `tests/test_architecture.py` walks the AST to enforce the layer rules: only `providers/`
  imports SDKs, only `storage/` touches files, and `stages/` never imports Prefect.

### 3.8 The iOS apps (`ios/`, untracked)
- **HyperFeed** (listener, about 1,260 lines): reads one RSS URL and shows a "today" digest
  card, the running order with source links, an archive, and an AVPlayer with lock-screen
  controls, 15/30s skips and 0.8–2× speed. Bug: titles with apostrophes show as `&#x27;`.
  **Its Xcode project is missing.**
- **HyperFeedDev** (about 1,790 lines): a Prefect console showing runs, a stage timeline, logs
  and artifacts. It can start or cancel a run and play the MP3.

### 3.9 Dead or legacy code
- `stages/legacy/draft.py` + `check.py` (about 1,700 lines): the per-story short-video writer
  (beats, hooks, captions) and the claim checker. Only `run.py --selftest` and the tests reach
  them. **`--selftest` tests only this legacy path, not the live pipeline.**
- `bench.py` benches the legacy writer, and its `--check` flag exits with "check.py does not
  exist".
- `checks/claims.py`, `entities.py`, `numbers.py` (REFERENCE_SCALES) and `quotes.verify` are
  used only by the legacy path.

---

## 4. What it actually produced

| | |
|---|---|
| Runs | 56, all `tech`, all started by hand from 2026-08-19 to 08-26 |
| Funnel | 54 reached reports → 38 scripts → 17 narrated → **7 published** |
| Published episode | 3–5 stories, 820–1,285 words, **5.9–10.6 min (mean 7.9)**, against a 15-min target |
| Writing losses | run56: 9 picked → 3 refused domains → 6 reports → **3 dropped as undraftable** after 5 attempts each |
| Wall clock | run56 took about 57 min, about 49 of them in `segment` (free-endpoint latency and retries) |
| LLM calls / run | about 33 (run56: 2 rank, 6 report, 1 vet, 24 segment), against a 50/day free cap |
| LLM spend | $0 since Aug 19. The $0.95 in `costs.jsonl` comes from the July Fireworks era. About half the file is test pollution. |
| TTS spend | about 73k ElevenLabs characters in total, about 7.6k per episode, not tracked in `costs.jsonl` |
| Failed calls | 142 `-failed` transcripts on disk, none counted in costs |

**Quality defects that shipped** (runs/run56, published):
- Story 2 is one real passage followed by **nine sign-offs in a row**: "Thanks for listening."
  "Goodbye." "See you next time." "Take care." … "Signing off." All of them were narrated in
  the middle of the episode. The fixed passage count forced the writer to fill slots, and the
  gates catch only exact duplicates.
- A passage that is just `"."`.
- Factual drift with no verifier: the intro says the new Macs let you "train models on your
  machine" (the story was about inference), the body says "macOS 26.2 arriving in December"
  (the source says it already shipped), and "roughly ten midrange GPUs" was invented.
- A retry once copied its own instructions into the script ("It was rejected for this, and
  only this…").
- The intro uses "we" and "the audience", both banned by the prompt, with no gate to stop it.

---

## 5. What is worth carrying into the rebuild

These are ideas and lessons, not code. Most of them are model-independent.

**Architecture**
1. **The run directory as the unit of work**: immutable per-stage artifacts plus a full
   transcript of every model call. This made every failure in 56 runs diagnosable after the
   fact. Keep it, possibly backed by a DB.
2. **One model gateway** (`json_call(purpose, …)`) with a purpose → model/params map. Swapping
   to local vLLM, SGLang or llama.cpp should change one file.
3. **Orchestrator at the edge**: stages are plain functions, and the scheduler only wraps them.
   Keep the AST architecture test that enforces it.
4. **Refusals are not faults**: `ThinNewsDay`, `NothingFresh` and `Undraftable` are named
   outcomes, never retried, and shown differently from crashes.
5. **RSS as the product interface**: any podcast app works, and your app is one more client.

**Discovery and safety**

6. Keep discovery sources (aggregators like TLDR and HN) separate from fact sources (the
   article you actually fetch). Never write from an aggregator's summary.
7. Story age is a **hard filter before ranking**, never a score input.
8. A **deterministic SSRF floor** that no model can override, re-checked on every redirect hop.
   Use `ip.is_global` so Tailscale's 100.x range is blocked, and use a real public-suffix list
   for domains.
9. Check cached domain verdicts **before** ranking, so refused domains don't use up slots.

**Writing**

10. **The story is the unit**: one call per story against only its own notes, retry or drop
    it alone, and record *why* it was dropped.
11. **Never give the writer a length to hit.** "Word count is a ceiling, never a target" was
    written down here and then violated by the passage-count schema, which produced the
    sign-off padding. Let episode length follow from the news, not the other way round.
12. Informed repair: show the writer its own draft plus the one named defect. Watch for the
    writer echoing the repair instructions into the script.
13. Worked examples in prompts get copied word for word. Keep examples in one constant that a
    gate also checks, or leave them out.
14. **Deterministic checks in Python** for anything mechanical: quote substring with
    typography normalisation, figure provenance against the notes, binding each figure to the
    name the source attached it to ("Gemini Robotics ER 2" vs "Gemini Robotics 2"). Correctness
    checks fail closed. Taste checks fail open.
15. **Put a fact check back in.** The removed entailment stage caught fabricated quotes, and
    run56 shipped three factual errors without one. With local models the per-call cost and
    quota that justified removing it are gone.

**Audio**

16. Give TTS as much continuous text per request as it accepts: 22 readings sounded robotic,
    and 2–3 fixed it. Stitch through PCM, cache by a content hash, and take durations and
    timings from the real audio.
17. Judge a voice at **full episode length**. Voices built for social media go flat after
    about 3 minutes.

**Process**

18. Test that the **product comes out** end to end. The publish edge was once missing while
    every unit test passed.
19. Keep tests out of the real cost log: about 1,400 of the 2,834 rows in `costs.jsonl` are
    test fakes.

The `CLAUDE.md` pitfall log (48 entries) is the most valuable thing in the repo, but about
half of it is either free-tier folklore or video-era. Its model assignments are wrong in five
different places.

---

## 6. What to drop

- **All free-tier coping machinery**: the 429 → fallback switch, `EmptyResponse`, degenerate
  whitespace detection, the 402 handling, the "upstream provider" tracking, the
  `FREE_TIER_*` budget, `test_free_tier.py`, and `PRICES` entries of $0.
- **Measured caps of specific free models**: the 256-character nested-string cap and the
  32-item nested-array cap, and the schema contortions they forced (arrays of sentences, rank
  batches of 20). Re-measure on your local models and keep only what still applies. With
  grammar-constrained decoding (vLLM `guided_json`, llama.cpp grammars) most of it goes away.
- **Everything from the video era**: `stages/legacy/`, `bench.py`, beats, hooks, closers and
  captions, `REFERENCE_SCALES` / `scale_anchor`, image scraping, the `tts_text` vs
  `script_text` split (no audio tags are used), the per-word timing payload (unless you build
  synced transcripts), and the old ledger schema.
- **Most of segment.py's gate thicket.** Treat these checks as eval metrics first, and promote
  to blocking gates only the ones that keep firing on the new writer.
- **Prefect, probably.** It was adopted for scheduling, fan-out and a UI, but the schedule was
  never built and the logging needed workarounds. On your own hardware, a systemd timer or a
  small queue plus the run directory may be enough. If you want a DAG UI, choose it
  deliberately (the LabMon note mentions Airflow).
- `mc` shell-outs with credentials outside the repo, and the hand-rolled `.env` parser.

---

## 7. Gaps against the original vision

| Vision | Today |
|---|---|
| Users list their own interests/niches | One hardcoded niche (`tech`, actually AI-only feeds). Niches are code (a dataclass), TLDR is tied to `tech` in code, and there is no user model. |
| Most up-to-date news **every day** | No scheduler. Runs were started by hand during one week. No cross-day dedup, so episodes repeat stories. |
| Audio **and text** hybrid | Audio, plus an intro paragraph and a headline list in the show notes. The full script and word timings never leave the laptop. No transcript tag, article page or synced text. |
| Reliable output | 7 of 56 runs published. Episodes are half the target length. Filler and factual errors shipped. |
| Local models | All hosted free endpoints plus ElevenLabs. |

---

## 8. Before you delete anything

1. **Rotate** the Gemini and ElevenLabs keys exposed in public git history, and delete the
   unused secrets in `.env` and `.env.backup-before-two-voice`.
2. ~~Archive this working tree~~. Done 2026-12-16: local branch `archive/podcast-v1`, not
   pushed. It branches from the OLD local history, which contains the `.env` commit, so do not
   push it as is. `runs/` and `audio/` are still gitignored and exist only on this Mac.
3. Decide whether the 7 published episodes at `s3.tetrisatuci.org/hyperfeed/tech.xml` should
   stay up. A naive republish from a fresh machine will overwrite that feed.
4. Correct the LabMon project record: the "Airflow + self-hosted" version is not in this repo.

---

## Appendix: external dependencies and configuration

| Thing | Used for | Config |
|---|---|---|
| OpenRouter (free) | all LLM calls. `rank`, `report`, `draft` → `nvidia/nemotron-3-ultra-550b-a55b:free`. `segment`, `check`, `vet` → `dots-studio/dots-3-note-preview:free`. `segment` falls back to Nemotron. | `OPENROUTER_API_KEY` |
| ElevenLabs `eleven_v3` | narration | `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` |
| ffmpeg (undeclared) | PCM decode/encode | on PATH |
| MinIO on Hetzner + nginx/certbot | hosting MP3 + RSS | `mc` alias `hfup`, `S3_BUCKET`, `PODCAST_AUDIO_BASE_URL`, `PODCAST_FEED_BASE_URL` (the last four are missing from `.env.example`) |
| Prefect 3.8.3 server | orchestration + UI on :4200 | `make run`, `make deploy` |
| Feeds | OpenAI, HF, Google AI, Ars AI, Verge AI, TLDR AI, HN API | `sources.json` |
| Python pins | bs4, elevenlabs, feedparser, openai, prefect, pytest, requests | `requirements.txt` |
