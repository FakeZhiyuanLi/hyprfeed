"""Every constant in the pipeline. No magic numbers anywhere else.

Values with a comment saying "measured" were measured; do not round them back
to the obvious guess.
"""

# --- Story selection -------------------------------------------------------

MAX_STORY_AGE_HOURS = 72  # a gate, not a score: filter by age BEFORE ranking

# --- Podcast segment -------------------------------------------------------
# The output is a morning audio briefing, not a video. Several stories in one
# segment, in a running order, with the presenter's own connective tissue
# between them.

SEGMENT_TARGET_MINUTES = 15
# Below this the story is not worth a listener's morning, whatever the count.
# Applied BEFORE the story ceiling, so a quiet day yields a short briefing
# rather than a padded one.
MIN_STORY_SCORE = 6.0
# Stories reported at once. Each is one fetch plus one model call, and the
# model calls share a free-tier budget capped per DAY — so this is set by the
# politeness of hitting several publishers at once, not by local cores.
REPORT_CONCURRENCY = 4
# The writer fans out because each story is an independent call against its
# own notes, and nine in series is nine round trips of dead wall-clock.
#
# TWO, NOT FOUR, and the reason is caution rather than evidence: the empty
# body rate on this endpoint measured 30% and 0% sequential, 42% and 38% at
# four concurrent, and 46% at two — small samples, hours apart, and NOT a
# clean signal that concurrency causes empties. What is certain is the rate
# itself: this endpoint returns nothing on roughly two calls in five, against
# a documented one in five, and that is what the retry budget must absorb.
# Measure before moving this, and measure SPACED — a burst probe measures the
# throttle it caused.
SEGMENT_CONCURRENCY = 2
# Measured across run49, run50 and run51 — 35.7, 37.0 and 43.8 — and pooled
# rather than averaged per run, since the long run carries more of the
# evidence. Used ONLY to turn a target runtime into a passage count; every
# reported duration is measured, never estimated from this.
WORDS_PER_PASSAGE = 40.2
# A CEILING on stories, never a target — the same rule as word count. A thin
# news day is a shorter segment, not a padded one. Below the minimum there is
# no briefing worth listening to and the run should fail loudly.
MIN_STORIES_PER_SEGMENT = 3
# THREE, and this is a floor to build up from, not the destination. Five
# Eight failed on coverage; five drove the writer to ~9,000 output tokens and
# the free endpoint
# answered with 159,836 characters of whitespace — a decode failure, not a
# refusal. Three roughly halves the generation. A shorter briefing that ships
# beats a fifteen-minute one that never does; raise this once a run has come
# out the other end.
# DEPTH OVER BREADTH. Five stories at two to three minutes reaches fifteen
# minutes; twenty-three at forty seconds is a rundown, and the format this
# is modelled on does the opposite of a rundown.
# NINE PICKED TO LAND SEVEN. Reporting drops one or two on a normal day —
# a source it may not fetch, a story no model will write — and the running
# order is what survives that, not what was picked. Supply is not the
# constraint: `find` returns two thousand candidates and this takes nine.
MAX_STORIES_PER_SEGMENT = 9
# How much of the segment one story may take. A single story running most of
# the briefing is a monologue, which is the format this replaced.
#
# NEVER TIGHTER THAN AN EVEN SPLIT ALLOWS. A flat 0.4 is unsatisfiable for a
# two-story briefing, where each item is 50% by arithmetic — the gate fired on
# a segment with nothing wrong with it, on its first run. The ceiling is the
# larger of this and HEADROOM/N, so it only ever asks for something reachable:
# 75% at two stories, 50% at three, and 0.4 from four upward.
MAX_STORY_SHARE = 0.4
# Headroom over the even share, as a multiple of 1/N. At 1.5 a three-story
# briefing was capped at 50% and a real one came in at 51% — a gate overrun by
# one point, which is the caption-cap mistake again: discarding a good
# briefing for the fifty-first percent buys nothing. 1.8 catches a story that
# genuinely dominates (60% of three, 45% of four) and leaves a merely richer
# story alone.
STORY_SHARE_HEADROOM = 1.8

# Attempts at the segment gates. FOUR independent gates — coverage, links,
# share, passthrough — against three attempts meant the first real run died
# with each attempt failing a DIFFERENT gate, which is the budget being too
# small rather than the writing being hopeless. This is a budget for
# INDEPENDENT gates, not leniency: each one still rejects on first violation,
# and the retry keeps the writing that already passed.
MAX_SEGMENT_ATTEMPTS = 5
# Rewrites of a refuted ITEM before the briefing is abandoned. Small on
# purpose: each round is a fresh generation plus a full re-verification,
# and a claim the writer cannot ground in two tries is one the notes do
# not support.
MAX_VERIFY_ATTEMPTS = 2

# --- Script shape ----------------------------------------------------------
# Per-story shape, still used: each story's portion of the segment is drafted
# and verified on its own, against its own source.

MAX_SECONDS = 110  # hard cap on a single story's spoken length
WORDS_PER_SECOND = 2.1  # measured across three real narrations; 2.5 is 20% optimistic
MAX_DRAFT_ATTEMPTS = 3

# --- Candidate finding -----------------------------------------------------

HN_TOP_STORIES = 60  # how deep into /v0/topstories.json to look
HN_FETCH_TIMEOUT_SECONDS = 10
HN_FETCH_THREADS = 8
# signal_score = (COMMENT_W * descendants + POINT_W * points) / (age_h + OFFSET).
# Comments weigh above points: comments proxy for "people are arguing about this".
HN_COMMENT_WEIGHT = 2.0
HN_POINT_WEIGHT = 1.0
HN_AGE_OFFSET_HOURS = 2.0  # damps the near-zero-age spike for brand-new posts

SUMMARY_MAX_CHARS = 1000  # stored per candidate, HTML stripped
RANK_SUMMARY_CHARS = 400  # how much of the summary the ranking model sees
RANK_MAX_SCORE = 10
# How many candidates the ranker ever sees at once. The fresh-story count
# swings with the time of day — 13 one morning, 31 that afternoon — and the
# larger prompt tipped the free endpoint into returning scores for NO
# candidate at all, failing the run at its second stage. Ranking is a
# judgment over a shortlist, not a census: the signal score already orders
# them, so the tail it would have ranked last is the tail it never sees.
# The age gate leaves ~47 fresh candidates a day and only this many were ever
# scored, so two thirds were never looked at. Depth-over-breadth needs MORE
# GOOD STORIES, and the honest way to find them is to rank more of what came
# in — not to lower MIN_STORY_SCORE, which promotes the weak ones instead.
# `rank` truncated a 4,096-token ceiling at 34 candidates once; MAX_TOKENS
# for rank is 32,768, so there is room.
RANK_MAX_CANDIDATES = 40
# HOW MANY GO IN ONE CALL. Asked for 40 the ranker returned exactly 32, twice,
# with finish_reason "stop" and 3,221 output tokens against a 32,768 ceiling —
# a nested ARRAY caps at 32 elements the same way a nested string caps at 256
# characters. Well under it, because the cap was found on one day's prompt and
# a longer summary could move it.
RANK_BATCH_SIZE = 20

# --- Reporting (article fetch + slot extraction) ---------------------------

FETCH_TIMEOUT_SECONDS = 20
HTTP_USER_AGENT = "Mozilla/5.0 (compatible; HyperFeed/0.1)"
MIN_ARTICLE_CHARS = 400  # less than this means extraction failed, not a short article
# Hops a fetch may follow, each one re-gated by sources.is_allowed. News URLs
# arrive shortened and syndicated, so refusing redirects outright would drop
# real stories; following them blindly walks the gate past the only address it
# ever judged.
MAX_REDIRECTS = 4
# A ceiling on what one article may pour into memory. The body is read in
# chunks and cut here: reports fan out across threads, and an origin that
# streams for ever must cost one story, not the machine.
MAX_ARTICLE_BYTES = 5_000_000

MIN_IMAGE_DIM_PX = 200  # reject anything smaller on either axis
# Site-chrome filename patterns, matched against the lowercased URL path.
IMAGE_REJECT_PATTERNS = ("presence", "frame", "og-image", "social", "thumbnail", "_1x1")
MAX_IMAGE_DIM_FETCHES = 12  # budget for fetching image bytes when markup omits dims
IMAGE_DIM_FETCH_BYTES = 32768  # enough for PNG/GIF/WebP headers and JPEG SOF

REPORT_SLOTS = ("lede", "so_what", "numbers", "scale_anchor", "quote", "tension")

# --- Drafting --------------------------------------------------------------

# ElevenLabs v3 audio tags permitted in tts_text. Anything bracketed that is
# not on this list is stripped: stripping bracketed spans from tts_text must
# yield script_text exactly.
AUDIO_TAGS = ("[pause]", "[short pause]", "[excited]", "[curious]",
              "[serious]", "[dry]", "[emphatic]", "[thoughtful]")
MAX_TAGS_PER_SENTENCE = 1

# Ceiling on proof beats (numbers, quote, anchor) between the lede/so_what and
# the catch. The report ranks its numbers, so the writer should take the ones
# that earn a place and stop; without a ceiling it recites the whole list and
# a six-number report became an eight-beat lab-notebook recital.
MAX_PROOF_BEATS = 3

# Every beat carries one of these. `funnel` is distinct from `proof`: it means
# the beat pairs two numbers describing the same population, which the
# renderer treats differently. Recorded explicitly because a null kind makes
# it impossible downstream to tell a quote beat from a proof beat.
BEAT_KINDS = ("hook", "proof", "funnel", "quote", "catch", "closer")

# The closer bookends the hook and must be the shortest line in the script.
# Under 10 words, and OMITTED where the report cannot support one that is not
# filler — a script ending on a strong catch beats one padded with a hollow
# closer.
MAX_CLOSER_WORDS = 9

# The persistent on-screen overlay. Read at a glance on a phone, so it stays
# short. It is NOT spoken and is NOT a copy of the first sentence — subtitles
# already show that, and duplicating it wastes the strongest real estate in
# the frame.
#
# The ceiling is 9, not the 8 originally specified: across a 15-draft bench
# the caption was the largest single cause of outright draft failure, and the
# overrun was ALWAYS exactly one word ("States could skip public hearings
# before building gas plants"). Nine words still reads at a glance; throwing
# away an otherwise good script over the ninth does not buy legibility.
CAPTION_MIN_WORDS = 5
CAPTION_MAX_WORDS = 9
# Sharing this many consecutive words with the first sentence makes the
# caption a duplicate rather than the hook as text.
CAPTION_MAX_SHARED_RUN = 4

# There is no hook pool. A canned opener chosen before the story is known
# cannot tease it, and "Here's what's new." is dead air in short-form. The
# first sentence IS the lede — the most surprising concrete fact, under 12
# words — so it varies by construction, which defeats templated-opening
# detection better than rotating ten fixed strings ever did.

# Drafting is a writing task: at 0.7 two variants of one story came back
# byte-identical, which means the constraints left exactly one output.
DRAFT_TEMPERATURE = 0.9
# The opening has a SHAPE — greeting, day, a line about the morning, a phrase
# per story — and at the writer's temperature it wandered: one generation gave
# phrases, the next gave full headlines with the figures the stories are for.
# Low enough to hold the shape, not so low the greeting reads the same daily.
FRAMING_TEMPERATURE = 0.4

# Attempts at the deterministic prose gates before giving up.
#
# Raised from 2 to 3 when the gate count went from two (passthrough, rhythm)
# to five (+ quote, caption, beat structure). Measured on one story: 50% of
# first drafts pass and each gate fails independently ~17% of the time, so two
# attempts left a ~25% chance of losing a story that has nothing wrong with
# it. This is a budget for INDEPENDENT gates, not leniency — each individual
# gate still rejects on the first violation.
MAX_DRAFT_ATTEMPTS_PROSE = 3

# Banned wire-copy constructions and the superlative pattern lived here. They
# are gone with the rhythm gates, for the same reason: a regex cannot tell
# "reads like a legislative speech" from a call to action, and it spent two
# rounds of tuning learning not to flag the article's own words. Whether a
# sentence sounds machine-made is checks/style.py's judgment now.

# --- Models ----------------------------------------------------------------

# An OpenAI-compatible endpoint. Swapping to a self-hosted vLLM or SGLang
# deployment must be a change to this URL and the slugs below, and nothing
# else — llm.py is built around base_url + model + key, never around one
# vendor.
BASE_URL = "https://openrouter.ai/api/v1"

# A CEILING ON ONE REQUEST. Without it a stalled free endpoint blocks forever:
# a probe sat 30 minutes on a single call with 4.5s of CPU, and because the
# call never returned it never failed, so no retry ever fired and the log said
# nothing. Generous, because reasoning models are genuinely slow — `check` has
# taken over three minutes legitimately — but finite, so a hang becomes a
# retryable error instead of a dead run.
REQUEST_TIMEOUT_SECONDS = 300


# --- what may be fetched ---------------------------------------------------
# Ports a news article is ever served on. The floor in sources.py refuses the
# rest outright: a "reputable" hostname on port 22 is not journalism.
WEB_PORTS = (80, 443, 8080, 8443)
# How long a reputation verdict stands before it is asked again. A publisher
# does not stop being reputable often, but "never re-asked" means a mistake is
# permanent.
VERDICT_TTL_DAYS = 180
API_KEY_ENV = "OPENROUTER_API_KEY"

# FREE ENDPOINTS ONLY. `tests/test_free_tier.py` fails if a purpose is ever
# re-pointed at a paid slug. OpenRouter suffixes a free endpoint with ":free"
# — that is part of the slug, not a flag, and a free endpoint is a DIFFERENT
# endpoint from the paid one: its own limits, its own reliability, and an
# advertised parameter list that can be wrong in BOTH directions.
#
# What survived a day of probing every free slug against the REAL schemas:
#   dots-3-note      never returned a malformed body, at any size
#   nemotron-3-ultra does not list `response_format` and enforces it anyway;
#                    fails ~1 call in 5 with a null body, which llm.py retries
# What did not, and must not be tried again:
#   gemma-4-26b      advertises structured_outputs and does not have it — a
#                    markdown-fenced body for one purpose, a stray token
#                    injected mid-object for another, both at "stop"
#   nemotron-3-super `{"scores": [` then 4,000 characters of whitespace
#   glm-5.2:free,
#   gemma-4-31b      rate limited upstream in a shared pool
#   laguna, north    do not return JSON at all
DOTS_FREE = "dots-studio/dots-3-note-preview:free"
GLM_52_FREE = "z-ai/glm-5.2:free"
NEMOTRON_ULTRA_FREE = "nvidia/nemotron-3-ultra-550b-a55b:free"

# purpose -> (model, reasoning_effort).
#
# check judges the writer's output and re-queries report's extraction, so it
# must share priors with NEITHER: check is NVIDIA, everything upstream is Dots
# Studio. A free NVIDIA endpoint exists for the writer and is deliberately not
# used, because that would hand the checker the writer's priors.
#
# Reasoning tokens are billed as output — on a free endpoint the bill is zero
# but the DAILY REQUEST CAP is not, and reasoning spends time, not requests.
MODELS = {
    # SWAPPED, deliberately, and the two families are preserved rather than
    # merged. Nemotron Ultra writes; Dots checks. Pointing both at Nemotron
    # would give the checker the writer's priors, and that separation IS the
    # verification — see "The three families are load-bearing".
    #
    # Dots was the writer for eleven runs and degenerated on roughly one in
    # three: tens of thousands of characters of whitespace at `segment`, and
    # once at `rank` with 31 candidates. Nemotron Ultra never malformed a body
    # in probing and carries a 1M context. Its own failure mode is different
    # and milder — about one call in five returns an empty body, which
    # llm.py already retries as EmptyResponse.
    "rank": (NEMOTRON_ULTRA_FREE, "low"),      # judgment changes the ordering
    "report": (NEMOTRON_ULTRA_FREE, "high"),   # 1M context, judgment
    "draft": (NEMOTRON_ULTRA_FREE, "none"),    # per-story writer, bench only
    # DOTS WRITES THE EPISODE, because Dots is the one that ANSWERS. This was
    # Nemotron until availability was measured spaced across a day: Nemotron
    # returned 8 of 23, at a median 124 SECONDS for the empties, swinging from
    # 4-of-5 to 1-of-12 within the hour; Dots returned 14 of 14 at a median of
    # 22s. Nothing on this side moves that number — concurrency, max_tokens
    # and reasoning effort were each varied and each ruled out, and the slug
    # resolves to a single upstream (Nvidia) so there is no provider to route
    # around. A capable free model you cannot REACH is not a usable model.
    "segment": (DOTS_FREE, "medium"),
    # The veto, and a different family from everything above. Dots enforces a
    # strict schema and never returned a malformed body; its weakness was
    # LENGTH, and a verdict is ~90 tokens.
    "check": (DOTS_FREE, "medium"),
    # Is this publisher reputable enough to state facts from? Asked ONCE per
    # domain and cached, so this is a handful of calls a week, not per story.
    # Dots, deliberately: the writer must not also decide which sources it is
    # allowed to draw on.
    "vet": (DOTS_FREE, "low"),
}

# A SECOND CHOICE, tried only when the first is out of capacity.
#
# EMPTY ON PURPOSE. The mechanism stays because the 429 handling it brought is
# right on its own: a 429 means the endpoint has nothing left, so the call no
# longer spends five backoff attempts discovering that twice.
#
# glm-5.2:free was tried here and removed. It is the better WRITER — it
# enforces a strict schema (an enum trap excluding the natural answer came
# back inside the enum), it does NOT cap a nested string at 256 characters
# (1,148 and 1,216 where Nemotron stops dead), and it carries 256K of context.
# It is also unavailable: 2 of 18 requests answered across three samples at
# two times of day, spacing made no difference, and every segment attempt paid
# ~11s to be refused. Re-measure before reaching for it again rather than
# assuming either the capability or the scarcity still holds.
FALLBACKS: dict[str, tuple[str, str]] = {
    # THE WRITER IS THE ONE CALL A RUN CANNOT DO WITHOUT, so it keeps a second
    # family — and the pair is now the other way round. Nemotron is the
    # fallback because it is the one that goes missing: 8 of 23 answered
    # across three windows in a day against 14 of 14 for Dots. It stays here
    # rather than being deleted because the two resolve to DIFFERENT upstreams
    # (Nvidia and AtlasCloud), so they fail on different days, which is the
    # whole reason a fallback is worth having.
    "segment": (NEMOTRON_ULTRA_FREE, "medium"),
}

# USD per million tokens. Maintained by hand like REFERENCE_SCALES: a price
# guessed by a model is not a price.
#
# A free endpoint is priced 0.0 EXPLICITLY. cost_usd returns 0.0 for an
# UNPRICED model too, so an entry here is the only thing distinguishing "costs
# nothing" from "nobody wrote down what it costs".
PRICES = {
    GLM_52_FREE: {"input": 0.0, "output": 0.0, "cached_input": 0.0,
                    "as_of": "2026-08-20", "source": "openrouter :free endpoint"},
    DOTS_FREE: {"input": 0.0, "output": 0.0, "cached_input": 0.0,
                "as_of": "2026-08-18",
                "source": "OpenRouter /api/v1/models (free endpoint)"},
    NEMOTRON_ULTRA_FREE: {"input": 0.0, "output": 0.0, "cached_input": 0.0,
                          "as_of": "2026-08-18",
                          "source": "OpenRouter /api/v1/models (free endpoint)"},
}

# A free endpoint is rate limited per DAY, not just per minute: 20 requests a
# minute, and 50 a day until the account has bought credits (1,000 after). A
# 429 here is a spent quota, not a spike, and no backoff clears it.
FREE_TIER_DAILY_REQUESTS = 50
FREE_TIER_REQUESTS_PER_MINUTE = 20

DEFAULT_TEMPERATURE = 0.2
# Reasoning tokens count against this budget and are billed as output. "rank"
# looks trivial but scales with candidate count — 34 fresh candidates
# truncated a 4096-token ceiling mid-JSON — so every ceiling here is generous.
# A 15-minute read is ~1,900 words before the reasoning is counted, and
# reasoning is spent BEFORE the first output token, so segment's ceiling is
# sized for the reasoning like every other one here.
MAX_TOKENS = {"rank": 32768, "report": 32768, "draft": 16384,
              "segment": 65536, "check": 65536, "vet": 8192}
DEFAULT_MAX_TOKENS = 16384

LLM_MAX_RETRIES = 5
# When a purpose HAS a second model, spend fewer attempts on the first before
# switching: the fallback is the retry. Story 4 spent ten minutes and five
# attempts establishing that Nemotron had nothing to say, and Dots answered
# the moment it was asked.
RETRIES_BEFORE_FALLBACK = 2
LLM_BACKOFF_BASE_SECONDS = 2.0
LLM_BACKOFF_CAP_SECONDS = 60.0

# --- Narration -------------------------------------------------------------
# ~97% of marginal cost at roughly one credit per character. A 110-second
# script costs about 4x a short one, so caching is not an optimisation here.

# ONE VOICE. Two were tried and the switching every few seconds read as
# choppy rather than conversational — synthetic voices do not overlap,
# interrupt or breathe over each other, so a swap lands as a hard cut.
#
# What the two-voice experiment was worth keeping: a story is still built as
# PASSAGES rather than one block. That is what let the writer go deep without
# padding, and it means each passage is synthesised and cached on its own, so
# rewriting one story re-buys only its own audio.
# Below this a repeated line is plausibly coincidence — a short transition
# or a stock phrase — and flagging it would police the voice.
REPETITION_MIN_CHARS = 40
# The one short line that is exempt from that floor: the turn INTO a story.
# Compared as a phrase, not a sentence — run45 opened two items with
# "Unrelated, and worth a few minutes." and a third with the same words
# followed by a colon and the story, so whole-sentence matching saw two of
# the three. Six words is long enough that two turns naming different
# subjects cannot collide.
OPENING_PHRASE_WORDS = 6
# The runtime the OPENING announces is the one claim in it a listener can
# check against the file. It is estimated before the intro and outro exist —
# they are written in the same call that is told the number — so an estimate
# over the story bodies alone is short by however long the framing runs, plus
# the gap left between every passage. run50 announced "about six minutes" over
# 7.6 minutes of audio. Measured across the framings written so far.
FRAMING_WORDS_ALLOWANCE = 150
# THE WRITER TAKES THE FLOOR, every time. Asked for three to ten passages it
# wrote exactly three for every story in three consecutive runs, at a steady
# ~70 words each — so the minimum, not the prompt, sets the length of the
# show. Telling it in prose to go deeper moved 614 words to 632; raising this
# number is the lever that actually works.
# THE HARD FLOOR AND CEILING, not the target. The writer takes whatever floor
# it is given — run50 sat exactly on five for three of its four stories — so
# this number sets the length of the show, and a FIXED one cannot hold a
# runtime steady when the story count is not known until reporting has
# finished dropping. `segment.passages_per_story` derives the real number
# from SEGMENT_TARGET_MINUTES and how many stories survived, and clamps it
# here: five movements is the least a story can be told in, ten the most
# before it stops being a briefing.
MIN_PASSAGES_PER_STORY = 5
MAX_PASSAGES_PER_STORY = 10
# A CEILING ON THE STORY, not just on its passage count. run48 wrote story 2
# at 2,260 words across the maximum ten passages while its three neighbours
# came in at 269, 277 and 275 — the prompt asks for 250 to 400. It was caught
# by `share` at 73% of the briefing, which fails the whole EPISODE for one
# runaway story; checked per story it is one retry of that story alone, which
# is the unit everything else here is written in. Well clear of the 400 asked
# for, because a gate overrun by one word is a gate set too low.
MAX_WORDS_PER_STORY = 700
VOICE_ID_ENV = "ELEVENLABS_VOICE_ID"

# CHOSEN FOR LENGTH, not for a clip. Both voices this show used before —
# Liam, then Brian — are categorised `social_media` by ElevenLabs: built for
# something punchy and short. Over a seven-minute read they flatten, which is
# what "monotone, boring after three minutes" was. Max is categorised for
# documentary and e-learning, the one use case that is actually long-form,
# and it held up over a five-minute sample where the others sagged.
VOICE_NAME = "Max - Elearning and Documentary"
ELEVENLABS_KEY_ENV = "ELEVENLABS_API_KEY"
TTS_MODEL_ID = "eleven_v3"
TTS_OUTPUT_FORMAT = "mp3_44100_128"
# v3 settings, read from the SDK's VoiceSettings type — not a v2 shape.
# CHOSEN BY EAR, from four variants of the same passage. v3 has no breath
# control, so audible intake is tuned through the three settings below or not
# at all; each moved only as far as the sample supported.
TTS_VOICE_SETTINGS = {
    # LOWER stability is MORE expressive, not less reliable: it is how much
    # the delivery may vary between sentences, and 0.5 is the flat midpoint.
    # 0.35 breathed; 0.5 is where this voice went monotone for a listener at
    # minute four. 0.40 is the smallest step off 0.35 that still helps.
    "stability": 0.40,
    # THE BREATH SETTING, as far as there is one. similarity_boost is how
    # closely delivery clings to the reference recording — including that
    # recording's intake between sentences — so a high value reproduces
    # breathing faithfully rather than adding it. 0.75 was audible; 0.45 was
    # cleaner and thinner than the voice should be.
    "similarity_boost": 0.55,
    # STYLE 0.0 IS THE FLATTEST SETTING v3 HAS, and it was the default here
    # for every episode this show has produced. A briefing read with no style
    # exaggeration is a voice reciting, which is exactly how it sounded.
    # Style exaggerates performance, breaths included; 0.30 keeps the read
    # without the theatre.
    "style": 0.30,
    "use_speaker_boost": True,
    "speed": 1.0,
}
CREDITS_PER_CHARACTER = 1.0
# Stitching takes into one episode. PCM has no headers, so it concatenates
# safely where MP3 frames do not; these are the decode target and the single
# re-encode at the end.
PCM_SAMPLE_RATE = 44100
MP3_BITRATE = "128k"
# A breath between passages. Shorter than a speaker change would need — it
# is one person pausing, not the microphone moving.
# The API refuses more than 5,000 characters in one request, so a long
# episode cannot be a single reading. Everything under that is packed into as
# FEW readings as possible: v3 builds prosody across the text it is given, so
# every extra boundary is a place the voice starts cold. Twenty-two readings
# of one episode — seven of them under six seconds — is what "robotic" sounded
# like. Headroom under the limit because the count is characters, not tokens,
# and a long word should not tip a request over.
TTS_MAX_CHARS = 4500
# A breath between readings. There are only a handful now, so this is a seam
# between movements rather than a stutter between sentences.
PASSAGE_GAP_SECONDS = 0.35

# Where a finished episode is published, and under what name. The KEY shape
# `{niche}/{run_id}.mp3` is the one publish/feed.py promises every client and
# publish/serve.py parses locally — one convention, so a hosted episode and a
# local one are the same episode.
MC_ALIAS_ENV = "HYPERFEED_MC_ALIAS"
MC_ALIAS_DEFAULT = "hfup"
S3_BUCKET_ENV = "S3_BUCKET"
S3_BUCKET_DEFAULT = "hyperfeed"
FEED_DIR = "feeds"

AUDIO_DIR = "audio"  # cache, keyed by hash of (text, voice, model, settings)

# --- Bench -----------------------------------------------------------------

BENCH_DIR = "data/bench"
BENCH_MAX_SPEND_USD = 0.10

# --- Files and directories (relative to the project root) ------------------

RUNS_DIR = "runs"
COSTS_FILE = "costs.jsonl"
LEDGER_FILE = "ledger.json"
SOURCES_FILE = "sources.json"
# Run directories and bench output are numbered, not timestamped: run1, run2,
# ... and bench1.md, bench2.md. Both sort numerically — see
# runs.all_run_ids() for why string order is not safe here.

# --- Ledger ----------------------------------------------------------------

RELATED_TITLE_JACCARD = 0.5  # token-set overlap at or above this counts as related

# --- Reference scales ------------------------------------------------------
# Human-scale anchors for making big numbers legible. Maintained BY HAND: a
# scale anchor computed from a model-supplied reference is a hallucination
# wearing a division sign. Every entry must carry `source` and `as_of`.

REFERENCE_SCALES = {
    "midrange_phone_price_usd": {
        "value": 500,
        "unit": "USD",
        "source": "Launch price of a Pixel 9a-class mid-range phone",
        "as_of": "2026-07",
    },
    "average_us_salary_usd": {
        "value": 66600,
        "unit": "USD/year",
        "source": "US Social Security Administration national average wage index, 2024",
        "as_of": "2026-07",
    },
    "midrange_gpu_price_usd": {
        "value": 550,
        "unit": "USD",
        "source": "NVIDIA RTX 5070 MSRP at launch",
        "as_of": "2026-07",
    },
}


if __name__ == "__main__":
    print(f"MAX_STORY_AGE_HOURS = {MAX_STORY_AGE_HOURS}")
    print(f"segment: {MIN_STORIES_PER_SEGMENT}-{MAX_STORIES_PER_SEGMENT} stories, ~{SEGMENT_TARGET_MINUTES} min target")
    print(f"per-story cap: {MAX_SECONDS}s")
    print(f"WORDS_PER_SECOND = {WORDS_PER_SECOND}")
    print(f"base_url: {BASE_URL}")
    for _purpose, (_model, _effort) in MODELS.items():
        assert _model in PRICES, f"no price for {_model}"
        print(f"  {_purpose:7} -> {_model.split('/')[-1]:16} effort={_effort}")
    for key, scale in REFERENCE_SCALES.items():
        missing = [f for f in ("value", "unit", "source", "as_of") if f not in scale]
        assert not missing, f"REFERENCE_SCALES[{key!r}] missing {missing}"
        print(f"scale {key}: {scale['value']} {scale['unit']} "
              f"({scale['source']}, as of {scale['as_of']})")
    print("config OK")


# WHAT EACH MODEL ACTUALLY DOES, measured — not what its card claims.
#
# These facts were scattered across CLAUDE.md prose, where nothing could read
# them: the 256-character nested-string cap is why every spoken span in this
# pipeline is an ARRAY of sentences, and RANK_BATCH_SIZE is 20 because a
# nested array once came back truncated at 32. Both are properties of a MODEL,
# and the model under them changed on 2026-08-25 when `segment` moved to Dots.
#
# A free endpoint's capability list is wrong in BOTH directions, so every
# entry here is a measurement, with the date it was taken. `None` means "no
# limit found", never "not checked".
#
# THE CHAIN IS WHAT CONSTRAINS THE SCHEMA, not the primary. Dots returned
# 1,757 characters in a nested string where Nemotron stops dead at 256 — so
# the sentence-array design is not obsolete now that Dots writes the episode,
# it is required by the FALLBACK, which is the model that answers on the days
# the primary does not. tests/test_model_behaviour.py enforces exactly that.
MODEL_BEHAVIOUR = {
    DOTS_FREE: {
        "nested_string_chars": None,    # measured 1,757, no cap found
        "nested_array_items": None,     # returned 40 of 40 asked
        "enforces_schema": True,        # enum trap excluding the natural answer
        "reasoning_efforts_distinct": ("none",),  # low and medium both ~170
        "measured_on": "2026-08-25",
    },
    NEMOTRON_ULTRA_FREE: {
        "nested_string_chars": 256,     # measured exactly 256, twice, months apart
        # The 32-element truncation that set RANK_BATCH_SIZE did NOT reproduce
        # on 2026-08-25 (40 of 40 returned). ONE probe does not refute two
        # observations — this endpoint's behaviour swings by the hour — so the
        # cap stays recorded and the batch size stays conservative until a
        # spaced re-measurement says otherwise.
        "nested_array_items": 32,
        "enforces_schema": True,        # strict schema honoured despite not listing it
        "reasoning_efforts_distinct": ("none",),  # low 38, medium 18: normalised
        "measured_on": "2026-08-25",
    },
}


def chain_for(purpose: str) -> list[tuple[str, str]]:
    """Every (model, effort) a purpose may run on, primary first.

    A purpose is not served by one model but by an ordered chain, and a
    schema has to survive ALL of them: the fallback is the one answering on
    the day the primary is missing, so its limits bound the design.
    """
    chain = [MODELS[purpose]]
    second = FALLBACKS.get(purpose)
    if second is not None:
        chain.append(second)
    return chain
