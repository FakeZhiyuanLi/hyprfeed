# Verification models

Two models check every written line (`hyperfeed/stages/verify.py`):

| Model | Role | Where it runs |
| --- | --- | --- |
| FactCG-DeBERTa-v3-Large (`yaxili96/...@0430e35`) | first pass on every (cited sentences, line) pair, P(supported) | rack1: PyTorch, float32, CPU, batches of up to 8 inside an attention-memory budget |
| The reader: the writer's model, reasoning on (purpose `read` in `config.PURPOSES`) | second and last look at the lines FactCG failed or was unsure of, against the whole article | ms1, through `hyperfeed/providers/gateway.py` like every other purpose |

## The reader

It gets the whole article as numbered sentences, the publisher, the title, the
line spoken just before ("(none)" for the opening, the headline and bullets)
and the line as spoken. It lists everything the line asserts, and for each
thing says `stated`, `contradicted` or `not_stated` and which sentences it
read. The line is accepted only when every assertion is `stated`, at least one
points at a sentence, and every number it gives is an article sentence.

It is asked about a line when FactCG failed it, when the score is inside
`config.FACTCG_BORDERLINE`, or when `name_from_elsewhere` blocks it, and only
when no other check blocks the line. Its answer is final:

- Accepted: the entailment block and the `name_from_elsewhere` block go. The
  name stays in `verdicts["deterministic"]` as advisory, with
  `cleared_by: "reader"`.
- Refused: the line blocks as `entailment` (and `name_from_elsewhere` keeps
  blocking). The repair gets each failed assertion, its verdict and up to two
  of the article sentences it was read against, cut short, as data.
- Malformed or cut-off reply: the line blocks. Transport errors propagate.

It is never asked about a failing line that carries `name_dropped`,
`allegation_uncredited` or `attribution_unbound` (`verify._NO_RESCUE_CHECKS`),
nor about a context or transition line, which keeps its own bar
(`config.CONTEXT_CLAIM_SUPPORTED`). A headline is asked about only when neither
of its two citations passes without it.

Answers are remembered per article by (line before, line), so an unchanged line
is asked about once across the repair round, and in the eval harness once per
run. An accepted line whose line before is later deleted is read again behind
the line a listener now hears first; refused then, it is deleted as
`antecedent_deleted` (`verdicts["reader_reread"]`).

`verdicts["reader"]` holds `ok`, `assertions` and `seconds`, plus `failure` for
an unusable reply and `cached` for a remembered one. The harness summary counts
them under `reader` (`harness.reader_outcomes`).

Measured 2026-12-22 on 700 labelled lines, prompt and rule as shipped, one line
per call (`~/data/hyperfeed-eval/second-reader/` on ms1), against FactCG plus
Granite Guardian on the cited sentences, the pair it replaced:

| Lines | Reader |
| --- | --- |
| true lines the old pair deleted | accepts 88 of 88 |
| true lines Granite had rescued | accepts 215 of 222 |
| real errors Granite had approved | refuses 29 of 48 |
| planted errors | refuses 254 of 267 |
| seconds a call | about 8 (Granite about 24) |

The prompt and the schema are pinned by a test. Changing either means measuring
again.

# Verifier host

FactCG runs on rack1, not on ms1. The service there also still holds Granite
Guardian 4.1 8B (Q4_K_M GGUF, `ibm-granite/...-GGUF@bc78f09`, a `llama-server`
child process on 127.0.0.1). The pipeline no longer calls it, and the client has
no function for it, but `/health` is only `ok` while its `llama-server` is up,
and the harness refuses to start on a host that is not `ok`.

Both live in one service, `hf-verifier.service`, inside the Incus container
`hyperfeed` on rack1 (10.80.72.166). The code is `services/verifier/server.py`;
the pipeline reaches it only through `hyperfeed/providers/verifiers.py`.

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
  Send the cited spans +/- `config.CITATION_WINDOW`, never a whole article.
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

Client (`hyperfeed/providers/verifiers.py`):

```python
factcg(pairs: list[tuple[str, str]], *, name="factcg", recorder=None) -> list[float]
health(*, recorder=None) -> dict
```

The client sends at most `FACTCG_PAIRS_PER_REQUEST` = 8 pairs per HTTP request
so one attempt stays inside the 120 s timeout (8 max-length pairs measured
76 s); a failing request fails the whole call.

Errors are all `gateway.GatewayError`: `Unavailable` (connection, timeout,
503; retried within `ATTEMPT_BUDGET` = 3 attempts, then
`gateway.BudgetExhausted`), `Rejected` (4xx, never retried), `HostFault`
(other 5xx, never retried), `BadReply` (wrong count, a score outside
[0, 1]). These are correctness checks: a caller that gets any
of them treats the claim as UNVERIFIED (fail closed). Every attempt is one
line in `var/calls.jsonl` (purpose `verify.factcg` /
`verify.health`, the served `repo@revision`, latency, server seconds, the
request and reply). The token never enters a record.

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
(2026-12-17) it grew until systemd OOM-killed the unit after 7.5 hours. The
client's three attempts all fell inside the ~21 s restart, and one story was
dropped. With the cap, 40 replayed Guardian checks held llama-server flat at
~6.05 GB after the first 90 s. The client now waits 15 s, then 30 s, between
attempts (`verifiers.BACKOFF_SECONDS`), which outlasts a restart.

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
`~/.config/hyperfeed/env` (0600), which `config.load_env` reads. To rotate it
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

## Reach it from ms1 (development tunnel)

`config.ENDPOINTS["verifier"]` defaults to `http://127.0.0.1:18090`
(`HYPERFEED_VERIFIER_URL` overrides it). On ms1:

```sh
# start (idempotent)
pgrep -f '18090:10.80.72.166:8090' >/dev/null || \
  ssh -f -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
      -L 127.0.0.1:18090:10.80.72.166:8090 rack1
# check
curl -s http://127.0.0.1:18090/health | head -c 200; echo
# stop
pkill -f '18090:10.80.72.166:8090'
```

Tests:

```sh
uv run pytest -q tests/test_verifiers.py               # offline (MockTransport)
uv run pytest -q -m live -s tests/test_verifiers.py    # through the tunnel; prints latencies
uv run python -m hyperfeed.providers.verifiers --live  # one call of each
```
