"""The model-using stages: extract, write, verify.

Each stage takes an injectable `call` (gateway.json_call by default; tests pass
a stub), asks the gateway for a PURPOSE, and never imports another stage
(tests/test_architecture.py rule 5). Nothing here imports an orchestrator or
touches a file: a stage would run identically if the scheduler vanished.
"""
