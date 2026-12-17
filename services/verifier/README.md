# services/verifier

The verifier HOST: FactCG-DeBERTa-v3-Large and Granite Guardian 4.1 8B
(llama.cpp) behind one stdlib JSON service, `server.py`. It runs on rack1 in
the Incus container `hyperfeed` as `hf-verifier.service` (this directory's
unit file), from a root-owned copy in `/opt/hyperfeed-verifier/`.

- `GET /health`, `POST /factcg`, `POST /granite`; POSTs need `X-HyperFeed-Token`.
- The pipeline never imports this package: it calls the host over HTTP through
  `hyperfeed/providers/verifiers.py` (enforced by tests/test_architecture.py).
- `python server.py --selfcheck` checks verdict parsing, request validation and
  the no-wildcard bind rule without loading a model.

Install, start/stop, the token, the ms1 tunnel and measured latencies:
`docs/verifier.md`.
