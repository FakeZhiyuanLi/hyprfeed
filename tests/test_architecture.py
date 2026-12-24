"""The layer rules, with teeth.

Prose rules erode one convenient import at a time; v1 reached 10,775 lines
that way. Each rule below AST-walks the source and fails naming file:line.

  1. Network: only hyperfeed/providers/ talks to model servers (HTTP clients
     and model SDKs); only hyperfeed/fetch/ talks to the web (HTTP clients and
     raw sockets). Nothing else in hyperfeed/ or probes/ imports a network
     library. probes/ reaches models through hyperfeed.providers.
  2. Model ids and endpoint URLs live only in hyperfeed/config.py. The banned
     strings are READ FROM config, never hand-listed: v1 kept a vendor regex
     that silently passed every vendor nobody remembered to add.
  3. Filesystem: only hyperfeed/storage/ and config.py touch files or spawn
     processes, plus the narrow, reasoned exceptions in FS_EXCEPTIONS. An
     exception naming a file that no longer exists fails the suite, because
     v1 carried a stale exception for a deleted stage.
  4. Orchestrator: nothing under hyperfeed/stages/ or hyperfeed/checks/
     imports a scheduler or workflow engine. Recursive: v1 globbed one level
     and never looked inside stages/legacy/.
  5. Stages never import each other (recursive, relative imports resolved).

The scanners take a root directory so the self-tests at the bottom can run
them on synthetic trees and prove every rule can actually fail.

Run standalone:  uv run python -m tests.test_architecture
"""

from __future__ import annotations

import ast
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONFIG_REL = "hyperfeed/config.py"

# Trees the rules govern. tests/ is deliberately absent: tests may name
# models, open fixtures and stub transports.
SCANNED_TREES = ("hyperfeed", "probes")
# Top-level directories deliberately NOT scanned, each with a reason. Any
# other .py file in the repo fails test_every_python_file_is_governed, so a
# new top-level package (scripts/, run.py, flows/) cannot escape every rule
# just by living outside hyperfeed/.
UNSCANNED_TREES = {
    "tests": "tests may name models, open fixtures and stub transports",
    "var": "runtime data written by the gateway and probes, never source",
    "services": ("separately deployed hosts (verifier on rack1, labeller on ms1): they "
                 "serve HTTP and load model libraries, and hyperfeed/ must never "
                 "import them (test_pipeline_never_imports_services)"),
}

# ---------------------------------------------------------------- rule 1 data

# Libraries that speak HTTP. Providers need them to reach the model server,
# fetch needs them to reach the web; nobody else needs them at all.
HTTP_CLIENTS = frozenset({
    "httpx", "httpcore", "h11", "h2", "requests", "urllib3", "urllib.request",
    "http.client", "aiohttp", "pycurl", "websockets", "websocket", "grpc",
    "ftplib", "smtplib", "xmlrpc.client", "imaplib", "poplib", "nntplib",
    "telnetlib", "httplib2", "treq", "tornado.httpclient", "twisted.web",
    "curl_cffi",
})
# Libraries that FETCH A URL ON THEIR OWN when handed one (feedparser.parse(url),
# trafilatura.fetch_url, RobotFileParser.read, a headless browser). Each is a
# private fetch path that never meets the floor in hyperfeed/fetch/, which is
# exactly how v1's `find` fetched TLDR with no gate at all. Only fetch/ may
# hold them, next to the gate, and must feed them bytes it fetched itself.
SELF_FETCHING = frozenset({
    "feedparser", "trafilatura", "newspaper", "goose3",
    "scrapy", "selenium", "playwright", "pyppeteer", "mechanize",
    "requests_html", "cloudscraper", "urllib.robotparser", "webbrowser",
    "yt_dlp", "dns",  # dnspython: name resolution that bypasses the floor
})
# Below HTTP. Only the safe fetcher may need these (it resolves names and
# checks every address against the private/loopback floor).
RAW_NETWORK = frozenset({"socket", "ssl", "asyncio.streams", "socketserver",
                         "http.server"})
# Raw networking reached WITHOUT importing a network module: asyncio is
# imported for ordinary concurrency, so the import cannot be banned, but these
# calls open sockets or resolve names. Matched by call name.
RAW_NETWORK_CALLS = frozenset({
    "open_connection", "open_unix_connection", "start_server",
    "start_unix_server", "create_connection", "create_datagram_endpoint",
    "create_server", "sock_connect", "getaddrinfo",
})
# Anything that knows how to call a model. Only providers/ may hold one, so
# swapping a model server touches one package.
MODEL_SDKS = frozenset({
    "openai", "anthropic", "ollama", "litellm", "mlx", "mlx_lm", "mlx_vlm",
    "llama_cpp", "vllm", "transformers", "huggingface_hub", "cohere",
    "mistralai", "groq", "together", "google.genai", "google.generativeai",
    "elevenlabs", "langchain", "llama_index",
})

# Directory prefix -> library families it may import.
NETWORK_ALLOWED = {
    "hyperfeed/providers/": {"http", "model"},
    "hyperfeed/fetch/": {"http", "raw", "self-fetching"},
}
FAMILIES = {"http": HTTP_CLIENTS, "raw": RAW_NETWORK, "model": MODEL_SDKS,
            "self-fetching": SELF_FETCHING}

# ---------------------------------------------------------------- rule 3 data

FS_ALLOWED_PREFIXES = ("hyperfeed/storage/",)
FS_ALLOWED_FILES = (CONFIG_REL,)

# Imports that are filesystem or process access wholesale.
FS_MODULES = frozenset({"shutil", "subprocess", "tempfile", "glob", "fileinput",
                        "pty", "multiprocessing", "sqlite3", "shelve", "dbm"})
# os.<name> calls (and `from os import <name>`) that touch files or processes.
OS_FS_CALLS = frozenset({
    "remove", "unlink", "rename", "renames", "replace", "rmdir", "removedirs",
    "mkdir", "makedirs", "open", "fdopen", "truncate", "symlink", "link",
    "chmod", "chown", "system", "popen", "startfile", "execv", "execve",
    "execvp", "execvpe", "execl", "execle", "execlp", "execlpe", "spawnv",
    "spawnve", "spawnvp", "spawnvpe", "spawnl", "spawnle", "spawnlp",
    "spawnlpe", "posix_spawn", "posix_spawnp", "fork", "forkpty", "kill",
    "killpg", "listdir", "scandir", "walk", "fwalk", "utime", "chdir", "mkfifo",
    "mknod", "lchown", "lchmod",
})
# os.path.<name> calls that ask the filesystem (os.path.join etc. are pure).
OS_PATH_FS_CALLS = frozenset({
    "exists", "lexists", "isfile", "isdir", "islink", "getsize", "getmtime",
    "getatime", "getctime", "samefile",
})
# Method names that are file IO whatever the receiver is (Path and friends).
# AST cannot see types, so these are matched by name; the names are chosen
# to be distinctive enough that a non-file receiver is rare.
FS_METHODS = frozenset({
    "read_text", "write_text", "read_bytes", "write_bytes", "mkdir", "unlink",
    "rmdir", "touch", "symlink_to", "hardlink_to", "open", "rename",
    "iterdir", "rglob", "chmod", "lchmod", "exists", "is_file", "is_dir",
    # Process spawning and file logging reached without importing a banned
    # module: asyncio and logging are imported for other reasons.
    "create_subprocess_exec", "create_subprocess_shell", "ProcessPoolExecutor",
    "FileHandler", "RotatingFileHandler", "TimedRotatingFileHandler",
    "WatchedFileHandler",
})
# Module-level openers reached as <module>.open(...) are covered by "open"
# in FS_METHODS; the bare builtin is matched separately.
FS_BUILTINS = frozenset({"open", "ProcessPoolExecutor", "FileHandler",
                         "RotatingFileHandler", "TimedRotatingFileHandler",
                         "WatchedFileHandler"})


@dataclass(frozen=True)
class FsException:
    reason: str
    allowed: frozenset[str]           # operation names this file may use
    must_reference: str | None = None  # a name the file must use (anchors the path)


# Narrow, reasoned exceptions to rule 3. Each lists the exact operations it
# needs, so the exception cannot widen into general IO. An entry whose file
# is gone fails test_fs_exceptions_are_not_stale.
FS_EXCEPTIONS: dict[str, FsException] = {
    "hyperfeed/providers/gateway.py": FsException(
        reason="appends the model call log (one JSON line per call) under "
               "config.VAR_DIR; the log is transport telemetry, not a "
               "pipeline artifact, and must exist before storage/ does",
        allowed=frozenset({"open", "mkdir"}),
        must_reference="VAR_DIR",
    ),
}

# ---------------------------------------------------------------- rule 4 data

ORCHESTRATOR_DIRS = ("hyperfeed/stages/", "hyperfeed/checks/")
ORCHESTRATORS = frozenset({
    "prefect", "dbos", "celery", "django.core.management", "apscheduler",
    "schedule", "rq", "dramatiq", "huey", "airflow", "dagster", "luigi",
    "temporalio", "arq", "taskiq", "crontab", "sched", "kombu", "faust",
    "hatchet_sdk", "inngest", "flytekit", "metaflow", "kedro", "zenml",
    "rocketry", "procrastinate", "django_q", "django_rq", "ray.workflow",
    # The project's own orchestration layer, if it is ever added: the domain
    # never imports the orchestrator, only the other way round.
    "hyperfeed.flows", "hyperfeed.orchestrate",
})
# Integration packages ship as <engine>_<thing> (prefect_aws, dagster_dbt,
# celery_once): a top-level package starting with one of these is the engine.
ORCHESTRATOR_PACKAGE_PREFIXES = ("prefect_", "dagster_", "airflow_", "celery_",
                                 "dbos_", "temporalio_", "apscheduler_")

# ---------------------------------------------------------------- rule 5 data

STAGES_DIR = "hyperfeed/stages/"
STAGES_PKG = "hyperfeed.stages"

# =============================================================== scanner core


@dataclass(frozen=True)
class Import:
    module: str  # absolute dotted name (relative imports resolved)
    lineno: int


def source_files(root: Path, trees=SCANNED_TREES) -> list[Path]:
    """Every .py under the scanned trees, recursively."""
    files: list[Path] = []
    for tree in trees:
        base = root / tree
        if base.is_dir():
            files += [p for p in base.rglob("*.py")
                      if "__pycache__" not in p.parts and ".venv" not in p.parts]
    return sorted(files)


def all_python_files(root: Path) -> list[str]:
    """Every .py in the repo outside dot-dirs and caches, as relpaths."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d != "__pycache__"]
        out += [rel(root, Path(dirpath) / f) for f in filenames if f.endswith(".py")]
    return sorted(out)


def ungoverned_files(root: Path) -> list[str]:
    governed = SCANNED_TREES + tuple(UNSCANNED_TREES)
    return [f"{r}: outside every scanned tree {SCANNED_TREES} and not in "
            f"UNSCANNED_TREES; classify it, or the layer rules never see it"
            for r in all_python_files(root) if r.split("/")[0] not in governed]


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def module_name(relpath: str) -> str:
    parts = relpath[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _package_of(relpath: str) -> list[str]:
    parts = relpath[:-3].split("/")
    return parts[:-1]  # for __init__.py and plain modules alike, the dir


def _resolve(relpath: str, module: str | None, level: int) -> str:
    if level == 0:
        return module or ""
    pkg = _package_of(relpath)
    base = pkg[: len(pkg) - (level - 1)] if level > 1 else pkg
    return ".".join(base + ([module] if module else []))


def imports_of(relpath: str, tree: ast.Module) -> list[Import]:
    """Every module a file imports, as absolute names.

    `from a import b` yields both `a` and `a.b`, because b may be a
    submodule (`from urllib import request`). Constant-string dynamic imports
    (importlib.import_module, __import__) count too.
    """
    out: list[Import] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [Import(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = _resolve(relpath, node.module, node.level)
            out.append(Import(base, node.lineno))
            out += [Import(f"{base}.{a.name}" if base else a.name, node.lineno)
                    for a in node.names if a.name != "*"]
        elif isinstance(node, ast.Call) and node.args:
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            arg = node.args[0]
            if name in ("import_module", "__import__") and \
                    isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                out.append(Import(arg.value, node.lineno))
    return out


def matches(module: str, banned) -> str | None:
    """The banned entry `module` falls under (itself or a submodule of it)."""
    for b in banned:
        if module == b or module.startswith(b + "."):
            return b
    return None


def _report(rule: str, violations: list[str], hint: str) -> str:
    return f"{rule} ({len(violations)}):\n" + "\n".join(
        f"  {v}" for v in sorted(violations)) + f"\n{hint}"


# ================================================================== scanners


def scan_network(root: Path) -> list[str]:
    violations = []
    for path in source_files(root):
        r = rel(root, path)
        allowed: set[str] = set()
        for prefix, fams in NETWORK_ALLOWED.items():
            if r.startswith(prefix):
                allowed |= fams
        seen = set()
        for imp in imports_of(r, parse(path)):
            for fam, banned in FAMILIES.items():
                hit = matches(imp.module, banned)
                if hit and fam not in allowed and (imp.lineno, hit) not in seen:
                    seen.add((imp.lineno, hit))
                    owner = " or ".join(p for p, f in NETWORK_ALLOWED.items()
                                        if fam in f)
                    violations.append(f"{r}:{imp.lineno} imports {imp.module} "
                                      f"({fam} network library; belongs in {owner})")
        if "raw" not in allowed:
            for lineno, name in _calls_named(parse(path), RAW_NETWORK_CALLS):
                violations.append(f"{r}:{lineno} calls {name}() (raw network "
                                  f"access; belongs in hyperfeed/fetch/)")
    return violations


def _calls_named(tree: ast.Module, names) -> list[tuple[int, str]]:
    """(lineno, name) for every call to f(...) or x.f(...) with f in names."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            if name in names:
                out.append((node.lineno, name))
    return out


def scan_literals(root: Path, needles: set[str]) -> list[str]:
    folded = {n.casefold(): n for n in needles}
    violations = []
    for path in source_files(root):
        r = rel(root, path)
        if r == CONFIG_REL:
            continue
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
                value = node.value
                if isinstance(value, bytes):
                    value = value.decode("latin-1")
                text = value.casefold()
                for f, original in folded.items():
                    if f in text:
                        violations.append(f"{r}:{node.lineno} string literal contains "
                                          f"{original!r} (config.py owns it)")
    return violations


# Keys that, given a literal string value, hard-code a model or a server.
CONFIG_KEYS = frozenset({"model", "base_url", "api_base", "endpoint_url"})


def scan_config_shaped_literals(root: Path) -> list[str]:
    """`{"model": "some-id"}` or `model="some-id"` outside config.py.

    The needle scan only knows ids config already lists; a probe that
    hard-codes a model config has never heard of passes it. This catches the
    SHAPE instead, whatever the vendor.
    """
    violations = []
    for path in source_files(root):
        r = rel(root, path)
        if r == CONFIG_REL:
            continue
        for node in ast.walk(parse(path)):
            pairs = []
            if isinstance(node, ast.Dict):
                pairs = [(k.value, v) for k, v in zip(node.keys, node.values)
                         if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            elif isinstance(node, ast.Call):
                pairs = [(kw.arg, kw.value) for kw in node.keywords if kw.arg]
            for key, value in pairs:
                if key in CONFIG_KEYS and isinstance(value, ast.Constant) and \
                        isinstance(value.value, str) and value.value:
                    violations.append(f"{r}:{value.lineno} hard-codes {key}="
                                      f"{value.value!r} (config.py owns it)")
    return violations


def _fs_ops(relpath: str, tree: ast.Module) -> list[tuple[int, str]]:
    """(lineno, operation) for every filesystem/process touch in a file."""
    ops: list[tuple[int, str]] = []
    for imp in imports_of(relpath, tree):
        hit = matches(imp.module, FS_MODULES)
        if hit:
            ops.append((imp.lineno, f"import {hit}"))
        if imp.module.startswith("os.") and imp.module[3:] in OS_FS_CALLS:
            ops.append((imp.lineno, f"os.{imp.module[3:]}"))
        if imp.module.startswith("os.path.") and imp.module[8:] in OS_PATH_FS_CALLS:
            ops.append((imp.lineno, f"os.path.{imp.module[8:]}"))
    # `import os as o; o.system(...)` must not slip past a check for "os".
    os_names, ospath_names = {"os"}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "os":
                    os_names.add(a.asname or "os")
                elif a.name == "os.path" and a.asname:
                    ospath_names.add(a.asname)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and \
                node.module == "os":
            ospath_names |= {a.asname or a.name for a in node.names if a.name == "path"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id in FS_BUILTINS:
            ops.append((node.lineno, fn.id))
        elif isinstance(fn, ast.Attribute):
            recv = fn.value
            if isinstance(recv, ast.Name) and recv.id in os_names and fn.attr in OS_FS_CALLS:
                ops.append((node.lineno, f"os.{fn.attr}"))
            elif fn.attr in OS_PATH_FS_CALLS and (
                    (isinstance(recv, ast.Name) and recv.id in ospath_names) or
                    (isinstance(recv, ast.Attribute) and recv.attr == "path" and
                     isinstance(recv.value, ast.Name) and recv.value.id in os_names)):
                ops.append((node.lineno, f"os.path.{fn.attr}"))
            elif isinstance(recv, ast.Name) and recv.id in FS_MODULES:
                ops.append((node.lineno, f"{recv.id}.{fn.attr}"))
            elif fn.attr in FS_METHODS:
                ops.append((node.lineno, fn.attr))
            elif fn.attr == "basicConfig" and any(
                    kw.arg == "filename" for kw in node.keywords):
                ops.append((node.lineno, "logging.basicConfig(filename=)"))
    return sorted(set(ops))


def _references(tree: ast.Module, name: str) -> bool:
    return any((isinstance(n, ast.Name) and n.id == name) or
               (isinstance(n, ast.Attribute) and n.attr == name) or
               (isinstance(n, ast.alias) and n.name == name)
               for n in ast.walk(tree))


def scan_filesystem(root: Path, exceptions: dict[str, FsException]) -> list[str]:
    violations = []
    for path in source_files(root, trees=("hyperfeed",)):
        r = rel(root, path)
        if r in FS_ALLOWED_FILES or r.startswith(FS_ALLOWED_PREFIXES):
            continue
        tree = parse(path)
        exc = exceptions.get(r)
        ops = _fs_ops(r, tree)
        for lineno, op in ops:
            if exc and op in exc.allowed:
                continue
            where = (f"; FS_EXCEPTIONS allows only {sorted(exc.allowed)} here"
                     if exc else "")
            violations.append(f"{r}:{lineno} {op}() touches the filesystem or "
                              f"spawns a process{where}")
        if exc and exc.must_reference and ops and \
                not _references(tree, exc.must_reference):
            violations.append(f"{r}:{ops[0][0]} is exempt only for IO under "
                              f"{exc.must_reference}, and never references it")
    return violations


def stale_exceptions(root: Path, exceptions: dict[str, FsException]) -> list[str]:
    return [f"{r}: FS_EXCEPTIONS entry for a file that does not exist "
            f"(delete the exception; reason was: {e.reason})"
            for r, e in exceptions.items() if not (root / r).is_file()]


def scan_orchestrator(root: Path) -> list[str]:
    violations = []
    for path in source_files(root, trees=("hyperfeed",)):
        r = rel(root, path)
        if not r.startswith(ORCHESTRATOR_DIRS):
            continue
        for imp in imports_of(r, parse(path)):
            hit = matches(imp.module, ORCHESTRATORS) or next(
                (p for p in ORCHESTRATOR_PACKAGE_PREFIXES
                 if imp.module.split(".")[0].startswith(p)), None)
            if hit:
                violations.append(f"{r}:{imp.lineno} imports {imp.module} "
                                  f"(orchestrator {hit!r}; wrap the stage from "
                                  f"the orchestrator side instead)")
    return sorted(set(violations))


def _stage_of_module(module: str) -> str | None:
    if not module.startswith(STAGES_PKG + "."):
        return None
    return module[len(STAGES_PKG) + 1:].split(".")[0]


def _stage_of_file(relpath: str) -> str:
    # A stage is a top-level module or subpackage of stages/; the stages
    # package's own __init__ is "__init__" and owns no stage.
    rest = relpath[len(STAGES_DIR):]
    first = rest.split("/")[0]
    return first[:-3] if first.endswith(".py") else first


def scan_stage_imports(root: Path) -> list[str]:
    violations = []
    for path in source_files(root, trees=("hyperfeed",)):
        r = rel(root, path)
        if not r.startswith(STAGES_DIR):
            continue
        own = _stage_of_file(r)
        tree = parse(path)
        for imp in imports_of(r, tree):
            other = _stage_of_module(imp.module)
            if other and other != own:
                violations.append(f"{r}:{imp.lineno} imports {imp.module} "
                                  f"(stage {own!r} importing stage {other!r})")
        # `import hyperfeed.stages` / `from hyperfeed import stages` names no
        # stage, then reaches one as stages.draft.go(): no stage needs the
        # package object itself.
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                bare = any(a.name == STAGES_PKG for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = _resolve(r, node.module, node.level)
                bare = any(f"{base}.{a.name}" == STAGES_PKG for a in node.names)
            else:
                continue
            if bare:
                violations.append(f"{r}:{node.lineno} imports the {STAGES_PKG} "
                                  f"package itself (stage {own!r} reaching other "
                                  f"stages through it)")
    return sorted(set(violations))


# ===================================================== config-derived needles


def _load_config(path: Path, strip_env: bool):
    """Execute config.py as a private module; optionally with HYPERFEED_* unset
    so env overrides cannot hide the committed defaults from the scan."""
    saved = dict(os.environ)
    name = f"_hf_arch_config_{int(strip_env)}"
    try:
        if strip_env:
            for k in [k for k in os.environ if k.startswith("HYPERFEED_")]:
                del os.environ[k]
            os.environ["HYPERFEED_ENV_FILE"] = os.devnull
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod  # dataclasses resolve annotations through it
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.modules.pop(name, None)
        # Restore exactly what changed; clearing os.environ wholesale would
        # unset PATH and friends for the whole process, however briefly.
        for k in [k for k in os.environ if k not in saved]:
            del os.environ[k]
        for k, v in saved.items():
            if os.environ.get(k) != v:
                os.environ[k] = v


def config_needles(root: Path = ROOT) -> set[str]:
    needles: set[str] = set()
    for strip in (False, True):
        cfg = _load_config(root / CONFIG_REL, strip)
        for p in cfg.PURPOSES.values():
            needles.add(p.model)
        for e in cfg.ENDPOINTS.values():
            url = e.base_url
            needles |= {url, url.rstrip("/")}
            parts = urlsplit(url)
            if ":" in parts.netloc:  # host:port is specific enough to be a needle
                needles.add(parts.netloc)
                # ":8000/v1" catches the same server spelled another way
                # (localhost, 0.0.0.0, a tailnet name), which host:port misses.
                path = parts.path.rstrip("/")
                if path:
                    needles.add(f":{parts.port}{path}")
    return {n for n in needles if n}


# ======================================================= the rules, for real


def test_scanner_sees_the_tree():
    files = [rel(ROOT, p) for p in source_files(ROOT)]
    assert CONFIG_REL in files, f"scanner found no {CONFIG_REL}; wrong ROOT? {ROOT}"
    assert any(f.startswith("hyperfeed/providers/") for f in files)


def test_rule1_network_libraries_stay_in_providers_and_fetch():
    v = scan_network(ROOT)
    assert not v, _report(
        "Rule 1: network library imported outside its owner", v,
        "Model calls go through hyperfeed.providers; web fetching through "
        "hyperfeed.fetch.")


def test_every_python_file_is_governed():
    v = ungoverned_files(ROOT)
    assert not v, _report(
        "Python file outside every scanned tree", v,
        "Put it under hyperfeed/ or probes/, or add its top-level directory "
        "to UNSCANNED_TREES with a reason.")


def test_rule1_scans_its_owners():
    # Rule 1 must keep meaning something: if providers/ or fetch/ were renamed,
    # NETWORK_ALLOWED would quietly exempt nothing and the real owner would
    # start failing, or worse, the prefixes would match nothing at all.
    for prefix in NETWORK_ALLOWED:
        assert (ROOT / prefix).is_dir(), f"NETWORK_ALLOWED names {prefix}, which is gone"


def test_rule2_model_ids_and_endpoint_urls_live_only_in_config():
    needles = config_needles()
    cfg = _load_config(ROOT / CONFIG_REL, strip_env=True)
    # Guard against a vacuous pass: the needle set must cover every purpose
    # and endpoint config declares.
    assert cfg.PURPOSES and cfg.ENDPOINTS
    assert {p.model for p in cfg.PURPOSES.values()} <= needles
    assert {e.base_url for e in cfg.ENDPOINTS.values()} <= needles
    v = scan_literals(ROOT, needles) + scan_config_shaped_literals(ROOT)
    assert not v, _report(
        "Rule 2: model id or endpoint URL outside config.py", v,
        "Ask for a PURPOSE (config.PURPOSES) or read config.ENDPOINTS.")


def test_rule3_filesystem_only_in_storage_and_config():
    v = scan_filesystem(ROOT, FS_EXCEPTIONS)
    assert not v, _report(
        "Rule 3: filesystem or process access outside hyperfeed/storage/", v,
        "Route artifacts through storage/. A genuine exception goes in "
        "FS_EXCEPTIONS with a reason and the narrowest operation list.")


def test_rule3_fs_exceptions_are_not_stale():
    v = stale_exceptions(ROOT, FS_EXCEPTIONS)
    assert not v, _report("Rule 3: stale filesystem exception", v,
                          "v1 kept an exception for a deleted stage; do not.")


def test_rule4_stages_and_checks_never_import_an_orchestrator():
    v = scan_orchestrator(ROOT)
    assert not v, _report(
        "Rule 4: domain code imports an orchestrator", v,
        "The orchestrator imports the domain, never the reverse; a @task "
        "decorator on a stage function is this rule broken.")


def test_rule5_stages_never_import_each_other():
    v = scan_stage_imports(ROOT)
    assert not v, _report(
        "Rule 5: stage imports another stage", v,
        "Stages exchange data through storage, not imports. Shared helpers "
        "belong outside hyperfeed/stages/.")


# ============================================== self-tests: every rule fires


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for relpath, src in files.items():
        p = tmp_path / relpath
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return tmp_path


def _hits(violations: list[str]) -> set[str]:
    """file:line for each violation."""
    return {v.split(" ")[0] for v in violations}


def test_selftest_rule1(tmp_path):
    root = _tree(tmp_path, {
        "hyperfeed/stages/a.py": "import httpx\n",
        "hyperfeed/stages/b.py": "from urllib import request\n",
        "hyperfeed/stages/c.py": "import urllib.request as u\n",
        "hyperfeed/stages/d.py": "import importlib\nm = importlib.import_module('socket')\n",
        "hyperfeed/fetch/e.py": "import openai\n",          # fetch may not call models
        "hyperfeed/providers/f.py": "import socket\n",      # providers may not open sockets
        "probes/g.py": "import httpx\n",
        "hyperfeed/stages/h.py": "import feedparser\nfeedparser.parse(u)\n",  # fetches on its own
        "hyperfeed/stages/i.py": "import asyncio\nasyncio.open_connection('h', 80)\n",
        "hyperfeed/providers/j.py": "from urllib.robotparser import RobotFileParser\n",
        "hyperfeed/providers/k.py": "import asyncio\nloop.getaddrinfo('h', 80)\n",
        # Clean: allowed owners, and lookalikes that are not network access.
        "hyperfeed/providers/ok.py": "import httpx\nimport openai\n",
        "hyperfeed/fetch/ok.py": ("import httpx\nimport socket\nimport ssl\n"
                                  "import feedparser\nsocket.getaddrinfo('h', 80)\n"),
        "hyperfeed/stages/ok.py": "from urllib.parse import urlsplit\nimport socketserver_like\n",
        "probes/ok.py": "from hyperfeed.providers import gateway\n",
    })
    assert _hits(scan_network(root)) == {
        "hyperfeed/stages/a.py:1", "hyperfeed/stages/b.py:1",
        "hyperfeed/stages/c.py:1", "hyperfeed/stages/d.py:2",
        "hyperfeed/fetch/e.py:1", "hyperfeed/providers/f.py:1", "probes/g.py:1",
        "hyperfeed/stages/h.py:1", "hyperfeed/stages/i.py:2",
        "hyperfeed/providers/j.py:1", "hyperfeed/providers/k.py:2",
    }


def test_selftest_rule2(tmp_path):
    root = _tree(tmp_path, {
        CONFIG_REL: "M = 'Vendor-9B-x'\nU = 'http://10.0.0.5:8000/v1'\n",
        "hyperfeed/stages/a.py": "MODEL = 'vendor-9b-x'\n",  # case differs, still caught
        "hyperfeed/stages/b.py": "x = f'{1}http://10.0.0.5:8000/v1/chat'\n",
        "probes/c.py": "def f():\n    '''Calls Vendor-9B-x.'''\n",
        "hyperfeed/stages/ok.py": "# Vendor-9B-x in a comment is fine\nP = 'write'\n",
        "tests/ok.py": "M = 'Vendor-9B-x'\n",  # tests are not scanned
        "probes/d.py": "U = b'http://10.0.0.5:8000/v1'\n",                # bytes too
        "probes/e.py": "U = 'http://localhost:8000/v1/chat'\n",            # same server, other name
        # A model config never heard of, in config's SHAPE: the needles miss it.
        "probes/f.py": "body = {'model': 'Other-7B-new', 'messages': []}\n",
        "hyperfeed/stages/g.py": "c = Client(base_url='http://h:1/v1')\n",
        "hyperfeed/stages/ok2.py": "body = {'model': p.model}\nf(model=cfg.m)\n",
    })
    needles = {"Vendor-9B-x", "http://10.0.0.5:8000/v1", ":8000/v1"}
    assert _hits(scan_literals(root, needles)) == {
        "hyperfeed/stages/a.py:1", "hyperfeed/stages/b.py:1", "probes/c.py:2",
        "probes/d.py:1", "probes/e.py:1",
    }
    assert _hits(scan_config_shaped_literals(root)) == {
        "probes/f.py:1", "hyperfeed/stages/g.py:1",
    }


def test_selftest_rule2_needles_come_from_config(tmp_path, monkeypatch):
    root = _tree(tmp_path, {CONFIG_REL: (
        "import os\nfrom dataclasses import dataclass\n"
        "@dataclass(frozen=True)\nclass E:\n    base_url: str\n"
        "@dataclass(frozen=True)\nclass P:\n    model: str\n"
        "ENDPOINTS = {'a': E(os.environ.get('HYPERFEED_X_URL', 'http://h:1/v1'))}\n"
        "PURPOSES = {'p': P('m-1')}\n")})
    monkeypatch.setenv("HYPERFEED_X_URL", "http://override:2/v1")
    needles = config_needles(root)
    # Both the live override and the committed default are banned.
    assert {"m-1", "http://h:1/v1", "http://override:2/v1", "h:1", ":1/v1",
            "override:2", ":2/v1"} <= needles
    assert os.environ["HYPERFEED_X_URL"] == "http://override:2/v1"  # env restored


def test_selftest_rule3(tmp_path):
    root = _tree(tmp_path, {
        CONFIG_REL: "open('x')\n",                                  # allowed
        "hyperfeed/storage/runs.py": "import shutil\nopen('x')\n",  # allowed
        "hyperfeed/stages/a.py": "with open('x') as f: pass\n",
        "hyperfeed/stages/b.py": "from pathlib import Path\nPath('x').write_text('y')\n",
        "hyperfeed/stages/c.py": "import os\nos.remove('x')\n",
        "hyperfeed/stages/d.py": "import shutil\n",
        "hyperfeed/stages/e.py": "from subprocess import run\n",
        "hyperfeed/stages/f.py": "from os import unlink\n",
        "hyperfeed/stages/deep/g.py": "p.mkdir(parents=True)\n",
        "hyperfeed/stages/h.py": "import os as o\no.system('rm -rf x')\n",   # aliased os
        "hyperfeed/stages/i.py": "import os\nos.path.exists('x')\nos.listdir('.')\n",
        "hyperfeed/stages/j.py": "import asyncio\nasyncio.create_subprocess_exec('ls')\n",
        "hyperfeed/stages/k.py": "import sqlite3\n",
        "hyperfeed/stages/l.py": "import logging\nlogging.basicConfig(filename='x.log')\n",
        "hyperfeed/stages/m.py": "from pathlib import Path\nfor p in Path('.').iterdir(): pass\n",
        # Exempt file: may open+mkdir under VAR_DIR, may NOT unlink.
        "hyperfeed/providers/gw.py": ("from hyperfeed.config import VAR_DIR\n"
                                      "VAR_DIR.mkdir(exist_ok=True)\n"
                                      "open(VAR_DIR / 'log', 'a')\n"
                                      "VAR_DIR.unlink()\n"),
        # Exempt file that writes somewhere other than VAR_DIR.
        "hyperfeed/providers/gw2.py": "open('/tmp/x', 'a')\n",
        "hyperfeed/stages/ok.py": ("from pathlib import Path\nimport os\n"
                                   "p = Path('a') / 'b'\nprint(p.name)\n"
                                   "os.path.join('a', 'b')\nos.environ.get('X')\n"),
        "probes/ok.py": "open('results.json', 'w')\n",  # rule 3 governs hyperfeed/ only
    })
    exc = {
        "hyperfeed/providers/gw.py": FsException("r", frozenset({"open", "mkdir"}), "VAR_DIR"),
        "hyperfeed/providers/gw2.py": FsException("r", frozenset({"open"}), "VAR_DIR"),
    }
    assert _hits(scan_filesystem(root, exc)) == {
        "hyperfeed/stages/a.py:1", "hyperfeed/stages/b.py:2",
        "hyperfeed/stages/c.py:2", "hyperfeed/stages/d.py:1",
        "hyperfeed/stages/e.py:1", "hyperfeed/stages/f.py:1",
        "hyperfeed/stages/deep/g.py:1", "hyperfeed/providers/gw.py:4",
        "hyperfeed/stages/h.py:2", "hyperfeed/stages/i.py:2",
        "hyperfeed/stages/i.py:3", "hyperfeed/stages/j.py:2",
        "hyperfeed/stages/k.py:1", "hyperfeed/stages/l.py:2",
        "hyperfeed/stages/m.py:2",
        "hyperfeed/providers/gw2.py:1",
    }
    stale = dict(exc, **{"hyperfeed/stages/deleted.py": FsException("gone", frozenset())})
    assert _hits(stale_exceptions(root, stale)) == {"hyperfeed/stages/deleted.py:"}


def test_selftest_rule4(tmp_path):
    root = _tree(tmp_path, {
        "hyperfeed/stages/a.py": "from prefect import task\n",
        "hyperfeed/stages/legacy/deep/b.py": "import dbos\n",   # nested, still seen
        "hyperfeed/checks/c.py": "import django.core.management.base\n",
        "hyperfeed/checks/sub/d.py": "from ...flows import daily\n",  # relative, resolved
        "hyperfeed/checks/e.py": "from prefect_aws import S3Bucket\n",   # integration pkg
        "hyperfeed/flows/daily.py": "import prefect\n",               # orchestrator itself: fine
        "hyperfeed/stages/ok.py": "import django.utils\nimport scheduler_like\n",
    })
    assert _hits(scan_orchestrator(root)) == {
        "hyperfeed/stages/a.py:1", "hyperfeed/stages/legacy/deep/b.py:1",
        "hyperfeed/checks/c.py:1", "hyperfeed/checks/sub/d.py:1",
        "hyperfeed/checks/e.py:1",
    }


def test_selftest_rule5(tmp_path):
    root = _tree(tmp_path, {
        "hyperfeed/stages/__init__.py": "",
        "hyperfeed/stages/draft.py": "",
        "hyperfeed/stages/rank.py": "from hyperfeed.stages import draft\n",
        "hyperfeed/stages/report.py": "from .draft import x\n",
        "hyperfeed/stages/legacy/__init__.py": "",
        "hyperfeed/stages/legacy/check.py": "from ..draft import go\n",  # v1's miss
        "hyperfeed/stages/legacy/deep.py": "import hyperfeed.stages.rank.sub\n",
        "hyperfeed/stages/sneak.py": "from hyperfeed import stages\nstages.draft.go()\n",
        "hyperfeed/stages/sneak2.py": "import hyperfeed.stages as s\n",
        # Clean: inside one stage package, and non-stage imports.
        "hyperfeed/stages/legacy/ok.py": "from . import check\nfrom hyperfeed import config\n",
        "hyperfeed/stages/ok.py": "from hyperfeed.providers import gateway\n",
    })
    assert _hits(scan_stage_imports(root)) == {
        "hyperfeed/stages/rank.py:1", "hyperfeed/stages/report.py:1",
        "hyperfeed/stages/legacy/check.py:1", "hyperfeed/stages/legacy/deep.py:1",
        "hyperfeed/stages/sneak.py:1", "hyperfeed/stages/sneak2.py:1",
    }


def test_selftest_ungoverned_files(tmp_path):
    root = _tree(tmp_path, {
        "hyperfeed/a.py": "", "probes/b.py": "", "tests/c.py": "", "var/d.py": "",
        ".venv/lib/e.py": "", "hyperfeed/__pycache__/f.py": "",
        "run.py": "", "scripts/backfill.py": "",
    })
    assert _hits(ungoverned_files(root)) == {"run.py:", "scripts/backfill.py:"}


def test_selftest_relative_import_resolution():
    assert _resolve("hyperfeed/stages/a.py", "b", 1) == "hyperfeed.stages.b"
    assert _resolve("hyperfeed/stages/x/__init__.py", "b", 1) == "hyperfeed.stages.x.b"
    assert _resolve("hyperfeed/stages/x/c.py", None, 2) == "hyperfeed.stages"
    assert module_name("hyperfeed/stages/x/__init__.py") == "hyperfeed.stages.x"


if __name__ == "__main__":
    print(f"root: {ROOT}")
    print(f"files scanned: {len(source_files(ROOT))}")
    print(f"config needles: {sorted(config_needles())}")
    results = {
        "governed files": ungoverned_files(ROOT),
        "rule1 network": scan_network(ROOT),
        "rule2 literals": scan_literals(ROOT, config_needles()),
        "rule2 config-shaped literals": scan_config_shaped_literals(ROOT),
        "rule3 filesystem": scan_filesystem(ROOT, FS_EXCEPTIONS),
        "rule3 stale exceptions": stale_exceptions(ROOT, FS_EXCEPTIONS),
        "rule4 orchestrator": scan_orchestrator(ROOT),
        "rule5 stage imports": scan_stage_imports(ROOT),
    }
    for name, v in results.items():
        print(f"{name}: {'OK' if not v else ''}")
        for line in v:
            print(f"  {line}")
    sys.exit(1 if any(results.values()) else 0)


def test_pipeline_never_imports_services():
    """hyperfeed/ and probes/ reach services only over HTTP, never by import."""
    import ast as _ast
    bad = []
    for tree in SCANNED_TREES:
        for path in sorted((ROOT / tree).rglob("*.py")):
            mod = _ast.parse(path.read_text(), str(path))
            for node in _ast.walk(mod):
                names = []
                if isinstance(node, _ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, _ast.ImportFrom) and node.module:
                    names = [node.module]
                for n in names:
                    if n == "services" or n.startswith("services."):
                        bad.append(f"{path.relative_to(ROOT)}:{node.lineno} imports {n}")
    assert not bad, "pipeline code imports a service: " + "; ".join(bad)
