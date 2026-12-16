# HyperFeed

A daily ~15-minute audio news briefing, one episode per niche per morning,
assembled from several stories and published as a podcast feed.

This file carries the rules and the scar tissue. README.md describes the structure;
read the code for the rest.

---

## Layer rules — non-negotiable

These exist because the previous build violated the first four and reached 10,775 lines
doing what should take about 2,000.

Each rule now has a DIRECTORY, so the boundary is visible in the tree and not only
here: `providers/` is the SDK boundary, `storage/` is the filesystem boundary,
`flows/` is the orchestrator boundary.

1. **Only `providers/llm.py` imports a model SDK** (and `providers/tts.py` the
   narration one). Stages call `llm.json_call(...)`. Swapping a model or provider
   must touch one file.
2. **Only `storage/runs.py` touches the filesystem for artifacts.** Stages receive a
   `Run` and call `run.read(name)` / `run.write(name, obj)`. No stage constructs a
   path or knows a filename. There is no `latest_*.json` — the run directory is the
   unit. `runs.py` derives PROJECT_ROOT by walking UP a known number of parents: it
   moved one directory deeper once and a single `.parent` silently repointed every
   artifact path, failing nothing.
3. **Only `storage/sources.py` decides whether a URL may be fetched.** One place,
   two gates. The FLOOR is arithmetic — scheme, credentials, port, and whether the
   host is private, loopback, link-local or a metadata address — and no model is
   consulted for it, because the URLs judged here come from pages nobody here
   controls and a poisoned one would otherwise talk the judge into fetching
   `169.254.169.254`. REPUTATION is a judgment and a model makes it, once per
   registrable domain, written back to sources.json with its reason and date.
   It FAILS CLOSED: an error mid-judgment denies.
4. **Stages never import each other.** One exception: `stages/legacy/check.py` calls
   `draft.py` for the retry loop. That is deliberate — the retry is an implementation
   detail of checking, not a pipeline edge. Those two live under `legacy/` because
   they are no longer pipeline stages; the segment writes every story at once.
5. **The orchestrator imports the domain; the domain never imports the orchestrator.**
   Prefect lives in `flows/` and nothing under `stages/` or `checks/` may import it.
   Every task is a thin wrapper over a stage that would run identically if Prefect
   vanished — which is what keeps the test suite runnable without a server, and the
   only reason taking an orchestration framework was safe at all. A `@task` decorator
   on a stage function is this rule broken.

Artifacts are immutable. `run.write` raises if the artifact already exists.

---

## Pitfalls

Every item below is a bug that actually shipped.

**Sentence splitting uses whitespace, never capitalisation.** A period followed by
whitespace is a boundary; one without is inside an identifier or number. Capitalisation
merged `"B200. torch.compile lifts speed"` into one sentence — scripts here legitimately
open with `torch.compile`, `npm`, `pip`. Keep a short abbreviation list (U.S., e.g.,
i.e., Inc., vs.) for the genuine exceptions.

**Video duration comes from real audio length, never an estimate.** A 20.9s video over
24.5s of narration silently truncated the final sentence. `calculateMetadata` derives
frames from the measured `duration_seconds`; scripts run 15–110s, so any fixed
`durationInFrames` is wrong.

**Word count is a ceiling, never a target.** `TARGET_WORDS = 112` against ~70 words of
facts made the model pad — first restating, then inventing "without extra fees", a
pricing claim absent from the source. Never give the writer a length to reach for.

**Story age is a gate, not a score.** Filter by age *before* ranking. A "daily
briefing" was generated from seven-month-old CES coverage because age was one input to
a score rather than a hard filter.

**Verify claims, not sentences.** Per-sentence `SUPPORTED`/`UNSUPPORTED` conflates
"asserts something false" with "isn't in the bullet list". Framing and judgment are
never entailed by a fact list, so it makes a voice structurally impossible.

**A pronoun subject is claim-bearing until resolved.** `"That is a research demo"`
reads as framing but asserted a fact contradicting the prior sentence, which said "now
in full production". Pass the prior sentence and resolve before classifying. Judgment
must survive resolution: `"This is the part that should worry NVIDIA"` passes.

**Strip vendor marketing during extraction.** NVIDIA's coinage "extreme-codesigned"
was promoted to a verified fact and built into a script. A claim that is only an
adjective with no number behind it gets dropped.

**Filter site chrome from scraped images aggressively.** `OpenAI_Presence_1x1.png` and
`Frame.png` passed a substring filter into a rendered video. Reject anything under 200px
on either axis; where markup omits dimensions, fetch headers rather than trust it.

**Never estimate word timing from character counts.** Real per-word timings come from
the ElevenLabs alignment and are in the payload.

**The alignment times audio tags as if they were spoken.** `[pause]` comes back as
seven aligned characters occupying 1.6s of real audio — the pause being performed. The
elapsed time is genuine and must stay in the timeline, but those characters are not
words, so map `tts_text` positions to `script_text` positions by walking both strings.
Arithmetic on tag lengths drifts, because stripping a tag also collapses a space.

**Pass `response_format` through unchanged.** Rewriting
`{"type": "json_schema", ...}` into `{"type": "json_object", ...}` means "any valid
JSON" and silently drops schema enforcement — `finish_reason` still reads `stop`, so the
request looks healthy and only downstream validation catches the violation. A test
asserting an enum field is respected is the only way to know enforcement is live.

**`finish_reason == "length"` means truncated, invalid JSON.** Detect it explicitly and
raise. Do not attempt to parse.

**Reasoning tokens are billed as output and dwarf the answer.** Kimi at
`reasoning_effort="low"` billed 8,376 output tokens to return 250 tokens of JSON — 95%
invisible, since `reasoning_content` comes back empty. Measure `"none"` per purpose
rather than assuming: it produced byte-comparable drafts at 1/27th the cost, but
reordered the ranking, so `rank` keeps its reasoning and `draft` does not. GLM and
DeepSeek accept the same efforts; `"minimal"` is rejected by all three.

**Higher reasoning effort made the checker worse, not just dearer.** GLM at `high` spent
all 32,768 output tokens deliberating one judgment claim and truncated mid-JSON; at
`medium` it returned identical verdicts in ~340 tokens. Entailment is bounded — extra
reasoning only finds more to say. Nor is a "trivial" call a small one: rank truncated a
4096-token ceiling at 34 candidates, because reasoning is spent before the first output
token. Size `MAX_TOKENS` for the reasoning, not the answer.

**A near-miss NAME passes entailment, and the report launders it.** run6 shipped
"Gemini Robotics 2 identifies the key moments with almost 90% accuracy" — the article
credits that to Gemini Robotics ER 2, one of the three models "Gemini Robotics 2" is the
FAMILY name for. All three such claims came back SUPPORTED, and `absorbed_into_report`
then wrote the wrong name into the notes as verified fact. Presence is not the test:
"Gemini Robotics 2" is in that article. Bind the FIGURE to the NAME — take the source
sentences carrying the claim's figure and require the claim's name to be one used THERE
— and judge against source_text alone, because the report's own lede carried the error
while its `numbers` had it right. Expand shorthand first ("ER 2" is a token-suffix of
"Gemini Robotics ER 2") or the near-miss test declines. A version number is part of the
name, not a measurement: counting the "2" made the family sentence look like it carried
the claim's figure. Refute only a near miss (shared leading token); an unnamed
paraphrase is left to the checker, because a deterministic veto has to be right
every time.

**A beat may only claim a slot the report populated.** run6's five beats were all
labelled `scale_anchor` while `scale_anchor` was null — invented provenance on every
line, and invisible downstream because a fabricated label looks exactly like a real
one: `slots_used` recorded a slot the report never filled, `_KIND_FROM_SLOT` infers
kinds from it, and `_quote_problem` asks which beats claim slot == "quote". Check it,
never repair it — which fact a sentence rests on is not recoverable from the sentence,
so guessing relabels the beat instead of fixing it.

**A spoken span asked for as ONE string comes back capped at 256 characters.**
Free Nemotron Ultra narrated "Ads appear only for Free and Go plan \u2014" and "...two
point six billion parameters \u2014 match higher", then closed the JSON correctly:
`finish_reason` read "stop" at 632 output tokens against a 65,536 ceiling, so no
transport check saw a fault, and verification passed 13/13 \u2014 an unfinished sentence
asserts nothing false, it just stops. Every field named `body` capped at exactly 256
across a dozen generations at temperature 0.9, nested or top-level, including one asked
for 120+ words; `sentences` elements reached 293 and a field named `story` returned
2,586. The mechanism is NOT nesting depth \u2014 that was assumed from two probes and
run15 refuted it in both directions. Ask for an ARRAY of sentences everywhere a span is
spoken, repairs included: items measured 955 and 994 characters that way against 256,
and a one-string repair field died at 256 twice running. THE CAP IS PER MODEL, AND THE
CHAIN IS WHAT CONSTRAINS THE SCHEMA: Dots returns 1,757 characters in the same nested
field, so once it became the primary this design looked obsolete and is not — Nemotron
is still the fallback, and the fallback is what writes the episode on the days the
primary is missing. A schema must satisfy the WEAKEST model a purpose can run on. Every span must still end on a
terminal mark (after closing quotes); repairs never pass through `evaluate`.

**The fixed allowlist was the reason most stories vanished.** Six domains, deny by
default, and `report._fetch` raises on anything else — which `collect` records as a
DROPPED story, so a briefing quietly shrank instead of failing. Every discovery source
worth adding (a newsletter, an aggregator) links wherever the story is: one day of TLDR
cited venturebeat, bloomberg, arxiv, cursor.com and liquid.ai, and five of those six
were refused. A model now judges the publisher once per domain. Keep the safety floor
deterministic anyway — reputation is an opinion, but whether a host is `127.0.0.1` is
not, and that half must never be arguable.

**The SDK retries underneath you, and the timeouts multiply.** A call logged 446
seconds under a 300-second timeout because `openai.OpenAI` defaults to `max_retries=2`
and its attempts sit INSIDE this module's own loop: one `json_call` attempt was up to
three HTTP attempts, and a full call up to fifteen. One story burned forty minutes that
way. The timeout is per HTTP ATTEMPT, never per call. Set `max_retries=0` — llm.py owns
backoff, the 429 switch and the fallback, and two retry policies fighting is worse than
either alone. Where a fallback exists, spend a SHORT budget on the primary: the fallback
is the retry, and five attempts against a dead endpoint is ten minutes spent learning
what the first two already said.

**An endpoint that answers nothing needs a different endpoint, not another retry.**
Nemotron returned empty bodies on 7 of 9 segment calls in one run — the documented rate
is about one in five — and a story that hit five in a row killed a run whose four
reports were already paid for. An empty body is the PROVIDER returning nothing, not the
model writing badly, so falling back is right here where it would be wrong for bad
output: a second model must never be used to paper over the first one's mistakes, only
over its absence. `config.FALLBACKS` carries a different FAMILY for `segment` so the
two fail on different days.

**A nested ARRAY caps at 32 elements, like a nested string caps at 256.** Asked to
score 40 candidates the ranker returned exactly 32, twice, with `finish_reason` "stop"
and 3,221 output tokens against a 32,768 ceiling — so no transport check and no token
accounting saw a fault. The guard is what caught it: `_rank` refuses to guess a missing
score rather than dropping the candidate, and the run failed loudly instead of quietly
ranking two thirds of the day. Batch anything that asks for a long list, and keep the
batch well under the cap — 32 was measured on one day's prompt, and a longer summary
could move it.

**A voice has a USE CASE, and a social-media voice cannot carry seven minutes.** Both
voices this show shipped — Liam, then Brian — are categorised `social_media` by
ElevenLabs: tuned for something short and punchy. Over a long read they flatten, and
"monotone, boring after three minutes" is what that sounds like. The account's
`informative_educational` and `conversational` voices exist for exactly this, and Max
("Elearning and Documentary") held up across a five-minute sample where the others
sagged. Judge a voice at the LENGTH it will actually be used: a 20-second clip hides
the failure entirely, and the complaint was about minute four. Settings compound it —
`style: 0.0` is the flattest v3 offers and was the default for every episode until now,
while LOWER `stability` means MORE expressive, not less reliable.

**Chunking synthesis is what "robotic" sounds like.** v3 builds prosody across the text
it is handed, so every request boundary is a place the voice starts cold. The two-voice
format needed one request per turn — a request carries one voice — and reverting to a
single narrator left that chunking in place: a seven-minute episode became 22 separate
readings, seven of them under six seconds and one of them 1.0s, each read with no
context and stitched with a gap. tts.py had warned about precisely this and the warning
was ignored while adapting it. The API refuses more than 5,000 characters, so an episode
cannot be ONE reading — pack passages into as few as that allows (two, for a
6,556-character script), which also absorbs the one-second fragments into the speech
around them instead of voicing them alone.

**Name the exceptions that mean YOUR code is wrong, not the ones that mean theirs is.**
run36 died on a provider refusing a story's content, and the fix caught `SegmentRejected`
and `LLMError` — then run40 died in the same place because the SDK raises its own
`BadRequestError`, one exception type to the left. Transport and provider faults arrive
under names nobody can enumerate in advance, so listing them loses that race forever.
Invert it: drop on ANY exception except `TypeError`, `AttributeError`, `KeyError` and
`NameError`, which mean the code is wrong and must still reach the operator — the same
rule the style handler learned when `run=None` was reported as "passed".

**A provider refuses CONTENT, and the refusal is model-specific.** A story about Grok
exfiltrating user data through encrypted prompt-injection payloads came back 400 "bad
request" from the fallback's provider on all five attempts, while the primary accepted
the identical prompt — parameters were not the cause, and bisecting proved it: the same
call without schema, without system, at temperature 0, was refused just the same, and
the story's notes alone were accepted. A story NOBODY will write is a dropped story, not
a dead run — the rule `report` already applies to one it cannot fetch — and a dropped
story must leave the running order entirely, because coverage asks whether every story
GIVEN was covered and would otherwise fail the briefing for the drop that saved it.

**One call cannot write the whole episode.** Asked for five stories at five passages
each, the writer spent 82%, then 87%, then 91% of its output on story one and left the
rest as empty passages or one block copied five times; five of twelve of those oversized
calls came back with empty bodies. It reads as a writer that cannot follow a brief and
it is a request that is too big. THE STORY IS THE UNIT for writing as it already is for
reporting: one call per story against that story's notes alone, one more for the intro
and outro. Cross-story repetition then cannot happen — a story that never sees its
neighbours cannot repeat them — coverage stops being a gate the writer can fail, and a
bad story is rewritten without disturbing four good ones.

**A story repeating ITSELF ships as audio; the gate only looked at its neighbours.**
run55 narrated story 2 saying "Then, to Quantization-Aware Healing." five times and
"Staying with Quantization-Aware Healing for a moment." four times — ten passages
holding three distinct lines — and story 1 said three of its passages twice. The audio
was faithful; the script repeated. `repetition_problems` compares ACROSS stories only,
on the reasoning that a repeated phrase inside one story is ordinary spoken emphasis.
That is true of a PHRASE inside a sentence and false of a whole PASSAGE, which is one
movement of the telling and is never delivered twice on purpose. The 40-character floor
hid it a second way: the transition that repeated is 36 characters, so even across
stories it was exempt. `self_repetition_problems` runs per story with NO length floor —
inside one story there is no length at which repeating a movement is intended — and it
sits in `_story_problems`, so the stuck story is rewritten alone.

PINNING A COUNT DOES NOT PIN A STORY, and the same run proved it twice. Story 4 of
run55 shipped TWO passages: its call returned ten and `minItems` was genuinely
enforced, but eight held an empty string, and the filter that drops blank passages
dropped them without counting them. Saying one movement again and leaving eight blank
are the same fault wearing different clothes — a writer filling a quota it has no
material for — and both were silent because each looked like a shorter story rather
than a broken one. Count the blanks BEFORE discarding them
(`_blank_passage_problems`), and treat either as a retry.

**A stuck writer looks like four different defects.** run27 opened items 2, 3 and 4
with one identical sentence about Asana — the model had begun repeating itself. Five
attempts died on four DIFFERENT gates (passthrough, coverage, misassignment, share)
because every one of them saw the repetition and described it as something else: a
wrong label, a dominant story, an uncovered one. Each retry then went off fixing the
name it was given. When attempts fail on a different gate each time, suspect one cause
upstream of all of them rather than a writer that cannot hold a brief — and give that
cause its OWN gate, ahead of the ones that mislabel it. That gate has to run FIRST to
do that job: `repetition` sat AFTER `share` for four runs while its own comment claimed
otherwise, so a stuck writer was still told it had a dominant story.

**Nothing loaded `.env` — and the second time, it published.** `publish_feed` reads the
public base URL from the environment with `""` as its default, so publishing run49
without calling `runs.load_env()` wrote every enclosure as `/tech/run49.mp3`. It
uploaded cleanly, served HTTP 200, and is a feed no podcast client can resolve — the
audio was fine and unreachable. An empty default turns a missing configuration into a
silently wrong artifact; the feed is this product's ONLY interface, so `build` now
refuses a base URL that is not absolute. A default that cannot possibly be correct
should not be a default.

**A gate at the EPISODE level throws away the stories that were fine.** run48 wrote
story 2 at 2,260 words across the maximum ten passages while its three neighbours came
in at 269, 277 and 275 against a brief asking for 250 to 400. `share` caught it — 73% of
the briefing, correctly — and failed the whole episode, discarding three good stories
and the reports already paid for. `MAX_PASSAGES_PER_STORY` bounds the passage COUNT and
nothing bounded the words inside them. Once the story is the unit for writing, every
defect a single story can hold has to be checked where it can be repaired alone: a
runaway story is one retry, not a dead run. Ask of any episode-level gate what it would
do with three good stories and one bad one.

**Per-story isolation stops repetition and stops VARIATION with it.** run45 opened
three of its four stories with one identical "Unrelated, and worth a few minutes." —
not a stuck writer but the opposite: each story is written by a call that cannot see
its neighbours, so no call knew the phrase was taken. Handed three worked transitions,
two naming a company and one naming nothing, every independent call reached for the
only one that fits any story. A shared example list is shared STATE across calls that
are otherwise isolated. Anchor the varying thing to something only that story has —
requiring the turn to NAME ITS SUBJECT makes four calls diverge without any of them
seeing the others — and delete the subject-less example, because it is the one they
converge on. The gate missed it twice over: at 35 characters it sat under
`REPETITION_MIN_CHARS`, which exists so ordinary short lines may recur, and the fourth
story ran the same words into a colon so whole-SENTENCE matching saw two of the three.
A turn into a story is the one short line that may never repeat; compare it as a
PHRASE of the first few words, punctuation stripped.

**Delete a gate once its defect is structurally impossible.** `misassignment_problems`
fingerprinted each body by names and figures and rejected the briefing when another
story's notes matched better. It was built when ONE call wrote the whole episode and
returned its own `story_index` values, having once returned them shifted by one. One
call per story ended that — `generate` stamps the index from the loop and the writer
never sees it — so the gate could no longer catch anything and was pure false-positive
surface. It then killed run44: a correctly filed Grok passage fingerprinted to the
single token "4", scoring 1 against another story and 0 against its own. TWO separate
faults, and either alone is enough. The margin was noise — a deterministic veto needs
evidence, and 1-against-0 is not evidence. And the fingerprint was blind, because
`entities.names_in` requires TWO tokens: it was written for the near-miss check, where
multi-word names are the point, and reused here as an identity test where Grok, Meta,
Anthropic and OpenAI — the words that actually name an AI story — are all invisible to
it. An extractor carries the question it was built for; check that question still holds
before reusing it. When a boundary makes a defect unreachable, the gate for it does not
become harmless, it becomes a liability with no upside.

**A gate that judges only the FIRST address is not a gate.** `sources.is_allowed`
vetted the URL handed in, then `requests.get` followed redirects on its own — so
an allowlisted page answering 302 sent the fetch anywhere, `169.254.169.254`
included, with nothing judging where it landed. urlopen does the same, and
`find` fetched TLDR's issue URL with no gate at all. The floor also read a
hostname as safe for CONTAINING A DOT, which `169-254-169-254.nip.io` satisfies
by design. Follow redirects BY HAND and re-gate every hop; resolve the name and
apply the same arithmetic to every address it answers with. Discovery gets its
own predicate — asking `is_allowed` about an aggregator earns an honest "not
reputable" and switches discovery off.

**A flag read in a loop and assigned in one of two branches is a crash waiting
for the right order.** `json_call` kept a per-model retry budget plus a flag
saying "we already switched". The 429 branch switched without setting it, so an
empty body FOLLOWED BY a 429 — the two faults these endpoints actually produce —
raised UnboundLocalError from the top of the loop instead of falling back. That
is a NameError, which `segment` re-raises as a code bug, so the fallback that
exists to save the run killed it instead. One ABSOLUTE budget that every switch
refills needs no flag.

**The last stage was never wired in, and every test passed.** `publish_run`
writes the `published` marker; `feed.episode_from_run` lists no run without
one. Nothing called `publish_run` outside its own test file — not `run.py`'s
stage registry, not the Makefile, not `flows/daily.py` — so `/{niche}.xml`
served a well-formed channel with ZERO items, permanently, while every
finished episode sat on the laptop. Both halves were tested and both were
correct; only the EDGE between them was missing, and an edge is what no unit
test looks at. For the one artifact a listener actually receives, test that
the product comes out, not that each stage would produce it if called.

**A parameter reused as a local is a defect that only fires on attempt two.**
`_write_story` took the passage COUNT as `passages`, then wrote the drafted
passages back over it. Attempt 1 called `story_schema(2)`; attempt 2 called it
with a LIST OF DICTS, which landed in `minItems` — an invalid schema carrying
the whole previous draft, refused by the provider on every remaining attempt.
The story then dropped through `generate`'s catch-all, so a story that failed
one gate could never be retried and `MAX_SEGMENT_ATTEMPTS = 5` bought exactly
one. Nothing saw it, because the happy path never rebinds and no fixture ever
rejected a first draft. A retry loop needs a test where the FIRST attempt
fails.

**A story that vanished and a story nobody would write look identical.** run54 kept six
reports and shipped four; the two drops left NOTHING in any artifact, because `generate`
held them in a local list used for one log line. One was a provider declining the
content — permanent for that model, fine on another family — and one was an endpoint
returning nothing, which the same story would survive an hour later. Opposite responses,
identical hole in the running order. `segment.json` now carries every drop with a KIND
(`outcomes.drop_kind`), classified by behaviour and never by exception type, because
naming transport types loses that race forever. The number of kinds is the number of
distinct things an operator would do next, not the number of describable causes.

**Deterministic checks run in Python, never through a model.** Quote matching is a
substring search, anchor arithmetic is division, date filtering is a comparison. These
are the only checks immune to shared model priors — even with three families in play, a
deterministic check is the only one that cannot be talked out of a verdict.

**A worked example teaches its instances, not its technique.** One example closer
("4,722 got nothing") came back reworded in 24 of 24 drafts and pushed variant overlap
70% → 85%. Show the SHAPE with contrasting cases and say outright that the instance is
not the move. Saying it is not enough on its own: run46 opened its Grok story "Then, to
the breach at Microsoft." — the transition example verbatim, naming a company absent
from the story. That is a FABRICATED FACT spoken aloud, not a style tic, and no gate
reading shape would question it because the sentence is a perfectly ordinary turn. Keep
the examples in ONE constant the prompt and a gate both read, and check for the
instance; a fixed-string search cannot be talked out of its verdict, which is what a
pipeline with no verification left has instead.

**A multi-sentence quote loses its length exemption.** The splitter halves the quote
before `rhythm_problems` looks for it whole, so nothing matched and every story with a
two-sentence quote was undraftable. Match a substantial contiguous run — and check the
quote BEFORE pacing, or a trimmed quote reports as "over 20 words" and the writer trims
it further.

**"Start over" is the wrong retry once gates are independent.** With five gates at ~60%
clean per draft, three attempts should fail ~6% of the time; every story failed instead,
each attempt dying on a DIFFERENT gate, because the retry discarded writing that had
already passed. Show the writer its own draft, name the one defect, keep the rest — and
repair a self-contained field (the caption) in place rather than spending a draft on it.

**The erosion floor asks for the opening BEAT, not the lede SLOT.** A hook is routinely
built from a number ("5,000 labs asked Washington for AI money"), so a fully verified
script with 0 refuted claims was failed for "no lede". Once beats carry a kind, every
structural question is about kinds; slots only say where the material came from.

**A gate overrun by exactly one word is a gate set too low.** The 8-word caption cap
was the largest single cause of draft failure across a 15-draft bench, and every
overrun was nine words. Discarding a good script for the ninth buys no legibility.

**A verbatim run is only passthrough if the writer could have said it differently.**
"38.3% on the ARC-AGI-3 public set" is 8 tokens with no paraphrase — six are a figure or
the benchmark's name — and counting raw tokens rejected three redrafts running, making
the story undraftable. Score the run by CONTENT words: not stopwords, not figures, not
names. `[A-Z][a-zA-Z]+` also misses `ARC-AGI-3`, so collect hyphenated identifiers too.
The caption gate must NOT inherit this: it asks whether the same text appears twice,
where a repeated run of names and figures is exactly the duplication it exists to catch.

**A caption is written short, never cut short.** Trimming an over-long caption to the
word ceiling passes every check and ships "How OpenAI got 38% from a model that scored"
on screen for the whole video. Cutting at a clause boundary instead fails whenever the
first N words contain no boundary, which is the common case. Reject the draft and name
the failure in the retry prompt — the overrun is always a tacked-on trailing qualifier.

**Numbered ids do not sort like timestamped ones.** Run directories and bench output
were UTC timestamps, where string order happened to equal creation order — `latest()` is
just the last element of a sort. `run10` sorts before `run2` as a string, so the moment a
tenth run existed, `--resume` and `--render` would have silently targeted the wrong
directory. Sort on the parsed integer, and allocate the next id from a numeric max.

**Redirected logs buffer, so a running pipeline looks hung.** `python run.py > log` in
the background wrote ZERO bytes for minutes — logging's StreamHandler wraps stderr, which
is block-buffered off a terminal. A full run takes minutes and its log is the only sign
it is alive; reconfigure the handler stream to line-buffered at startup.

**Nothing loaded `.env`.** `llm.py` read `os.environ` and said "add it to .env"; no
module ever opened that file, so live runs worked only when the key happened to be
exported. Reading it is filesystem access, so it lives in `runs.py`, and a real
environment variable always wins over the file.

---

## Conventions that differ from defaults

**`WORDS_PER_SECOND = 2.1`** — measured across three real narrations, not guessed. The
obvious 2.5 was consistently 20% optimistic for this voice.

**Script length is dynamic, driven by beats.** Each populated report slot is at most
one beat; one sentence per beat; cover once and stop. A three-beat story is a
three-sentence script and that is a correct result. Hard cap `MAX_SECONDS = 110`. The
writer is never shown a target duration — `estimated_seconds` is a measurement.

**The first line is a hook, not a lede; the last is a closer.** A lede ANSWERS, a hook
opens a gap — test it by asking whether the line could CLOSE the script, and rewrite it
if it could. "Washington put $5 billion into AI research" is inert next to "5,000 labs
asked Washington for AI money". The closer bookends that gap, is under 10 words, and is
OMITTED when the notes cannot support one. It may not be required to beat every other
sentence strictly: next to a 3-word funnel beat that demands a 2-word closer.

**Two numbers sharing a unit run larger-first when one is a subset.** "278 selected.
Over 5,000 applied" throws the attrition away by giving the outcome before the pool.

**Beats carry a `kind`, not just a `slot`.** `funnel` and `proof` are both slot
`number`, so neither is inferable — a null kind leaves nothing downstream able to tell
a paired-number beat from a plain one.

**The caption is claim-bearing and goes through `check` like a sentence.** On screen for
the whole video and screenshottable, so an unverified one is worse than an unverified
spoken line. Assert it reaches neither `script_text` nor `tts_text`, and shares no
4-word run with the first sentence — otherwise it just repeats the subtitles.

**Subjectivity is permitted in exactly three places:** which fact leads, what gets
framed as the catch, and sentence rhythm. Never about the world.

**A statistic is not a proxy for taste, and the writer will game it.** A minimum
sentence-length stdev of 2.5 got "The public set only." appended to a script that did
not need it — a four-word fragment that moved the spread from 2.33 to 2.69. The gate
commissioned the sentence it existed to prevent, and every threshold in that family
needed retuning against the next counterexample ([6, 13, 4, 10] reads fine and the
mean-based rule rejected it). Rhythm gates, the 20-word ceiling and the banned-phrase
regexes are gone; `checks/style.py` reads the script and quotes what sounds wrong.

**One sentence per beat, asserted.** A beat holding two sentences desynchronised
everything mapping beats to lines — `sentences` is re-derived by splitting script_text,
so 5 beats became 6 sentences and the renderer drew a line with the wrong beat's
treatment, silently. Split a multi-sentence beat into multiple beats at build time (the
HOOK keeps its kind on the first part, every other kind on the last) and assert the
counts match. Three beats in one real draft needed splitting: this is routine, not rare.

**A bad closer is dropped, not raised.** It must share a subject with the hook and must
not restate the catch — run1 ended with the caveat said twice. Both are mechanical, but
failing the draft over them spends an attempt on something whose correct outcome is
often OMISSION. Log it and ship the script ending on its catch.

**Match subjects on a PREFIX, not a stem.** "applied"/"applications" landed on different
roots because how much comes off depends on which suffix matches first, and tightening
the rules broke "releases" instead. Five shared characters answers the only question
being asked.

**Decide the angle before writing, but do not let it become a source.** The caption
repeatedly found a better framing than the script did, so it is now written first from
the report slots and handed to the writer as the brief. That makes it a single point of
failure: an angle saying "Gemini Robotics 2" for the notes' "Gemini Robotics ER 2" put
that error into three separate claims at once. Tell the writer to take every name and
figure from the NOTES, never from the brief.

**The gates were downstream of the prompt.** Deleting the rhythm statistics did not stop
the writer manufacturing fragments — 12 of 14 benched scripts were still flagged, almost
all for closers that restated the previous line ("1,072 bugs. Two weeks.", "Not the 90%
one."). The cause was two instructions: "SHORTER than every other sentence" is a length
target, and "it may restate the stake" licenses the restatement. Requiring the closer to
carry an UNUSED fact, then making it opt-in ("start from the assumption that there is no
closer"), took flagged scripts 85% -> 42% and closers 12/14 -> 0/14. When a gate fires
constantly, look at what the prompt asked for before adjusting the gate.

**A taste check fails OPEN; a correctness check does not.** Style judgment is
subjective and non-deterministic, so it gets one retry and then records the complaint
in `script.json` and ships. A factually wrong script must never ship, but a slightly
clunky script that ships beats a clean one that does not exist. Do not "fix" this by
making style blocking — a correctness check earns its veto by being right every time.

**Fail open on transport, never on a bug.** The style handler caught every exception,
so passing `run=None` raised inside the transcript writer, reported "passed", and three
tests asserted against a verdict no model ever produced. TypeError, AttributeError and
KeyError mean the call was built wrong: re-raise them.

**Two text fields, always.** `script_text` is clean and is the source of truth for
subtitles, checking, and visual matching. `tts_text` carries ElevenLabs v3 audio tags.
Stripping bracketed spans from `tts_text` must yield `script_text` exactly — assert it.

**Models are chosen per purpose, never per call site.** All on OpenRouter,
OpenAI-compatible, and ALL on free endpoints — `tests/test_free_tier.py` fails if a
purpose is re-pointed at a paid slug, because a paid call from an unfunded account
fails 402 before the model runs. `config.MODELS` maps a purpose to a (model, reasoning
effort) pair: `rank` and `draft` on Gemma 4 26B, `report` on Dots3-Note, `check` on
Nemotron 3 Ultra. Stages pass a purpose string to `llm.json_call`, never a model name.
The free tier caps requests per DAY (50, then 1,000 once credits are bought) against
~6-10 per run, so a 429 is a spent quota no backoff clears, not a spike.

**Entailment checking was REMOVED, and this is what it used to catch.** The
`verify` stage judged every spoken claim against the article it came from. Over 250
claims it refused 11; in the last six runs before removal, 1 of 128. Removed by
decision after that record, so the cost is known and was accepted: of those 11, two
were QUOTES FABRICATED and attributed to named people, one was "OpenAI has paused
development" where the article said it slowed some development, one dated a
vulnerability to a different exploit, and one called a coding tool a scheduler. Nothing
now stands between a plausible sentence and the audio except the report extraction and
the segment's own gates. `narrate` says so on every run. Two model families still
exist — Nemotron Ultra writes, Dots vets sources and judges style — but the family
separation is no longer a verification, because nothing verifies.

**Availability is a property of the DAY, and it is the one to measure first.** The
segment writer was failing ~40% of calls and every hypothesis about our own code was
wrong: concurrency was ruled out (6 of 6 empty concurrent against 5 of 6 spaced —
spacing changes nothing), `max_tokens` was ruled out (8192 avoids empties by TRUNCATING,
4 of 5 at finish_reason "length"), reasoning effort was ruled out (`low` and `medium`
spend identical reasoning tokens — OpenRouter normalises them, so two cells that looked
like a finding were one configuration sampled twice), and content was ruled out (all
five real stories accepted directly). The slug resolves to a SINGLE upstream, so there
was no provider to route around either. What remained was time: identical settings
answered 4 of 5, then 1 of 12, then 3 of 6, within one day. Nemotron returned 8 of 23 at
a median 124 SECONDS per empty; Dots returned 14 of 14 at 22s, on a different upstream.
So `segment` runs on Dots now and Nemotron is the fallback. Two lessons: at n=5 this
rate swings 0-of-5 to 4-of-5 between IDENTICAL configurations, so a five-call probe
cannot attribute anything — and no retry policy survives this, because the in-call
budget spans two minutes while the bad windows span hours. Record which upstream served
each call (`llm._provider_of`), or a transcript can only say the model returned nothing.

**A capable free model you cannot reach is not a usable model.** glm-5.2:free beats
Nemotron on every capability that matters here: it enforces a strict schema, it does
NOT cap a nested string at 256 characters (1,148 and 1,216 where Nemotron stops dead),
and it carries 256K of context. It answered 2 of 18 requests across three samples at two
times of day; spacing calls 20s apart changed nothing, so it is shared capacity being
exhausted, not a bucket a burst drained. Measure AVAILABILITY as well as capability
before adopting a slug — and measure it spaced, because a burst probe measures the
throttle you caused. `config.FALLBACKS` survives that experiment, empty: a 429 means
the endpoint has nothing left, so it must not spend five backoff attempts learning that
twice.

**A free endpoint is a different endpoint, and its capability list can be wrong in
BOTH directions.** Free Nemotron 3 Ultra lists no `response_format` and enforces a
strict schema anyway; OpenRouter also DROPS an unsupported parameter silently rather
than erroring, so a call that "succeeded" is no evidence the effort was applied. The
capability list is a hint — reading it as a refusal cost this pipeline its checker for
an afternoon. Probe every slug with an enum trap whose enum EXCLUDES the natural
answer: an unenforced schema and a lucky guess are otherwise the same output.

**A free endpoint reports its failures in the BODY, not the status.** One Nemotron
Ultra call in five returns HTTP 200, `finish_reason` "error" and a null message, having
billed output tokens — no exception to catch, and not `finish_reason == "length"`, so
it fell through to `json.loads(None)` and was reported as the model returning non-JSON.
Detect the empty body where the response is read, raise something retryable
(`EmptyResponse`), and never let a transport fault be logged as the model's fault.

**A 402 is a reservation, not a bill.** OpenRouter holds `max_tokens` against the
balance BEFORE running the call, so a paid `check` was refused over a 65,536-token
ceiling while its real answer is ~90 tokens. The fix is credit or a free endpoint,
never a smaller ceiling — `MAX_TOKENS` is sized for the reasoning, and undersizing it
truncates mid-JSON. Detect 402 explicitly and never retry it: it is not transient.

**Schema enforcement is per-model.** The enum test runs against all three. Never assume
a `response_format` behaviour observed on one model holds on another.

**`draft`'s model is a judgment call, not a measured one.** GPQA and coding benchmarks
do not predict whether a 25-second script sounds human. Settle it with `--draft-model`
and bench output, not an index.

**LLM cost is $0; narration is the whole bill.** Every purpose runs on a free
endpoint, so the constraint that used to be money is now the DAILY REQUEST CAP —
keep the check schema tight to save tokens only where it saves time. Price free models
at 0.0 EXPLICITLY: `cost_usd` returns $0 for an unpriced model too, so an omission and
a free endpoint are indistinguishable in costs.jsonl without the entry.

**Narration is ~97% of marginal cost** at ~one credit per character; everything else is
rounding. Cache on a hash of the exact input; never synthesize a script that failed
checking.

**Remotion `<Sequence>` resets `useCurrentFrame()` to zero.** Word timings are absolute
seconds from the audio start, so subtitles inside a sequence must subtract the
sequence's own start or every word lights up early by its offset.

**Scraping source images was a strategy for a source list we no longer have.** It was
designed for Hugging Face posts carrying diagrams and benchmark charts; Ars Technica and
The Verge carry ONE decorative hero image, and after de-duplication and headshot
filtering a story often has none. The fix was not an image API — it was to render the
numbers, ratios and quote already sitting in report.json. Every treatment must work with
zero images, because zero is the common case, not the fallback.

**A byline portrait is identified by its UPLOAD YEAR, not its filename or shape.** The
headshot that reached a rendered frame was `Dang.jpg` at 600x400 — no telltale name, not
square, past the 200px floor. What gave it away: `/uploads/2018/` on a story published in
2026. A CMS stores a staff photo once and reuses it for years; a story's own art is
uploaded with the story.

**Animate in FRAMES, not in fractions of the beat.** A funnel drop scheduled over 50-90%
of its beat never finished, because "278 got it." runs 2.5 seconds — the attrition, the
entire point of the treatment, was never on screen. The same fractions stretch a quote
reveal across ten seconds on a long beat. Start at a fixed frame, cap at a proportion.

**Beat kinds are indexed per BEAT; the renderer consumes them per LINE.** A beat may
hold two sentences and narrate splits on sentences, so lines outnumber beats — every
treatment after the multi-sentence beat shifted by one, putting the closer treatment on a
caveat and dropping the real closer to a number card. Match each line back to its beat.

**A chart must check that its two numbers share a unit.** Taking the two largest figures
in the sentence drew "$100,000" against "60 hours" as proportional bars — money against
time, a relationship the script never claimed. `draft.py` defines a funnel as two numbers
SHARING a unit where one counts a subset of the other; the renderer must apply the same
test or it invents the comparison.

**A ratio can be carried by a verb with no second number.** "The attack halved its key
strength" is a funnel whose numbers are absent; falling through to a number card rendered
the word "strength." at display size. Derive the implied pair, or fall back to a
proportional before/after — the bars carry the ratio, the labels carry the words.

**A persistent overlay must clear the badge at its WRAPPED height.** The caption sat on
top of the source badge whenever the headline wrapped to two lines; a fixed offset
computed from the one-line case is wrong for the story that actually needs the room.

**`height: auto` on a wide image does not fill a vertical frame.** A 16:9 photo covered
~56% of the 9:16 frame with black below it, and `objectFit: cover` cannot crop without
a constrained height. Set BOTH axes and move the framing to `objectPosition`.

**Size display type to the frame, not a constant.** A fixed 150px key phrase fit "278"
and ran "breakthroughs" off both edges; long subtitles then grew up into it.

**`REFERENCE_SCALES` is maintained by hand** in `config.py`, each value with a `source`
and `as_of`. An anchor computed from a model-supplied reference is a hallucination
wearing a division sign.

---

## Out of scope

Do not add these. Each was considered and rejected for this build.

- LangChain, LlamaIndex
- Vector databases — this is daily news, not retrieval
- Docker for local development; image or video generation APIs
- Any human-in-the-loop recording path; a script is just text
- A private JSON API for the phone app — the podcast RSS feed is the
  interface, so every other client works too and the app is never the only
  way to listen. BOTH apps in `ios/` hold to this. `HyperFeed` reads one URL,
  `/{niche}.xml`, and then only the `<enclosure>` the feed itself supplies;
  `HyperFeedDev` reads Prefect's own REST API. Building them cost the pipeline
  no endpoint of its own — but it did expose that the feed was never SERVED
  (only `run.py --feed`, to stdout) and that `serve.py` refused byte ranges,
  so the named interface was one no client could subscribe to or scrub.

Two entries here were REVERSED, and the reversals are the point:

- **Video, and one story per video.** The product is now a ~15-minute morning
  audio briefing covering several stories. `render.py` and the Remotion
  project are deleted; `MAX_SECONDS` and the beat machinery survive only for
  the per-STORY writer that `bench.py` still uses.
- **Prefect.** Rejected while this was one story run by hand; adopted when it
  became a scheduled daily job with per-story fan-out. It lives in `flows/`
  and NOTHING under `stages/` or `checks/` imports it — the tests run without
  a server, and that boundary is the whole reason adopting it was safe.

---

## Working agreements

- **This file is context, not enforcement.** The layer rules are enforced by
  `tests/test_architecture.py`, which AST-walks the source. If a boundary matters, it
  belongs in that test as well as here.
- **This file does not update itself.** Add a line when a pitfall is discovered — the
  concrete failure, not a general principle. Directory layouts and dependency lists go
  in README.md; they go stale here.
- **The budget is ~45 entries, not 200 lines.** The line cap was the proxy; the real
  constraint is how many distinct failures a reader can hold. Entries are already about
  six lines each, so squeezing prose buys nothing — when this file is over budget the
  question is which pitfall has been ENGINEERED AWAY (a gate now enforces it, a test now
  catches it) and can therefore be deleted, not which paragraph can be shortened. Delete
  those; never delete a live failure to hit a number.
- Every module gets a `__main__` block that exercises it standalone. Pin dependencies.
  A module inside a package runs with `-m` (`python -m storage.runs`), never as a bare
  path: running the file directly puts its own directory on `sys.path` rather than the
  project root, so every `import config` fails. The one exception is `flows/daily.py`,
  which bootstraps `sys.path` because it is an entry point people will reach for by
  filename.
- `run.py --selftest` runs the pipeline against committed fixtures with all model calls
  stubbed. Use it to verify changes without spending money.
- Prefer failing loudly to degrading quietly. No fresh story, a script that fails
  checking, or a run with no audio are all real outcomes and should look like errors.
- README.md is generated last from what the code actually does, not from what it is
  planned to do.