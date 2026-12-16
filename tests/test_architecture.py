"""The layer rules, with teeth.

CLAUDE.md is context, not enforcement. The previous build eroded exactly these
boundaries one convenient import at a time, so each rule here AST-walks the
source and fails naming the offending file and line.

  1. Only llm.py imports a model SDK (openai, elevenlabs).
  2. Only runs.py touches the filesystem: imports pathlib / os.path, calls open().
  3. Stages never import each other, except check.py -> draft.py.
  4. Only sources.py (and sources.json, which is data) contains a domain literal.
  5. Only config.py contains a base_url or model-name literal.
  6. No stage passes a model name to json_call — it takes a purpose.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SDK_ROOTS = {"openai", "google", "anthropic", "elevenlabs"}
# One module per vendor SDK, and nothing else may import one: llm.py owns the
# text models, tts.py owns narration. Swapping either provider touches one
# file. A stage that imports an SDK has taken provider knowledge into the
# pipeline, which is how the previous build reached 10,775 lines.
# Unique basenames, so grouping them under providers/ changed nothing here.
SDK_ALLOWED = {"llm.py", "tts.py"}
# Each SDK belongs to exactly one module — tts.py must not reach for openai,
# llm.py must not reach for elevenlabs.
SDK_OWNER = {"openai": "llm.py", "google": "llm.py", "anthropic": "llm.py",
             "elevenlabs": "tts.py"}

MODEL_LITERAL_ALLOWED = {"config.py"}
# A provider path ("accounts/fireworks/models/..."), a vendor-versioned slug
# (kimi-k2.6, nemotron-3-ultra-550b-a55b, gpt-4o, claude-opus-5), or an
# inference base URL. The vendor list is not decoration: a slug for a vendor
# missing from it passes this test silently, so adding a model to config.py
# means adding its vendor here.
MODEL_LITERAL_RE = re.compile(
    r"(accounts/[\w-]+/(?:models|routers)/[\w.-]+"
    r"|\b(?:kimi|deepseek|glm|gemini|gemma|gpt|claude|llama|qwen|mistral|minimax"
    r"|nemotron|dots\d?|grok|command|phi)[\w.]*-[\w.]+"
    r"|https?://[\w.-]*(?:api|inference|openai|openrouter|anthropic|fireworks)"
    r"[\w.-]*/[\w/.-]*)",
    re.IGNORECASE)

FS_ALLOWED = {"runs.py"}
# Rule 2 protects ARTIFACT IO: nothing but runs.py may read or write the
# pipeline's data. An entry point computing its own location so `python
# flows/daily.py` can find the project root is neither — it resolves a module
# path and touches no file. Exempted for the pathlib IMPORT only; open() and
# os.path stay banned there, so the exemption cannot widen into real IO.
FS_PATHLIB_EXEMPT = {"daily.py"}

# Both exceptions are the same shape: a CHECKER importing the WRITER it will
# ask to fix what it rejected. The retry is an implementation detail of
# checking, not a pipeline edge — nothing flows the other way.
STAGE_IMPORT_EXCEPTIONS = {("check", "draft"), ("verify", "segment")}

# The domain rule protects the FETCH allowlist: a URL a stage might scrape
# belongs in sources.json and nowhere else. The inference endpoint is not a
# content source, and rule 5 requires it to live in config.py, so config's
# model/base_url literals are exempt here — and only here.
DOMAIN_ALLOWED = {"sources.py"}
# An XML namespace URI is an IDENTIFIER, never a fetch target: the podcast
# feed names the iTunes and Atom namespaces because RSS requires those exact
# strings, and nothing ever requests them. Exempted by PATTERN rather than by
# exempting feed.py wholesale, so a real domain literal appearing there is
# still caught.
XML_NAMESPACE_RE = re.compile(
    r"https?://(?:www\.)?(?:itunes\.com/dtds/|w3\.org/\d{4}/"
    r"|purl\.org/rss/)")
DOMAIN_EXEMPT_LINES = {"config.py": MODEL_LITERAL_RE,
                       "feed.py": XML_NAMESPACE_RE}
DOMAIN_RE = re.compile(
    r"\b[a-z0-9][a-z0-9-]*\.(?:com|org|net|io|ai|co|dev|app|edu|gov|google)(?=[/\s\"']|$)")


# Every package the rules apply to. `flows` is deliberately absent from the
# SCANNED set for the orchestrator rule only — see test_only_flows_import_prefect,
# which skips it by directory rather than by omission.
SOURCE_PACKAGES = ("stages", "stages/legacy", "checks", "providers", "storage",
                   "publish", "flows", "discovery")


def project_files() -> list[Path]:
    """Every source file the layer rules govern.

    Listed by PACKAGE, not by a bare root glob: when the modules were grouped
    into providers/, storage/ and publish/, a root-only glob stopped seeing
    them and four rules silently began passing because they had nothing left
    to check.
    """
    files = sorted(ROOT.glob("*.py"))
    for pkg in SOURCE_PACKAGES:
        files += sorted((ROOT / pkg).glob("*.py"))
    assert files, "found no source files — is the test running from the wrong place?"
    return files


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def imported_modules(tree: ast.Module):
    """Yield (module_name, lineno, level) for every import statement."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno, 0
        elif isinstance(node, ast.ImportFrom):
            yield node.module or "", node.lineno, node.level


def format_violations(rule: str, violations: list[str]) -> str:
    return f"{rule}:\n" + "\n".join(f"  {v}" for v in violations)


def test_only_llm_and_tts_import_model_sdks():
    violations = []
    for path in project_files():
        for module, lineno, _ in imported_modules(parse(path)):
            root_name = module.split(".")[0]
            if root_name not in SDK_ROOTS:
                continue
            owner = SDK_OWNER[root_name]
            if path.name != owner:
                violations.append(
                    f"{path.relative_to(ROOT)}:{lineno} imports {module} — "
                    f"that SDK belongs to {owner}")
    assert not violations, format_violations(
        "model SDK imports outside their owning module", violations)


def test_only_runs_touches_the_filesystem():
    violations = []
    for path in project_files():
        if path.name in FS_ALLOWED:
            continue
        rel = path.relative_to(ROOT)
        tree = parse(path)
        for module, lineno, level in imported_modules(tree):
            root_name = module.split(".")[0]
            if level == 0 and root_name == "pathlib" \
                    and path.name not in FS_PATHLIB_EXEMPT:
                violations.append(f"{rel}:{lineno} imports pathlib")
            if module in ("os.path", "posixpath", "ntpath"):
                violations.append(f"{rel}:{lineno} imports {module}")
        for node in ast.walk(tree):
            if (isinstance(node, ast.ImportFrom) and node.module == "os"
                    and any(a.name == "path" for a in node.names)):
                violations.append(f"{rel}:{node.lineno} imports os.path")
            if (isinstance(node, ast.Attribute) and node.attr == "path"
                    and isinstance(node.value, ast.Name) and node.value.id == "os"):
                violations.append(f"{rel}:{node.lineno} uses os.path")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "open"):
                violations.append(f"{rel}:{node.lineno} calls open()")
    assert not violations, format_violations(
        "filesystem access outside runs.py", violations)


def test_stages_never_import_each_other():
    violations = []
    for path in sorted((ROOT / "stages").glob("*.py")):
        if path.name == "__init__.py":
            continue
        this_stage = path.stem

        def stage_names(node):
            # Every spelling: import stages.x / from stages import x /
            # from stages.x import y / from .x import y / from . import x
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if parts[0] == "stages" and len(parts) > 1:
                        yield parts[1]
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    if node.module:
                        yield node.module.split(".")[0]
                    else:
                        yield from (a.name for a in node.names)
                elif node.module == "stages":
                    yield from (a.name for a in node.names)
                elif node.module and node.module.startswith("stages."):
                    yield node.module.split(".")[1]

        for node in ast.walk(parse(path)):
            for imported in stage_names(node):
                if imported != this_stage \
                        and (this_stage, imported) not in STAGE_IMPORT_EXCEPTIONS:
                    violations.append(
                        f"stages/{path.name}:{node.lineno} imports stage {imported!r}")
    assert not violations, format_violations(
        "cross-stage imports (only check -> draft is allowed)", violations)


def test_only_config_contains_model_literals():
    """Model slugs and base URLs live in config.py. A stage that names a model
    is choosing one, which is llm.py's job via config.MODELS."""
    violations = []
    for path in project_files():
        if path.name in MODEL_LITERAL_ALLOWED:
            continue
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = MODEL_LITERAL_RE.search(node.value)
                if match:
                    violations.append(
                        f"{path.relative_to(ROOT)}:{node.lineno} "
                        f"contains model/base_url literal {match.group(0)!r}")
    assert not violations, format_violations(
        "model or base_url literals outside config.py", violations)


def test_no_stage_passes_a_model_name_to_json_call():
    """json_call's first argument is a purpose key from config.MODELS. A
    stage reaching for config.KIMI or config.MODELS has taken model selection
    back out of llm.py."""
    # Derived, never a second copy of the list: a hardcoded set goes stale the
    # moment a purpose is added, and then fails a legitimate new stage while
    # claiming a layer rule was broken.
    import config
    purposes = set(config.MODELS)
    violations = []
    for path in project_files():
        if path.name == "llm.py":
            continue
        rel = path.relative_to(ROOT)
        for node in ast.walk(parse(path)):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "json_call"):
                continue
            if not node.args:
                violations.append(f"{rel}:{node.lineno} json_call with no purpose")
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                if first.value not in purposes:
                    violations.append(
                        f"{rel}:{node.lineno} json_call purpose {first.value!r} "
                        f"is not one of {sorted(purposes)}")
            else:
                violations.append(
                    f"{rel}:{node.lineno} json_call purpose is not a literal "
                    "string (a model name may be reaching llm.py)")
    assert not violations, format_violations(
        "json_call must take a purpose, never a model name", violations)


def test_no_module_references_model_constants_outside_config():
    """Nothing outside config.py and llm.py should read config.MODELS or a
    slug constant: that is model selection leaking back into callers."""
    banned = {"MODELS", "PRICES", "BASE_URL", "NEMOTRON_ULTRA_FREE",
              "NEMOTRON_SUPER_FREE", "GEMMA_FREE", "DOTS_FREE", "KIMI_PAID"}
    allowed = {"config.py", "llm.py", "bench.py"}  # bench reports which model ran
    violations = []
    for path in project_files():
        if path.name in allowed:
            continue
        for node in ast.walk(parse(path)):
            if (isinstance(node, ast.Attribute) and node.attr in banned
                    and isinstance(node.value, ast.Name) and node.value.id == "config"):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno} "
                                  f"reads config.{node.attr}")
    assert not violations, format_violations(
        "model selection must stay in llm.py", violations)


def test_only_sources_contains_domain_literals():
    violations = []
    for path in project_files():
        if path.name in DOMAIN_ALLOWED:
            continue
        exempt = DOMAIN_EXEMPT_LINES.get(path.name)
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if exempt and exempt.search(node.value):
                    continue  # a model slug or inference URL, not a fetch target
                match = DOMAIN_RE.search(node.value)
                if match:
                    violations.append(
                        f"{path.relative_to(ROOT)}:{node.lineno} "
                        f"contains domain literal {match.group(0)!r}")
    assert not violations, format_violations(
        "domain literals outside sources.py (the allowlist is sources.json)",
        violations)


# --- rule 5: the domain never imports the orchestrator ---------------------

ORCHESTRATOR_ROOTS = {"prefect"}
# flows/ IS the orchestrator layer. Everything else must run without it.
ORCHESTRATOR_ALLOWED_DIRS = {"flows"}


def test_only_flows_import_prefect():
    """Prefect may wrap the domain; it may never appear inside it.

    Every task in flows/ is a thin wrapper over a stage that would run
    identically if Prefect vanished. That is what keeps this suite runnable
    without a server — and a @task decorator on a stage function, or a
    `from prefect import ...` in checks/, is the boundary already gone.
    """
    violations = []
    for path in project_files():
        if path.parent.name in ORCHESTRATOR_ALLOWED_DIRS:
            continue
        for module, lineno, _level in imported_modules(parse(path)):
            if module.split(".")[0] in ORCHESTRATOR_ROOTS:
                violations.append(
                    f"{path.relative_to(ROOT)}:{lineno} imports {module!r}")
    assert not violations, format_violations(
        "only flows/ may import an orchestrator", violations)


def test_the_orchestrator_layer_actually_uses_prefect():
    """The rule above is vacuous if flows/ does not exist or has stopped using
    Prefect — a passing test that proves nothing is worse than no test."""
    daily = ROOT / "flows" / "daily.py"
    assert daily.exists(), "flows/daily.py is missing"
    modules = {m.split(".")[0] for m, _, _ in imported_modules(parse(daily))}
    assert "prefect" in modules, "flows/daily.py no longer imports prefect"
