# M0 report: access, gateway, fetcher, measurements (2026-12-16)

All numbers measured on the real hardware on 2026-12-16. They replace the
community estimates in the design doc. ms1's oMLX was shared with another
project ("relay", about 5 concurrent requests around the clock) during every
LLM measurement, so the LLM figures are what HyperFeed will actually see.

## Exit criteria

| Criterion | Result |
| --- | --- |
| Schema enforcement live | Yes. oMLX enforces `response_format: json_schema` through xgrammar with no setting change: the enum trap returned an enum value (natural answer excluded) with no Warning header, with and without reasoning. |
| v1's caps (256-char string, 32-item array) | Absent: a 6,154-character string and a 60-item array came back intact. |
| `guided_grammar_enabled` on the shared model | NOT needed and must stay off. In oMLX 0.8.6rc2 it applies a default EBNF grammar to every request without `response_format`, which would constrain relay's calls, and it conflicts with the model's MTP decoding. |
| Adversarial fetch table | 197 offline tests pass in the code floor; the `hf-fetch` container's network ACL independently blocks the bridge, other containers, the LAN, 169.254.169.254, 100.100.100.100, rack1 LabMon and ms1 oMLX (curl from inside, all refused; public HTTPS 200). |
| `hyperfeed` container reaches only ms1's model and TTS ports | NOT done: it needs to join the tailnet as `tag:hyperfeed` and a tailnet ACL, both the owner's steps. |
| Measurements replace estimates | Done, below. |

## LLM: Qwen4-35B-A3B-oQ3e-mtp on ms1's shared oMLX

| Measure | Estimate | Measured |
| --- | --- | --- |
| Decode, 1 request | ~95-100 tok/s | 29 tok/s (shared load) |
| Decode, 2 in parallel | - | 52-59 tok/s each, ~111 tok/s combined |
| Prefill, ~6k-token prompt | 1,500-2,000 tok/s | 1,200-2,750 tok/s |
| Reasoning cost (enum trap) | - | on: 107 tokens, 12.3 s; off: 8 tokens, 0.5 s; schema held both ways |

Config now turns reasoning off for compile, extract, write and repair, and keeps
it for rank. The per-attempt timeout is 600 s, because a non-streamed 8k-token
reply at 29 tok/s takes about 280 s.

Nightly estimate for 5 users (~550k tokens, ~85% prompt): about 5 min of
prefill plus about 12-15 min of decode at 2 parallel calls. Fits the window.

## rack1 `hyperfeed` container (Ryzen 9 3900X, 6 threads, CPU only)

| Measure | Estimate | Measured | Peak memory |
| --- | --- | --- | --- |
| FactCG-DeBERTa-v3-Large, batch 1 | 0.3-0.5 s/check | 0.49 s median | 1.9 GB |
| FactCG, batch 8 | - | 0.29 s/pair | 1.9 GB |
| Granite Guardian 4.1 8B Q4_K_M, prefill | 50-100 tok/s | 23-25 tok/s | 5.6 GB (`--load-mode none`) |
| Granite, one check, cold | - | 28 s | |
| Granite, one check, article prefix cached | - | 9.3 s median | |
| Qwen3-Embedding-0.6B fp32, 3,000 short texts | ~3 min | 6.9 min | 3.6 GB |
| faster-whisper small.en int8, beam 1 | RTF ~0.1 | RTF 0.14 (55 min audio in ~8 min) | 0.8 GB |

Consequences:
- Granite is 3-4x slower than estimated. The design's cap of 150 checks a night
  would take 23-70 min. Cap it at about 40 checks with the article cached as the
  prompt prefix (~6 min), group checks by story, or move it to the 1070 Ti once
  its driver is repaired. FactCG stays the screen on every sentence.
- Embeddings must run in float32 (bf16 is 7x slower on Zen 2).
- Use whisper beam 1.

## ms1 TTS: Qwen3-TTS-12Hz-0.6B-Base 8-bit (mlx-audio 0.6.12)

| Measure | Estimate | Measured |
| --- | --- | --- |
| Real-time factor (150-445 words) | ~0.7 | 0.18 (5.5x real time) |
| Peak process memory | 2-3 GB | 5.2-5.5 GB, only with the decoder chunk cut from 300 to 25 tokens and a 256 MB MLX cache limit; stock settings need ~14 GB for long inputs |
| Voice designed once, reused | open question | Works: designed with the 1.7B VoiceDesign model (no 0.6B VoiceDesign exists), reused as ref_audio + ref_text; speaker similarity 0.99 |
| Same seed, same text | open question | Bit-identical output |
| Skips or repeats at 445 words | risk | None found (Parakeet ASR) |
| Speaking pace | 2.1 words/s | 3.3-3.6 words/s, copied from a fast reference clip |

Consequences:
- The TTS wrapper must ship the decoder-chunk and cache-limit settings, and its
  memory preflight must require at least 7 GB free+inactive, not 4 GB.
- Record a slower reference clip (about 2.3 words/s) before the voice bake-off.
- Number reading is untested; the test texts had no digits.

## Incidents

- The voice-design run used stock decoder settings on the shared ms1 and pushed
  about 1.7 GB to swap; a first ASR attempt swapped another ~69 MB before its
  watchdog stopped it. oMLX stayed up throughout and was never touched. Every
  later run used the fixed settings with no swapping.

## Owner steps still open for M0

1. Rotate the Gemini and ElevenLabs keys exposed in v1's git history.
2. Join the `hyperfeed` container to the tailnet as `tag:hyperfeed`, and add an
   ACL that lets it reach only `ms1:8000` and `ms1:8001` (and lets vps1 reach
   `hyperfeed:8000` later, in M4).
3. Optionally create a dedicated oMLX sub-key for HyperFeed (it uses the main
   key from a private env file today).
4. Choose the product domain and the Brave Search plan.
5. Optionally repair rack1's 1070 Ti driver (580 branch) to speed up Granite.

## Where things are

- Code: ms1 `~/code/hyperfeed` (private, no remote).
- Benchmarks: rack1 `hyperfeed` container `/home/ubuntu/bench/` (models, llama.cpp
  build, results-m0.json); ms1 `~/code/hyperfeed-bench/tts/` (venv, models in
  `../hf-cache`, WAVs, results-m0.json).
- v1 run data (private): ms1 `~/data/hyperfeed-v1/`.
