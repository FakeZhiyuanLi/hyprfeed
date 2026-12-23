# services/verifier

The verifier HOST: FactCG-DeBERTa-v3-Large and Granite Guardian 4.1 8B
(llama.cpp) behind one stdlib JSON service, `server.py`. It ran on rack1 in
the Incus container `hyperfeed` as `hf-verifier.service` (this directory's
unit file), from a root-owned copy in `/opt/hyperfeed-verifier/`.

- `GET /health`, `POST /factcg`, `POST /granite`; POSTs need `X-HyperFeed-Token`.
- **Nothing in the pipeline calls it since 2026-12-22.** The reader replaced both
  models (`docs/verifier.md`), and baseline 9 confirmed it. Stopped and disabled on
  2026-12-23; `systemctl enable --now hf-verifier` in the container brings it back.
- `python server.py --selfcheck` checks verdict parsing, request validation and
  the no-wildcard bind rule without loading a model.

Install, start/stop, the token, the ms1 tunnel and measured latencies:
`docs/verifier.md`.
