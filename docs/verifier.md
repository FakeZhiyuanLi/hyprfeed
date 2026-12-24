# Verification

Every written line is checked against its article by `hyperfeed/stages/verify.py`:
deterministic checks first, then one model asked two questions that are kept
apart: does the article say this (the reader), and can someone who only listens
follow it (the listener).

## The listener

A model that has the article fills in "the incident" or "that figure" from it,
also when told not to. So another call works out what such words mean first, and
gets the story and nothing else (purpose `listen`, reasoning off, one call for
the spoken lines and one for the headline with the bullets). It lists every
expression that sends a listener back to something said before, and what they
take it to mean, or `nothing`.

Code puts each on the line that has its words (the model's line numbers slip by
one now and then) and drops the ones no line has and the ones the listener does
not need. It also drops names and plain nouns: only an expression with a word
that points back near its start (`the`, `this`, `it`, `such`, ...) goes on. And
it drops a meaning the line itself gives. The source, when it is spoken in front
of the story, is heard before line 1.

**What the article means there.** A follow call gets the article and the list of
references, and answers for each: `same`, `different`, `missing` (the listener
has nothing for it and needs it) or `plain` (its own words say it, or it means no
particular thing). `missing` counts only when the listener did answer `nothing`.
It runs without reasoning (purpose `follow`); what it calls lost is asked once
more with reasoning (purpose `confirm`), and that answer stands.

A lost reference never deletes a line. The repair is told what the listener hears
and what the article means, and to say that in the line (`verdicts["reference"]`).
A line that still has one is kept with the record, and the harness counts it as
`unfollowed`. When a reply is unusable the lines keep what is known by then,
`detail["reading"]["listen_failed"]` says so, and the harness counts it.

## The reader

The writer's model with reasoning on (purpose `read` in `config.PURPOSES`), on
ms1 through `hyperfeed/providers/gateway.py`. It gets the whole article as
numbered sentences, the publisher, the publication date, the title, the
line spoken just before ("(none)" for the opening, the headline and bullets) and
the line. It never sees the references: given them, it filed a false detail as an
unclear reference and passed the line.

It lists everything the line asserts, word for word: `stated`, `contradicted` or
`not_stated`, with the sentences it read. The line is accepted only when every
assertion is `stated`, at least one points at an article sentence, and every
number it gives is one, or 0, the byline, for a credit to the publisher. Only a
context or transition line may assert nothing.

It reads every headline, bullet and spoken line, whatever type the writer gave
it, unless another check already blocks the line. Its answer is final:

- Accepted: the line stays. The blocking checks it may answer
  (`verify.ALARM_CHECKS`: names, figures and who said it) become advisory
  (`cleared_by: "reader"`). What the reader forgives stays a veto and is never
  read: a dropped hedge or "allegedly", "announced" told as "launched", a changed quotation, a
  narrator who says "I". A misspelt name (`name_misspelt`), which it reads past,
  asks for the repair.
- Refused: the line blocks as `entailment` (a line filed as framing as
  `context_claim` or `transition_claim`). The repair gets each failed assertion,
  its verdict and up to two of the article sentences it was read against.
- Malformed or cut-off reply: the line blocks. Transport errors propagate.

The one repair may change only what was complained about: a line without a problem
comes back as it was written, and so does one that passed before and is blocked
now (`repair.taken_back` in the detail). A repair that no blocking check asked for
is kept only when nothing blocks, no line is gone and fewer things are left to
mend; else the draft stands. What still fails is deleted, and
a kept line whose line before was deleted is settled again, in order. One with a
pronoun subject goes unread as `antecedent_deleted`: the reader takes the missing
name from the article and accepts it. One that now opens the story on "The
company" goes as `opening_lost`. Any other the reader accepted is read behind the
line now before it, and deleted when refused (`antecedent_deleted`) or when the
reply is unusable (`reread_failed`).

A framed story (`Variant.frame`) has one sentence written by code that says whose
account it is. It is not read. The first line is checked without it, because it
is heard before it. The writer is asked once to give that line the party's credit
or the party as its subject. This is a request and not a guarantee: a line that
still has neither ships, with the reason in the story's detail, and "OpenAI leads
every benchmark" passes, because its subject is the party. The label comes next.
Later lines are checked with the frame in force; the "line spoken just before"
that the reader sees is the story line, not the frame. `_speak_frame` adds the
frame last, after the first fact sentence that survived, so a deleted or repaired
opening moves it and never doubles it. It waits one line when the next line opens on
a pronoun, which would point at it. A line that opens the story only because the one
before it was deleted is not checked again without the frame. That is rare (2 of 133
stored framed stories lost their first line), and the frame follows at once.

Up to `config.READER_CONCURRENCY` calls run at once for one story. Answers are
remembered per article by (line before, line), so a line nobody changed is never
asked again: across the repair round, and in the eval harness across a run. The
listener's answers are remembered by the lines heard so far, the follow answers by
the line, the words and what was heard.

On the record: `verdicts["reader"]` (`ok`, `assertions`, `seconds`; `failure`
for an unusable reply, `cached` for a remembered one), `verdicts["references"]`
(all of them) and `verdicts["reference"]` (the lost ones), `reader_reread`, and
`detail["reading"]` (listener and follow calls, reader calls and wall seconds for
the story). The harness counts them under
`reader`. In a mutation run only the mutated line is read and nothing is listened
to, and a line that only a failed reply blocked is an error, not a catch.

The prompts and schemas are pinned by a test. Changing any means measuring again.
Measured 2026-12-23, mostly on lines of baseline 9, each read once
(`docs/eval.md`, "The listener and the reader"):

| Lines | Result |
| --- | --- |
| planted errors baseline 9 caught | 126 of 134 refused by the reader alone |
| false details in a reference, written for a review | 24 of 24 refused |
| false linking lines written for the test | 19 of 20 refused |
| shipped lines nobody found wrong | 3 of 328 refused; 47 of 556 flagged for a reference |
| true lines baseline 9 deleted | 12 of 14 no longer refused |
| references to the wrong thing that shipped | 19 of 46 flagged |
| other errors that shipped | 6 of 83 refused, 4 of 35 flagged |

So half of the wrong references pass, and most lost hedges and wrong credits.

A read takes a median of 7 seconds with two calls at once. The whole check of a
story takes about 105 seconds and writes 1.8 times the tokens it did in baseline
9. Near its limit the reader can answer the same line differently on another call,
although the temperature is 0.

# Verifier host

**The pipeline no longer calls this service.** FactCG and Granite Guardian 4.1
8B judged lines before the reader did. The service was stopped and disabled on
2026-12-23, after baseline 9. Its files stay, so it can be started again:
`hf-verifier.service` in the Incus container `hyperfeed` (10.80.72.166), code in
`services/verifier/server.py`. The client that called it is gone from the repo,
and nothing in the pipeline or the harness needs the service, the tunnel or the
token.

## API

All bodies are JSON. POSTs need the header `X-HyperFeed-Token` (the shared
secret); `GET /health` is open and holds no secrets.

| Call | Request | Reply |
| --- | --- | --- |
| `GET /health` | - | `{"ok", "models": {factcg, granite: repo, revision, ...}, "llama_server", "uptime_s", "auth"}`; 503 with `ok: false` when llama-server is down |
| `POST /factcg` | `{"pairs": [{"premise", "claim"}, ...]}` (1-256 pairs) | `{"scores": [float], "seconds", "model"}` |
| `POST /granite` | `{"document", "claim"}` | `{"supported": bool, "raw", "seconds", "score": "yes"/"no", "prompt_tokens", "evaluated_tokens", "cached_tokens", "model"}` |

Rules the host keeps:

- FactCG REFUSES (400) a pair longer than 2,048 tokens instead of truncating
  it: the template puts the premise first, so truncation would cut the claim.
  Send the cited sentences, never a whole article.
- Guardian scores RISK. `<score> yes </score>` means the claim is UNGROUNDED,
  so `supported = (score == "no")`. Any other output is a 502 that carries
  `raw`; an unparsed verdict is never read as a pass.
- The document is rendered into the system turn ahead of the claim. Send a
  story's checks back to back with the SAME document string and llama-server
  reuses it as a cached prefix (`evaluated_tokens` < `prompt_tokens`).
- One lock: FactCG and Guardian take turns on the 6 CPUs.
- FactCG batches hold up to 8 pairs AND at most one max-length pair's
  attention memory (batch x longest^2 <= 2,048^2). A fixed batch of 8 pairs of
  ~1,650 tokens OOM-killed the whole unit at MemoryMax=10G (review, M1).
- Control-token strings (`<|end_of_text|>`, `<|start_of_role|>`, ...) in the
  document or claim are defused before rendering: llama-server parses them as
  real turn markers, so a scraped page could otherwise forge a judge turn.
- A `<score>` inside an unclosed `<think>` is not a verdict (502).
- Over-long Guardian prompts (more than ctx 4,096 minus 48) are refused (413).

A caller that gets any error must treat the claim as unverified.

## Measured (rack1, 2026-12-16)

| Call | Latency |
| --- | --- |
| `/health` through the tunnel | 0.1-0.2 s |
| FactCG, 2 short pairs (in container) | 1.4 s |
| FactCG, 4 pairs on a 3-sentence premise (through tunnel) | 5.6 s* |
| Guardian, new document (~315 tokens) | 12-14 s |
| Guardian, next claim on the same document | 8.5-9 s (prefix reused: 162 of 310 tokens evaluated) |
| Guardian, identical repeat | 2.2 s |
| Service start (both models loaded) | ~11 s (FactCG 4 s, llama-server 6-7 s) |
| FactCG, 1 pair of ~2,000 tokens | 10.4 s |
| FactCG, 8 pairs of ~2,000 tokens (one per forward pass) | 75.7 s |

Memory: python+FactCG ~2.4 GB RSS (up to ~3.6 GB during a ~1,900-token
pair), llama-server ~6.05 GB RSS at ctx 4,096 once warm; unit `MemoryMax=10G`.
The cgroup's `memory.current` sits near 10 GB because it counts page cache
(the GGUF read at load); the kernel reclaims that without an OOM kill.

`--cache-ram 256` is required. llama-server keeps finished prompts' KV state
in a host-RAM cache that defaults to 8 GiB. In the first full M1 baseline
(2026-12-17) it grew until systemd OOM-killed the unit after 7.5 hours. With
the cap, 40 replayed Guardian checks held llama-server flat at ~6.05 GB after
the first 90 s.

*One live run measured Guardian at 32-48 s per check: prompt evaluation was
normal (17-21 tok/s) but generation fell from 5.4 to 0.3 tok/s. The
container's 6 CPUs (cpuset 4-5,11,14,17,19 on a 12-core/24-thread Ryzen 9
3900X) are shared with the `proj-*` containers, and token generation with 6
threads on 6 CPUs waits for the slowest thread. Minutes later the same calls
were back at 8.5-12 s.

## Operate it (inside the container)

From the Mac or ms1, prefix each command with
`ssh rack1 'incus exec hyperfeed -- ...'`.

```sh
systemctl status hf-verifier            # state, memory, both processes
systemctl restart hf-verifier           # ~11 s until /health is ok
systemctl stop hf-verifier              # stops llama-server too (same cgroup)
journalctl -u hf-verifier -n 50         # access log + llama-server timings
curl -s http://10.80.72.166:8090/health # from inside the container or rack1
```

Install or update (from a checkout on the Mac or ms1; ms1 can `ssh rack1`):

```sh
ssh rack1 'incus exec hyperfeed -- mkdir -p /opt/hyperfeed-verifier'
ssh rack1 'incus exec hyperfeed -- sh -c "cat > /opt/hyperfeed-verifier/server.py"' < services/verifier/server.py
ssh rack1 'incus exec hyperfeed -- sh -c "cat > /etc/systemd/system/hf-verifier.service"' < services/verifier/hf-verifier.service
ssh rack1 'incus exec hyperfeed -- sh -c "chown -R root:root /opt/hyperfeed-verifier; systemctl daemon-reload; systemctl enable --now hf-verifier; systemctl restart hf-verifier"'
```

The code is root-owned and read-only to the service user `ubuntu`. It uses the
M0 bench environment: `/home/ubuntu/bench/.venv` (torch CPU, transformers
5.27.1), `/home/ubuntu/bench/llama.cpp/build/bin/llama-server` (commit
`db1abdd`) and `/home/ubuntu/bench/models/` (revisions in `revisions.json`).
`python /opt/hyperfeed-verifier/server.py --selfcheck` tests the parsing and
binding rules without loading a model.

### The token

`/etc/hyperfeed/verifier.env` (root, 0600) holds
`HYPERFEED_VERIFIER_TOKEN=<64 hex>`; systemd reads it before dropping to
`ubuntu`, and the unit fails to start without it. ms1 holds the same line in
`~/.config/hyperfeed/env` (0600). To rotate it
without printing it:

```sh
ssh rack1 'incus exec hyperfeed -- sh -c "umask 077; printf \"HYPERFEED_VERIFIER_TOKEN=%s\n\" \$(python3 -c \"import secrets;print(secrets.token_hex(32))\") > /etc/hyperfeed/verifier.env; systemctl restart hf-verifier"'
# on ms1: drop the old line, then copy the new one across
sed -i '' '/^HYPERFEED_VERIFIER_TOKEN=/d' ~/.config/hyperfeed/env
ssh rack1 'incus exec hyperfeed -- grep ^HYPERFEED_VERIFIER_TOKEN= /etc/hyperfeed/verifier.env' >> ~/.config/hyperfeed/env
```

### Binding

The service binds `HF_VERIFIER_HOST:HF_VERIFIER_PORT` (unit default
10.80.72.166:8090) and refuses any host that is empty, does not resolve, or
resolves to a wildcard (`0` binds 0.0.0.0 too). A connection idle for 60 s
mid-request is dropped. The container's eth0
address comes from Incus DHCP; if it ever changes, the bind fails and systemd
retries every 10 s, so update `HF_VERIFIER_HOST` in the unit (or reserve the
address with `incus config device override hyperfeed eth0
ipv4.address=10.80.72.166`, the owner's call). Nothing on the tailnet can
reach 10.80.72.0/24 except through rack1.

## Reach it from ms1 (tunnel)

```sh
pgrep -f '18090:10.80.72.166:8090' >/dev/null || \
  ssh -f -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
      -L 127.0.0.1:18090:10.80.72.166:8090 rack1
curl -s http://127.0.0.1:18090/health | head -c 200; echo
pkill -f '18090:10.80.72.166:8090'      # stop
```

Tests, without the models: `uv run pytest -q tests/test_verifier_host.py`.
