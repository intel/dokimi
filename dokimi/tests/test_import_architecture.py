# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The package's import contract: layers, no new import cycles, wrapped clients.

Three rules, read from one import graph of ``dokimi/`` (``ast``, no import is run):

* **Layers.** Every module sits in one layer of :data:`LAYERS` and imports only from
  its own layer or the layers below it. ``cli`` and ``commands`` are the front end; no
  other module imports them. An edge already breaking this is in
  :data:`LAYER_BASELINE` with its reason.
* **Cycles.** An import cycle is a strongly connected component (SCC) of the graph.
  Every SCC must be one of :data:`CYCLE_BASELINE`: no new cycle, no module joining a
  baselined one. A baselined cycle that shrinks or breaks leaves the baseline in the
  same change, so it cannot grow back.
* **Wrapped clients.** LLM provider SDKs are imported only by :mod:`dokimi.llm`, and a
  child process is started only by :mod:`dokimi.process`. Exceptions are in
  :data:`BANNED_BASELINE` and :data:`SPAWN_BASELINE`.

Function-level (lazy) imports count: they defer a cycle to call time, they do not
remove the dependency. Imports under ``if TYPE_CHECKING:`` never run, so they count
for layers but not for cycles.

A baseline only shrinks. Never add an entry to make a new import pass: import from
the right layer, or move the shared piece down. Each rule has a test below that plants
a violation in a scratch package and checks the rule fails on it, so a broken checker
cannot pass silently.
"""

from __future__ import annotations

import ast
import functools
import gc
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

import pytest

from tests.exit_site_scan import EXIT_HELPER, exit_sites, may_end_process

PROJECT = Path(__file__).resolve().parents[1]
PACKAGE = "dokimi"

#: Layers, top first. An entry names a module or a package (and everything under it);
#: the bare package name means ``dokimi/__init__.py`` only. A module may import from
#: its own layer and any layer below it.
LAYERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # The argparse front end: parses flags, calls into the tracks, prints.
    ("frontend", ("dokimi.__main__", "dokimi.cli", "dokimi.cli_routes", "dokimi.commands")),
    # Whole tracks and the tools beside them: static run, novelty, executable tasks,
    # repositories, subjects, reports, dashboards, the one-command pipeline.
    ("tracks", (
        "dokimi.agent_run", "dokimi.config_check", "dokimi.context", "dokimi.coverage", "dokimi.dashboard",
        "dokimi.datasets_export", "dokimi.eval_coverage", "dokimi.eval_coverage_map", "dokimi.eval_drafts", "dokimi.explore", "dokimi.external", "dokimi.harnesses",
        "dokimi.memory",
        "dokimi.novelty", "dokimi.opportunities", "dokimi.orchestrator", "dokimi.report", "dokimi.repos",
        "dokimi.runner", "dokimi.runs", "dokimi.schema_check", "dokimi.schema_compat", "dokimi.scorecard", "dokimi.visibility", "dokimi.visibility_queries", "dokimi.visibility_review",
        "dokimi.skill_coverage", "dokimi.visibility_split", "dokimi.visibility_workflow",
        "dokimi.visibility_score", "dokimi.visibility_question_review",
        "dokimi.subjects", "dokimi.task_formats", "dokimi.tool_preference", "dokimi.tool_study",
    )),
    # The LLM evaluation engine: answering, judging, panels, arms, questions, personas.
    ("evaluation", (
        "dokimi.eval", "dokimi.personas", "dokimi.plugins", "dokimi.questions",
        "dokimi.treatments",
    )),
    # Content loaders and pure scoring: doc sources, skills, agent profiles, Markdown
    # ingest, static metrics, gates.
    ("components", (
        "dokimi.agent_profiles", "dokimi.digest_entries", "dokimi.gate", "dokimi.ingest", "dokimi.llms_txt", "dokimi.mcp",
        "dokimi.metrics", "dokimi.skills",
    )),
    # What everything shares: defaults, registries, artifact and record I/O, the LLM and
    # process chokepoints, console output.
    ("foundation", (
        "dokimi", "dokimi._version", "dokimi.artifacts", "dokimi.caching", "dokimi.cli_flags",
        "dokimi.cli_model_ref", "dokimi.cli_output", "dokimi.cli_types", "dokimi.exit_codes", "dokimi.config", "dokimi.console",
        "dokimi.container_policy", "dokimi.defaults", "dokimi.docker_cmd",
        "dokimi.intents", "dokimi.judged", "dokimi.llm", "dokimi.llm_cli", "dokimi.llm_json",
        "dokimi.llm_providers", "dokimi.llm_sampling", "dokimi.llm_turn",
        "dokimi.llm_pricing", "dokimi.measure", "dokimi.process", "dokimi.process_hooks", "dokimi.process_io",
        "dokimi.atomic_write", "dokimi.digest", "dokimi.files", "dokimi.frontmatter", "dokimi.model_names",
        "dokimi.provenance", "dokimi.question_ids", "dokimi.records", "dokimi.registry", "dokimi.utils", "dokimi.write_probe",
        "dokimi.yaml_unique", "dokimi.yaml_safe", "dokimi.pattern_glob", "dokimi.brace_alternatives", "dokimi.user_regex",
        "dokimi.judge_rule", "dokimi.spend", "dokimi.spend_preview", "dokimi.text_spans",
        "dokimi.code_spans", "dokimi.dokimi_commit", "dokimi.quote_marks", "dokimi.markdown_cell", "dokimi.markdown_blocks",
        "dokimi.markdown_escapes",
        # Token/cost record the LLM chokepoint fills; it lives under metrics/ but
        # depends on nothing and is read by every LLM caller.
        "dokimi.metrics.usage",
    )),
)

#: Imports that already cross a layer upward, (importer, imported): reason.
#: Empty: the novelty gate reads coverage from dokimi.metrics.bundle_coverage.
LAYER_BASELINE: dict[tuple[str, str], str] = {}

#: Import cycles that exist today, each the exact module set of one SCC: reason.
CYCLE_BASELINE: dict[frozenset[str], str] = {
    frozenset({"dokimi.eval.judge_sequential", "dokimi.eval.judge_validity"}):
        "judge_validity imports the SPRT bounds lazily from judge_sequential",
    frozenset({"dokimi.harnesses.exploration", "dokimi.harnesses.models"}):
        "models imports summarize_exploration lazily; exploration needs OperationRecord",
    frozenset({"dokimi.repos.bases", "dokimi.repos.manifest"}):
        "manifest imports check_bases lazily; bases needs RepoCheckReport",
    frozenset({"dokimi.repos.l0.adapters", "dokimi.repos.l0.core"}):
        "core imports adapters lazily; adapters needs Scan from core",
    frozenset({"dokimi.commands.repo", "dokimi.commands.repo_run"}):
        "repo dispatches to repo_run lazily; repo_run reuses repo's manifest helpers",
}

#: Third-party modules only their wrapper imports: banned module -> the wrapper.
BANNED_IMPORTS: dict[str, str] = {
    "anthropic": "dokimi.llm",
    "langchain_anthropic": "dokimi.llm",
    "langchain_openai": "dokimi.llm",
    "litellm": "dokimi.llm",
    "openai": "dokimi.llm",
}

#: Modules importing a banned module anyway, (importer, banned module): reason.
BANNED_BASELINE: dict[tuple[str, str], str] = {
    ("dokimi.eval.ragas_eval", "langchain_anthropic"):
        "ragas takes a LangChain chat model; dokimi.llm has no LangChain adapter",
    ("dokimi.eval.ragas_eval", "langchain_openai"):
        "ragas takes a LangChain chat model; dokimi.llm has no LangChain adapter",
    ("dokimi.questions.validator", "openai"):
        "embeddings for deduplication; dokimi.llm wraps chat completions only",
}

#: The process wrapper; every other module starts a child through it.
SPAWN_WRAPPER = "dokimi.process"
_SPAWNS = {
    "subprocess": {"Popen", "call", "check_call", "check_output", "getoutput",
                   "getstatusoutput", "run"},
    "os": {"execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
           "popen", "posix_spawn", "posix_spawnp", "spawnl", "spawnle", "spawnlp",
           "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "system"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
}

#: Modules that still start a child directly: module -> (spawn sites, reason).
#: Empty: the docker-* harnesses start every child through dokimi.process.
SPAWN_BASELINE: dict[str, tuple[int, str]] = {}


# --- the import graph -------------------------------------------------------------

#: Edge kinds, strongest first: a module-level import, one inside a function, one
#: under ``if TYPE_CHECKING:``.
MODULE, LAZY, TYPING = "module", "lazy", "typing"
_RANK = {MODULE: 0, LAZY: 1, TYPING: 2}


@dataclass(frozen=True)
class Imports:
    """One package's imports: first-party module edges and third-party names."""

    modules: frozenset[str]
    #: importer -> imported first-party module -> (kind, line)
    edges: Mapping[str, Mapping[str, tuple[str, int]]]
    #: importer -> top-level third-party (or stdlib) module -> line
    external: Mapping[str, Mapping[str, int]]
    trees: Mapping[str, ast.Module]

    @functools.cached_property
    def nodes(self) -> Mapping[str, list[ast.AST]]:
        """module -> ``list(ast.walk(tree))``, walked once on first use for the spawn and exit rules (#1596).

        Not in the fixture's build: each xdist worker builds the fixture, few of them run those rules.
        """
        return {m: list(ast.walk(t)) for m, t in self.trees.items()}


def _module_name(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


_ImportNode = ast.Import | ast.ImportFrom


def _typing_guard_names(imports: Iterable[_ImportNode]) -> tuple[set[str], set[str]]:
    """Names bound to ``TYPE_CHECKING`` and to the ``typing`` module by these imports."""
    flags: set[str] = set()
    modules: set[str] = set()
    for node in imports:
        if isinstance(node, ast.ImportFrom) and node.module == "typing" and not node.level:
            flags |= {a.asname or a.name for a in node.names if a.name == "TYPE_CHECKING"}
        elif isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == "typing"}
    return flags, modules


def _guarded_by_type_checking(test: ast.expr, flags: set[str], modules: set[str]) -> bool:
    if isinstance(test, ast.Name):
        return test.id in flags
    return (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
            and isinstance(test.value, ast.Name) and test.value.id in modules)


def _import_kinds(tree: ast.Module) -> list[tuple[_ImportNode, str]]:
    """Every import of ``tree`` with its kind, in the order ``ast.walk`` meets them.

    One walk of the tree: an import inside a function is lazy, one in the body of an ``if TYPE_CHECKING:``
    (at any depth) is type-only, which wins over lazy, and any other is a module-level import.
    """
    found: list[tuple[_ImportNode, bool, tuple[ast.expr, ...]]] = []
    queue: deque[tuple[ast.AST, bool, tuple[ast.expr, ...]]] = deque([(tree, False, ())])
    while queue:
        node, lazy, guards = queue.popleft()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append((node, lazy, guards))
            continue
        lazy = lazy or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        if isinstance(node, ast.If):
            queue.extend((stmt, lazy, (*guards, node.test)) for stmt in node.body)
            queue.extend((stmt, lazy, guards) for stmt in node.orelse)
        else:  # an import is a statement: no expression holds one, so none is entered
            queue.extend((child, lazy, guards) for child in ast.iter_child_nodes(node)
                         if not isinstance(child, ast.expr))
    flags, modules = _typing_guard_names(node for node, _, _ in found)
    return [(node, TYPING if any(_guarded_by_type_checking(g, flags, modules) for g in guards)
             else LAZY if lazy else MODULE) for node, lazy, guards in found]


def _owner_module(name: str, modules: frozenset[str]) -> str | None:
    """The longest prefix of ``name`` that is a module of the package, if any."""
    while name and name not in modules:
        name = name.rpartition(".")[0]
    return name or None


def _import_targets(node: ast.Import | ast.ImportFrom, here: str,
                    modules: frozenset[str]) -> list[str]:
    """The dotted names one import statement reaches, relative imports resolved."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if node.level:
        base = here.split(".")[: len(here.split(".")) - node.level + 1]
        origin = ".".join(base + ([node.module] if node.module else []))
    else:
        origin = node.module or ""
    # `from pkg import sub` depends on pkg.sub; any other name, on pkg.
    subs = [f"{origin}.{a.name}" for a in node.names if f"{origin}.{a.name}" in modules]
    return subs if len(subs) == len(node.names) else [*subs, origin]


def build_imports(root: Path, package: str = PACKAGE) -> Imports:
    """Parse every module under ``root/package``; nothing is imported."""
    paths = {_module_name(p, root): p for p in sorted((root / package).rglob("*.py"))}
    modules = frozenset(paths)
    trees = {m: ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
             for m, p in paths.items()}

    edges: dict[str, dict[str, tuple[str, int]]] = {}
    external: dict[str, dict[str, int]] = {}
    for mod, tree in trees.items():
        here = mod if paths[mod].name == "__init__.py" else mod.rpartition(".")[0]
        out = edges.setdefault(mod, {})
        ext = external.setdefault(mod, {})
        for node, kind in _import_kinds(tree):
            for target in _import_targets(node, here, modules):
                if target != package and not target.startswith(package + "."):
                    ext.setdefault(target.partition(".")[0], node.lineno)
                    continue
                dst = _owner_module(target, modules)
                if dst is None or dst == mod:
                    continue
                if dst not in out or _RANK[kind] < _RANK[out[dst][0]]:
                    out[dst] = (kind, node.lineno)
    return Imports(modules, edges, external, trees)


def _pop_component(stack: list[str], on_stack: set[str], root: str) -> set[str]:
    """Pop the Tarjan stack down to ``root``: that is one component."""
    component = set()
    while True:
        w = stack.pop()
        on_stack.discard(w)
        component.add(w)
        if w == root:
            return component


def strongly_connected(imports: Imports, kinds: Iterable[str] = (MODULE, LAZY)
                       ) -> list[frozenset[str]]:
    """Import cycles: every SCC with more than one module (Tarjan)."""
    keep = set(kinds)
    graph = {m: sorted(d for d, (k, _) in imports.edges.get(m, {}).items() if k in keep)
             for m in sorted(imports.modules)}
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[frozenset[str]] = []

    def visit(v: str) -> None:
        index[v] = low[v] = len(index)
        stack.append(v)
        on_stack.add(v)
        for w in graph[v]:
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            component = _pop_component(stack, on_stack, v)
            if len(component) > 1:
                found.append(frozenset(component))

    for v in graph:
        if v not in index:
            visit(v)
    return found


# --- the rules --------------------------------------------------------------------


def layer_of(module: str, layers=LAYERS, package: str = PACKAGE) -> str | None:
    """The layer of the longest entry naming ``module`` or a package above it."""
    best: tuple[int, str] | None = None
    for name, entries in layers:
        for entry in entries:
            hit = module == entry or (entry != package and module.startswith(entry + "."))
            if hit and (best is None or len(entry) > best[0]):
                best = (len(entry), name)
    return best[1] if best else None


def layer_violations(imports: Imports, layers=LAYERS) -> dict[tuple[str, str], str]:
    """Every import of a higher layer: (importer, imported) -> description."""
    rank = {name: i for i, (name, _) in enumerate(layers)}
    found = {}
    for src, deps in imports.edges.items():
        src_layer = layer_of(src, layers)
        for dst, (kind, line) in deps.items():
            dst_layer = layer_of(dst, layers)
            if src_layer and dst_layer and rank[dst_layer] < rank[src_layer]:
                found[(src, dst)] = f"{src}:{line} ({src_layer}) imports {dst} ({dst_layer}), {kind}"
    return found


def cycle_problems(found: Iterable[frozenset[str]],
                   baseline: Mapping[frozenset[str], str]) -> list[str]:
    """A cycle not in the baseline, or a baseline entry that is no longer a cycle."""
    found = set(found)
    problems = []
    for cycle in sorted(found - set(baseline), key=sorted):
        grown = [b for b in baseline if b < cycle]
        what = (f"grew from {sorted(min(grown, key=lambda s: (len(s), sorted(s))))}"
                if grown else "is new")
        if any(cycle < b for b in baseline):
            what = "shrank: replace its CYCLE_BASELINE entry with this set"
        problems.append(f"import cycle {sorted(cycle)} {what}")
    for gone in sorted(set(baseline) - found, key=sorted):
        if not any(cycle < gone for cycle in found):
            problems.append(f"baselined cycle {sorted(gone)} is gone: delete it from CYCLE_BASELINE")
    return problems


def banned_imports(imports: Imports, banned=BANNED_IMPORTS) -> dict[tuple[str, str], int]:
    """(importer, banned module) -> line, for every importer but the wrapper."""
    return {(mod, name): line
            for mod, names in imports.external.items()
            for name, line in names.items()
            if name in banned and mod != banned[name]}


def _spawn_imports(nodes: Iterable[ast.AST]) -> tuple[dict[str, str], dict[str, tuple[int, str]]]:
    """Module aliases (alias -> module) and directly imported spawn names
    (alias -> (import line, module)) of a file, given as the nodes of its tree."""
    module_aliases: dict[str, str] = {}
    name_aliases: dict[str, tuple[int, str]] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in _SPAWNS:
                    module_aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module in _SPAWNS and not node.level:
            for a in node.names:
                if a.name in _SPAWNS[node.module]:
                    alias = a.asname or a.name
                    # Keep the earliest import (not the latest) for consistent error reporting
                    if alias not in name_aliases:
                        name_aliases[alias] = (node.lineno, node.module)
    return module_aliases, name_aliases


def spawn_sites(nodes: Sequence[ast.AST]) -> list[int]:
    """Lines that start a child process without :mod:`dokimi.process`, in a module given as ``list(ast.walk(tree))``.

    Each launch counts once: an attribute call (``subprocess.run(...)``) or a call
    through a directly imported name (``execute(...)`` after ``from subprocess import
    run as execute``). A directly imported name that is never called counts at its
    import line, since it may be passed around and called there.
    """
    module_aliases, name_aliases = _spawn_imports(nodes)
    lines: list[int] = []
    called: set[str] = set()
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in name_aliases:
            called.add(func.id)
            lines.append(node.lineno)
        elif (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                and func.attr in _SPAWNS.get(module_aliases.get(func.value.id, ""), ())):
            lines.append(node.lineno)
    lines += [line for alias, (line, _) in name_aliases.items() if alias not in called]
    return sorted(lines)


def stale_entries(baseline: Iterable, found: Iterable) -> list:
    """Baseline entries that no longer match anything found: they must be deleted."""
    return sorted(set(baseline) - set(found))


def spawn_problems(imports: Imports, baseline: Mapping[str, tuple[int, str]],
                   wrapper: str = SPAWN_WRAPPER) -> list[str]:
    counts = {m: spawn_sites(nodes) for m, nodes in imports.nodes.items() if m != wrapper}
    problems = []
    for mod, lines in sorted(counts.items()):
        allowed = baseline.get(mod, (0, ""))[0]
        if len(lines) > allowed:
            problems.append(f"{mod} starts a process at lines {lines}; use {wrapper}.run")
    for mod, (allowed, _) in sorted(baseline.items()):
        now = len(counts.get(mod, []))
        if now < allowed:
            problems.append(f"{mod} has {now} spawn site(s), baseline {allowed}: lower SPAWN_BASELINE")
    return problems


#: Modules that end the process (sys.exit, os._exit, exit, quit, raise SystemExit): only the frontend may.
#: A library raises InputError and cli.main exits 2. Empty: nothing outside the frontend exits.
EXIT_BASELINE: dict[str, tuple[int, str]] = {}


def exit_problems(imports: Imports, baseline: Mapping[str, tuple[int, str]],
                  helper: str = EXIT_HELPER) -> list[str]:
    counts = {m: exit_sites(t, imports.nodes[m]) if may_end_process(imports.nodes[m]) else []
              for m, t in imports.trees.items() if layer_of(m) != "frontend" and m != helper}
    problems = []
    for mod, lines in sorted(counts.items()):
        allowed = baseline.get(mod, (0, ""))[0]
        if len(lines) > allowed:
            problems.append(f"{mod} ends the process at lines {lines}; raise InputError (dokimi.files) "
                            "and let cli.main exit 2")
    for mod, (allowed, _) in sorted(baseline.items()):
        now = len(counts.get(mod, []))
        if now < allowed:
            problems.append(f"{mod} has {now} exit site(s), baseline {allowed}: lower EXIT_BASELINE")
    return problems


# --- the package ------------------------------------------------------------------


@pytest.fixture(scope="module")
def imports() -> Iterable[Imports]:
    # The ~540 trees, built and then frozen with the collector off, are not walked
    # again by each later gen-2 collection of the worker (#1596 F).
    gc.disable()
    try:
        built = build_imports(PROJECT)
        gc.freeze()
    finally:
        gc.enable()
    try:
        yield built
    finally:
        gc.unfreeze()


def test_legacy_utils_exports_still_resolve():
    from dokimi import digest, files, frontmatter, model_names, records, utils

    modules = {
        digest: ("GitDigestTree", "digest_text", "file_contents", "file_digest", "git_tree", "key_bytes", "link_text",
                 "tree_digest"),
        files: ("InputError", "is_symlink_loop", "read_json_input", "read_json_input_bytes", "refuse_device",
                "retry_writable"),
        frontmatter: ("describe_yaml_error", "parse_frontmatter", "parse_frontmatter_strict"),
        model_names: ("check_bedrock_model", "model_identity", "same_evaluator", "same_model",
                      "warn_judge_independence", "warn_recorded_self_judge"),
        records: ("question_id",),
    }
    assert set(utils.__all__) == {name for names in modules.values() for name in names}
    for module, names in modules.items():
        for name in names:
            assert getattr(utils, name) is getattr(module, name)


def test_package_uses_the_new_modules(imports):
    users = sorted(module for module, deps in imports.edges.items() if "dokimi.utils" in deps)
    assert not users, f"{users} import dokimi.utils; import the names from their defining modules"


def test_every_module_is_in_a_layer(imports):
    unplaced = sorted(m for m in imports.modules if layer_of(m) is None)
    assert not unplaced, f"{unplaced} are in no layer: add them to LAYERS in this test"


def test_no_import_crosses_a_layer_upward(imports):
    new = layer_violations(imports)
    added = [desc for edge, desc in sorted(new.items()) if edge not in LAYER_BASELINE]
    assert not added, (
        "imports from a higher layer (see LAYERS in tests/test_import_architecture.py; "
        "frontend modules are imported by no one):\n  " + "\n  ".join(added))


def test_a_fixed_layer_violation_leaves_the_baseline(imports):
    stale = stale_entries(LAYER_BASELINE, layer_violations(imports))
    assert not stale, f"{stale} no longer cross a layer; delete them from LAYER_BASELINE"


def test_import_cycles_do_not_grow(imports):
    problems = cycle_problems(strongly_connected(imports), CYCLE_BASELINE)
    assert not problems, "\n".join(problems)


def test_llm_provider_sdks_go_through_dokimi_llm(imports):
    found = banned_imports(imports)
    added = sorted(f"{m}:{line} imports {name}; use {BANNED_IMPORTS[name]}"
                   for (m, name), line in found.items() if (m, name) not in BANNED_BASELINE)
    stale = stale_entries(BANNED_BASELINE, found)
    assert not added, "\n".join(added)
    assert not stale, f"{stale} no longer import the banned module; delete them from BANNED_BASELINE"


def test_only_the_frontend_ends_the_process(imports):
    problems = exit_problems(imports, EXIT_BASELINE)
    assert not problems, "\n".join(problems)


def test_child_processes_start_through_dokimi_process(imports):
    problems = spawn_problems(imports, SPAWN_BASELINE)
    assert not problems, "\n".join(problems)


def test_baselines_are_explained_and_name_real_modules(imports):
    reasons = [*LAYER_BASELINE.values(), *CYCLE_BASELINE.values(), *BANNED_BASELINE.values(),
               *(reason for _, reason in SPAWN_BASELINE.values()),
               *(reason for _, reason in EXIT_BASELINE.values())]
    assert all(r.strip() for r in reasons), "every baseline entry carries its reason"
    named = {*(m for edge in LAYER_BASELINE for m in edge), *(m for c in CYCLE_BASELINE for m in c),
             *(m for m, _ in BANNED_BASELINE), *SPAWN_BASELINE, *EXIT_BASELINE}
    assert named <= imports.modules, f"{sorted(named - imports.modules)} name no module"


# --- each rule fails on a violation ---------------------------------------------


def _package(tmp_path: Path, files: dict[str, str]) -> Imports:
    for rel, text in {"dokimi/__init__.py": "", **files}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.parent != tmp_path / "dokimi":
            (path.parent / "__init__.py").touch()
    return build_imports(tmp_path)


def test_core_importing_the_frontend_is_a_violation(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/eval/judge.py": "def f():\n    from dokimi.commands import run\n",
        "dokimi/commands/run.py": "",
    })
    assert ("dokimi.eval.judge", "dokimi.commands.run") in layer_violations(imports)


def test_an_upward_import_is_a_violation_even_when_type_only(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/llm.py": ("from typing import TYPE_CHECKING\n"
                          "if TYPE_CHECKING:\n    from dokimi.eval import stats\n"),
        "dokimi/eval/stats.py": "from ..llm import LLM\n",
    })
    found = layer_violations(imports)
    assert set(found) == {("dokimi.llm", "dokimi.eval.stats")}
    assert found[("dokimi.llm", "dokimi.eval.stats")].endswith("typing")


def test_a_new_and_a_grown_cycle_fail_and_a_type_only_one_does_not(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/eval/a.py": "from dokimi.eval import b\n",
        "dokimi/eval/b.py": "def f():\n    from . import a\n",
        "dokimi/eval/c.py": "from dokimi.eval.a import X\n",
        "dokimi/eval/d.py": "import typing\nif typing.TYPE_CHECKING:\n    from . import e\n",
        "dokimi/eval/e.py": "from . import d\n",
    })
    cycles = strongly_connected(imports)
    ab = frozenset({"dokimi.eval.a", "dokimi.eval.b"})
    assert cycles == [ab]
    assert cycle_problems(cycles, {ab: "known"}) == []
    assert "is new" in cycle_problems(cycles, {})[0]
    grown = cycle_problems([ab | {"dokimi.eval.c"}], {ab: "known"})
    assert "grew from" in grown[0]


def test_a_shrunk_or_broken_cycle_must_leave_the_baseline():
    abc = frozenset({"a", "b", "c"})
    assert "shrank" in cycle_problems([frozenset({"a", "b"})], {abc: "known"})[0]
    assert "is gone" in cycle_problems([], {abc: "known"})[0]


def test_a_provider_sdk_outside_the_wrapper_is_banned(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/llm.py": "def f():\n    from litellm import completion\n",
        "dokimi/eval/judge.py": "def f():\n    import litellm.utils\n",
    })
    assert set(banned_imports(imports)) == {("dokimi.eval.judge", "litellm")}


def test_a_direct_spawn_outside_the_wrapper_fails(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/process.py": "import subprocess\nsubprocess.Popen(['x'])\n",
        "dokimi/a.py": "import subprocess as sp\nsp.run(['x'])\nsp.TimeoutExpired\n",
        "dokimi/b.py": "from subprocess import check_output\n",
        "dokimi/c.py": "import os\nos.system('x')\nos.path.join('a')\n",
    })
    problems = spawn_problems(imports, {"dokimi.c": (2, "two sites once")})
    assert [p.split()[0] for p in problems] == ["dokimi.a", "dokimi.b", "dokimi.c"]
    assert "lower SPAWN_BASELINE" in problems[-1]


def test_imported_callable_aliases_count_each_launch_once(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/one.py": "from subprocess import run as execute\nexecute(['x'])\n",
        "dokimi/two.py": "from subprocess import run as execute\nexecute(['x'])\nexecute(['y'])\n",
        "dokimi/idle.py": "from subprocess import run\n",
    })
    assert spawn_sites(imports.nodes["dokimi.one"]) == [2]  # the call, not the import
    assert spawn_sites(imports.nodes["dokimi.two"]) == [2, 3]
    assert spawn_sites(imports.nodes["dokimi.idle"]) == [1]  # never called: the import
    baseline = {"dokimi.one": (1, "one"), "dokimi.two": (1, "one"), "dokimi.idle": (1, "one")}
    problems = spawn_problems(imports, baseline)
    assert problems == ["dokimi.two starts a process at lines [2, 3]; use dokimi.process.run"]


def test_stronger_edge_kind_wins_for_duplicate_imports(tmp_path):
    """A type-only import of b followed by a lazy one must leave a lazy edge, so the
    a <-> b cycle is seen; the order of the two imports does not matter."""
    for name, a_src in {
        "typing_first": ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from dokimi import b\n"
                         "def f():\n    from dokimi import b\n"),
        "lazy_first": ("def f():\n    from dokimi import b\n"
                       "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from dokimi import b\n"),
    }.items():
        root = tmp_path / name
        root.mkdir()
        imports = _package(root, {"dokimi/a.py": a_src, "dokimi/b.py": "from dokimi import a\n"})
        assert imports.edges["dokimi.a"]["dokimi.b"][0] == LAZY
        assert strongly_connected(imports) == [frozenset({"dokimi.a", "dokimi.b"})]


def test_an_import_is_module_lazy_or_type_only_by_where_it_sits(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/a.py": (
            "from typing import TYPE_CHECKING\n"
            "from dokimi import m1\n"
            "try:\n    from dokimi import m2\nexcept ImportError:\n    from dokimi import m3\n"
            "def f(x=1):\n    from dokimi import m4\n"
            "    if TYPE_CHECKING:\n        from dokimi import m5\n"
            "    else:\n        from dokimi import m6\n"
            "    with open(x):\n        import dokimi.m7\n"
            "class C:\n    def g(self):\n        def h():\n            from dokimi import m8\n"
            "if TYPE_CHECKING:\n    from dokimi import m9\n"
            "    def k():\n        from dokimi import m10\n"
            "else:\n    from dokimi import m11\n"
            "async def j():\n    from dokimi import m12\n"),
        **{f"dokimi/m{i}.py": "" for i in range(1, 13)},
    })
    kinds = {dst.removeprefix("dokimi."): kind for dst, (kind, _) in imports.edges["dokimi.a"].items()}
    assert kinds == {"m1": MODULE, "m2": MODULE, "m3": MODULE, "m4": LAZY, "m5": TYPING, "m6": LAZY,
                     "m7": LAZY, "m8": LAZY, "m9": TYPING, "m10": TYPING, "m11": MODULE, "m12": LAZY}


def test_a_stale_layer_or_banned_baseline_entry_is_reported():
    assert stale_entries({("a", "b"): "x", ("c", "d"): "y"}, {("c", "d"): "z"}) == [("a", "b")]
    assert stale_entries({("m", "litellm"): "x"}, {}) == [("m", "litellm")]
    assert stale_entries({}, {("m", "litellm"): 1}) == []


def test_only_typing_TYPE_CHECKING_guards_against_cycles(tmp_path):
    """A non-typing TYPE_CHECKING attribute (e.g., foo.TYPE_CHECKING) should not
    be treated as a typing guard, so a real runtime import is not hidden from the
    cycle check."""
    imports = _package(tmp_path, {
        "dokimi/a.py": ("class Foo:\n    TYPE_CHECKING = False\n"
                       "if Foo.TYPE_CHECKING:\n    from dokimi import b\n"),
        "dokimi/b.py": "from dokimi import a\n",
    })
    cycles = strongly_connected(imports)
    # The edge from a to b is real (not guarded by typing.TYPE_CHECKING), so the cycle is detected
    assert cycles == [frozenset({"dokimi.a", "dokimi.b"})]


def test_spawn_sites_keeps_earliest_import_for_duplicate_aliases(tmp_path):
    """When the same callable is imported multiple times (e.g., in try/except), keep
    the first import line. If called, report the call line; if never called, report
    the earliest import."""
    imports = _package(tmp_path, {
        "dokimi/proc.py": ("try:\n"
                          "    from subprocess import run as execute\n"
                          "except ImportError:\n"
                          "    from os import system as execute\n"
                          "execute(['x'])\n"),
    })
    # The alias is called, so only the call line [5] is reported (earliest import tracked internally)
    lines = spawn_sites(imports.nodes["dokimi.proc"])
    assert lines == [5]


def test_grown_cycle_reports_smallest_proper_subset():
    """When a new cycle is a superset of multiple baselined cycles, report the
    smallest one for clarity (not an arbitrary one dependent on iteration order)."""
    abc = frozenset({"a", "b", "c"})
    ab = frozenset({"a", "b"})
    ac = frozenset({"a", "c"})
    # New cycle is {a, b, c}, which is a superset of both {a, b} and {a, c}
    # Include ab and ac in the found list so they are not reported as gone
    problems = cycle_problems([ab, ac, abc], {ab: "known1", ac: "known2"})
    assert len(problems) == 1
    assert problems == [
        "import cycle ['a', 'b', 'c'] grew from ['a', 'b']"]


def test_aliased_typing_guards_are_typing_only(tmp_path):
    imports = _package(tmp_path, {
        "dokimi/a.py": "from typing import TYPE_CHECKING as TC\nif TC:\n    from dokimi import b\n",
        "dokimi/b.py": "from dokimi import a\n",
        "dokimi/c.py": "import typing as t\nif t.TYPE_CHECKING:\n    from dokimi import d\n",
        "dokimi/d.py": "from dokimi import c\n",
    })
    assert imports.edges["dokimi.a"]["dokimi.b"][0] == TYPING
    assert imports.edges["dokimi.c"]["dokimi.d"][0] == TYPING
    assert strongly_connected(imports) == []


def test_tie_between_equal_size_subsets_is_stable():
    abc = frozenset({"a", "b", "c"})
    ab = frozenset({"a", "b"})
    ac = frozenset({"a", "c"})
    forward = cycle_problems([ab, ac, abc], {ab: "known1", ac: "known2"})
    backward = cycle_problems([ab, ac, abc], {ac: "known2", ab: "known1"})
    assert forward == backward


@pytest.mark.parametrize("source, lines", [
    # a definition's own name does not bind before its header is evaluated (the header runs in the enclosing scope)
    ("import sys\ndef sys(x=sys.exit(2)):\n    pass\n", [2]),
    ("import sys\nclass sys(sys.exit(2)):\n    pass\n", [2]),
    ("import sys\nasync def sys(x=sys.exit(2)):\n    pass\n", [2]),
    # unshadowed builtins exit and quit, bound to another name
    ("stop = exit\nstop(2)\n", [2]),
    ("stop = quit\nstop(2)\n", [2]),
    ("exit = print\nexit(2)\n", []),
    # a function's alias of a binding made later at module level: the function runs after that binding
    ("import sys\ndef f():\n    stop = end\n    stop(2)\nend = sys.exit\nf()\n", [4]),
    ("import sys\ndef f():\n    e = Stop\n    raise e(2)\nStop = SystemExit\nf()\n", [4]),
    # assignment expressions bind their target
    ("import sys\nif (stop := sys.exit):\n    stop(2)\n", [3]),
    # a global declaration sends the name to the module, past the parameter that shadows it
    ("import sys\ndef outer(sys):\n    def inner():\n        global sys\n        sys.exit(2)\n    return inner\n", [5]),
    # a rebinding of the same line is read in source order
    ("import sys; stop = sys.exit; stop(2); stop = None\n", [1]),
    ("import sys; E = SystemExit; raise E(3); E = None\n", [1]),
    ("import sys; s = sys; s.exit(2); s = None\n", [1]),
    # a nonlocal name bound by a plain assignment in the enclosing scope: the sibling's alias reaches the exit
    ("import sys\ndef outer():\n    x = None\n    def inner():\n        nonlocal x\n        x = sys.exit\n    def other():\n        x(2)\n    return other\n", [8]),
    # a name declared twice in one function: both declarations redirect to the module, and the lookup ends there
    ("import sys\ndef f():\n    global sys\n    global sys\n    sys.exit(2)\n", [5]),
    # a chain of nonlocal declarations: the middle scope only declares x, so the binder is the outer one
    ("import sys\ndef outer():\n    x = None\n    def mid():\n        nonlocal x\n        def inner():\n            nonlocal x\n            x = sys.exit\n        inner()\n    def other():\n        x(2)\n    mid()\n    return other\n", [11]),
    # a global rebinding made in a function runs only when it is called: module-level sys.exit is still a site
    ("import sys\ndef f():\n    global sys\n    sys = None\nsys.exit(1)\n", [5]),
    # a pattern capture, a loop, augmented or with target binds after the value that is evaluated first
    ("import sys\ndef f(value):\n    match value:\n        case sys:\n            sys.exit(2)\n", []),
    ("import sys\nfor sys in sys.exit(2):\n    pass\n", [2]),
    ("import sys\nsys += sys.exit(2)\n", [2]),
    ("import sys\nwith sys.exit(2) as sys:\n    pass\n", [2]),
    # in a function the loop target makes sys local, so the iterable reads an unbound name
    ("import sys\nasync def f():\n    async for sys in sys.exit(2):\n        pass\n", []),
    ("import sys\ndef f(value):\n    match value:\n        case [*sys]:\n            sys.exit(2)\n", []),
    ("import sys\ndef f(value):\n    match value:\n        case {**sys}:\n            sys.exit(2)\n", []),
    # arity mismatch and a starred target keep the names as other bindings
    ("import sys\na, b = (sys.exit,)\nb(2)\n", []),
    ("import sys\na, *b = sys.exit, 1\nb(2)\na(2)\n", []),
    # an exit callable or SystemExit unpacked from a literal of the same shape, nested too
    ("import sys\nstop, = (sys.exit,)\nstop(2)\n", [3]),
    ("import sys\na, (b, c) = 1, (sys.exit, 2)\nb(2)\n", [3]),
    # a module-level name is read as builtin until its own assignment runs; a function's local is unbound before it
    ("raise SystemExit(2)\nSystemExit = ValueError\n", [1]),
    ("exit(2)\nexit = print\nquit(2)\nquit = print\n", [1, 3]),
    ("import sys\ndef f():\n    exit(2)\n    exit = print\n", []),
])
def test_exit_sites_resolves_names_by_scope_and_source_order(source, lines):
    assert exit_sites(ast.parse(source)) == lines
