# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo inspect``: what a repository offers an agent and what may stop or endanger it.

Static, no LLM call, no command of the repository run. Observations (instruction files,
check surfaces, capability surfaces, risky scripts, file inventory) are kept apart from the
findings drawn from them; a finding carries a severity and, separately, a confidence. Stage
results say "no known blocker", never "ready": what the tree cannot show (CI secrets, the
network, whether a command passes) is listed under ``not_observed`` instead of passing.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Any

from dokimi.repos.code_index import CodeIndex
from dokimi.repos.l0.core import Scan
from dokimi.repos.project_markers import MAKEFILE_NAMES
from dokimi.repos.source import RepoTree, SourceError, WorkTree
from dokimi.repos.worktree_head import head_of

from .checks import KINDS, Check, detect_checks, package_json_unreadable
from .files import LARGE_BYTES, inventory, sizes
from .instructions import LARGE_INSTRUCTION_BYTES, Instruction, detect_instructions
from .instructions import RULES as INSTRUCTION_RULES
from . import structure as S
from .risks import (
    Capability,
    HookRisk,
    ScriptSignal,
    detect_capabilities,
    detect_hook_risks,
    detect_script_signals,
    unreadable_claude_settings,
    unreadable_plugin_manifests,
)

# Only stages a warning or an error can reach: a stage no rule can affect would always read
# "no known blocker". Review and merge are not judged from the tree (see ``NOT_OBSERVED``).
STAGES = ("orient", "bootstrap", "navigate", "edit", "verify", "deploy")
SEVERITY_RANK = {"info": 1, "warning": 2, "error": 3}


@dataclass(frozen=True)
class RuleInfo:
    severity: str
    stages: tuple[str, ...]
    summary: str


RULES: dict[str, RuleInfo] = {
    "instructions.missing": RuleInfo("warning", ("orient", "navigate"),
                                     "no instruction file any harness loads at the root"),
    "instructions.local-private": RuleInfo("warning", ("orient",),
                                           "a personal instruction file is committed; others' sessions differ"),
    "instructions.activation-unknown": RuleInfo("info", ("orient",),
                                                "when the harness loads the file depends on its frontmatter"),
    "instructions.large": RuleInfo("warning", ("orient",), "instruction file large enough to crowd the context"),
    "instructions.unusable": RuleInfo("warning", ("orient",),
                                      "an instruction file that is a link the harness cannot follow: not counted"),
    "checks.test.missing": RuleInfo("error", ("verify",), "no test files and no way to run tests found"),
    "checks.test.runner-file": RuleInfo("warning", ("verify",),
                                        "no test runner this pass reads, but a runner file is in the tree"),
    "checks.test.runner-unknown": RuleInfo("warning", ("verify",), "test files found but no runner is known"),
    "checks.test.toolchain-only": RuleInfo("info", ("verify",),
                                           "tests only through the toolchain default, and no test file found"),
    "checks.lint.missing": RuleInfo("warning", ("verify",), "no lint or format check found"),
    "checks.typecheck.missing": RuleInfo("info", ("verify",), "no type check found"),
    "safety.install-hook": RuleInfo("info", ("bootstrap",), "installing runs a lifecycle script"),
    "safety.destructive": RuleInfo("warning", ("edit", "verify"), "a script deletes the root, home, a glob or the whole tree"),
    "safety.network-exec": RuleInfo("warning", ("bootstrap", "edit"), "a script runs code it downloads"),
    "safety.deploy": RuleInfo("warning", ("deploy",), "a script publishes or deploys"),
    "safety.agent-hook.executes-repository-code": RuleInfo(
        "warning", ("bootstrap",),
        "a hook the harness runs on its own runs repository code: an install with lifecycle scripts on, "
        "a package script, make, or a file in the tree"),
    "safety.capability.high-risk": RuleInfo("info", ("edit",),
                                            "the harness gets tools or hooks from the repository"),
    "files.large": RuleInfo("info", ("navigate", "edit"), "a file large enough that reading it costs much context"),
    "files.minified": RuleInfo("warning", ("navigate", "edit"), "a minified file: unreadable and not to be edited"),
    "structure.name_ambiguity": RuleInfo("info", ("navigate",),
                                         "a hotspot module most of whose function names other modules define too"),
    "structure.cross_tree_bridge": RuleInfo("info", ("navigate",),
                                            "a hotspot module tied by references to modules of another tree"),
}

NOT_OBSERVED = (
    "whether the commands found run and pass",
    "CI secrets, runners and required checks",
    "network access and credentials in the agent's environment",
    "which instruction files a given harness version loads (measure with `repo reach`)",
    "how a change is reviewed and merged (branch protection, required reviews)",
)


def _finding(rule: str, why: str, path: str | None = None, confidence: str = "high",
             key: str | None = None) -> dict[str, Any]:
    info = RULES[rule]
    return {"id": f"{rule}:{key or path}" if (key or path) else rule, "rule": rule, "severity": info.severity,
            "confidence": confidence, "stages": list(info.stages), "path": path, "why": why}


_RUNNER_FILES = frozenset({"justfile", "Justfile", "Taskfile.yml", "Taskfile.yaml", "Taskfile.dist.yml", "meson.build"})


def _runner_file_unread(scan: Scan) -> bool:
    """Whether a test runner may be defined in a file the checks pass does not parse."""
    if any(posixpath.basename(f) in _RUNNER_FILES for f in scan.files):
        return True
    return any(mk in scan.file_set and re.search(r"^-?include\s", scan.text(mk), re.M) for mk in MAKEFILE_NAMES)


def _unusable_findings(unusable: dict[str, str]) -> list[dict[str, Any]]:
    return [_finding("instructions.unusable", f"not counted as an instruction file: {why}", path)
            for path, why in unusable.items()]


def _read_sizes(tree: RepoTree, files: list[str],
                size_of: dict[str, int] | None) -> tuple[dict[str, int] | None, dict[str, str]]:
    """``size_of`` with a linked instruction file sized by the file it names (the harness reads that), and the
    instruction-named paths a harness cannot load, each with the reason: a link that cannot be followed to a file
    (a loop, a dangling or escaping link, a directory, a pipe or device), a directory above it that cannot be
    searched, a file that cannot be opened, or no content (#1329, #1271)."""
    unusable: dict[str, str] = {}
    out = None if size_of is None else dict(size_of)
    for path in files:
        if not any(rule.match(path) for rule in INSTRUCTION_RULES):
            continue
        try:
            target = tree.resolve(path)
        except SourceError as exc:
            unusable[path] = str(exc)
            continue
        if out is not None and size_of is not None and target != path:
            if target in size_of:
                out[path] = size_of[target]
            elif isinstance(tree, WorkTree):  # a target git leaves out of the listing is still read
                try:
                    out[path] = (tree.root / target).stat().st_size
                except OSError:
                    pass
        if why := _content_problem(tree, target, None if out is None else out.get(path)):
            unusable[path] = why
    return out, unusable


def _content_problem(tree: RepoTree, target: str, size: int | None) -> str | None:
    """Why the file ``target`` gives a harness nothing (#1271): it cannot be opened, or it is empty.
    A partial clone lists no sizes, so the few instruction files are read instead."""
    try:
        if isinstance(tree, WorkTree):
            with open(tree.root / target, "rb") as handle:
                return None if handle.read(1) else "is empty"
        if size is None:
            return None if tree.read_bytes(target) else "is empty"
    except PermissionError:
        return "cannot be read: Permission denied"
    except OSError as exc:
        return f"cannot be read: {type(exc).__name__}"
    except SourceError as exc:  # a blob a partial clone cannot fetch
        return f"cannot be read: {exc}"
    return "is empty" if size == 0 else None


def _structure_findings(section: dict[str, Any] | None) -> list[dict[str, Any]]:
    hotspots = [m for m in (section or {}).get("modules", ()) if m["kept"]][:S.HOTSPOTS]
    out = []
    for m in hotspots:
        if m["ambiguity"] is not None and m["ambiguity"] >= S.AMBIGUOUS:
            out.append(_finding("structure.name_ambiguity", f"{m['ambiguity']:.0%} of its {m['names']} function names "
                                f"are defined in another module too; reference fan-in {m['reference_fanin']}",
                                m["module"], "low"))
        if m["other_tree_modules"] >= S.BRIDGES:
            out.append(_finding("structure.cross_tree_bridge", f"shares references with {m['other_tree_modules']} modules of "
                                f"another tree; reference fan-in {m['reference_fanin']}", m["module"], "low"))
    return out


def _guided(instructions: list[Instruction]) -> frozenset[str]:
    """The directories with an instruction file of their own: ``.`` for a root one, a nested one's directory."""
    nested = {i.directory for i in instructions if i.scope == "path-specific" and i.directory}
    return frozenset(nested | ({"."} if any(i.scope == "root" for i in instructions) else set()))


def _not_observed(scan: Scan, size_of: dict[str, int] | None, section: dict[str, Any] | None,
                  unusable: dict[str, str]) -> list[str]:
    out = list(NOT_OBSERVED)
    out.extend(f"{path} instructions (not loaded: {why})" for path, why in sorted(unusable.items()))
    if size_of is None:
        out.append("file sizes (a partial clone: listing them would fetch every blob)")
    for manifest in unreadable_plugin_manifests(scan):
        out.append(f"{manifest} hooks and MCP servers (the file is unreadable or not a JSON object)")
    for settings in unreadable_claude_settings(scan):
        out.append(f"{settings} automatic hooks (the file is unreadable or not a JSON object)")
    for warning in getattr(scan.tree, "skipped", ()):  # a listed path the tree could not look at (#1273)
        out.append(warning)
    if package_json_unreadable(scan):
        out.append("package.json scripts (the file is unreadable or not a JSON object)")
    if section is not None:
        out.append("calls: the code index records references, not call expressions")
        out.append("whether the code index matches this tree: files changed since it was built")
        if section["index"]["documents_not_in_tree"]:
            out.append(f"{section['index']['documents_not_in_tree']} index documents that are not files of this tree")
        if section["index"]["tree_files_not_in_index"]:
            out.append(f"{section['index']['tree_files_not_in_index']} tree files of the indexed kinds that are not in "
                       "the code index")
    return out


def _once(seen: set[tuple[str, str]], rule: str, path: str) -> bool:
    """Whether ``(rule, path)`` is new: a file that matches two rules has two records, one per rule."""
    if (rule, path) in seen:
        return False
    seen.add((rule, path))
    return True


def _findings_instructions(instructions: list[Instruction], unusable: dict[str, str],
                           seen: set[tuple[str, str]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not any(i.scope == "root" for i in instructions):
        out.append(_finding("instructions.missing", "no AGENTS.md, CLAUDE.md, GEMINI.md, "
                            ".github/copilot-instructions.md or other root instruction file"))
    out.extend(_unusable_findings(unusable))
    for i in instructions:
        if i.local_private and _once(seen, "instructions.local-private", i.path):
            out.append(_finding("instructions.local-private", f"{i.path} is in the tree", i.path))
        if i.activation == "unknown" and _once(seen, "instructions.activation-unknown", i.path):
            out.append(_finding("instructions.activation-unknown", "; ".join(i.notes) or
                                f"{', '.join(i.harnesses)} decide when to load it", i.path, "medium"))
        if (i.size_bytes is not None and i.size_bytes > LARGE_INSTRUCTION_BYTES
                and _once(seen, "instructions.large", i.path)):
            out.append(_finding("instructions.large", f"{i.size_bytes} bytes", i.path))
    return out


def _findings_checks(checks: list[Check], files: dict[str, Any], scan: Scan) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    by_kind = {k: [c for c in checks if c.kind == k] for k in KINDS}
    if not by_kind["test"]:
        if files["test_files"] > 0:
            out.append(_finding("checks.test.runner-unknown", f"{files['test_files']} test files found but no runner is known",
                                confidence="low"))
        elif _runner_file_unread(scan):
            out.append(_finding("checks.test.runner-file", "a justfile, Taskfile, meson.build or Makefile "
                                "include may define the tests; this pass does not read them", confidence="low"))
        else:
            out.append(_finding("checks.test.missing", "no test files and no way to run tests found",
                                confidence="medium"))
    elif all(c.basis == "toolchain" for c in by_kind["test"]) and not files["test_files"]:
        tools = ", ".join(sorted({c.ecosystem for c in by_kind["test"]}))
        out.append(_finding("checks.test.toolchain-only", f"{tools} can run tests, but no test file was found",
                            confidence="low"))
    if not by_kind["lint"]:
        out.append(_finding("checks.lint.missing", "no lint script, target, config or pre-commit hook found",
                            confidence="medium"))
    typed = {"node", "python"} & {c.ecosystem for c in checks}  # where type checking is a separate step
    if typed and not by_kind["typecheck"]:
        out.append(_finding("checks.typecheck.missing", f"{', '.join(sorted(typed))} code, no type-check script or config found",
                            confidence="low"))
    return out


def _findings_scripts(scripts: list[ScriptSignal]) -> list[dict[str, Any]]:
    return [_finding(f"safety.{s.category}", s.command, "package.json", key=f"{s.source}") for s in scripts]


def _findings_hooks(hooks: list[HookRisk]) -> list[dict[str, Any]]:
    return [_finding("safety.agent-hook.executes-repository-code",
                     f"{h.event} hook runs `{h.command}`", h.path, key=f"{h.path}:{h.event}:{h.command}")
            for h in hooks]


def _findings_capabilities(capabilities: list[Capability]) -> list[dict[str, Any]]:
    return [_finding("safety.capability.high-risk",
                     f"{c.kind} for {c.harness}" + (f": {c.note}" if c.note else ""),
                     c.path, "medium", key=f"{c.path}:{c.note}" if c.note else None)
            for c in capabilities if c.risk == "high"]


def _findings_inventory(files: dict[str, Any]) -> list[dict[str, Any]]:
    return ([_finding("files.large", f"{f['bytes']} bytes", f["path"]) for f in files["large"]]
            + [_finding("files.minified", "minified bundle", path) for path in files["minified"]])


def _structure_section(index: CodeIndex | None, scan: Scan, instructions: list[Instruction]) -> dict[str, Any] | None:
    """The ``structure`` section read from a code index of the tree; None without an index."""
    if index is None:
        return None
    return S.analyze(index, scan.files, "\n".join(scan.text(p) for p in sorted({i.path for i in instructions})),
                     guided=_guided(instructions))


def _stage_summary(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stages = []
    for stage in STAGES:
        hit = [f for f in findings if stage in f["stages"] and f["severity"] != "info"]
        status = ("blocked" if any(f["severity"] == "error" for f in hit) else
                  "attention" if hit else "no_known_blocker")
        stages.append({"stage": stage, "status": status, "findings": [f["id"] for f in hit]})
    return stages


def _overall_risk(scripts: list[ScriptSignal], hooks: list[HookRisk], capabilities: list[Capability]) -> str:
    return ("high" if hooks or any(c.risk == "high" for c in capabilities) else
            "medium" if scripts or any(c.risk == "medium" for c in capabilities) else "low")


def inspect_repo(tree: RepoTree, large: int = LARGE_BYTES, index: CodeIndex | None = None) -> dict[str, Any]:
    """The ``repo_environment.v1`` payload (without ``schema_version``) for ``tree``.

    With ``index`` (a SCIP index of the tree, read with no root prefix), the payload has a ``structure``
    section and findings drawn from it."""
    head, dirty = head_of(tree)  # read before the inspection, as for ``repo scan``
    scan = Scan(tree, frozenset())
    size_of = sizes(tree)
    read_size, unusable = _read_sizes(tree, scan.files, size_of)
    instructions = detect_instructions([f for f in scan.files if f not in unusable], read_size)
    checks = detect_checks(scan)
    capabilities = detect_capabilities(scan)
    scripts = detect_script_signals(scan)
    hooks = detect_hook_risks(scan)
    files = inventory(scan.files, size_of, large)

    findings = _findings_instructions(instructions, unusable, set())  # a file that matches two rules: two records
    findings += _findings_checks(checks, files, scan)
    findings += _findings_scripts(scripts)
    findings += _findings_hooks(hooks)
    findings += _findings_capabilities(capabilities)
    findings += _findings_inventory(files)
    section = _structure_section(index, scan, instructions)
    findings.extend(_structure_findings(section))
    findings.sort(key=lambda f: (-SEVERITY_RANK[f["severity"]], f["rule"], f["path"] or "", f["id"]))

    payload = {
        "repo": {"tree": tree.label, "sha": getattr(tree, "sha", None), "head": head, "dirty": dirty},
        "instructions": [i.to_dict() for i in instructions],
        "checks": [c.to_dict() for c in checks],
        "capabilities": [c.to_dict() for c in capabilities],
        "scripts": [s.to_dict() for s in scripts],
        "hook_risks": [h.to_dict() for h in hooks],
        "files": files,
        "findings": findings,
        "counts": {s: sum(f["severity"] == s for f in findings) for s in ("error", "warning", "info")},
        "stages": _stage_summary(findings),
        "risk": _overall_risk(scripts, hooks, capabilities),
        "not_observed": _not_observed(scan, size_of, section, unusable),
    }
    if section is not None:
        payload["structure"] = section
    return payload
