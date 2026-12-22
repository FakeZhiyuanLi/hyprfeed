"""The owner's labelling page: one claim at a time, judged against its source.

A stdlib HTTP app (no dependencies) over hyperfeed.eval.labels, which owns the
queue and the answers. It binds to ms1's TAILNET address only (or loopback),
never 0.0.0.0 or a LAN address: the queue holds copyrighted article text and
the page writes labels. It also answers only to the host names it was started
for, so a page elsewhere cannot DNS-rebind its own name onto this address and
read the queue or post labels from the owner's browser.

    uv run python -m services.labeller.server                 # serve the queue
    uv run python -m services.labeller.server --build-from RUN_DIR [--limit 200]
    uv run python -m services.labeller.server --calibrate     # score the verdicts
    uv run python -m services.labeller.server --selftest      # in-memory check

The model verdicts are behind a "show model" toggle, closed by default: an
owner who sees "refused" first is labelling the model, not the claim.

Routes: GET /  (next item, or ?item=ID to change an answer), POST /label,
GET /progress.json, GET /calibrate.json, GET /healthz.
"""

from __future__ import annotations

import argparse
import html
import io
import ipaddress
import json
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from hyperfeed.eval import labels

DEFAULT_PORT = 8765
HOMELAB_PREVIEW = Path.home() / ".local/bin/homelab-preview"
MAX_BODY_BYTES = 64 * 1024
WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]", "*"})
TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")      # Tailscale's CGNAT range
REQUEST_TIMEOUT_SECONDS = 30   # an idle socket (a browser preconnect) must not hold a thread forever
_RECORD_LOCK = threading.Lock()  # threaded server; one writer to labels.jsonl at a time
BUTTONS = (("supported", "Supported", "1"), ("unsupported", "Unsupported", "2"),
           ("judgment", "Judgment", "3"), ("skip", "Skip", "4"))

CSS = """
:root{color-scheme:light dark;--fg:#1b1b1f;--bg:#fafaf7;--muted:#5d5d66;--line:#d8d8d0;
--mark:#fff1a8;--focus:#1f5fd1;--card:#ffffff}
@media (prefers-color-scheme:dark){:root{--fg:#ececf0;--bg:#16161a;--muted:#a4a4ae;
--line:#3a3a42;--mark:#5a4b00;--focus:#7fb0ff;--card:#1f1f25}}
*{box-sizing:border-box}
body{margin:0;font:17px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--fg);background:var(--bg)}
main,header,footer{max-width:46rem;margin:0 auto;padding:0 1rem}
header{display:flex;gap:1rem;align-items:center;justify-content:space-between;padding-top:1rem}
header progress{flex:1;height:.6rem}
.count{font-variant-numeric:tabular-nums;font-weight:600}
.prev{color:var(--muted);margin:1.2rem 0 .3rem;font-size:.95rem}
.claim{font-size:1.6rem;line-height:1.3;margin:.2rem 0 1.2rem;font-weight:650}
h2{font-size:1rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);margin:1.2rem 0 .4rem}
ol.evidence{list-style:none;padding:0;margin:0;border:1px solid var(--line);border-radius:.5rem;background:var(--card)}
ol.evidence li{padding:.6rem .8rem;border-top:1px solid var(--line)}
ol.evidence li:first-child{border-top:0}
ol.evidence li.cited{background:var(--mark)}
.sid{display:inline-block;min-width:2.4rem;color:var(--muted);font-variant-numeric:tabular-nums}
.badge{font-size:.75rem;font-weight:700;text-transform:uppercase;margin-left:.4rem;border:1px solid currentColor;border-radius:.3rem;padding:0 .25rem}
form{margin-top:1.2rem}
label{display:block;font-weight:600;margin-bottom:.3rem}
textarea{width:100%;min-height:3rem;font:inherit;padding:.5rem;border:1px solid var(--line);border-radius:.4rem;background:var(--card);color:var(--fg)}
.buttons{display:grid;grid-template-columns:repeat(4,1fr);gap:.5rem;margin-top:.8rem}
@media (max-width:34rem){.buttons{grid-template-columns:1fr 1fr}}
button{font:inherit;font-weight:650;padding:.9rem .5rem;border-radius:.5rem;border:2px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer;min-height:3rem}
button[aria-pressed=true]{border-color:var(--focus)}
button kbd{display:block;font-size:.75rem;color:var(--muted);font-weight:400}
button:focus-visible,textarea:focus-visible,summary:focus-visible,a:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
details{margin:1.4rem 0;border:1px dashed var(--line);border-radius:.5rem;padding:.5rem .8rem}
summary{cursor:pointer;font-weight:600}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:.6rem 0 0}
dt{color:var(--muted)} dd{margin:0;overflow-wrap:anywhere}
footer{color:var(--muted);font-size:.9rem;padding-bottom:2rem}
.flash{padding:.5rem .8rem;border-left:4px solid var(--focus);background:var(--card);margin-top:1rem}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
"""

JS = """
document.addEventListener('keydown', function (e) {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest('textarea, input, select')) return;
  if (e.key === 'm') { var d = document.getElementById('model'); if (d) { d.open = !d.open; } return; }
  var b = document.querySelector('button[data-key="' + e.key + '"]');
  if (b) { e.preventDefault(); b.click(); }
});
"""


def _e(text) -> str:
    return html.escape("" if text is None else str(text))


def _page(title: str, body: str) -> str:
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{_e(title)}</title><style>{CSS}</style></head><body>{body}"
            f"<script>{JS}</script></body></html>")


def _header(prog: dict) -> str:
    done, total = prog["labelled"], prog["total"]
    return (f"<header><span class=count aria-live=polite>{done} / {total}</span>"
            f"<progress max='{max(total, 1)}' value='{done}' aria-label='Labelled {done} of {total}'>"
            f"</progress></header>")


def _model_panel(item: dict) -> str:
    m = item.get("model") or {}
    score = m.get("factcg")
    rows = [
        ("Reader", json.dumps(m.get("reader"), ensure_ascii=False)),
        ("Checks it overruled", ", ".join(m.get("cleared") or []) or "none"),
        ("Final", json.dumps(m.get("final"), ensure_ascii=False)),
        ("FactCG (older runs)", "none" if score is None else f"{score:.3f}"),
        ("Granite (older runs)", json.dumps(m.get("granite"), ensure_ascii=False)),
        ("Standalone rewrite (older runs)", item.get("decontext") or "none"),
        ("Scored claim (older runs)", item.get("scored_claim") or "none"),
        ("Sampled as", f"{item.get('stratum', '?')} (packet {item.get('packet_id')})"),
    ]
    cells = "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in rows)
    return (f"<details id=model><summary>Show model verdicts <kbd>m</kbd></summary>"
            f"<dl>{cells}</dl></details>")


def render_item(item: dict, prog: dict, *, current: dict | None = None, last: dict | None = None,
                flash: str = "") -> str:
    """The page for one item. `current` is its existing label, when changing one."""
    ev = []
    for e in item["evidence"]:
        badge = "<span class=badge>cited</span>" if e["cited"] else ""
        ev.append(f"<li class='{'cited' if e['cited'] else ''}'><span class=sid>[{_e(e['id'])}]</span>"
                  f"{'<mark>' if e['cited'] else ''}{_e(e['text'])}{'</mark>' if e['cited'] else ''}"
                  f"{badge}</li>")
    chosen = (current or {}).get("label")
    buttons = "".join(
        f"<button type=submit name=label value={value} data-key={key} "
        f"aria-pressed={'true' if value == chosen else 'false'} aria-keyshortcuts={key}>"
        f"{name}<kbd>{key}</kbd></button>" for value, name, key in BUTTONS)
    previous = (f"<p class=prev><span class=sr>Line before: </span>Before: {_e(item['previous'])}</p>"
                if item.get("previous") else "<p class=prev>First line of the story.</p>")
    last_html = ""
    if last and last.get("item_id") != item["item_id"]:
        last_html = (f"<p>Last: <q>{_e(last.get('claim', '')[:80])}</q> labelled {_e(last['label'])}. "
                     f"<a href='/?item={_e(last['item_id'])}'>Change</a></p>")
    note = _e((current or {}).get("note", ""))
    body = (
        _header(prog)
        + "<main>"
        + (f"<p class=flash role=status>{_e(flash)}</p>" if flash else "")
        + previous
        + f"<h1 class=claim id=claim>{_e(item['claim'])}</h1>"
        + "<section aria-labelledby=ev-h><h2 id=ev-h>Source sentences (cited ones highlighted)</h2>"
        + f"<ol class=evidence>{''.join(ev)}</ol></section>"
        + "<form method=post action=/label aria-labelledby=claim>"
        + f"<input type=hidden name=item_id value='{_e(item['item_id'])}'>"
        + f"<label for=note>Note (optional)</label><textarea id=note name=note rows=2>{note}</textarea>"
        + f"<div class=buttons role=group aria-label='Label this claim'>{buttons}</div></form>"
        + _model_panel(item)
        + "</main><footer>"
        + last_html
        + "<p>Keys: 1 Supported, 2 Unsupported, 3 Judgment, 4 Skip, m toggles the model panel. "
          "See docs/labelling.md for what each label means.</p></footer>"
    )
    return _page(f"Label {prog['labelled']} / {prog['total']}", body)


def render_done(prog: dict, last: dict | None = None) -> str:
    counts = ", ".join(f"{prog[k]} {k}" for k in labels.LABELS)
    change = (f"<p><a href='/?item={_e(last['item_id'])}'>Change the last answer</a></p>" if last else "")
    body = (_header(prog) + "<main><h1 class=claim>Nothing left to label.</h1>"
            f"<p>{_e(counts)}.</p>{change}"
            "<p><a href='/calibrate.json'>The verdicts against your labels (JSON)</a></p></main>")
    return _page("Labelling done", body)


def _last_answer() -> dict | None:
    recs = labels.read_labels()
    if not recs:
        return None
    rec = dict(recs[-1])
    item = labels.get_item(rec["item_id"])
    rec["claim"] = item["claim"] if item else ""
    return rec


class LabellerHandler(BaseHTTPRequestHandler):
    server_version = "HyperFeedLabeller/0.1"
    timeout = REQUEST_TIMEOUT_SECONDS

    def log_message(self, fmt: str, *args) -> None:  # one terse line per request
        sys.stderr.write(f"labeller {self.command} {self.path} {args[1] if len(args) > 1 else ''}\n")

    def _send(self, status: int, body: str | bytes, ctype: str = "text/html; charset=utf-8",
              headers: dict | None = None) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "form-action 'self'; frame-ancestors 'none'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, obj) -> None:
        self._send(200, json.dumps(obj, indent=1, ensure_ascii=False), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        """The Host header names one of the server's own names. Fails closed:
        a server with no allowlist answers nobody."""
        allowed = getattr(self.server, "allowed_hosts", None) or frozenset()
        host = urlsplit("//" + self.headers.get("Host", "")).hostname
        return bool(host) and host.lower() in allowed

    def _refuse_host(self) -> None:
        self._send(421, _page("Wrong host", "<main><h1>Not served under this host name</h1></main>"))

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._refuse_host()
        url = urlsplit(self.path)
        if url.path == "/healthz":
            return self._send(200, "ok\n", "text/plain; charset=utf-8")
        if url.path == "/progress.json":
            return self._json(labels.progress())
        if url.path == "/calibrate.json":
            return self._json(labels.calibrate())
        if url.path != "/":
            return self._send(404, _page("Not found", "<main><h1>Not found</h1></main>"))
        query = parse_qs(url.query)
        prog, last = labels.progress(), _last_answer()
        wanted = query.get("item", [""])[0]
        if wanted:
            item = labels.get_item(wanted)
            if item is None:
                return self._send(404, _page("Not found", "<main><h1>No such item</h1></main>"))
            current = labels.latest_labels().get(wanted)
            return self._send(200, render_item(item, prog, current=current, last=last,
                                               flash="Changing an earlier answer." if current else ""))
        item = labels.next_item()
        if item is None:
            return self._send(200, render_done(prog, last))
        return self._send(200, render_item(item, prog, last=last))

    do_HEAD = do_GET

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return origin is None
        return urlsplit(origin).netloc == self.headers.get("Host", "")

    def do_POST(self) -> None:
        if not self._host_ok():
            return self._refuse_host()
        if urlsplit(self.path).path != "/label":
            return self._send(404, _page("Not found", "<main><h1>Not found</h1></main>"))
        if not self._same_origin():
            return self._send(403, _page("Forbidden", "<main><h1>Cross-origin post refused</h1></main>"))
        raw_length = (self.headers.get("Content-Length") or "0").strip()
        if not raw_length.isdigit():
            # int() would crash the handler on "abc"; "-1" would read to EOF and hang.
            return self._send(400, _page("Bad request", "<main><h1>Bad Content-Length</h1></main>"))
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            return self._send(413, _page("Too large", "<main><h1>Request too large</h1></main>"))
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
        field = lambda k: form.get(k, [""])[0]  # noqa: E731
        try:
            with _RECORD_LOCK:
                labels.record(field("item_id"), field("label"), field("note"))
        # Only the two refusals record() means. A bare KeyError or ValueError
        # (a malformed queue line, a corrupt file) is a bug and must surface.
        except (labels.UnknownItem, labels.BadLabel) as exc:
            return self._send(400, _page("Bad request", f"<main><h1>Not recorded</h1><p>{_e(exc)}</p>"
                                                        "<p><a href='/'>Back</a></p></main>"))
        self._send(303, "", headers={"Location": "/"})


# ------------------------------------------------------------------ in-memory calls

class _MemorySocket:
    """Enough of a socket for StreamRequestHandler: reads a canned request,
    collects the reply. Lets tests and --selftest drive the real handler."""

    def __init__(self, data: bytes):
        self._in = io.BytesIO(data)
        self.out = bytearray()

    def makefile(self, mode: str, *args, **kwargs):
        return self._in

    def sendall(self, data) -> None:
        self.out += bytes(data)

    def settimeout(self, value) -> None:   # StreamRequestHandler.setup() applies the handler timeout
        pass


class _NoServer:
    server_name, server_port = "memory", 0
    allowed_hosts = frozenset({"memory"})


def call(method: str, path: str, body: bytes = b"", headers: dict | None = None) -> tuple[int, dict, bytes]:
    """Run one request through LabellerHandler with no socket: (status, headers, body)."""
    hdrs = {"Host": "memory", **(headers or {})}
    if body:
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        hdrs["Content-Length"] = str(len(body))
    raw = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    sock = _MemorySocket(raw.encode() + body)
    LabellerHandler(sock, ("127.0.0.1", 0), _NoServer())
    head, _, payload = bytes(sock.out).partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split()[1])
    out_headers = {k.lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    return status, out_headers, payload


# ------------------------------------------------------------------ entry point

def check_bind_host(host: str) -> str | None:
    """None when `host` may be bound, else why not. Every address the name
    resolves to must be loopback or in the tailnet range: a string blacklist
    let "0" through, which binds every interface just like 0.0.0.0."""
    if host in WILDCARD_HOSTS:
        return f"refusing to bind {host!r}: bind the tailnet address only"
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
    except OSError as exc:
        return f"cannot resolve {host!r}: {exc}"
    for a in sorted(addrs):
        ip = ipaddress.ip_address(a)
        if ip.is_unspecified or not (ip.is_loopback or ip in TAILNET_V4):
            return f"refusing to bind {host!r} ({a}): only a tailnet (100.64.0.0/10) or loopback address"
    return None


def allowed_hosts(host: str, url: str, extra: list[str] | tuple[str, ...] = ()) -> frozenset[str]:
    """Host names the page answers to: the bound address, the printed URL's
    name and its first label (MagicDNS short name), plus any --allow-host."""
    names = {host, *extra}
    name = urlsplit(url).hostname
    if name:
        names |= {name, name.split(".")[0]}
    return frozenset(n.lower() for n in names if n)


def make_server(host: str, port: int, hosts: frozenset[str]) -> ThreadingHTTPServer:
    # Threaded: a browser that opens a connection and sends nothing (Chrome's
    # preconnect) blocked the single-threaded server for every other request.
    httpd = ThreadingHTTPServer((host, port), LabellerHandler)
    httpd.daemon_threads = True
    httpd.allowed_hosts = hosts
    return httpd


def tailnet_host() -> str:
    out = subprocess.run([str(HOMELAB_PREVIEW), "host"], capture_output=True, text=True, timeout=15, check=True)
    return out.stdout.strip()


def public_url(host: str, port: int) -> str:
    try:
        out = subprocess.run([str(HOMELAB_PREVIEW), "url", str(port)], capture_output=True, text=True,
                             timeout=15, check=True)
        if out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return f"http://{host}:{port}/"


def _selftest() -> None:
    import tempfile

    from hyperfeed import config
    from hyperfeed.storage import files

    with tempfile.TemporaryDirectory() as tmp:
        config.EVAL_DIR = Path(tmp)
        item = {"item_id": "abc123", "packet_id": "p1", "claim": "The <rover> landed on Tuesday.",
                "previous": "", "decontext": None, "cited_ids": [2], "stratum": "easy", "weight": 1.0,
                "evidence": [{"id": 1, "text": "Launch was in May.", "cited": False},
                             {"id": 2, "text": "The rover landed on Tuesday.", "cited": True}],
                "model": {"factcg": 0.8, "granite": None, "final": "supported"}}
        files.append_jsonl(labels.queue_path(), item)
        status, _, page = call("GET", "/")
        assert status == 200 and b"The &lt;rover&gt; landed" in page and b"<mark>The rover" in page, page[:300]
        assert b"0 / 1" in page
        status, hdrs, _ = call("POST", "/label", b"item_id=abc123&label=supported&note=")
        assert status == 303 and hdrs["location"] == "/", (status, hdrs)
        status, _, page = call("POST", "/label", b"item_id=abc123&label=supported",
                               {"Origin": "http://evil.example"})
        assert status == 403
        assert call("GET", "/", headers={"Host": "evil.example:8765"})[0] == 421
        assert check_bind_host("0") and check_bind_host("0.0.0.0") and not check_bind_host("127.0.0.1")
        status, _, page = call("GET", "/")
        assert b"Nothing left" in page and b"1 / 1" in page
        assert labels.progress()["supported"] == 1
    print("labeller server OK")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m services.labeller.server", description=__doc__.split("\n")[0])
    ap.add_argument("--host", help="address to bind (default: ms1's tailnet address from homelab-preview)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="another host name the page may be reached by (repeatable)")
    ap.add_argument("--build-from", type=Path, metavar="RUN_DIR", help="append items from a harness run, then exit")
    ap.add_argument("--add-deleted-from", type=Path, metavar="RUN_DIR",
                    help="append every claim the verifier deleted in a harness run, then exit")
    ap.add_argument("--agreement", type=Path, metavar="SIDE_FILE",
                    help="compare the owner's answers with another labeller's side file, then exit")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--calibrate", action="store_true", help="score the stored verdicts against the labels as JSON, then exit")
    ap.add_argument("--selftest", action="store_true", help="render and post in memory, then exit")
    args = ap.parse_args(argv)
    if args.selftest:
        _selftest()
        return 0
    if args.build_from:
        added = labels.build_queue(args.build_from, limit=args.limit, seed=args.seed)
        print(f"queued {added} new items -> {labels.queue_path()}; progress {labels.progress()}")
        return 0
    if args.add_deleted_from:
        added = labels.add_deleted(args.add_deleted_from, seed=args.seed)
        print(f"queued {added} deleted claims -> {labels.queue_path()}; progress {labels.progress()}")
        return 0
    if args.agreement:
        print(json.dumps(labels.agreement(args.agreement), indent=1, ensure_ascii=False))
        return 0
    if args.calibrate:
        print(json.dumps(labels.calibrate(), indent=1))
        return 0
    host = args.host or tailnet_host()
    problem = check_bind_host(host)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    url = public_url(host, args.port)
    httpd = make_server(host, args.port, allowed_hosts(host, url, args.allow_host))
    print(f"labeller: {url}  (queue {labels.queue_path()}, "
          f"{labels.progress()['remaining']} left; Ctrl-C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
