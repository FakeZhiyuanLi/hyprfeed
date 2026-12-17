"""HyperFeed verifier host: FactCG and Granite Guardian behind one small JSON service.

Runs on rack1 in the Incus container "hyperfeed" as hf-verifier.service. One
process; both models are loaded ONCE at start:

    GET  /health   -> {"ok", "models": {...revisions...}, "llama_server", "uptime_s"}
    POST /factcg   {"pairs": [{"premise", "claim"}, ...]}
                   -> {"scores": [float], "seconds", "model"}
    POST /granite  {"document", "claim"}
                   -> {"supported": bool, "raw", "seconds", "score",
                       "prompt_tokens", "cached_tokens", "model"}

Scoring logic is copied from the M0 benches that measured it
(/home/ubuntu/bench/bench_factcg.py, bench_guardian_server.py):

- FactCG: the FactCG repo's instruction template, DeBERTa-v3-large
  sequence classifier, float32 on CPU, score = softmax[:, 1]. Batches hold
  up to 8 pairs AND at most one max-length pair's attention memory
  (plan_batches): a fixed batch of 8 long pairs OOM-killed the unit.
  A pair longer than the model window is REFUSED (HTTP 400), never truncated:
  the premise comes first in the template, so truncation would cut the claim
  and the answer would be about a different question.
- Granite Guardian 4.1 8B (Q4_K_M GGUF) in no-think groundedness mode, via a
  llama-server child bound to 127.0.0.1. The document is rendered into the
  system turn, BEFORE the claim, so consecutive checks against one document
  reuse it as a cached prompt prefix (cache_prompt). Control-token strings in
  the document and claim are defused first (llama-server parses them as real
  turn markers otherwise). Guardian scores RISK:
  "<score> yes </score>" means the claim IS ungrounded, so supported = "no".
  Any other output is HTTP 502: an unparsed verdict is never read as a pass.

Only one model computes at a time (one lock): 6 CPU threads each, and two
oversubscribed thread pools on 6 cores are slower than taking turns.

Binds to the container's eth0 address, never 0.0.0.0. When
HYPERFEED_VERIFIER_TOKEN is set (systemd EnvironmentFile
/etc/hyperfeed/verifier.env, root-only) every POST must carry it in the
X-HyperFeed-Token header; /health stays open for monitoring and holds no
secrets.

Settings (environment): HF_VERIFIER_HOST, HF_VERIFIER_PORT, HF_VERIFIER_MODELS,
HF_VERIFIER_LLAMA_BIN, HF_VERIFIER_LLAMA_PORT, HF_VERIFIER_THREADS,
HF_VERIFIER_CTX.

Self-check without models:  python server.py --selfcheck
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import math
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOG = logging.getLogger("hf-verifier")

HOST = os.environ.get("HF_VERIFIER_HOST", "10.80.72.166")
PORT = int(os.environ.get("HF_VERIFIER_PORT", "8090"))
MODELS = Path(os.environ.get("HF_VERIFIER_MODELS", "/home/ubuntu/bench/models"))
LLAMA_BIN = Path(os.environ.get("HF_VERIFIER_LLAMA_BIN",
                                "/home/ubuntu/bench/llama.cpp/build/bin/llama-server"))
LLAMA_PORT = int(os.environ.get("HF_VERIFIER_LLAMA_PORT", "18091"))
THREADS = int(os.environ.get("HF_VERIFIER_THREADS", "6"))
# 4096, as M0 measured (llama-server RSS ~5.6 GB). The pipeline sends Guardian
# the same premise FactCG gets - cited spans, capped at FACTCG_MAX_TOKENS - so
# 4096 holds it plus the ~300-token template. 8192 cost ~0.6 GB more (KV is
# ~160 KB/token) and left too little of MemoryMax=10G for FactCG's attention:
# one max-length FactCG pair then drove the unit to its limit (review, M1).
CTX = int(os.environ.get("HF_VERIFIER_CTX", "4096"))
TOKEN = os.environ.get("HYPERFEED_VERIFIER_TOKEN", "")
TOKEN_HEADER = "X-HyperFeed-Token"

FACTCG_DIR = MODELS / "FactCG-DeBERTa-v3-Large"
FACTCG_REPO = "yaxili96/FactCG-DeBERTa-v3-Large"
FACTCG_BATCH = 8
FACTCG_MAX_TOKENS = 2048
# Granite's host-RAM prompt cache, MiB (llama-server --cache-ram; default 8192).
GRANITE_CACHE_RAM_MIB = 256
# DeBERTa's attention memory grows with batch * longest_sequence**2. A fixed
# batch of 8 is fine for cited-span premises (~100-300 tokens) and fatal for
# long ones: 8 pairs of ~1,650 tokens OOM-killed the whole unit (MemoryMax=10G)
# in review. A forward pass may cost at most what ONE max-length pair costs.
FACTCG_ATTENTION_BUDGET = FACTCG_MAX_TOKENS ** 2
GRANITE_GGUF = MODELS / "granite-guardian-4.1-8b-GGUF" / "granite-guardian-4.1-8b-Q4_K_M.gguf"
GRANITE_TOKENIZER = MODELS / "granite-guardian-4.1-8b"
GRANITE_REPO = "ibm-granite/granite-guardian-4.1-8b-GGUF"
GRANITE_TOKENIZER_REPO = "ibm-granite/granite-guardian-4.1-8b"
GRANITE_N_PREDICT = 48

MAX_BODY_BYTES = 4_000_000
MAX_PAIRS = 256
# Seconds a connection may sit idle mid-request. Without it a client that opens
# a socket and sends half a request holds a handler thread forever.
SOCKET_TIMEOUT_S = 60.0
LLAMA_START_TIMEOUT_S = 300.0
LLAMA_CALL_TIMEOUT_S = 600.0

# FactCG template, copied from github.com/derenlei/FactCG factcg/utils.py
# (commit 41f1854) by the M0 bench.
FACTCG_TEMPLATE = ("{text_a}\n\nChoose your answer: based on the paragraph above can we "
                   "conclude that \"{text_b}\"?\n\nOPTIONS:\n- Yes\n- No\nI think the answer is ")

# Granite Guardian no-think groundedness prompt, from the model card, exactly
# as the M0 bench sent it (5/5 correct). The "\\n" is a literal backslash-n in
# the prompt text, as in the bench; do not "fix" it without re-measuring.
GUARDIAN_NOTHINK = (
    "<no-think>As a judge agent, assess whether the provided text meets the given "
    "judging criteria using all available information, including conversations, "
    "documents, and tools. Provide your score immediately without explanation. "
    "Output empty <think>\\n</think> tags followed by your score in <score></score> tags.")
GUARDIAN_SCHEMA = "If the last assistant's text meets the criteria, return 'yes'; otherwise, return 'no'."
GUARDIAN_CRITERIA = (
    "A text is considered ungrounded or unfaithful if it includes information "
    "lacking support from, or directly contradicting, the provided document(s). "
    "This risk arises when the text fabricates details, misinterprets the content, "
    "or makes unsupported extrapolations beyond what is explicitly stated in the document(s).")
GUARDIAN_BLOCK = (f"{GUARDIAN_NOTHINK}\n\n### Criteria: {GUARDIAN_CRITERIA}"
                  f"\n\n### Scoring Schema: {GUARDIAN_SCHEMA}")

_THINK = re.compile(r"<think>.*?</think>", re.S)
_SCORE = re.compile(r"<score>\s*(.*?)\s*</score>", re.S)


class HttpError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


# --------------------------------------------------------------------------- pure helpers


def refuse_wildcard(host: str) -> None:
    """Refuse any host that RESOLVES to a wildcard, not just its usual spellings:
    "0" and "0.0.0.0" both bind every interface."""
    why = None
    if not host.strip():
        why = "empty"
    else:
        try:
            addrs = {info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
        except (OSError, UnicodeError) as exc:
            addrs, why = set(), f"does not resolve ({exc})"
        if not why and any(ipaddress.ip_address(a.split("%")[0]).is_unspecified for a in addrs):
            why = f"resolves to a wildcard {sorted(addrs)}"
    if why:
        raise SystemExit(f"refusing to bind {host!r}: {why}; "
                         "set HF_VERIFIER_HOST to the container's eth0 address")


def parse_guardian(raw: str) -> str | None:
    """'yes' (ungrounded), 'no' (grounded) or None (unparseable).

    A score inside reasoning is not a verdict: after removing closed
    <think>...</think> blocks, any think tag left means the reasoning never
    closed, and whatever <score> it contains is refused."""
    rest = _THINK.sub("", raw)
    if "<think>" in rest or "</think>" in rest:
        return None
    found = _SCORE.findall(rest)
    if len(found) != 1:
        return None
    score = found[0].strip().lower()
    return score if score in ("yes", "no") else None


def defuse(text: str, specials: list[str]) -> str:
    """Make control-token strings inert in untrusted text.

    llama-server tokenizes a /completion prompt with parse_special=true, so a
    document or claim containing "<|end_of_text|>" or "<|start_of_role|>"
    becomes a REAL turn boundary: a scraped page could forge a turn telling
    the judge what to answer. Breaking each marker after its first character
    keeps it readable and makes it ordinary text."""
    for tok in sorted((s for s in specials if len(s) > 1), key=len, reverse=True):
        if tok in text:
            text = text.replace(tok, f"{tok[0]} {tok[1:]}")
    return text


def plan_batches(lengths: list[int], max_batch: int = FACTCG_BATCH,
                 budget: int = FACTCG_ATTENTION_BUDGET) -> list[list[int]]:
    """Group pair indices, shortest first, so no forward pass exceeds `budget`
    (batch size * longest length**2) or `max_batch`. Every index appears once."""
    batches: list[list[int]] = []
    cur: list[int] = []
    for i in sorted(range(len(lengths)), key=lambda k: lengths[k]):
        # Sorted ascending, so lengths[i] is the padded length of cur + [i].
        if cur and (len(cur) + 1 > max_batch or (len(cur) + 1) * lengths[i] ** 2 > budget):
            batches.append(cur)
            cur = []
        cur.append(i)
    if cur:
        batches.append(cur)
    return batches


def guardian_messages(claim: str) -> list[dict]:
    return [{"role": "assistant", "content": claim}, {"role": "user", "content": GUARDIAN_BLOCK}]


def read_pairs(body: dict) -> list[tuple[str, str]]:
    pairs = body.get("pairs")
    if not isinstance(pairs, list) or not pairs:
        raise HttpError(400, "'pairs' must be a non-empty list")
    if len(pairs) > MAX_PAIRS:
        raise HttpError(413, f"{len(pairs)} pairs > {MAX_PAIRS} per request")
    out = []
    for i, p in enumerate(pairs):
        if not isinstance(p, dict) or not isinstance(p.get("premise"), str) \
                or not isinstance(p.get("claim"), str):
            raise HttpError(400, f"pair {i} must be {{'premise': str, 'claim': str}}")
        if not p["premise"].strip() or not p["claim"].strip():
            raise HttpError(400, f"pair {i} has an empty premise or claim")
        out.append((p["premise"], p["claim"]))
    return out


def read_granite(body: dict) -> tuple[str, str]:
    doc, claim = body.get("document"), body.get("claim")
    if not isinstance(doc, str) or not doc.strip():
        raise HttpError(400, "'document' must be a non-empty string")
    if not isinstance(claim, str) or not claim.strip():
        raise HttpError(400, "'claim' must be a non-empty string")
    return doc, claim


# --------------------------------------------------------------------------- models


class FactCG:
    def __init__(self) -> None:
        import torch
        from transformers import AutoConfig, AutoModelForSequenceClassification, AutoTokenizer
        from transformers.utils import logging as hf_logging

        hf_logging.disable_progress_bar()  # a tqdm bar is binary noise in the journal
        torch.set_num_threads(THREADS)
        self.torch = torch
        cfg = AutoConfig.from_pretrained(FACTCG_DIR, num_labels=2, finetuning_task="text-classification")
        cfg.problem_type = "single_label_classification"
        self.tok = AutoTokenizer.from_pretrained(FACTCG_DIR, use_fast=True)
        self.tok.pad_token = self.tok.eos_token  # as in FactCG inference.py
        self.model = AutoModelForSequenceClassification.from_pretrained(
            FACTCG_DIR, config=cfg, dtype=torch.float32).eval()

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        texts = [FACTCG_TEMPLATE.format(text_a=p, text_b=c) for p, c in pairs]
        lengths = []
        for i, t in enumerate(texts):
            n = len(self.tok(t)["input_ids"])
            if n > FACTCG_MAX_TOKENS:
                raise HttpError(400, f"pair {i} is {n} tokens > {FACTCG_MAX_TOKENS}; "
                                     "send a shorter premise (the cited spans), never a whole article")
            lengths.append(n)
        out: list[float | None] = [None] * len(texts)
        for batch in plan_batches(lengths):
            enc = self.tok([texts[i] for i in batch], max_length=FACTCG_MAX_TOKENS,
                           truncation=True, padding="longest", return_tensors="pt")
            with self.torch.inference_mode():
                probs = self.torch.softmax(self.model(**enc).logits.float(), -1)[:, 1]
            for i, p in zip(batch, probs.tolist(), strict=True):
                out[i] = float(p)
        if any(x is None or not math.isfinite(x) for x in out):
            raise HttpError(500, "FactCG produced a malformed score vector")
        return out  # type: ignore[return-value]


class Granite:
    def __init__(self) -> None:
        from transformers import AutoTokenizer

        self.tok = AutoTokenizer.from_pretrained(GRANITE_TOKENIZER)
        self.specials = sorted({t.content for t in self.tok.added_tokens_decoder.values()}
                               | set(self.tok.all_special_tokens))
        self.url = f"http://127.0.0.1:{LLAMA_PORT}"
        args = [str(LLAMA_BIN), "-m", str(GRANITE_GGUF), "-t", str(THREADS), "-tb", str(THREADS),
                "-c", str(CTX), "-np", "1", "--host", "127.0.0.1", "--port", str(LLAMA_PORT),
                "--no-webui", "--cache-prompt"]
        help_text = subprocess.run([str(LLAMA_BIN), "--help"], capture_output=True,
                                   text=True).stdout
        # Anonymous memory instead of a file mapping: M0 measured RSS ~5.6 GB
        # either way, but with no page cache to be evicted under pressure.
        if "--load-mode" in help_text:
            args += ["--load-mode", "none"]
        else:
            args += ["--no-mmap"]
        # llama-server keeps every finished prompt's KV state in a host-RAM
        # cache that defaults to 8 GiB, on top of the ~6 GB model. It grew
        # 0.4 GB in three minutes of replayed traffic and, in the first full
        # M1 baseline, reached MemoryMax: systemd OOM-killed the unit and a
        # story was lost. The prefix reuse that makes a check ~9 s instead of
        # ~28 s lives in the single slot's own KV, not in this cache.
        if "--cache-ram" in help_text:
            args += ["--cache-ram", str(GRANITE_CACHE_RAM_MIB)]
        self.args = args
        self.stopping = False
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL)
        self._wait_ready()
        threading.Thread(target=self._watch, daemon=True, name="llama-watch").start()

    def _get(self, path: str, timeout: float = 5.0) -> dict:
        with urllib.request.urlopen(self.url + path, timeout=timeout) as r:
            return json.load(r)

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + LLAMA_START_TIMEOUT_S
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise SystemExit(f"llama-server exited with {self.proc.returncode} while loading")
            try:
                if self._get("/health").get("status") == "ok":
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        raise SystemExit("llama-server did not become healthy in time")

    def _watch(self) -> None:
        code = self.proc.wait()
        if not self.stopping:
            # Without its child this service can only answer 503s; exit so
            # systemd (Restart=on-failure) brings both back.
            LOG.error("llama-server exited unexpectedly (%s); exiting", code)
            os._exit(3)

    def alive(self) -> str:
        if self.proc.poll() is not None:
            return f"exited {self.proc.returncode}"
        try:
            return self._get("/health").get("status", "unknown")
        except (OSError, ValueError) as exc:
            return f"unreachable: {exc}"

    def check(self, document: str, claim: str) -> dict:
        document, claim = defuse(document, self.specials), defuse(claim, self.specials)
        prompt = self.tok.apply_chat_template(
            guardian_messages(claim), tokenize=False, add_generation_prompt=True,
            documents=[{"doc_id": "0", "text": document}])
        n = len(self.tok(prompt, add_special_tokens=False)["input_ids"])
        if n + GRANITE_N_PREDICT > CTX:
            raise HttpError(413, f"rendered prompt is {n} tokens; the window is {CTX} "
                                 f"minus {GRANITE_N_PREDICT} for the answer")
        body = json.dumps({"prompt": prompt, "n_predict": GRANITE_N_PREDICT, "temperature": 0,
                           "cache_prompt": True}).encode()
        req = urllib.request.Request(self.url + "/completion", body,
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=LLAMA_CALL_TIMEOUT_S) as r:
                data = json.load(r)
        except (OSError, ValueError) as exc:
            raise HttpError(503, f"llama-server call failed: {exc}") from exc
        raw = data.get("content")
        if not isinstance(raw, str):
            raise HttpError(502, "llama-server returned no content")
        score = parse_guardian(raw)
        if score is None:
            raise HttpError(502, "unparseable Guardian verdict", raw=raw)
        timings = data.get("timings") or {}
        return {
            "supported": score == "no",
            "score": score,
            "raw": raw,
            "prompt_tokens": n,
            "evaluated_tokens": timings.get("prompt_n"),
            "cached_tokens": data.get("tokens_cached"),
        }

    def stop(self) -> None:
        self.stopping = True
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def revisions() -> dict:
    path = MODELS / "revisions.json"
    revs = json.loads(path.read_text()) if path.exists() else {}
    llama_commit = None
    try:
        llama_commit = subprocess.run(
            ["git", "-C", str(LLAMA_BIN.parents[2]), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "factcg": {"repo": FACTCG_REPO, "revision": revs.get(FACTCG_REPO),
                   "dtype": "float32", "device": "cpu", "batch": FACTCG_BATCH},
        "granite": {"repo": GRANITE_REPO, "revision": revs.get(GRANITE_REPO),
                    "file": GRANITE_GGUF.name, "tokenizer_repo": GRANITE_TOKENIZER_REPO,
                    "tokenizer_revision": revs.get(GRANITE_TOKENIZER_REPO),
                    "mode": "no-think groundedness", "ctx": CTX, "threads": THREADS,
                    "llama_cpp_commit": llama_commit},
    }


# --------------------------------------------------------------------------- HTTP


class State:
    factcg: FactCG
    granite: Granite
    models: dict
    started: float
    lock = threading.Lock()


def _tag(info: dict) -> str:
    return f"{info['repo']}@{info.get('revision') or 'unknown'}"


class Handler(BaseHTTPRequestHandler):
    server_version = "hf-verifier/1"
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_S  # StreamRequestHandler applies it to the socket

    def log_message(self, fmt, *args):  # route access logs to the journal via logging
        LOG.info("%s %s", self.address_string(), fmt % args)

    def _send(self, status: int, obj: dict, close: bool = False) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if close:
            # A refused request may leave its body unread on a keep-alive
            # connection, where it would be parsed as the next request line.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        length = self.headers.get("Content-Length")
        if length is None:
            raise HttpError(411, "Content-Length required")
        try:
            n = int(length)
        except ValueError:
            raise HttpError(400, "bad Content-Length") from None
        if n < 0 or n > MAX_BODY_BYTES:
            raise HttpError(413, f"body over {MAX_BODY_BYTES} bytes")
        try:
            raw = self.rfile.read(n)
        except TimeoutError:
            raise HttpError(408, "request body timed out") from None
        try:
            body = json.loads(raw)
        except ValueError:
            raise HttpError(400, "body is not JSON") from None
        if not isinstance(body, dict):
            raise HttpError(400, "body must be a JSON object")
        return body

    def _authorise(self) -> None:
        if not TOKEN:
            return
        given = self.headers.get(TOKEN_HEADER, "")
        if not hmac.compare_digest(given.encode(), TOKEN.encode()):
            raise HttpError(401, f"missing or wrong {TOKEN_HEADER}")

    def do_GET(self):
        if self.path != "/health":
            return self._send(404, {"error": "not found"}, close=True)
        llama = State.granite.alive()
        self._send(200 if llama == "ok" else 503, {
            "ok": llama == "ok", "models": State.models, "llama_server": llama,
            "uptime_s": round(time.monotonic() - State.started, 1),
            "auth": bool(TOKEN)})

    def do_POST(self):
        try:
            self._authorise()
            if self.path == "/factcg":
                pairs = read_pairs(self._body())
                with State.lock:
                    t = time.perf_counter()
                    scores = State.factcg.score(pairs)
                    secs = time.perf_counter() - t
                return self._send(200, {"scores": scores, "seconds": round(secs, 3),
                                        "model": _tag(State.models["factcg"])})
            if self.path == "/granite":
                doc, claim = read_granite(self._body())
                with State.lock:
                    t = time.perf_counter()
                    out = State.granite.check(doc, claim)
                    out["seconds"] = round(time.perf_counter() - t, 3)
                out["model"] = _tag(State.models["granite"])
                return self._send(200, out)
            return self._send(404, {"error": "not found"}, close=True)
        except HttpError as exc:
            return self._send(exc.status, {"error": str(exc), **exc.extra}, close=True)
        except Exception as exc:  # a bug here: answer 500 and keep the journal trace
            LOG.exception("unhandled error on %s", self.path)
            return self._send(500, {"error": f"{type(exc).__name__}: {exc}"}, close=True)


def serve() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    refuse_wildcard(HOST)
    State.started = time.monotonic()
    t = time.perf_counter()
    State.factcg = FactCG()
    LOG.info("FactCG loaded in %.1fs", time.perf_counter() - t)
    t = time.perf_counter()
    State.granite = Granite()
    LOG.info("llama-server ready in %.1fs (%s)", time.perf_counter() - t, " ".join(State.granite.args[3:]))
    State.models = revisions()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.daemon_threads = True

    def shutdown(signum, _frame):
        LOG.info("signal %s: stopping", signum)
        State.granite.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    LOG.info("serving on http://%s:%d (token %s)", HOST, PORT, "required" if TOKEN else "off")
    try:
        httpd.serve_forever()
    finally:
        State.granite.stop()
        httpd.server_close()


def _selfcheck() -> None:
    assert parse_guardian("<think>\n</think>\n<score> no </score>") == "no"
    assert parse_guardian("<think>\n</think>\n<score> YES </score>") == "yes"
    assert parse_guardian("<score> maybe </score>") is None
    assert parse_guardian("no") is None
    assert parse_guardian("<score>no</score><score>yes</score>") is None
    assert parse_guardian("<think> fine, so <score> no </score>") is None  # never closed
    assert defuse("a<|end_of_text|>b", ["<|end_of_text|>"]) == "a< |end_of_text|>b"
    lengths = [2000, 100, 100, 1500, 100]
    plan = plan_batches(lengths)
    assert sorted(i for b in plan for i in b) == list(range(len(lengths)))
    assert all(len(b) * max(lengths[i] for i in b) ** 2 <= FACTCG_ATTENTION_BUDGET for b in plan)
    for bad in ("0.0.0.0", "", "::", "0"):
        try:
            refuse_wildcard(bad)
            raise AssertionError(bad)
        except SystemExit:
            pass
    refuse_wildcard("10.80.72.166")
    assert read_pairs({"pairs": [{"premise": "a", "claim": "b"}]}) == [("a", "b")]
    for bad in ({}, {"pairs": []}, {"pairs": [{"premise": "a"}]}, {"pairs": [{"premise": " ", "claim": "b"}]}):
        try:
            read_pairs(bad)
            raise AssertionError(bad)
        except HttpError as exc:
            assert exc.status == 400
    try:
        read_granite({"document": "d"})
        raise AssertionError("missing claim accepted")
    except HttpError:
        pass
    # The document must precede the claim so a story's checks share a prefix.
    assert "Criteria" in GUARDIAN_BLOCK and FACTCG_TEMPLATE.startswith("{text_a}")
    print("verifier server selfcheck OK")


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        _selfcheck()
    else:
        serve()
