# The eval harness

The harness runs frozen story packets through the real pipeline stages
(extract, write, verify) and scores the result. It is how a change to a
model, a prompt, a threshold or a check is judged before it is trusted. M1
runs it on frozen packets only; there is no live pipeline yet.

Code: `hyperfeed/eval/harness.py`. Packets: `hyperfeed/eval/packets.py`
(stored in `$HYPERFEED_EVAL_DIR/packets/`, default `~/data/hyperfeed-eval/`).
Mutations: `hyperfeed/eval/mutations.py`. Tests: `tests/test_harness.py`.

## Before you run

The harness calls one server: oMLX on ms1, for every model step (extract,
write, repair, classify and read). It needs no other host and no tunnel. Runs
before 2026-12-22 also used FactCG and Granite Guardian on rack1. Sections
below that describe those runs mention both.

oMLX on ms1 is shared with another project. Keep runs small unless you need
the whole set.

## Run

All commands run on ms1 in `~/code/hyperfeed`.

```sh
~/.local/bin/uv run python -m hyperfeed.eval.harness run \
    [--samples N] [--packets id,id] [--tags t,t] [--mutations]
```

- `--packets`: comma-separated packet ids. List them with
  `uv run python -m hyperfeed.eval.packets list`.
- `--tags`: keep packets that carry ALL the given tags (for example
  `v1_failure`, `update`, `regular`, `sports`).
- `--samples N`: run each packet N times. The summary reports the median of
  each metric. Packet files for sample k > 1 are `<id>.s<k>.json`.
- `--mutations`: also measure how many planted errors the verifier catches
  (see below). This makes the most calls: one control verification plus one
  verification per mutation, per packet.

What happens per packet:

1. `extract` turns the source spans into facts, and `checks.facts` checks
   each fact against its cited spans.
2. `write` drafts a `full` variant from the facts that passed.
3. For a packet with `prior_facts` (tag `update`), `write` also drafts an
   `update` variant. It is offered only the facts that are new (rule below).
4. `verify` checks every variant: deterministic checks, then the reader (see
   [verifier.md](verifier.md)). Then one repair, a recheck, deletion, and the
   drop rule.
5. With `--mutations`, the surviving sentences of the verified full variant
   are mutated and re-verified.

The reader's answers are remembered for the run by (line before, line), so a
line it has judged is not paid for twice.

A stage that fails (a transport fault or a provider refusal) drops that story
as `error:<kind>`, and the run goes on. A `TypeError`, `AttributeError`,
`KeyError` or `NameError` means the code is wrong, so it stops the run.

### The update novelty rule

A fact is NOT new when some prior fact has:

- the same figures, in both directions (`checks.numbers.same_figure`), and
- shared content words covering at least 60% of the SMALLER fact's content
  words (`NOVELTY_MIN_SHARED`). The smaller side, because a new article
  restates an old note with more detail: measured against the new fact's own
  words, "$12,000 compared with Asana's roughly $6 million estimate for the
  previous staffing plan" scored 25% against the prior "AI solution cost
  $12,000 compared to $6 million for staffing" and was offered as news.

Content words are lowercase tokens of 3 or more characters that are not
stopwords and not bare digits, with a trailing plural "s" dropped, cut to a
5-character prefix so that "applied" and "applications", and "cost" and
"costs", match. Each packet file records the decision in
`novelty` (fact id to the matching prior fact id, or null when new).

Prior facts are not offered as recap facts. They carry no spans of this
source, so a recap sentence could not be verified.

### Mutations

`eval.mutations.mutate_all` plants at most one error per class (figure swap,
near-miss name, status flip, fabricated quote, sign-off padding, prompt echo,
and others) in a fact sentence. `other` is the next packet by id that is a
different story. Only verification runs on a mutated variant: the repair call
is refused, so the score measures detection, not repair.

- **Caught**: round one fails the mutated sentence, or adds a story-level
  blocking defect that the control did not have.
- **Control**: the same sentences, unmutated, verified the same way. A
  sentence that the control already fails is a false flag (reported as
  `control.false_flag_rate`).
- **Confounded**: the mutation landed on a sentence that the control already
  failed. Nothing can be learned from it, so it is left out of recall.
- **caught_by**: `model` when the blocking check came from a model
  (entailment, context/transition claim), otherwise
  `deterministic`. Compare it with each mutation's `expected_catcher`.

## Read the results

A run writes `$HYPERFEED_EVAL_DIR/runs/<UTC run id>/`:

| File | Contents |
| --- | --- |
| `manifest.json` | arguments, config snapshot and its hash; written first |
| `packets/<id>.json` | `packet_id`, `facts` (with every check result), `spans`, `variant` (full), `variants` (full and update), `novelty`, `mutation_control`, `mutations`, `timings` per stage in seconds, `calls`, `usage`, `error` |
| `calls.jsonl` | every model call record, tagged with packet and stage, prompts and bodies stripped (the full records also go to `var/calls.jsonl`) |
| `summary.json` | the metrics below, the config and its hash |

Print a summary with:

```sh
~/.local/bin/uv run python -m hyperfeed.eval.harness report RUN_ID   # or: latest
```

If a run stopped before it wrote `summary.json`, `report` recomputes the
metrics from the packet files it did write.

Metrics in `summary.json` under `metrics`:

- `facts`: extracted, ok, and `failing_by_check` (blocking and advisory checks).
- `variants`: attempted, drafted, published (kept), `dropped_by_kind`
  (`thin`, `undraftable`, `unverifiable`, `error:<kind>`), `drop_rate`, and
  the same per kind.
- `sentences`: spoken, deleted, `deleted_by_check` (from `delete_reason`),
  deleted headlines and bullets, and repairs attempted and accepted.
- `reader`: lines asked, accepted, refused and failed, names it cleared, and
  second readings after a deletion. Runs before 2026-12-22 have `granite` and
  `factcg_histogram` instead.
- `mutations`: recall `overall`, `by_expected` catcher, `by_class` (each with
  `caught_by`, `confounded` and `errors`), and the control false-flag rate.
- `usage`: LLM attempts, tokens and seconds, and the same per purpose.
- `timings`: seconds per stage, summed over packets.

The config hash covers the model and settings of each purpose, the thresholds in `config.py`, the stage
constants, and a hash of every prompt. Two runs with the same hash ran the
same configuration.

## Promote and diff

The golden summary (`$HYPERFEED_EVAL_DIR/golden.json`) is the baseline a
change must not make worse.

```sh
~/.local/bin/uv run python -m hyperfeed.eval.harness diff RUN_ID            # against golden
~/.local/bin/uv run python -m hyperfeed.eval.harness diff RUN_ID --against OTHER_RUN_ID
~/.local/bin/uv run python -m hyperfeed.eval.harness promote RUN_ID [--force]
```

The promotion rule:

- No safety metric is worse. The safety metrics are the mutation recalls:
  overall, per expected catcher, and per class. A recall that the golden run
  measured and the new run did not is a regression, so a run without
  `--mutations` cannot be promoted over one with it.
- The drop rate rises by at most 5 points (`DROP_RATE_SLACK`).

`diff` prints each regression, a note for each new metric, and every other
metric that changed. It exits 1 when there is a regression. `promote` runs the
same diff against the current golden and refuses (exit 1) when it finds a
regression, unless you pass `--force`. The old golden is appended to
`golden-history.jsonl` before it is replaced.

With few packets, a recall moves in large steps (one mutation out of three is
33 points). Compare runs with the same packets and samples, and use
`--samples` when a decision depends on a small difference.

## Label

Labels say whether the judge is right. Every run directory is a labelling
source:

```sh
~/.local/bin/uv run python -m services.labeller.server --build-from RUN_DIR --limit 200
```

It reads `packets/*.json` and queues claims from every variant (the
`variants` list). See [labelling.md](labelling.md) for the labeller and for
`calibrate`. Also queue the claims the verifier deleted
(`--add-deleted-from RUN_DIR`): a queue of survivors cannot show a false
deletion.

### What the first labels found (2026-12-17)

Claude labelled 240 claims from baseline 2 (200 kept, 40 deleted). Each claim
was labelled blind by two independent passes, and a third pass decided
disagreements. These labels stand in for the owner's labels. Findings:

- 35 of the 40 deletions removed a true sentence, and the deterministic
  checks made most of them. `name_unsourced` was wrong 16 of 16 times.
  The source wrote names with different typography: "GPT‑5.6" with a
  non-breaking hyphen, "Sam “Kold” Kolder", or "United Soccer League (USL)
  Championship". In some cases the splitter had cut a sentence after a
  quoted nickname. `status_conflict` and `status_vs_fact` were wrong 8 of 8
  times: they read cues from neighbouring sentences ("prosecutors will go
  on"), or they trusted the extractor's status when the source did not say
  it. Fixed in `checks/names.py`, `checks/sentences.py` and `text/spans.py`.
  A replay of the deterministic checks over both baselines cleared 27 + 14
  blocks and kept every mutation catch.
- About 2.9% of shipped claims are unsupported (weighted). They are subtle:
  a swapped role, a wrong attribution, an added detail. No FactCG threshold
  separates them well (best F1 about 0.3), so `FACTCG_SUPPORTED` stays 0.5.
- When FactCG failed a claim and Granite then supported it, Granite was
  right 39 times out of 45. The overrule stays.

### Baseline 3: the fixed checks on a fresh run (2026-12-17)

Run `20261217T130030Z`: all 55 packets, Granite cap 250, mutations on, with
the same config hash as baseline 2 (`20261217T054028Z`).

| | Baseline 2 | Baseline 3 |
|---|---|---|
| Sentences deleted | 42 | 23 |
| Headlines deleted | 14 | 7 |
| Bullets deleted | 14 | 3 |
| Deletions by `name_unsourced` or a status check | 19 | 0 |
| Mutation recall | 440/501 (87.8%) | 454/503 (90.3%) |
| Control sentences flagged | 0/629 | 2/644 |

`harness diff` reports two regressions. Neither came from the name fix:

- **entity_swap: 53/53 to 52/53.** The missed swap was "AI Window" to
  "Smart Window AI", and the pre-fix code also misses it on a replay. Both
  names are in the source, so no name check can refuse it.
- **status_flip: 12/25 to 11/23.** A replay of the deterministic checks on
  this run, with the old code and with the new code, showed that judging
  status on the cited spans lost three catches. One was not a real catch,
  because the old code also deleted the true original sentence. The other
  two were real: "Today, we release QAD Q4_0 GGUFs" carried no status cue,
  so "will be available later this year" had nothing to conflict with.
  `checks/status.py` now reads "we release", "we're launching" and similar
  first-person forms as available. It also reads a future time placed before
  the verb ("Next month, we release the beta") as a schedule. A replay of both
  baselines shows the two catches back and no new block on any control
  sentence.

Two independent labelling passes, plus a third pass for disagreements, judged
every claim this run deleted or flagged. These labels are in
`labels/baseline3-deletions.jsonl`, not in the label queue. Of 33 deletions,
30 removed a true claim:

| Check | Deleted | True |
|---|---|---|
| `context_claim` | 14 | 13 |
| `name_from_elsewhere` (some also `entailment`) | 7 | 6 |
| `entailment` alone, mostly headlines | 5 | 5 |
| `transition_claim` | 3 | 2 |
| `near_miss_name` | 2 | 2 |
| `antecedent_deleted` (after a false deletion) | 1 | 1 |
| `repeated_opening` with `name_from_elsewhere` | 1 | 1 |

- `context_claim` is a model check on framing sentences ("There is growing
  concern about covert recording tied to smart glasses"). It is now the
  largest source of false deletions.
- `name_from_elsewhere` refuses a name the cited spans do not carry, even when
  the name is the story's own subject (Harvey, Meta, Grok, URC, GGUF). It does
  the same when another span spells out an acronym ("Association of Flight
  Attendants" for "AFA").
- `near_miss_name` matched "California Supreme Court" against "California
  Anti-Death Penalty Coalition". The only shared token is a place name; the
  source says "state Supreme Court".
- Of the 2 control flags, one is a real error: the claim says the player's
  average "made him the fifth seed eliminated", but the source says the defeat
  did. The other one, a `context_claim` on a framing sentence, is false.

### Relaxing the name checks: what was safe (2026-12-17)

Baseline 3's false name deletions had five causes:
- an acronym the source defines in another span ("AFA" for "Association of Flight Attendants");
- an acronym's plural ("GGUFs");
- a title ("Gov. Gavin Newsom" against "Governor Newsom");
- a state left implicit ("the state Supreme Court" against "California Supreme Court");
- the article's own subject, named only in its title.

Each relaxation was replayed over three runs and attacked by three rounds of
adversarial review. Only one relaxation survived. A name counts as cited when
the cited span writes the acronym of a "Long Form (LF)" or "LF (Long Form)"
pair that the source defines, and both of these hold:
- the acronym stands alone as a name;
- no other capitalised phrase in the source shares its initials.

The check emits an advisory `name_written_otherwise` instead of a block. It
clears 4 true deletions across baselines 1–3 and loses no mutation catch.

Each other relaxation let through a wrong name that HEAD blocked:

| Relaxation | Wrong name it let through |
|---|---|
| Initials without a source definition | "AI" licensed "Apple Intelligence"; "GB" licensed "Google Brain" |
| A place word exempted in `near_miss` | China Mobile for China Telecom (this also switched off `figure_binding`) |
| Plurals | "NFL GMs" named GM; "iPhone 6s" named the iPhone 6 |
| Titles | "the governor praised Adams" made Mayor Adams a governor; a mayor and a governor who share a surname were merged |
| States | It had to trust the extractor's name, and it read "West Virginia" as naming Virginia |
| Title words from the article title | "Gemini Robotics ER 2" became "Gemini Robotics 2" with nothing catching it |

These sentences therefore stay deleted. The cheaper fix is upstream: the
writer should name things the way the cited sentence does. Also, a sentence
that names the article's subject (Harvey, Meta) is deleted by `entailment` too,
because the FactCG premise holds only the cited spans. Relaxing the name check
alone saves nothing there.

### The writer names things as its cited facts do (2026-12-18)

On baselines 1–3, 14 of the 18 name blocks on shipped sentences had one cause.
The writer took a name from a fact the sentence did not cite, as in "Harvey
notes that…" citing a fact that never says Harvey. The other 4 were names the
extractor resolved ("OpenAI" in OpenAI's own report, "California Supreme
Court").

The fix was in three places:
- **The writer and repair prompts.** Every name in a fact sentence must appear
  in a fact it cites. A name that only another fact gives means citing that
  fact too. An acronym is never spelled out, and a title or place is never
  added. The opening sentence cites a fact that names its subject.
- **The checker's message.** A blocking `name_from_elsewhere` now says which
  citable facts give the name ("f3 names it: cite it, or leave the name out").
  The repair sees facts, never spans, so "span [9]" gave it nothing to act on.
- **Two check bugs this run exposed.** First, figures: "+47.3pp" is now
  parsed, and a joined "255s" counts as seconds, but only beside a time word
  ("p90", "latency"). A plural model number such as "747s" or "Model 3s" is
  not seconds. Second, opening pronouns: an opening is deleted without a model
  call only when the pronoun is the subject after an adverbial phrase ("In
  March, it…", "Priced at $999, it…"). An opening whose text before the comma
  is a clause ("Harvey introduced Harvey Tenet, its first…") goes to the
  model.

Run `20261217T233033Z` covered the 12 packets that had name blocks, with 2
samples each and mutations off:

| Name-check deletions per story | |
|---|---|
| Baseline 1 | 0.75 |
| Baseline 2 | 0.42 |
| Baseline 3 | 0.58 |
| This run | 0.12 |

The 3 that remain are the extractor-resolved names. Total deletions were
flat, at 3.7% of sentences against 3.4–4.0%, because the two check bugs above
deleted 5 true sentences in this run. Both bugs are fixed since. A replay over
all four runs shows those 5 cleared, no new blocks, and no mutation catch
lost.

### Context claims are checked, not deleted (2026-12-18)

The verifier used to delete every context or transition sentence that the
model classified as a claim, without checking it against the source. That
happened to 58 sentences across four runs. Blind labels found 51 of them true,
most of them opening lines that set the scene ("American air travel has faced
a series of accidents and system failures").

Such a sentence cites no fact, so it is now checked against source sentences
retrieved for it: the 6 sentences that share the most content words with it,
plus the article's first 3, capped at 1,200 words. It must score at least
`CONTEXT_CLAIM_SUPPORTED` = 0.85 on FactCG. That is a higher bar than the 0.5
for a fact sentence, which is checked against the source sentences it cites.

The threshold was calibrated on 158 sentences: the 58 real deletions, labelled
blind, and 100 false context sentences written for this test and each
confirmed false by a second reader. The data is in
`labels/context-claims.jsonl`.

| Threshold | True kept (of 51) | Real false blocked (of 7) | Written false blocked (of 100) |
|---|---|---|---|
| 0.5 (+ Granite) | 51 | 2 | 77 |
| 0.85 | 37 | 6 | 96 |

At 0.5, five of the seven real false sentences passed, for example "The Prem
is exploring adding Welsh sides" when the Prem says it is "not a serious
option". Summary-level framing is where FactCG is weakest, so the bar is high.
Granite changed nothing at 0.85, so it is not spent on these sentences.

Two other parts of the change:
- **Drift.** When the model's standalone rewrite changed more than the
  subject, the spoken sentence is scored too and the lower score stands, as
  for fact sentences. A review found the first version scored only the
  rewrite.
- **Prompts.** The writer and repair prompts now say that a sentence saying
  what happened, the opening sentence included, is a fact sentence that cites
  its facts.

A status check over the retrieved sentences was measured and left out. It
caught nothing that the 0.85 bar missed, and it blocked one true sentence.

Run `20261218T021058Z` covered the 22 packets that had these deletions, with 1
sample and mutations off:

| | Sentences deleted | Context/transition claims deleted |
|---|---|---|
| Baselines 2–3 | 6.0–7.1% | 15–17 |
| This run | 1.7% | 0 |

The writer now files most framing as cited fact sentences. Five context claims
remained, and all five were kept; blind labels found all five true.

Not fixed: a headline is checked against the facts its bullets cite, but a
headline usually restates the opening fact, which no bullet may cite. Five of
the run's 7 headline deletions were `figure_outside_citation` for that
reason, for example the "£150 household fee" headline.

### Headlines are checked against the opening sentence too (2026-12-18)

A headline was checked as a fact sentence that cites its bullets' facts. It
usually restates the story's opening sentence instead, and the bullets often
don't cite that sentence's facts. Across five runs this rule blocked 60
distinct headlines. Blind labels found 53 of them true, in
`labels/headlines-blocked.jsonl`.

The verifier now also checks the headline as citing the facts of the opening
spoken fact sentence, running the deterministic checks, FactCG and Granite in
the same round. A headline passes if either citation passes in full. The
opening citation may only rescue a headline whose bullets' citation failed on
where its support sits (`entailment`, `figure_outside_citation`,
`name_from_elsewhere`). A content veto under the bullets' citation, such as a
status conflict or a near-miss name, stands. Granite is spent on the second
citation only when the first still fails.

Offline replay over 235 headlines, with planted errors (figure, unit, name,
entity, status, invented detail) applied to each headline:

| Citation rule | Headlines blocked | True blocked | False blocked (of 7) | Planted caught (of 513) |
|---|---|---|---|---|
| Bullets only (before) | 63 | 56 | 7 | 489 |
| Bullets + opening, as one premise | 26 | 22 | 4 | 480 |
| Every cited fact | 13 | 12 | 1 | 434 |
| Bullets **or** opening (chosen) | 40 | 33 | 7 | 487 |

Merging the facts into one premise let three of the seven false headlines
through. FactCG grows lenient as its premise grows, and planted status flips
were the first to slip. Checking each citation separately keeps each premise
narrow. The two planted errors the chosen rule loses both score 0.76 and 0.84
under the opening citation, which is above Granite's borderline band.

A review of the first version found two regressions, both fixed and tested:
- The opening citation cleared a deterministic `status_conflict` that the
  bullets' citation had caught. That let a false "has shipped" headline
  through, because the opening fact's premise lacked the "will ship" sentence.
- The second citation spent Granite budget even when the first had already
  passed the headline.

Run `20261218T052417Z` covered the 18 packets whose headlines were blocked in
at least two runs (1 sample, mutations off, started before the two review
fixes). Headline deletions fell from 5–11 per run on those packets to 1. Ten
headlines passed on the opening citation; blind labels found all ten true.
The one deletion ("Major financiers are working with Nvidia on a $500 billion
plan…") is true as well.

### Baseline 4: all of 2026-12-18's fixes on a fresh run (2026-12-18)

Run `20261218T101508Z`: all 55 packets, Granite cap 250, mutations on, at
commit `5fd7b67`. This includes the writer name rules, the joined `pp`/`s`
figures, the context-claim check and the headline opening citation. The
config hash changed from baseline 3 (`20261217T130030Z`), so `harness diff`
says CONFIG CHANGED.

| | Baseline 3 | Baseline 4 |
|---|---|---|
| Sentences spoken | 708 | 664 |
| Sentences deleted | 23 | 13 |
| Headlines deleted | 7 | 6 |
| Bullets deleted | 3 | 2 |
| Deletions that removed a true claim | 30 of 33 | 16 of 21 |
| Mutation recall | 454/503 (90.3%) | 451/504 (89.5%) |
| Control sentences flagged | 2/644 | 0/606 |

`harness diff` reports five recall regressions, all small. Two classes cause
them, and neither comes from the 2026-12-18 changes:

- **prompt_echo, 41/55 to 37/55.** Both runs miss the same templates. "Per
  the fact sheet, …" and "…, as stated in the article text provided." match
  no pattern in `checks/prose.META_PATTERNS`, so only FactCG and Granite can
  catch them. Granite calls most of them supported: 10 such misses in this
  run against 4 in baseline 3. That gap predates baseline 3.
- **invented_specific, 53/55 to 50/55.** All five misses are attribution
  tails ("the company said in a statement on Monday", "according to three
  people familiar with the matter"). FactCG failed four of them and Granite
  called all five supported. The mutations land on different sentences in
  each run, so a change of 3 in 55 is within sampling noise.

Story length: full stories have 619 drafted sentences against 667, and
12,692 kept words against 13,194 (−4%). Median story length fell from 12
sentences to 11. Fact coverage did not change: of the facts each story was
offered, 95% of non-quote facts and 94% of quotes are cited, against 96% and
98%. One packet is an outlier. `reg-business-bbcnews` wrote 6 sentences
against 12, leaving out every fact that names a person (Jenkins, Mills,
Streeter, Thiru, Reynolds), although all of them were offered and passed
their checks. One sample cannot show whether the name rule caused this.

Two independent labelling passes, plus a third pass for the three
disagreements, judged all 21 deletions. The labels are in
`labels/baseline4-deletions.jsonl`. Five deletions removed a false claim:

- Three sentences named "OpenAI" in OpenAI's own report, which says only
  "we". This is the extractor-resolved name problem, and here deletion is the
  correct result.
- "In 2025 the FAA won Palantir a no-bid contract" makes the FAA the winner.
  The source says Palantir won it.
- A headline drops the source's "seemingly" ("Meta ran ads for an AI porn
  tool that encouraged nudifying female US politicians").

The 16 deletions of true claims:

| Check | Deleted | True |
|---|---|---|
| `entailment` alone (FactCG and Granite both refused) | 6 sentences, 3 headlines | 5, 2 |
| `status_conflict` on a headline | 3 | 3 |
| `figure_binding` on a bullet | 2 | 2 |
| `name_unsourced` with `entailment` | 3 | 0 |
| `name_from_elsewhere` with `entailment` | 1 | 1 |
| `status_vs_fact` | 1 | 1 |
| `antecedent_deleted` (after a correct deletion) | 1 | 1 |
| `near_duplicate` (true, but a repeat) | 1 | 1 |

`context_claim` and `transition_claim` deleted nothing, against 17 in
baseline 3. Six of the 16 true deletions are deterministic vetoes, which must
be right every time:

- **`figure_binding` on model names.** "LFM2.5-230M, LFM2.5-350M, …" read as
  the figures 230M and 350M. Those figures were then bound to "QAD GGUFs"
  instead of "QAD Q4". A size or version in a model name is part of the name.
- **`status_conflict` on headlines.** It refused "GPT-5.6 model family now
  available in Kiro" ("the source only says announced") and "DSpark draft
  model checkpoints released" ("only says proposed"). The sources say "is now
  available" and "Today, we release".
- **`status_vs_fact`.** It read "The FAA released a revised staffing target"
  as `available` and set that against the fact's `announced`. Releasing a
  document is not shipping a product.

### The six deterministic false vetoes, fixed (2026-12-18)

Baseline 4 found six true claims that deterministic checks deleted. Each one
had a separate cause:

- **`figure_binding` on model names.** "LFM2.5-230M" read as the figure
  230M. A number after a hyphen inside a capitalised alphanumeric name is
  now kind `name_part`. It is never a claimed figure. The source can still
  use it to license a claim, so "the 2.6B model" stays licensed by
  "LFM2.5-2.6B". A year ("Q4-2025") and a lowercase size ("gemma-3-27b",
  "Qwen3-32b") stay what they were. The name checks cannot see a lowercase
  id, so the figure check is the only gate for it.
- **The month May read as the modal "may".** "In May it released a revised
  target" read as a plan. The month is now recognised by context over the
  whole clause, never by case: "May Be Available" and "This may be" stay
  modal. It is renamed, not removed, so "Next May" stays a future time.
- **"Draft models" read as a legislative draft.** Speculative-decoding nouns
  in lower case (draft models, tokens, checkpoints, decoders, LLMs) are not
  a `proposed` cue. A legal or document noun after them is: "draft model
  law", "draft Model Spec".
- **"Will continue working together" read as a future release.** A
  partnership that carries on no longer counts as future, unless the clause
  then names a release ("will continue working to ship it"). "Will remain
  unavailable until March", "will still ship" and "will continue to roll
  out" are still future.

The first version also judged a headline's status against the spans of both
its citations together. Review showed that this passes false headlines whose
opening fact is about another product or market ("Tern 2 is available" with
"Tern 3 has shipped"). After the fixes above, no baseline-4 headline needed
it, so it was removed.

The prompt-echo check also gained the writer's input vocabulary: "per the
fact sheet", "source spans", "article text provided" at the end of a clause,
"as stated in the article/facts/notes" at the end of a clause, "according to
the checked facts" and "the source article". A phrase the source itself uses
is exempt, and that now includes the thing a lead-in names ("per the fact
sheet" in a story about a White House fact sheet, written as "fact sheet",
"factsheet" or "fact‑sheet"). Every match is now judged, so an exempt first
match no longer hides a real echo later in the same sentence.

Two review rounds tried to break the fixes. The first found 11 real problems,
the second 8 smaller ones, and all of them are fixed with regression tests in
`tests/test_checks_{numbers,status,prose}.py`.

Replay of the deterministic checks over all eight stored runs (every real
sentence, bullet, fact and planted mutation):

| | Before | After |
|---|---|---|
| True items blocked that are now passed | — | 3 sentences/bullets, 1 fact |
| Labelled-false items still blocked | — | all (the QAD bullet labelled false keeps `name_from_elsewhere`) |
| Real sentences newly blocked | — | 0 |
| Planted errors caught deterministically | — | +63 `prompt_echo`, 0 lost in any class |
| Baseline-4 headlines with a status veto | 3 | 0 |
| Planted status flips on headlines vetoed | 2 of 34 | 2 of 34 |

**Prompt-echo recall is now fitted.** The 63 new catches are the three
mutation templates the check used to miss ("Per the fact sheet, …", "Based
on the source spans, …", "…, as stated in the article text provided."). The
patterns were written after seeing those templates, so prompt_echo recall no
longer measures how well the check generalises. Against 26 hand-written
paraphrases, the first version caught 5 (HEAD caught 2). Treat that class's
recall as an upper bound until it is measured on paraphrases kept apart from
the pattern author.

Still open, and older than these fixes:
- A year written "mid-2024" or "late-2024" is not read as a year, so a
  shifted year there has no year check.
- "Per the fact sheet" is exempt whenever the source mentions any fact sheet.

## Sign-off clauses (2026-12-20)

Baseline 4 missed 15 of 55 planted sign-offs. Every miss was a sign-off GLUED
ONTO a fact sentence ("..., so watch this space."), and `is_signoff` only asks
whether a whole sentence is nothing but a sign-off. `prose.signoff_clause` now
tries the last one to three clauses (after a comma, semicolon, colon or spaced
dash, outside quotes) against the same sign-off phrases, and `story_problems`
reports a hit as a `signoff` defect, so the repair round is told to end the
sentence where its fact ends. A one-word tail ("is called, simply, Goodbye") and
a Title Case tail (an album called See You Tomorrow) are names, not sign-offs.

Decision, taken without the owner (standing instruction of 2026-12-20): a
sign-off clause is blocking and repaired like a whole-sentence sign-off; it is
not trimmed in code, because the repair round already exists and a trim would
be a second way to change shipped text.

Replay over every stored run: 222 of 222 planted sign-offs flagged, 0 of 2,663
distinct real sentences and bullets flagged. The four mutation templates are
covered by name, so 100% is an upper bound; seven held-out phrasings in
`tests/test_checks_prose.py` are the honest evidence that it generalises.

## Hedges made certainties, and status flips that are not errors (2026-12-20)

Baseline 4 caught 10 of 20 planted status flips. Read one by one, the misses
were two different things.

1. Flips that do not contradict the source. The generator flipped any cue in
   the WRITER's sentence, including a "reportedly" the writer added over a fact
   the source states flatly ("Apple has removed Kromix, according to a
   spokesperson" -> "officially removed"). That sentence is still true, so a
   miss there measures nothing. `mutations.status_flip` now flips only a cue
   that the cited spans state. Over the five stored runs that had status flips,
   32 of 91 were writer-only cues.
2. Hedges made certainties, which FactCG scored as supported and Granite called
   grounded: "could raise" -> "will raise", "reportedly labeling" ->
   "officially labeled", "plans to review" -> "has already begun to review".
   `status.hedge_upgrade` finds them by aligning on the VERB: will VERB where the
   window says could/might/may VERB (a "would" inside reported speech is a
   backshifted "will" and does not count); officially VERB over reportedly
   VERB; a reportedly-VERB dropped with no attribution or modal left in the
   claim; "already" over "plans to VERB". `sentences._fact_defects` reports it
   as the blocking defect `hedge_upgrade`. A first version that tested any hedge
   in the span against any booster in the claim flagged 11 true sentences out
   of 2,640. The aligned version flags 0.

Replay on source-stated flips only: baseline 4 went from 8/14 to 14/14, and
all four runs together from 34/59 to 57/59. The check was written while
looking at these misses, so that figure is an upper bound. The evidence that
it generalises is the eight held-out cases in `tests/test_checks_status.py`;
the next fresh run is the real measure.

Owner call taken under the standing instruction of 2026-12-20 ("hedge-word
status"): a hedge in the source is part of the claim. A sentence that drops it
is unsupported, and the repair round restores it.

## Editorial review: is it interesting, and does it say why it matters? (2026-12-20)

Every gate above asks whether a sentence is TRUE. None asks whether the story
is worth hearing. On 2026-12-20 the owner asked for a judgment on three axes,
interesting, accurate and insightful, and said Claude should make it. So
every story baseline 4 shipped was read against its source article by a panel
of Claude editors. Each editor read about seven stories. The rubric is in
`hyperfeed/eval/editorial.md`, and scores run 1-5, where 5 is a good human
radio bulletin and 3 is competent but flat.

| Baseline 4, 55 stories | mean | distribution |
|---|---|---|
| interest | 2.45 | 1:3  2:27  3:22  4:3 |
| insight | 1.95 | 1:12  2:34  3:9 |
| accuracy (against the article, emphasis and omission included) | 3.29 | 2:10  3:21  4:22  5:2 |
| for the ear | 2.09 | 1:7  2:36  3:12 |

- The lead was right in 18 of 55 stories.
- Every one of the 55 articles says in its own words why the event matters.
  The story conveyed that in 17.
- Most common defects:
  - a list of facts with no thread (46);
  - insight the extractor never pulled (44);
  - hard to follow by ear (39);
  - a buried lead (35);
  - no "so what" (35);
  - padding (35).

The cause sits upstream of the writer. The extractor filled its twelve facts
in READING ORDER and had no notion of why a fact matters, so the "why it
matters" paragraph (usually near the end) rarely became a fact. The writer
then read what it got in the order it got it. Line-by-line accuracy is close
to solved; editorial accuracy is not. The editors' accuracy complaints were
mostly:
- a dropped hedge or limit;
- one analyst's forecast spoken as consensus;
- a company's claims about its own product spoken without "X says";
- the article's framing lost (an article arguing that flying is very safe,
  retold as a safety crisis).

What changed, in order:
- `2a04ed9`: hedges made certainties are a deterministic defect, at both the
  fact and the sentence level.
- `3560321`:
  - Facts carry a ROLE: event, point, cause, consequence, next, reaction,
    caveat, detail or background.
  - Facts carry an ATTRIBUTION.
  - Facts are listed by importance, and keep their hedges.
  - The writer has rules for the telling:
    - open on the event;
    - give the point within three sentences;
    - keep threads together;
    - link two facts only where a fact states the link;
    - keep attribution and hedges;
    - leave background out.
  - No length target and no worked example; both v1 lessons still hold.
- `37e4729`: the fact gate credits a quote to a speaker named where the quote
  opens or closes, or to the nearest named person before a "she said". Quotes
  carry the reactions, and 15 of 80 were being withheld.

The editors' synthesis also proposed things that were NOT done, and why:
- A separate selection call, and article-kind tiers: measure the prompt
  change first.
- An in-loop model judge of interest: a taste check belongs in the bench,
  not the gate.
- A free-form "why it matters" sentence written by the model: it would
  either be deleted or ship the model's own analysis.

### Trial 1 against baseline 4, blind (24 stories)

The run was 20261220T123903Z, at `3560321`, on 24 of the 55 packets (all 16
regular packets and 8 v1 packets), with no mutations. Editors saw Story A and
Story B in alternating order and were not told which was which.

| 24 stories | baseline 4 | trial 1 |
|---|---|---|
| preferred | 7 | **17** |
| interest | 2.62 | 3.00 |
| insight | 2.25 | 2.75 |
| accuracy against the article | 3.42 | 3.75 |
| for the ear | 2.79 | 2.75 |
| conveys the article's own why-it-matters | 38% | **75%** |
| accuracy complaints per story | 3.25 | 2.75 |

Structurally:
- Stories went from 11.0 to 9.8 spoken sentences and from 236 to 264 words.
  There are fewer sentences, but they are longer.
- 14 of the 24 articles yielded a `point` fact; 12 of the 14 stories used it,
  8 of them within the first three sentences.

Of the seven stories the editors preferred in baseline 4:
- One was a bug: an OpenAI post says "we", and "OpenAI says" failed the name
  check. Fixed by `0f331d0` (the byline).
- One lost its news because the fact gate withheld the deciding quote. Fixed
  by `37e4729`.
- The rest were the trial's remaining weaknesses:
  - an agency's own figures spoken as fact;
  - an opinion column read as news;
  - sentences too long to follow by ear;
  - the same projection said twice.

`8525bf0` addresses those in the prompts. Listenability did not move, and
that is the next target.

### Trial 3 against baseline 4, blind (the same 24 stories)

The run was 20261220T133703Z, at `8525bf0`, which includes the byline, the
speaker fix, orphaned openers, and the round-two prompts.

| 24 stories | baseline 4 | trial 3 |
|---|---|---|
| preferred | 4 | **20** |
| interest | 2.54 | 3.33 |
| insight | 2.08 | 2.96 |
| accuracy against the article | 3.25 | 3.79 |
| for the ear | 2.67 | 2.67 |
| lead right | 71% | 88% |
| conveys the article's why-it-matters | 25% | 67% |

Panel noise: baseline 4 scored 2.62 on interest in one review and 2.54 in the
other. Read differences under about 0.15 as noise.

Structurally:
- 276 words and 11.8 sentences per story.
- Mean sentence length 23.3 words, against 27.0 in trial 1 and 21.5 in
  baseline 4.
- 18 sentences over 35 words, against 44 in trial 1 and 11 in baseline 4.
- Quotes withheld by the fact gate fell from 14 to 4.
- No story is left without a headline.

Of the four stories still preferred in baseline 4, two lost a causal thread
the article had, one closed on an article-update note, and one was a narrow
call.

Still wrong, by the editors' account:
- Listening has not improved: long sentences, jargon left unexplained, and
  runs of three figures.
- A feature article's human angle loses to its policy facts (Medicaid).
- The same decision is still said twice in some stories.

## Baseline 5, and what its labels found (2026-12-20)

Run 20261220T142019Z at 8525bf0: 55 packets × 3 samples, mutations on,
Granite cap 750 (config 19be434c5e64e0b6).

| | Baseline 4 | Baseline 5 |
|---|---|---|
| Mutation recall, all classes | 451/504 (89.5%) | 485/496 (97.8%) |
| Deterministic classes | 91.7% | 405/407 (99.5%) |
| Model classes | 77.8% | 81/87 (90.0%) |
| prompt_echo / signoff | 67% / 73% | 55/55 / 55/55 |
| status_flip | 50% | 19/21 |
| invented_specific | – | 51/55 |
| near_miss_name | 15/16 | 12/13 |
| Control false flags | | 0/635 |
| Variants kept | | 60/60 |

701 sentences were spoken and 18 deleted; 4 headlines were deleted (6 in
baseline 4). `diff` flagged near_miss_name 0.9375 → 0.9231 as a regression.
It is one tagline that was missed in all three samples (fixed below), so baseline
5 was promoted with `--force`.

A Claude panel labelled two sets. They are in `labels/baseline5-deletions.jsonl` and
`labels/baseline5-granite-rescues.jsonl`.

- **Deletions.** Of 55 deletions, 19 were right and 36 removed a true sentence.
  The causes were entailment failures on paraphrase (16), repeated_opening on
  spec lists and attribution frames (6), and a decontext rewrite that invented
  the subject (three BBC "She" lines resolved to "Kiir" and "Kemi Badinos").
  Some name checks also fired on a name found only in the title.
- **Granite rescues.** Of 152 kept units that FactCG failed and Granite passed,
  111 were supported and 41 were not, so a rescue is right about 73% of the time.
  Most of the 41 credit the claim to the wrong party: "Hugging Face says" on
  Liquid AI's own posts, "Asana says" for OpenAI's narration, "The Guardian
  argues" for a signed column, and "according to reports" added from nowhere.
- **Misses.** An adversarial triage of the 11 misses found that some were not
  errors: the generator had planted lines the article does not contradict.
  The real misses were these:
  - appended tails ("the company said in a statement on Monday", "according
    to three people familiar with the matter") that FactCG failed and
    Granite passed;
  - previewed in place of released;
  - a near-miss name inside a hyphenated tagline;
  - an unresolved "That" in the Stanford line;
  - a remark credited to the wrong person (Varma's remark to Truong).

Seven fixes followed. Each was built in its own ms1 worktree and reviewed
by an agent that tried to break it. Each was then fixed again, and replayed over every stored run
(12 runs, about 8,000 real sentences and 3,500 mutations) before it was
merged (merge 09e1216).

### Credit claims to the publisher, author or speaker the article gives

- A post at huggingface.co/blog/<org>/ is published by that org.
  `python -m hyperfeed.eval.packets outlets [--write]` recomputes the outlet.
  It was run with `--write` on the frozen packets on 2026-12-20 and changed
  6 of them (to Liquid AI ×4, Dharma AI and Multiverse Computing). A backup
  of the old packets is in `packets.bak-20261220`.
- The extractor and writer prompts now say:
  - the article's "we" is its publisher;
  - a news outlet's own voice gets no credit;
  - a column is credited to its named author, with the outlet;
  - a customer gets only what the article gives it;
  - no speaker, source, report, statement or channel may be added.
  The writer's fact tag reads "credited to X", not "says X", because "says X" had
  turned "Asana believes" into "Asana says".
- A sentence that credits a checked fact to the publisher is no longer a
  blocking name from elsewhere ("Liquid AI says"), because only the byline
  (span 0) names the publisher. Narrow on purpose: the publisher only, and only
  in the crediting position.
- Hand count on 18 packets, one sample each, of shipped lines that credit
  someone: 41 right and 70 wrong before, 118 right and 3 wrong after.
  The extractor still follows the rules differently on each sample. Vendor
  figures in customer stories now ship uncredited rather than credited to
  the wrong party.

### Invented specifics and swapped speakers (checks/sentences.py)

All five checks are licensed by the whole article, and every pattern is narrow:

- `date_unsourced` (blocking) catches a weekday used as a date that the article
  never gives. The article licenses a day by naming it, by abbreviating it, or
  by giving a full date that falls on it. `verify_variant` now also passes the
  publication date (commit 09e1216).
- `anonymous_sourcing_unsourced` (blocking) catches sourcing through
  "people familiar with the matter" and the like. Any common wire form of
  that sourcing in the article licenses it.
- `statement_unsourced` (blocking) catches "in a statement" when the article
  reports no channel of speech at all.
- `speaker_swap` (blocking) catches a paraphrase credited to someone other
  than the person the cited facts credit.
- `subject_swap` is advisory only. A maker swapped for its product is true as
  often as false.

Replay results:

- 0 new blocks on 8,079 real sentences and bullets.
- Mutations newly caught:
  - 169 of 387 invented specifics, including 21 of the 25 that shipped;
  - 38 of 181 misattributed quotes, including Varma and Truong;
  - 16 entity swaps;
  - 7 fabricated quotes.
- Granite cannot overrule a blocking check.

### Decontext rewrites are checked before they are scored (stages/verify.py)

A rewrite is rejected when it adds a name that no earlier story line writes, when it
leaves a pronoun subject unresolved, or when it carries an earlier line
verbatim. A rejected rewrite gets one batched retry. If the retry also fails,
the line is scored behind the nearest earlier fact line and scored alone, and
the lower score stands.

Replay of 552 stored verifications, with the retry forced to fail:
- 4 sentences are newly kept: the three BBC lines and one Mac Studio line.
- 0 sentences are newly deleted.
- The Stanford "That is a decline" mutation is now caught.

A wrong antecedent that is a common noun rather than a name ("The researchers
say") can still pass.

### repeated_opening blocks only a stuck writer (checks/prose.py)

The check now blocks only two shapes:
- a turn said twice;
- a restarted sentence that adds nothing.

A shared subject, a shared attribution frame or parallel list items are
reported as an advisory `shared_opening`. Verify does not repair or delete
for an advisory.

Replay: the old rule blocked 16 sentences with the deleted ones restored, and
28 round-1 drafts. The new rule blocks 0 of each. A story that opens five lines
with "The Guardian argues that" now ships that way. That is a listening
problem, and the editorial review owns it.

### Near-miss names inside hyphenated taglines (checks/names.py)

A lowercase hyphen compound ("Next-gen") may now join a name that is already
open. A hyphenated title (Secretary-General, Vice-President, Ex-CEO) splits a
name. The planted change from "Next-gen AI Magic" to "Next-gen Magic" is now
caught: 7 newly caught mutations, none lost, and no real sentence changed.

### Status: previewed is not released, and exfiltration is not a rumour (checks/status.py)

Rule D blocks "X previewed Y" when a cited span says the same Y was released at
the same time.

It is narrow, because no real sentence has exercised it. It stays silent on:
- "teased";
- a cited span that mentions preview material, a pre-release stage or a
  limited release;
- an object that is only partly the same thing.

On a held-out probe of 45 true "previewed" sentences, rule D blocked none and
caught 6 of 6 flips. Rule C no longer reads data leaked to an attacker or a
third party as a rumour.

Stored status_flip catches went from 124 to 128 of 152. Copilot "could" →
"will" is no longer caught; it was caught only through the rumour misreading.

### The mutation generator no longer plants true lines (eval/mutations.py)

- pronoun_contradiction has conditional and attributive guards, and the
  "voted on" line now needs a voting body.
- The "could" → "will" flip aligns the whole verb.
- "launched" → "announced" applies only to products, judged by the phrase's
  head noun.
- entity_swap matches tokens and rejects non-entities, demonyms, qualifiers
  and halves of "X of Y" names.
- Each run now reports planted counts per class. `diff` counts a class that
  is newly silent as a regression.

Recall from earlier baselines is not directly comparable: on baseline 5's
inputs, pronoun plants fall from 102 to 88 and entity swaps from 161 to 152.

## Baseline 6: the seven fixes together (2026-12-21)

Run 20261221T021655Z at 09e1216: 55 packets × 3 samples, mutations on, Granite
cap 750 (config cb54d7842fb00575). This is the first run with corrected publishers
on the six Hugging Face-hosted packets. `diff` against baseline 5 reported
"PASS: promotable", and the run was promoted as golden.

| | Baseline 5 | Baseline 6 |
|---|---|---|
| Mutation recall | 485/496 | 483/485 |
| Deterministic classes | 405/407 | 416/416 |
| Model classes | 81/87 | 69/70 |
| Control false flags | 0/635 | 2/628 |
| Sentences spoken / deleted | 701 / 18 | 687 / 15 |
| Headlines deleted | 4 | 2 |
| Variants kept | 60/60 | 60/60 |
| Granite checks used | | 513 of 750 |

The mutation set changed with the generator fixes, so per-class recall is not
directly comparable with baseline 5. No class fell below the planting floor.
The three misses:
- an entity swap ("Oakland Roots argues" for the columnist's argument), which
  FactCG failed at 0.25 and Granite rescued;
- a pronoun line whose decontext rewrite changed the predicate;
- an invented "according to three people familiar with the matter", which
  sourcing elsewhere in the article licensed.

### Labels (Claude panel)

The labels are in `labels/baseline6-deletions.jsonl`,
`labels/baseline6-granite-rescues.jsonl` and `labels/baseline6-review.json`
(audit, blind pairs, triage, synthesis).

- **Deletions: 19 of 61 right (31%).** Of the 42 wrong deletions:
  - 24 were deterministic misfires. These include 12 first-person fires on
    "we", "us" and "I" inside quotes credited to Kimmel and Trump, a "3.18x"
    against a source's bare "3.18", and speaker_swap firing on a claim's
    subject.
  - 18 were FactCG or Granite failing on paraphrase.
  - Baseline 5's deletion count was lower, but that run had fewer
    first-person lines.
- **Granite rescues: 138 of 146 supported (94.5%)**, up from 73% in baseline 5.
  All 8 unsupported rescues credit the claim to the wrong party, or change its
  scope:
  - "Mark Rubinstein reckons … $1 trillion", where the estimate is
    Blackstone's;
  - "approached the Prem", where it was the RFU.
- **Attribution audit**, of every shipped line that credits someone (55
  stories × 3 samples):
  - Credits: 1,112 right and 54 wrong (95.4% right). 36 of the 54 trace to the
    extractor's attribution field, for example OpenAI's narration credited to
    Asana, or Ars Technica's own voice credited to Apple.
  - 102 lines state a party's own claim as plain fact. About 72 of them come
    from first-party posts, and about 54 appear only in a headline or bullet.
  - About 20 lines drop a hedge, and about 18 leave a reference orphaned (a
    surname that is never introduced).
- **Blind editorial A/B against baseline 5 (55 pairs)**: baseline 6 was
  preferred 29 to 26. Accuracy was 3.60 against 3.36, and stories scoring 2 or
  lower for accuracy fell from 10 to 3. The four Hugging Face-hosted posts went
  from 1 to 4. The other scores:

  | | Baseline 5 | Baseline 6 |
  |---|---|---|
  | Listenability | 2.51 | 2.58 |
  | Interest | 3.00 | 2.91 |
  | Insight | 2.56 | 2.47 |
  | Opening leads on the news | 41/55 | 45/55 |
  | Says why it matters | 31/55 | 28/55 |

  The differences in interest and insight are within noise. Insight is still the
  weakest score.

The fixes for these findings are on branches `fix6/*`, described in the next
section once merged.

## The baseline 6 fixes (2026-12-21)

Four branches, each built in its own ms1 worktree from 829fe9e. An agent tried
to break each one, and the author then fixed every finding. Each finding has a
regression test. All four were merged into main (6c3f2dd), where the full suite
passes: 1,660 passed, 14 deselected (1,432 before).

**fix6/vetoes: deterministic checks that deleted true lines** (checks/prose,
sentences, names, numbers, status)
- Quotes in straight single marks ('raping our country') now count as
  quotes, so a quoted speaker's "we", "us" or "I" is not the narrator's. The
  quote must be in the source word for word. If any straight-quoted passage in
  the line is not verbatim, the exemption is withdrawn for the whole line. This
  keeps a stored misquote of Trump blocked.
- Name checks:
  - an affiliation the source gives in an appositive with a current title
    ("Streeter, chief investment strategist, Wealth Club") licenses "X of Org".
    A former employer does not.
  - a sentence-initial participle ("Assuming Steinberg") is not part of a name.
  - name_from_elsewhere is advisory when the name is resolved nearby: a
    defined acronym, the publisher of its own post, the credited speaker's
    affiliation, or a quoted "we" or pronoun with no other name between.
- speaker_swap: "The company says DSpark adds" does not make DSpark the speaker.
  ", said P" is still bound to P.
- figure_unsourced: "up to 3.18 throughput improvement" licenses 3.18x; "a 2.5
  point improvement" does not.
- hedge_upgrade: a plain statement elsewhere licenses a dropped hedge only when it
  shares more of the claim than the hedged sentence does.
- anonymous_sourcing_unsourced: licensed by the cited spans and their window,
  not by the whole article. It is refused when the cited span credits a named
  outlet. This catches the FT tail that shipped in baseline 6.

Replay over 15 stored runs (11,467 real lines, 4,961 mutations): 0 new blocks on
real lines, 0 mutation catches lost, +20 invented_specific caught, and 28 true
lines no longer blocked, each one inspected. Baseline 6's wrong deletions still
blocked deterministically fell from 21 to 0.

**fix6/verify** (stages/verify.py, new checks/credit.py)
- `credit_swap` (advisory): when the sentence credits a party that the cited
  source sentences do not credit, Granite may not overrule a FactCG fail.
  Over all stored runs it stops 4 of baseline 6's 8 wrong rescues and 31 of
  baseline 5's 41. It fires on none of the 249 rescues labelled supported.
  It still fires on many true credits that pass FactCG, which is why it stays
  advisory.
- A decontext rewrite may change only its subject (`changed_predicate`). The
  kept words must stay in order, so "That beat Google's Pixel" cannot become
  "Google's Pixel beat the iPhone 17". About 13% of rewrites now cost a retry.
  In replay, no true sentence changed fate.
- Headlines: the repair schema has no maxLength. A new blocking `headline_cut`
  check catches a headline cut at the limit, from any path. It fired on all six
  stored cut headlines (three shipped) and on none of the other 795.
- A bullet that repeats the headline leaves the list, keeping its record. The
  last verified bullet is never removed.

**fix6/extract-write** (records, extract, checks/facts, write)
- Each fact carries a voice: quoted, speech, publisher narration or none.
  First-party claims are credited to the publisher. A fact must resolve on its
  own (`references`): no "the company", no "that claim" with its referent outside
  the fact.
- The writer must credit a fact's party in a headline or bullet as well as in
  speech, keep the source's hedges, give a person's full name and role at
  first mention, and build the story on the article's own reason it matters.
- Optional repairs (redraft, page, credit) keep the draft on a transport
  fault, instead of dropping the story.
- The review closed a speaker_swap hole ("Asana says" over OpenAI's narration)
  and stopped a roman-numeral I counting as a speaker.
- Trial 5 (the audit's 11 worst packets and 3 controls, 2 samples), hand-counted
  against the articles:
  - wrong credits fell from 24 to 6;
  - uncredited self-reported claims fell from 34 to 22;
  - dropped hedges fell from about 6 to 3;
  - orphaned references fell from 4 to 2.
- The costs:
  - spoken deletions rose from 12 to 18 of about 345;
  - vendor stories now credit nearly every line;
  - stakes did not measurably improve.
- Ten of the remaining uncredited lines were credited by the writer ("The Verge
  notes") and stripped by verify's repair.

**fix6/generator** (eval/mutations)
- Three new mutation classes:
  - `credit_swap`: the claim moves to another party the article shows
    speaking.
  - `hedge_drop`: a hedge the cited source puts on the claim is deleted.
  - `sourcing_moved`: an outlet or anonymous-sourcing frame from elsewhere in
    the article is added.
- The review found hedge_drop planting true lines: stacked hedges, "can
  achieve up to", and claims the article settles later. Guards now stop those
  cases. All 174 distinct hedge_drop plants were then read against their
  sources.
- Today's deterministic checks catch:
  - credit_swap: 38 of 39 on baseline 6;
  - hedge_drop: 9 of 80, through hedge_upgrade only;
  - sourcing_moved: 11 of 18.
- Both new hedge and sourcing classes are labelled deterministic, because
  a check against the cited spans can refute every one. So by_expected
  deterministic recall will drop when a baseline with these classes is first
  promoted. That drop is the coverage gap, not a regression.

## Baseline 7: the baseline 6 fixes together (2026-12-21)

Run 20261221T150028Z at 6c3f2dd: 55 packets × 3 samples, mutations on, Granite
cap 750 (config 644d194f47b25fb5). `diff` against baseline 6 reported "PASS:
promotable". The comparison left out the three classes baseline 6 did not
plant. The run was promoted as golden after the review below.

| | Baseline 6 | Baseline 7 |
|---|---|---|
| Mutation recall, all classes | 483/485 | 514/534 |
| Recall without the three new classes | 483/485 | all caught |
| credit_swap / sourcing_moved (new) | | 14/14, 6/6 |
| hedge_drop (new) | | 3/24 |
| Control false flags | 2/628 | 0/642 |
| Sentences spoken / deleted | 687 / 15 | 708 / 17 |
| Headlines / bullets deleted | 2 / 5 | 4 / 3 |
| Variants kept | 60/60 | 60/60 |
| Granite checks used | 513 of 750 | 629 of 750 |

These are medians over the three samples, so the per-class counts do not add up
exactly to the totals. `by_expected.deterministic` fell from 1.0 to 0.953. That
is the hedge_drop coverage gap, not a regression: no old class lost a catch.

### Labels (Claude panel)

The labels are in `labels/baseline7-deletions.jsonl`,
`labels/baseline7-granite-rescues.jsonl` and `labels/baseline7-review.json`
(audit, blind pairs, triage, synthesis).

- **Missed mutations: 65 reviewed.**
  - 59 are real errors. 58 of those drop a hedge or a bound:
    - "about", "roughly", "up to" or "as much as" before a figure: 42
    - "appears to", "seems" or "seemingly": 11
    - "nearly doubled" or "almost none": 4
    - "within evaluation variance": 1
  - The 59th real miss is a status flip.
  - 6 are not errors: the generator planted a hedge drop that the article
    supports elsewhere, or swapped in the fuller name of the same product.
  - FactCG cannot see hedges. A hedged original and its mutant score within
    0.01 of each other.
  - Root causes:
    - `numbers.licensed_by` never reads a source figure's approx flag.
    - `_is_approx` misreads "as much as".
    - `hedge_upgrade` has no rule for "appears to".
- **Deletions: 16 of 66 right (24%)**, down from 31%. Only 11 of the 66 deleted
  lines were unsupported. The other 5 right deletions removed a pronoun line
  whose antecedent had itself been wrongly deleted.
  - Deterministic misfires caused 28 wrong deletions:
    - near_miss_name: 15. Ten of these come from gluing "QAD Q4" onto
      LFM2.5 model names.
    - name_from_elsewhere: 7
    - first_person_plural on "us" inside a credited quote: 3
    - speaker_swap: 2
    - name_unsourced: 1
  - FactCG and Granite rejected 19 supported lines. Typical cases are a
    publisher's "we" turned into the publisher's name, and a quote turned into
    reported speech.
  - 11 deletions left a broken story. One example is a CalMatters story that
    now opens "That appeared to give Newsom a major setback".
  - The baseline 6 fixes removed every wrong deletion baseline 6 had. The
    writer's new full-name and credit habits then produced new name lines for
    the same checks to misjudge.
- **Granite rescues: 163 of 183 supported (89%)**, down from 94.5%. Of the 19
  unsupported rescues:
  - 9 credit the outlet's own reporting to a party the article quotes;
  - 4 harden a hedge ("was becoming a blocker" becomes "had become").
- **Attribution audit:**
  - Credits: 1,440 right and 70 wrong (95.4% right, the same rate as
    baseline 6).
  - The Oakland Roots column alone has 16 wrong credits: the columnist's
    argument is credited to "The Guardian says".
  - About 25 wrong credits give the outlet's reporting to someone it quotes.
    One example is "Donald Trump says Renee Good … was shot and killed".
  - Lines that should carry a credit: 46, down from 102.
  - Other factual errors: 61, among them four stories that speak relative dates
    ("tomorrow", "the week before last").
  - Overcredited: 56 findings in 29 stories. Examples are "all 10 spoken lines
    open with OpenAI says" and "10 of 12 lines end according to OpenAI".
- **Blind editorial A/B against baseline 6 (55 pairs):** baseline 7 was
  preferred 26 to 27, with 2 ties.

  | | Baseline 6 | Baseline 7 |
  |---|---|---|
  | Accuracy | 3.47 | 3.60 |
  | Insight | 2.49 | 2.56 |
  | Interest | 2.95 | 2.95 |
  | Listenability | 2.67 | 2.42 |
  | Opening leads on the news | 43/55 | 48/55 |
  | Says why it matters | 30/55 | 30/55 |

  The writer's credit rules bought accuracy and cost listening. Five baseline 7
  stories scored 1 for listenability, all of them vendor posts with a credit on
  every line. Baseline 6 had none. The regression stories went 6 to 10 against
  baseline 7, the v1 stories 20 to 17 for it.

### What follows from it

The fixes are on branches `fix7/*`:
- `hedges`: figure and epistemic hedge checks, plus the generator's value
  compare.
- `vetoes`: the 28 deterministic misfires.
- `premise`: publisher identity and the previous line given to FactCG and
  Granite, and a narrow model question for invented causal links.
- `sourcing`:
  - packet genre and byline;
  - one fact per clause;
  - columns credited to their author;
  - absolute dates;
  - a people list with descriptors taken from the article;
  - response and thesis facts;
  - an attribution_unbound check.
- `frame`, built on `sourcing`: a story names its source once when that source
  starts speaking, and again only when the speaker changes. A vendor's own post
  is framed once as the company's account. The frame is checked with every
  line.

The frame branch is a product decision. A listener hears whose account a story
is at the start and when it changes. Accuracy then no longer has to be bought
with a credit on every line.

## The baseline 7 fixes (2026-12-22)

Five branches from 6c3f2dd (`frame` is built on `sourcing`), each in its own
ms1 worktree. An agent tried to break each one, and the author then fixed or
answered every blocking finding.

The reviews taught one lesson four times: **a clean replay over stored lines
does not show that a check is right every time.** Stored lines only contain
phrasings the writer has already used. Reviewers' hand-built lines broke checks
that had replayed with zero false flags. Test a blocking check on both.

**fix7/hedges: dropped hedges and bounds** (checks/numbers, status, sentences;
eval/mutations)
- `figure_hedge_dropped` fires when a line states a figure flat, or with its
  bound turned around, although every statement of that figure in the article
  is hedged. `hedge_dropped` covers "appears to", "seemingly", "nearly doubled",
  "almost none" and "within evaluation variance".
- Rounding can no longer cross a strict bound: "4,500" does not license "more
  than 5,000".
- A dropped lower bound ("more than 15%" said as "15%") is advisory.
- The review found about 15 true phrasings that the first version blocked
  ("capped at 30%", "younger than 13"). They now count as hedges.
- Replay: catches of planted hedge drops went from 6 to 62 of 71, with none lost
  in any class. Of 14,789 kept lines, 18 are newly blocked. All 18 are real
  hedge drops that shipped.
- Kept on purpose: "Asana estimates the savings at $6 million" stays blocked
  when the source says "roughly $6 million".

**fix7/vetoes: deterministic checks that deleted true lines** (checks/names,
prose, sentences; stages/verify)
- 25 of baseline 7's 28 wrong vetoes now pass. The other three stay blocked:
  the article never writes "California Supreme Court" or "English Rugby Football
  Union", and the checks do not infer a place into a name.
- The stored mutations did not exercise the new exemptions. The reviewer made
  92,115 name swaps from kept lines, and the first version let through 821 that
  main blocked. Each exemption now needs evidence in the article. On the 92,091
  eligible swaps the branch catches exactly what main catches (70,602).
- A line whose antecedent was deleted is kept when it still resolves, or its
  checked rewrite is spoken instead.

**fix7/premise: context for the models** (stages/verify)
- A line that fails only on entailment, and speaks for the publisher, gets a
  second look with the byline in its premise. FactCG and Granite must both pass
  it. This recovers 5 of the 19 lines the models wrongly rejected in
  baseline 7, and no line labelled unsupported passes.
- The review got "we plan to" shipped as done through the second look. A plan,
  hope or forecast word in the source now rules it out.
- A cause the article never states ("so", "leaving", "because") goes to one
  model question. On stored lines it flagged 26, of which 21 are invented links
  and 4 are true. The answer varies with what else is in the batch, so watch
  `causal_link` deletions.
- It does not stop wrong Granite rescues.

**fix7/sourcing: who says what** (stages/extract, checks/credit, facts, genre)
- Genre and byline are read from the packet at load. The 55 packets are 32
  news, 13 vendor posts, 5 customer stories, 3 opinion, 1 interview and 1 press
  release.
- One clause is one fact. A column is credited to its author, or to "the
  CalMatters opinion column" when unsigned. Relative times become dates. A
  person's descriptor must sit next to their name in the article.
- `attribution_unbound` blocks only on proof: the credited party is nowhere near
  the claim, or its own speech frame governs a different clause. Otherwise it is
  advisory and stops a Granite rescue. That veto fires on 26 of 481 labelled
  rescues, all of them unsupported.
- Trial (10 packets × 2 samples, counted by hand): wrong credits fell from 26
  to 0.
- Known cost: two wrong credits of baseline 7 that FactCG passes would still
  ship, with a recorded flag.

**fix7/frame: the source, said once** (checks/spoken, text/genre, stages/write,
verify)
- A story that is one party's own account opens with one fixed sentence written
  by code: "This is OpenAI's own account, from a post it published.", "This is
  from a press release issued by Field Museum.", or "This is an opinion column
  published by CalMatters." No model words it. Anything else takes no sentence,
  and nor does a site that only hosts other people's posts (Hugging Face,
  Medium, arXiv). 20 of the 55 packets take one.
- The writer is asked not to credit the framed party again, except for an
  allegation and for its first claim after someone else has spoken.
- A relative time ("next week") is recorded. It never causes a rewrite or a
  deletion.
- A response to an allegation is added once when the facts have one.
- `name_dropped` (a line that lost a name: "at a facility in.") asks for a
  repair and stops a Granite rescue. It does not delete on its own.

**No code edits a finished line.** The first version removed "OpenAI says" from
lines in code, and rewrote relative times. It took five review rounds to accept
that this cannot be made safe. Each round fixed the shapes the last one found,
and the next found more: "Northwind said Contoso was to blame and cut off
access" became "Contoso was to blame and cut off access"; "offers free entry
this weekend" became "offers free entry". FactCG and Granite passed most of
them. Replays over stored lines were clean almost every time. The code was
deleted (about 950 lines of it), so a repeated credit is now spoken. **When a
rule over English needs a third patch, delete the rule.**

Known limits: news filed under /opinion/ would be introduced as a column; a
relative time can still be spoken; a vendor post can still be labelled
`customer_story` in the data, although the sentence no longer says so. This
version had no trial with the real models before merging. Baseline 8 ran without
it, so baseline 9 measures it alone.

## Baseline 8: the baseline 7 fixes, without the frame (2026-12-22)

Run 20261222T090022Z: 55 packets × 3 samples, mutations on, Granite cap 750
(config 57f4c23e44bd9975). Not promoted: the judge changed before it was
reviewed in full, so baseline 7 stays golden.

| | baseline 7 | baseline 8 |
| --- | --- | --- |
| planted errors caught | 514 of 534 | 527 of 532 |
| dropped hedges caught | 3 of 24 | 22 of 26 |
| untouched sentences flagged | | 0 of 658 |
| spoken sentences, deleted (medians) | | 717, 12 |

The four hedge misses are small ("up to four", "nearly covers").

Labels: `labels/baseline8-deletions.jsonl`. Of 57 deletions over the three
samples, 11 removed an unsupported line, 3 followed another deletion, and **43
removed a true line**. Two causes:
- Both judges saw only the cited sentences and their neighbours, so a short name
  ("ER 2") or "these tools" had nothing to refer to.
- `name_from_elsewhere` was wrong in all 16 lines it deleted ("Governor Newsom"
  for the article's "Gov. Gavin Newsom").

## One reader of the whole article is the only model judge (2026-12-22)

**Decision.** FactCG and Granite no longer judge anything. The writer's model
(Qwen4-35B-A3B on ms1), with reasoning on, gets the whole article, the line
before and one line. It lists what the line asserts and points at the sentence
behind each thing. [verifier.md](verifier.md) has the rules and the final
measurement. The deterministic checks stay.

**Why.** Each step was measured on labelled lines before it was decided:
- Giving FactCG and Granite more of the article made them worse at both jobs.
  They are built for a short premise.
- The reader accepted all 88 true lines the two had wrongly deleted for
  entailment, and refused 29 of 48 real errors Granite had approved.
- Keeping FactCG in front of it bought nothing. Of 695 lines baseline 8 shipped,
  the reader refused 11. Nine were real errors, and FactCG had scored most of
  them at 0.8 or more.
- On linking lines it accepted 47 of 50 true ones (FactCG 36) and refused 105 of
  107 false ones (FactCG 102).
- It takes about 3 seconds a line, three at a time. The old pair took about 24.

**The prompt.** The first version accepted a party's claim or an allegation said
as plain fact. One paragraph ("Whose word it is") and the publication date were
added. On the same lines, real errors accepted fell from 33 to 29 of 82. True
lines did not suffer: 685 of 695 shipped lines accepted against 684, and 88 of 88
known true lines both times. A stricter wording was tried and rejected because
it refused good lines.

**What went.** About 3,300 net lines: both clients, premises, retrieval, the
thresholds, the causal-link question, and the rewriting of a line to stand alone.

**What it costs.**
- The model that writes also judges. The two judges came from other families, so
  a mistake Qwen makes twice now has only the deterministic checks behind it.
- `entity_swap` and `pronoun_contradiction` rest mostly or wholly on the reader.
  Watch both in every baseline.
- About a third of the subtle real errors in the labels still pass: one analyst
  told as several, "apparently" dropped.
- It fills in a missing name from the article. "He told ministers ..." with
  nobody named before it was accepted, so a pronoun line now goes with the
  deleted line that named it, in code.
- A line filed as judgment ships unread (7 lines in three runs). A true line that
  cites the wrong facts is not noticed.

To reverse it, revert the merge. The rack1 service is still running, and it stays
until baseline 9 confirms this.

**Labels corrected.** The reader found 11 labels that said supported and were
wrong: "Newsom, whom Guerrero had appointed" (backwards), "had become a blocker"
for "was becoming", and three lines crediting Asana with OpenAI's words. The rows
keep `label_was`. The old files are in `labels/before-20261222/`. Rescue figures
in the sections above were counted before this.

## Baseline 9: the first run with one judge (2026-12-23)

Run 20261223T000015Z at f39fb45: 55 packets × 3 samples, mutations on, 0 failed
calls. It is also the first run with the frame. **Not promoted: baseline 7 stays
golden.** The single judge is confirmed.

| | baseline 7 | baseline 9 |
| --- | --- | --- |
| planted errors caught | 514 of 534 | 532 of 534 |
| dropped hedges caught | 3 of 24 | 24 of 25 |
| swapped names caught | 52 of 52 | 48 of 51 |
| untouched sentences flagged | | 0 of 675 |
| spoken sentences, deleted (medians) | 708, 17 | 730, 4 |

**Blind accuracy audit.** Readers checked every shipped line (headline, bullets,
speech) of six shuffled versions of each story, three from each build, without
knowing the build. A second reader tried to refute every report (30 of 167 were
dropped, 10 added).

| wrong lines | baseline 7 | baseline 9 |
| --- | --- | --- |
| all | 171 of 2,555 (6.7%) | 129 of 2,680 (4.8%) |
| serious | 25 | 24 |
| distinct errors: wrong credit, missing credit | 22, 16 | 7, 7 |
| distinct errors: reference to the wrong thing | 18 | 22 |
| versions that credit one party until it hurts | 59 | 22 |

So the judge change did not let more real errors out. The credit gains belong to
`sourcing` and the frame.

**Blind editorial pairs** (110, samples 1 and 2): baseline 7 preferred 59,
baseline 9 50, tie 1. That is within chance. Means, 7 then 9: interest 2.64,
2.51; insight 2.37, 2.48; accuracy 3.95, 3.80; listenability 2.37, 2.27. The
opening was judged to work in 89 and 69 of 110.

**The frame is in the wrong place.** 31 of the 40 framed stories fail as
openings ("opens on a disclaimer, not the news"), against 10 of the 70 others.
It does its job on repeated credits, so it moves after the first line and is
not dropped.

**The reader repairs a line before it judges it.** This is the main cause of what
still passes. It resolves "the incident", "the tool" or "that figure" from the
article and approves its own version. It also leaves a swapped word out of its
assertions ("the Sen budget"), or explains it away ("a Slavic language
(Russian)"). Of the 70 distinct baseline 9 errors confirmed on tracing, the
writer made 37, the extractor 18, the order of the lines 11 and a repair 4.

**Deletions.** 19 over the three samples, headlines and bullets included; 5 were
right. Of the 14 wrong ones, 11 are the reader: 5 too literal about a credit
("the company says"), 3 the same sentence misread in one story, 1 a scope, 1 a
pronoun in a quote, and 1 where it turned the sentence round before judging it.
The other 3 are rules: `name_unsourced` ("ICAEW Suren Thiru"), `speaker_swap`
("Top", from a book title) and `status_conflict` ("due to" read as a future).
Baseline 8 removed 43 true lines.

**Misses.** 13 over the three samples. 6 are not errors in their place ("It is
already on sale today" about glasses that are on sale), so the generators need
the same care as the checks.

Labels: `labels/baseline9-deletions.jsonl`, `labels/baseline9-errors.jsonl` (one
row per wrong line, both builds, with the stage that made it) and
`labels/baseline9-review.json`.

**Next.** Move the frame. Make the reader judge the line as a listener hears it.
Read the lines filed as judgment too (one invented a statement by OpenAI). Then
baseline 10.

## The baseline 9 fixes: the frame, the extractor, the writer (2026-12-23)

Branch fix9/writer. Not a baseline: one sample each, read by the author of the
change. Two reviewers read the first version. They blocked it because of its
extractor, which was then rebuilt.

**What changed.**

- The frame is spoken right after the first surviving fact line ("That is
  OpenAI's own account, from a post it published."). It is never first, never
  spoken twice and never the last line of a story that airs. The writer is
  asked to credit the party in the first line or make it the subject. When the line after the frame
  would open on a pronoun, the frame waits one line. A copy of the frame that the
  writer wrote out is taken away, and anything else in that line stays.
- A fact rests on ONE sentence of the article, plus the sentences that its
  meanings point at. Before the text, the extractor fills in what each word means
  that points outside the sentence, and the limits on the claim. Both are kept in
  the fact's checks (`read`), so a wrong meaning can be traced.
- A quotation that the article breaks to name its speaker ("... finance laws,"
  said X. "At no point ...") is verbatim when each whole sentence is, in sentences
  that follow one another. Over 187 stored quotations this passes 9 more, and all 9
  are the speaker's own words. A senator's denial was blocked by this in all three
  baseline 9 samples.
- A blocked quotation, or a figure from a sentence the fact does not cite, goes
  back to the extractor once. A fact listed twice word for word is offered once.
- The writer prompt says that the listener has heard only the lines before this
  one. That replaced the ban on two sentences that open alike, the advice on
  short names, "every later sentence explains the first" and "only point facts
  say why the story matters".

**Why the first version was wrong.** It let a fact cite three sentences of its own,
chosen before the text. The text then said all three. In the reviewer's 18 packets
42 of 202 facts held two or more statements (5 of 205 in baseline 9). Stories filled
up on early detail. The ProPublica story aired an allegation and lost both denials
in three extractions of three. On the ten packets tried first, one sentence a fact
brought facts with several statements to 4 of 116. A denial was usable in every new
extraction of the ProPublica story, and it was spoken in all three stories verified.

**Measured** on 48 packets: the author's 36 and the reviewer's 18, which overlap.
Before the figure redraft was added.

| 48 packets | baseline 9 | new |
| --- | --- | --- |
| facts; words per fact | 562; 27.5 | 557; 24.4 |
| facts over 45 words | 46 | 21 |
| facts with several statements | 11 | 5 |
| facts blocked by the checks | 32 | 30 |
| usable facts left unused | 52 of 530 | 53 of 527 |
| stories at the 14-line limit | 13 | 7 |
| later lines that credit the framed party again (18 stories) | 47 of 199 | 51 of 178 |
| tokens the extractor wrote | 93,315 | 105,095 |

The baseline column is after verification and the new one is drafts, so the counts of
lines are a guide. Repeated credits did not get better: one draft (asana-update)
credits OpenAI in nearly every line, and baseline 9 has a sample like that too.

Verification was run on 16 of the 48 and then stopped: 176 lines, 1 deleted, 7
repaired. In the 10 framed ones the frame is spoken once, after the first line.

The figure redraft was tried on four of the packets that had such facts: blocked facts
went from 9 of 48 to 2 of 45. It is in neither the table nor
the 16.

**Tried and dropped.**

- Asking for facts that stand alone in words only: the faults hardly moved.
- Two or three sentences of its own for each fact: see above. With no limit it
  was worse, at 36 to 41 words a fact.
- A Source line that told the writer not to write the frame: 39 credits in 151
  later lines. The copy is taken away in code instead.

**Still wrong.**

- The extractor can still fill in the wrong meaning. "Our model" became Harvey
  Tenet, where the article means a Qwen model, in every extraction of the first
  version and in 2 of 5 of this one. The others say "Harvey's model", which a
  listener can still hear as Tenet. In two verified runs of two the reader also passed
  other models' results (3.6 and 12.1 points, 90% lower cost) as Tenet's, because
  the fact said only "the post-trained model".
- "The country launched a separate probe" still follows a line about the US, and
  one draft opens a line on "Most recently, it was the scrapping of a small space
  station", which points at nothing.
- The deleted line was the opening of a ProPublica story, over the word "Hawaii",
  which its fact does not carry. The story then opens on "Kao asserted that the
  support was a quarter million dollars", and nobody has said who Kao is.
- A repair can drop credits it was not asked to touch. One repair of a headline and a
  bullet took an opinion column's credit out of five lines, the first one included.
  The same call replayed 14 times never did it again, so no prompt change could be
  shown to help and none was made.
- The label often follows a line that has just named the same party ("OpenAI says
  ... That is OpenAI's own account"), in customer stories and in the unsigned
  column. It is clumsy and not wrong.
- `near_miss` blocks true facts ("East Asia" next to "East Asian"), and the figure
  check does not read "37-year-old" as 37 years.

## The listener and the reader (branch fix9/reader, 2026-12-23)

Baseline 9's reader mended a line from the article before it judged it. Two
questions are now asked apart, each by a call that cannot see the other's side.
`docs/verifier.md` has the design.

- **Is it true?** The reader gets the article, the line before and the line, and
  judges every assertion. One the article does not carry blocks the line.
- **Can it be followed?** A listener hears only the story and says what "the
  incident" or "that figure" means there; a call with the article says whether
  that is what is meant. A reference that is lost asks for the one repair. It
  never deletes a line.
- Every spoken line is read. The first call that sorted claims from judgments is
  gone.

**Why apart.** The first version of this branch gave the reader the references
too. Review showed that it then filed a false detail as an unclear reference
("the American science agency" for the Portuguese one) and passed the line: 7 of
24 such lines, all 24 of which main refuses.

All numbers are the final prompts on stored lines, each read once. Only the
model answers; the other checks are left out unless named.

| The reader | n | Refused |
| --- | --- | --- |
| lines with a false detail in a reference (review) | 24 | 24 |
| other false lines (review, two sets) | 33, 9 | 30, 9 (main: 29 of the 33) |
| true lines (review) | 49 | 1 |
| planted errors baseline 9 caught | 134 | 126 |
| planted errors baseline 9 missed | 13 | 1 |
| false linking lines written for the test | 20 | 19 |
| shipped lines no error row names | 328 | 3 |
| stored context and transition lines | 12 | 1 |
| lines baseline 9 deleted wrongly | 14 | 2 |
| lines baseline 9 deleted rightly | 5 | 3 |
| lines behind the rows of `baseline9-errors.jsonl` for this run | 129 | 6 |

The last row can only show gains: baseline 9 shipped all 129.

| The listener and the follow calls | n | Flagged |
| --- | --- | --- |
| shipped references to the wrong thing | 46 | 23 |
| shipped lines with another error | 35 | 4 |
| shipped lines no error row names, in the same stories | 1,184 | 105 |
| lines written with a lost reference (review) | 20 | 16 |
| lines written without one (review) | 58 | 10 |

**The flags on good lines.** On the 169 of those lines the first version had also
read, 19 are flagged now and 12 were then. Some are fair ("the crystal
analysis", never introduced); others are the listener being slow. A flag costs a
repair, never a line, and the repair must now leave the story better.

**The 8 caught before and not refused now.** 4 are status flips that
`status_conflict` still stops. 3 are not false ("Nvidia Jensen Huang"). 1 is a
real loss: "According to NVIDIA" for a statement by OpenAI.

**The rules.**

- `speaker_swap` becomes an alarm the reader answers, like `name_from_elsewhere`.
  The reader refused 32 of the 33 planted errors that only these two had caught;
  the other is the NVIDIA line above.
- `name_unsourced` keeps its veto, except for a name whose every word is in the
  article ("ICAEW Suren Thiru", "Israeli", "OpenAI" for "Open AI"): that is an
  alarm. 200 of the 203 stored plants with this defect are vetoed as before; the
  other 3 are "Nvidia Jensen Huang".
- `status_conflict` keeps its veto, because the reader misses status flips.
- "Due to" accuses a line only before a verb the rule knows ("due to ship"), and
  clears one whatever follows. So "due to hit shops" about a product already on
  sale is left to the reader, and so is a plan told as done ("due to roll out in
  June" in the article, "available now" in the line).

**The generators.** Four kinds of true line are no longer planted: a shorter name
for the same files, a plan about a product already on sale, a victory that ended
in a defeat, and a person who only loses a title.

**The repair.** In the first version a repair could make a story worse: it
reworded lines nobody had complained about and dropped credits, and those shipped.
Now a line without a problem stays as written, a line that passed and is blocked
after the repair comes back, and a repair that only a reference asked for is kept
only when fewer things are left to mend and no line is gone.

**Whole stories.** 13 stored stories, as if just written, the final code against
the first version of this branch:

| | First version | Now |
| --- | --- | --- |
| reading, median (range), two calls at once | 191 s (77 to 341) | 105 s (46 to 155) |
| tokens written per story | 18,700 | 13,000 |
| repaired | 8 | 7, of which 5 kept |
| lines deleted | 0 | 0 |
| lines that ship with a flag | 4 | 7 |

Baseline 9 took a median of 38 seconds for these 13 with three calls at once, and
wrote 7,300 tokens a story over all its stories. The model server was shared, so
seconds are rough. More flags ship because two repairs that did not help were
refused. In four short stories with false lines written in, every false line was
repaired, or deleted when the repair reply was made unusable.

**Tried and dropped.**

- The article and the story in one call: 2 of 11 wrong references flagged,
  because a model that has the article fills the words in.
- The follow call without reasoning: the same 23 of 46, but 92 of 556 good lines
  flagged. With reasoning over every reference: 23 of 46 and 57 of 547 good
  spoken lines, but one call of up to 5,000 tokens that held up the story. So it
  runs without reasoning first and asks again, with it, only about what is lost.
- Reader prompts that say less about what a line calls people and things: more
  true lines refused, or no gain.
- Reasoning for the listener: four to five times the tokens, no better.
- More questions about scope and hedges in the reader's prompt: none of 14 hard
  errors gained.

**What it does not do.** Half of the wrong references pass, and so do nearly all
dropped hedges and wrong credits. The reader is still too literal about some
credits: a union's court argument told in the article's own voice may not be
credited to the union.

## Merging the two branches (2026-12-23)

Both were merged after a second review found no blocking fault. Changed at the
merge:

- The listener hears the frame where it is spoken: behind the first line, or the
  second (`verify.frame_place`, used by both).
- A quotation of several sentences: each after the first must begin its span, so
  the end of "I would not say the threat is over" is not a sentence of its own.
- Of a fact listed twice, the copy that passed the checks is kept.
- A repair that only a reference asked for may drop no bullet and no spoken line,
  counted apart: an added bullet had hidden a dropped opening.
- The follow call names the thing itself, in words that can be said aloud, and
  leaves alone what the article leaves open. The old wording had put "the Copilot
  exploits described in this story" into Microsoft's mouth. On the 38 stories
  behind the 46 shipped wrong references it flags 19 of them (22 before; one of
  the 3 lost was no error) and 47 of 556 good lines (56 before). On 225 references
  of 20 stories the new wording mentions the article in none, the old in 2.

## Baseline 10: the frame moved, the listener added (2026-12-23)

Run 20261223T184530Z at 091467f: 55 packets × 3 samples, mutations on, 0 failed
calls. **Not promoted: baseline 7 stays golden.** The gate refuses it (one
regression against 7, four against 9) and the blind review agrees.

| | baseline 9 | baseline 10 |
| --- | --- | --- |
| planted errors caught (medians) | 532 of 534 | 517 of 523 |
| swapped names caught | 48 of 51 | 48 of 53 |
| dropped hedges caught | 24 of 25 | 26 of 27 |
| untouched sentences flagged | 0 of 675 | 0 of 632 |
| lines wrongly deleted, three samples | 14 of 19 | 6 of 9 |
| reading time a story | 41.5 s | 76.3 s |

**Blind accuracy audit**, same method as baseline 9, both builds mixed. This
round's readers were stricter: they put baseline 9 at 5.7% where the last round
put it at 4.8%. So only the two columns below compare with each other.

| | baseline 9 | baseline 10 |
| --- | --- | --- |
| lines with an error | 154 of 2,680 (5.7%) | 159 of 2,534 (6.3%) |
| of these serious | 32 | 28 |
| distinct errors: reference to the wrong thing | 29 | 28 |
| distinct errors: missing credit | 11 | 21 |
| distinct errors: wrong detail | 12 | 20 |
| distinct errors: cause added or reversed | 6 | 1 |

**No more accurate.** The listener was built for references to the wrong thing, and
their number did not move.

**Blind editorial pairs** (110 each). Against baseline 7: 47 to 63. Against
baseline 9: 56 to 54. Both are within chance, but baseline 7 has now led twice.

| means | 7 against 10 | 9 against 10 |
| --- | --- | --- |
| interest | 2.74, 2.51 | 2.59, 2.60 |
| insight | 2.51, 2.37 | 2.56, 2.38 |
| accuracy | 3.98, 3.84 | 4.02, 3.91 |
| listenability | 2.37, 2.40 | 2.25, 2.45 |
| openings that work | 86, 78 | 65, 81 |

Moving the frame worked: 25 of 40 framed openings work, against 2 of 40 in
baseline 9. Editors still call it clumsy in the second line.

**What the listener's repairs did.** 207 lines were changed. A reviewer read each
beside the article.

| asked for | lines | fixed an error | made a new one | easier to follow | harder |
| --- | --- | --- | --- | --- | --- |
| a reference only | 134 | 13 | 8 | 64 | 23 |
| anything else | 73 | 33 | 5 | 12 | 22 |

56 of the 134 requests were not needed. Three of the new errors put the repair's
words inside a speaker's quotation marks. The five in the second row are one line
of the Trump timeline, where the reader took "will go on to charge" in a year-end
review for a future and the repair copied it.

**Why baseline 7 reads better.** The reasons editors gave are nearly all about what
was chosen, not how it was said: baseline 10 leaves out the cause, the date or the
thing that makes the story news ("never tells the listener that a decision is
imminent", "never explains that cause", "a pile of unconnected dollar figures").
Interest and insight have stayed near 2.5 of 5 over four baselines, whatever was
done to the checks. The writer has never been allowed to reason, and it sees only
a list of facts.

**Misses.** 15 over three samples; 8 are not errors in their place. Six of the 7
real ones are swapped names, which the reader corrects as it reads.

Labels: `labels/baseline10-deletions.jsonl`, `-errors.jsonl`, `-repairs.jsonl` and
`-review.json`.

**Next.** Compare writers before anything else: reasoning on, the whole article in
view, a plan first. Then limit the reference repair, never inside quotation marks.

## Quotations in straight single marks (2026-12-23)

The writer mostly quotes with plain ' marks. The verbatim check read only " and
curly marks, so a changed word inside '...' was left to the reader, which mends
it. Found through baseline 10's repairs, which put "OpenAI is" into a line of
Jimmy Kimmel's.

A passage of four words or more between plain single marks is now a quotation
(`checks/sentences.py`). Over the 2,831 stored lines of all runs that hold such a
mark it adds seven blocking findings. Six are real: "our country" given as "the
country", "force us" as "force people", "our discipline" as "the discipline",
Kimmel's line twice, and a softened version of what Trump said in place of his
words. The seventh was an old fault in the speaker rule, which took a name beside a
pronoun ("He said the G20 was ...") for the speaker. It no longer fires on a line
whose subject is a pronoun.

Words inside a quotation are also no longer sent to repair as a lost reference.

## A new writer (2026-12-23)

Four baselines of work on the checks left interest and insight near 2.5 of 5, and
the editors kept giving one reason: the story leaves out why it matters. So the
writer was compared, not the checks, on baseline 10's stored facts for 24 stories.
Every version was read blind by two editors (48 rankings a round) and audited line
by line, each reported error then put to a second reader who tried to refute it.

**Round one: drafts, before verification** (rank 1 to 5; baseline 7 as shipped).

| writer | mean rank | interest | insight | listening | first places | errors, serious + minor |
| --- | --- | --- | --- | --- | --- | --- |
| baseline 7 | 3.17 | 2.69 | 2.62 | 2.38 | 4 | 2 + 33 of 380 lines (9.2%) |
| baseline 10's writer | 3.15 | 2.69 | 2.46 | 2.33 | 2 | 7 + 10 of 376 (4.5%) |
| the same, reasoning on | 3.79 | 2.44 | 2.21 | 2.35 | 0 | 9 + 16 of 411 (6.1%) |
| short brief, article, reasoning | **1.52** | 3.50 | 3.46 | 3.75 | **39** | 11 + 20 of 405 (7.7%) |
| an editor's plan first | 3.38 | 2.67 | 2.35 | 2.46 | 3 | 5 + 18 of 412 (5.6%) |

Reasoning alone made the old writer worse. The brief and the article made the
difference: some sixty rules, one for each defect ever seen, had left the model
no room to tell a story.

The winner had three faults: it drew conclusions the article does not draw, it
stopped at sentence 14 in 16 of 24 stories because nobody had told it of the
ceiling, and its endings repeated. A tighter brief answers those three.

**Round two: after verification.** A dropped story counts as last.

| writer | mean rank | interest | insight | listening | first places | errors, serious + minor |
| --- | --- | --- | --- | --- | --- | --- |
| baseline 7 | 4.00 | 2.44 | 2.40 | 2.31 | 1 | 5 + 26 of 380 lines (8.2%) |
| baseline 10 | 4.10 | 2.35 | 2.33 | 2.10 | 0 | 5 + 19 of 379 (6.3%) |
| round one's winner | 2.46 | 3.23 | 3.02 | 3.10 | 11 | 10 + 15 of 377 (6.6%) |
| tighter brief, no reasoning | 2.25 | 3.12 | 3.21 | 3.10 | 15 | 12 + 14 of 357 (7.3%) |
| **tighter brief, reasoning** | **2.19** | 3.30 | 3.13 | 3.02 | **21** | **3 + 18 of 342 (6.1%)** |

**Decision: the tighter brief with reasoning.** The three new writers are close on
rank; the serious errors decide it, 3 against 10 and 12. It is preferred to
baseline 7 in 35 of 48 comparisons and to baseline 10 in 43. Its one dropped story
costs two of the 13 lost to baseline 7. A draft took 95 s on a shared server, against
18 s for the old writer: a ten-story morning gains about 13 minutes run one after
another, which a job that starts before dawn can carry.

What changed in the code:

- `stages/write.py`: the new brief replaces the rules; every call of the writer
  carries the numbered article; the brief states the sentence ceiling the schema
  enforces. `write` reasons, with 16,000 tokens.
- A draft with fewer sentences citing a fact than a story needs
  (`MIN_FACT_SENTENCES`) earns the redraft. The trial's writer once stopped after
  one sentence and the story was dropped.
- `stages/verify.py`: a repaired line that stops mid-sentence is refused and the
  draft's comes back (`_undo_cuts`). The repair wrote a straight quotation mark,
  which closed the JSON string, and "will now focus on the implications of" was
  read as whole and shipped. Four lines of that one story were cut this way.

Two reviews of the change, before any baseline, found eight things, each confirmed
by a second reader; all are fixed. The trial had written only first tellings, and
the brief told the writer of an update that the listener "knows nothing about this
story". Four clauses now state what the checks already enforce, because drafts of
the trial lost lines to each: cite every fact a name or figure comes from; credit no
one the fact does not credit; an accusation names its maker in its own sentence; a
line with a name, a figure or a quotation is a fact line. A cut line is matched to
the draft by how it starts, since "Gough said:" is more like any short line than
like the quotation it was cut from. These clauses were not in the blind trial;
baseline 11 is their test.

Still open: a story that opens on a denial of something it never introduced (an
opinion column), "the country" with no country named, and errors that come from the
facts and so appear in every version.

## Baseline 11: the new writer, promoted (2026-12-24)

Run 20261224T064755Z, commit c9214f4, 55 packets, 3 samples, 10.3 hours, no
packet errors, no story dropped. It is golden now; baseline 7 was before it.

Blind review of the first sample against baseline 7: two editors and one
auditor a story, each reported error then given to a second reader to refute.

| | baseline 7 | baseline 11 |
| --- | --- | --- |
| stories preferred (3 split) | 13 | 39 |
| interest, insight, listening (of 5) | 2.64, 2.42, 2.27 | 3.20, 2.94, 2.85 |
| judged fit to air as it is (of 110) | 22 | 59 |
| lines with an error, serious + minor | 10 + 50 of 850 (7.1%) | 5 + 33 of 813 (4.7%) |

24 of these stories chose the writer. On the 31 that did not, baseline 11 is
preferred on 20 and baseline 7 on 9 (p = 0.06), and the error rates are 4.7%
and 5.5%, too close to call. So the gain in the writing holds on new stories;
the gain in accuracy is only shown on the ones the writer was chosen with.

`promote` needed --force. Planted entity swaps caught fell from 52 of 52 to 50
of 53 and pronoun contradictions from 29 of 29 to 25 of 26. That is the price
of one judge instead of three (see "One reader of the whole article"), not of
the writer: baseline 7 paid for its last points with 50 true lines deleted.
Dropped hedges caught went from 3 of 24 to 22 of 24.

What the review found:

- Where both editors preferred baseline 7 (13 stories), 24 of 26 margins were
  slight. The story does not say why the news matters, though the article does;
  a column's opinion is spoken as fact (Oakland Roots); the end is a list.
- 9 of the 38 wrong lines are references that point at the wrong thing ("customs
  officials there", "that has multiplied"), 6 are missing credits.
- "Minerals will make a final decision": the writer swapped one word of an
  article sentence for a word the article does not have, and the reader read
  "Ministers". Seen once.
- 40 lines and bullets were deleted in the three samples. Two readers agree 17
  were true and 15 wrong; they differ or call it arguable on 8. Most of the
  true ones were deleted by a deterministic check, without the reader.

Labels: baseline11-errors, baseline11-deletions, baseline11-review.

## Alarms, not vetoes (2026-12-24)

Of the 40 lines and bullets baseline 11 deleted, two readers agree 17 were true.
Most of those a deterministic check had deleted before the reader saw them. So
every such check was measured on both sides.

**What they flag in real drafts.** Baseline 11, three samples, 4,396 line checks:
67 distinct lines blocked by a check the reader could not answer. Two readers and
a third for the ties: 56 are right, 7 wrong, 4 arguable, and the check's own
complaint is true of 7. "DOT", "Welsh", "one hour and 47 minutes", "50 point 1
billion", a figure two sentences from the cited one.

**What the reader does without them.** Planted errors only a veto had caught
(baselines 10 and 11), and changes made for this test, read with no check:

| | Refused |
| --- | --- |
| one digit changed in a true line | 60 of 60 |
| `figure_unsourced`, `figure_outside_citation`, `year_unsourced` | 99 of 99 |
| `quote_speaker`, `attribution_unbound` | 47 of 47 |
| `name_unsourced`, `near_miss_name` | 67 of 69 |
| a first name or a version number changed | 56 of 57 |
| `hedge_upgrade` | 38 of 39 |
| `status_conflict` | 26 of 26 |
| `figure_hedge_dropped`, `hedge_dropped` | 35 of 74 |
| `status_vs_fact` ("announced" told as "launched") | 0 of 7 |
| a name with two letters swapped | 6 of 30 |
| a narrator who says "I think", "I was told" | 0 of 18 |

**The rules.** They replace "`name_unsourced` keeps its veto" above.

- Alarms the reader answers, with `name_from_elsewhere` and `speaker_swap`:
  `name_unsourced`, `near_miss_name`, `figure_unsourced`,
  `figure_outside_citation`, `year_unsourced`, `quote_speaker`,
  `quote_outside_citation`, `attribution_unbound`. The last but one had no plant
  of its own: where a quotation stands is not whether it is right.
- Still vetoes, because the reader forgives them: the dropped hedges,
  `status_vs_fact`, `quote_unsourced` and first person.
- `status_conflict` and `hedge_upgrade` stay vetoes in spite of their rows. The
  planted status flips are nearly all "available now" told as "next year", the
  easy direction. In the trial the reader accepted "indicted nine people over
  forging documents to hide illegal exports" for "allegedly". Between them they
  flagged 7 of 4,396 lines wrongly and lost one bullet and one line.
- `name_misspelt` is new, advisory, and asks for the repair: a word of a name one
  slip away from the source's. In 10,921 stored lines it fires four times, on
  "Taiwain" and "Taiwainese", which had all passed.
- The headline's second citation is gone: a misplaced figure is no veto now.
- The source's bracketed words may be spoken in a quotation.

**The trial.** Run 20261224T195918Z, the 16 packets flagged most, one sample, on
the first version of the change (the two vetoes above were alarms in it):

| | Trial | Baseline 11, per sample |
| --- | --- | --- |
| spoken lines deleted | 1 of 174 | 5.7 of 178 |
| lines rewritten by the repair | 23 | 30 |
| planted errors caught | 154 of 160 | 158 of 161 |

Every line that shipped over a new alarm is right. None of the 6 misses comes
from the change: the reader mended four swapped names, one of which had been
caught before by a check that misread the figures beside it, and no check fires on
the two dropped hedges.

**Still open.** Swapped names the article has elsewhere ("headed for Taiwan" for
China): the reader reads the name it expects.

## The first real nights (2026-12-24)

The first M2 night ran on the day's news: 348 headlines, 8 stories, 25 minutes.
Read against their articles, its lines made no unsupported claim (one reader,
Claude; not the 150-claim audit of the M2 gate). What it did show, all changed
the same day:

- **A figure without its condition.** "Up to 102.1 tokens per second" needed a
  helper model (44.4 without it) and "277,000 output tokens per task" was the
  highest reasoning setting. Both conditions stood in the next sentence, and the
  extractor's rule on limits looked only before a claim. It now looks after it
  too. Re-extracted, five articles kept them, and the Kimi story also gained that
  the weights are not out yet.
- **True facts refused by fixed checks.** `near_miss` had refused 8 of 595 stored
  facts and 4 of the night's, every one wrongly; in 11 of the 12 the fact itself
  used the name it was said to have mistaken. Such a name is no longer a
  candidate. A figure split as "102.1" + "tokens per second", or "26.4" +
  "billion parameters", was not found in the sentence it came from: the parser
  now reads value and unit together.
- **An article's age guessed from a link in it.** Only a date the page declares
  counts now. In 80 pages from 39 feeds one date was wrong and none of the
  declared ones changed.
- **Half an article.** ServeTheHome spreads a review over pages, and the results
  were on the later ones. The night follows `<article>/2/` and on.
- **What is news since a story was told** was decided by shared words, which
  called "announced" and then "released" the same. The model now writes what each
  fact adds and then says told, detail or development: 12 of 12 hard pairs, where
  asking for the label alone got 5. A story comes back only with a development.
  The word rule stays in the eval harness, whose baselines used it.
- **A story lost over its headline.** The judge rightly refused "11.2 months
  behind the frontier" (an average; it is 16.2 now), and no bullet was short
  enough to stand in. A longer verified bullet now does.

Not re-measured: the extraction rule changed after baseline 11, so the next full
baseline is the first to carry it.

## Tests

```sh
~/.local/bin/uv run pytest -q tests/test_harness.py      # offline, stubbed models
~/.local/bin/uv run python -m hyperfeed.eval.harness selfcheck
```
