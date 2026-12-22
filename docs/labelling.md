# Labelling claims to calibrate the verifiers

The verifier thresholds in `hyperfeed/config.py` (`FACTCG_SUPPORTED`,
`FACTCG_BORDERLINE`) are guesses until the owner labels about 200 claim and
evidence pairs. The labeller shows one written claim at a time next to the
source sentences it cites. You say whether the source supports it. Then
`calibrate` picks the FactCG threshold from your answers.

Code: `hyperfeed/eval/labels.py` (queue, answers, calibration) and
`services/labeller/server.py` (the page). Data lives outside the repo, in
`$HYPERFEED_EVAL_DIR/labels/` (default `~/data/hyperfeed-eval/labels/`):

- `queue.jsonl`: the items. Each one has the claim, the cited source spans plus
  `CITATION_WINDOW` spans on each side, the article sentences the reader rested
  on when it was asked, and the stored model verdicts. A claim
  is queued only if every fact it cites exists and every span those facts cite
  is in the source. Partial evidence would make a supported claim look
  unsupported.
- `labels.jsonl`: your answers. The file is append-only. If you answer an item
  again, the latest answer wins.

## Fill the queue

Run on ms1, in `~/code/hyperfeed`, after a harness run has written
`RUN_DIR/packets/<packet_id>.json`:

```sh
~/.local/bin/uv run python -m services.labeller.server --build-from RUN_DIR --limit 200
```

About 40% of each batch comes from the hard cases: FactCG and the reader (in
older runs, Granite) or the final verdict disagree, or the FactCG score is in the borderline band. The
rest is a random sample. Every item records a weight for its group, and
`calibrate` uses the weights, so the over-sampling does not bias the rates.
If you run the command again, it adds only items that are not already queued
or labelled.

`--build-from` queues only the claims that survived verification. A
threshold is judged by the claims it drops as well, so also queue the claims
the verifier deleted:

```sh
~/.local/bin/uv run python -m services.labeller.server --add-deleted-from RUN_DIR
```

This adds every deleted claim of the run, not a sample, as stratum `deleted`
with weight 1. The page does not show that an item was deleted, so this does
not change your answer.

## Start and stop

Run on ms1:

```sh
cd ~/code/hyperfeed
~/.local/bin/uv run python -m services.labeller.server            # --port 8765 is the default
```

The server binds only to ms1's tailnet address (from
`~/.local/bin/homelab-preview host`). `--host` accepts only a tailnet
(`100.64.0.0/10`) or loopback address; it refuses `0.0.0.0`, `0` and LAN
addresses. It prints the URL to open, for example
`http://ms1.tailde9d6d.ts.net:8765/`. That URL works from the Mac or a phone on
the tailnet. Press Ctrl-C to stop it. All answers are already on disk, so you
can stop at any time and continue later.

The page answers only to the bound address, the printed host name and its
short form (`ms1`). Any other `Host` gets status 421. This stops a web page
from pointing its own name at this address (DNS rebinding) and reading the
queue or posting labels through your browser. To reach the page by another
name, add `--allow-host NAME`.

Other commands:

- `--calibrate` prints the threshold sweep as JSON. The page also serves it at
  `/calibrate.json`, and `/progress.json` gives the counts.
- `--selftest` renders a page and records a label in memory, then exits.

## On the page

- The claim is in large type. The line before it is shown above it, because a
  claim that starts with "It" or "This" means what that line says. Replace
  the pronoun with what it refers to, then decide. "That is a research demo"
  after a line that says the product ships today asserts a fact, and the fact
  is wrong: label it **unsupported**, not judgment.
- The source sentences are listed with their span numbers. The cited ones are
  highlighted and marked "cited". Judge against these sentences only, not
  against what you know about the story.
- Keys: `1` Supported, `2` Unsupported, `3` Judgment, `4` Skip, `m` shows or
  hides the model panel. The keys do nothing while the note box has focus.
- The model scores are hidden by default. Answer first, then look if you want
  to: a score you see first changes your answer.
- To change your last answer, use "Change" in the footer.

## What each label means

**Supported**: The evidence states everything the claim asserts, or directly
implies it. Names, figures, dates and status (announced, shipped, rumored)
must match.

- Claim "The library cut its opening hours to four days a week." Evidence:
  "From March the library will open Tuesday to Friday only."
- Claim "Two of the three test flights ended early." Evidence: "Of three
  flights, only the second ran to the planned end; the first and third were
  cut short."

**Unsupported**: The claim asserts something the evidence does not say, or it
contradicts the evidence. This includes a wrong figure, a near-miss name (the
family name for one model of the family), a status that is too strong
("shipped" when the source says "announced"), and a figure given to the wrong
thing.

- Claim "The council approved the new bridge." Evidence: "The council will
  vote on the bridge proposal next month."
- Claim "Model Lite 2 scored 91% on the test." Evidence: "Model Lite 2 Pro
  scored 91%; the base Model Lite 2 scored 84%."

**Judgment**: The claim is framing, opinion or significance, and has no fact
to check. Use this label only when nothing factual is asserted. If a sentence
gives an opinion and also asserts a fact, label the fact.

- "That is the detail most readers will care about."
- "It is a small change with a long tail."

**Skip**: You cannot decide from what is shown. For example, the evidence is
garbled or cut off, the claim is unreadable, or you need the whole article.
Use the note to say why. Skipped items are not used for calibration.

- Claim "The second phase starts in spring." Evidence shows only a heading and
  a photo caption.
- Claim "It doubled." The line before is missing, so "it" cannot be resolved.

Use the optional note for anything a later reader needs, for example "wrong
name: base vs Pro" or "status: announced, not shipped".

## Labels written by a model

Each line in `labels.jsonl` records who answered in `by`. The page writes
`owner`. A model can stand in for the owner (`labels.record(..., by="<model>")`),
but its labels are not ground truth. `calibrate` counts the labels by labeller
in `labelled_by` and gives a warning when a model wrote any of them. When you
answer an item that a model labelled, your answer wins, because the latest
answer always wins.

To measure how much a model's labels can be trusted, hold out a random sample.
The model's answers for those items go in a side file. The owner labels them
blind on the page, and then the two are compared.

## Target counts

- Label 200 items in total. The page shows progress as `37 / 200`.
- To trust a threshold, you need at least 30 items labelled **supported** and
  30 labelled **unsupported**, each with a FactCG score. Below that,
  `calibrate` gives a warning. Because the queue over-samples hard cases, 200
  items usually give enough of each.
- Keep **skip** under about 10%. If you skip more, the evidence window is too
  narrow or the packets are bad. Report it, and do not just skip.

## What calibrate reports

For each threshold from 0.05 to 0.95 (plus the current
`FACTCG_SUPPORTED`), a claim with a score below the threshold is dropped. Then
the report gives:

- `accuracy`: the share of answers where the drop decision matches your label.
- `false_drop`: the share of **supported** claims that would be dropped.
- `miss`: the share of **unsupported** claims that would be kept.
- `precision`, `recall` and `f1`, with "unsupported" as the positive class.

Rates are weighted by each item's sampling weight, so the over-sampled hard
cases do not bias them (`calibrate(weighted=False)` gives raw counts). Weights
are worked out per `--build-from` batch, so a queue built from several batches
gives approximate rates.

`best` is the threshold with the highest F1 whose `false_drop` is 15% or
less. If two thresholds tie, the lower threshold wins. `final` scores the
stored final verdicts in the same way. Judgment and skip items are counted,
but they are not used. A change to `config.py` stays a manual decision.
