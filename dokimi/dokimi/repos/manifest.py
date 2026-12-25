# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Load and validate a repository's ``repo-eval.yaml`` (``repo_manifest.v1``).

The manifest and the tasks it points at belong to the scanned repository
(docs/repo-evaluation-contract.md). This module checks them in two passes:

- :func:`load_manifest` — the manifest on its own: JSON Schema shape, then the
  rules a schema cannot express (root-relative paths, allowed placeholders).
  Any failure raises :class:`ManifestError`.
- :func:`check_repo` — the manifest against one snapshot of the repository:
  declared paths exist, guidance globs match something, and every task
  directory carries a ``task.json`` whose core keys follow the contract (§3).
  Problems are collected into a :class:`RepoCheckReport`, not raised.

Keys in ``task.json`` beyond the core and workspace keys belong to the
repository's grader and are not read.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Callable

import yaml

from dokimi.artifacts import schema_errors
from dokimi.measure import SCORE_BOUND, as_float, is_finite
from dokimi.pattern_glob import match_posix_glob as match_glob
from dokimi.provenance import ProvenanceError, parse_provenance, parse_version

from .graders import DATA_FILES, NAMES as BUILTIN_NAMES, PREFIX as BUILTIN_PREFIX, TASK_PROBLEMS
from .graders.hidden_tests import HIDDEN_DIR, hidden_files, hidden_source
from .graders.mutation import file_problems as mutation_file_problems
from .guidance_globs import glob_selects
from .host_spec import HostSpecError, parse_host
from .instruction_rules import expand_instruction_globs
from .process_metrics import Counter, parse_counters
from .probes import parse_probes
from .source import GitTree, LinkLoopError, RepoTree, SourceArgumentError, SourceError, _NoSuchPath
from .useful_spec import UsefulSpecError, parse_useful

SCHEMA_VERSION = "repo_manifest.v1"
_RUN_KEYS = ("eval_dir", "tasks", "entry_points")
# entry_points may be left out: a task whose grader is built in (`dokimi:*`) needs no command, other than
# `dokimi:hidden_tests`, which needs entry_points.test (contract §2)
_REQUIRED_RUN_KEYS = ("eval_dir", "tasks")
DEFAULT_MANIFEST_PATH = ".agent-eval/repo-eval.yaml"
PLACEHOLDERS = frozenset({"eval_dir", "source_dir", "run_dir", "out", "task", "tests"})
# entry_points.test runs on a task's hidden test files ({tests}) and writes a JUnit report to {out} (contract §2)
_TEST_ENTRY_POINT = "entry_points/test"
# {source_dir} is a full-history clone, so it holds every fix: only the grading
# container gets it (contract §2).
_SOURCE_DIR_ENTRY_POINTS = frozenset({"entry_points/grade", "entry_points/oracle"})
# An egress host (contract §2), the same pattern as harness_profile.v1 `egress`: DNS labels
# (1-63 characters), optional :port (1-65535). `*` stands for exactly one whole label, and the last two labels are literal,
# so `*.example.com` and `bedrock-runtime.*.amazonaws.com` pass while `*`, `**` and `*.com` do not.
HOST_PATTERN = r"^(?:(?:\*|[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?::(?:[1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5]))?$"
_HOST_RE = re.compile(HOST_PATTERN)
# A commit SHA, optionally its parent. Branches, tags and HEAD move between
# repetitions, so they are refused (contract §3).
_BASE_RE = re.compile(r"^([0-9a-f]{7,40})(\^?)$")
TASK_REQUIRED = ("id", "family", "base", "prompt", "grader")
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")


# Run-dir entries the framework creates itself and the agent's container does not mount. An `image.env`
# scratch directory with one of these names would hand the agent the framework's own entry. The
# mounted ones (workspace, home, config) are not scratch and stay allowed: nothing new is mounted.
RESERVED_RUN_ENTRIES = frozenset({
    "grade-home", "agent-git",
    "meta.json", "task.json", "answer.txt", "events.jsonl", "run_context.json", "result.json", "grade.json",
    "agent.stdout", "agent.stderr", "grade.log", "grade.err", "oracle.log", "oracle.err",
    "egress.jsonl", "egress-sidecar.log",
    "isolation.log", "isolation.err", "test.log", "test.err", "hidden-tests.xml", "hidden-tests.json",
    "commands.json", "commands", "mutation.json", "mutation", "canaries.json",
})
_SCRATCH_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RUN_DIR_PREFIX = "{run_dir}/"


def _plain_part(part: str, first: bool) -> bool:
    if first:  # the entry itself: no leading dot (the runner's temporary files), no trailing dot (folded on Windows)
        return bool(_SCRATCH_PART.fullmatch(part)) and not part.endswith(".")
    return bool(re.fullmatch(r"[A-Za-z0-9._-]+", part)) and part not in (".", "..")


def scratch_name(value: str) -> str | None:
    """The run-dir entry an ``image.env`` value places state in, ``None`` for a value outside ``{run_dir}``.

    ``{run_dir}/ob`` and ``{run_dir}/ob/sub`` give ``ob``. Every component must be a plain name, and
    the first must not be a framework entry (compared without case: the host may fold it). Anything
    else (``{run_dir}//tmp``, ``..``, a NUL, a backslash) raises ``ValueError``.
    """
    if not value.startswith(_RUN_DIR_PREFIX):
        return None
    parts = value.removeprefix(_RUN_DIR_PREFIX).removesuffix("/").split("/")
    bad = next((p for i, p in enumerate(parts) if not _plain_part(p, first=i == 0)), None)
    if bad is not None:
        raise ValueError(f"{value!r}: {bad!r} is not a plain name (letters, digits, '.', '_' and '-', "
                         "starting with a letter or digit)")
    if parts[0].casefold() in RESERVED_RUN_ENTRIES:
        raise ValueError(f"{value!r}: {parts[0]!r} is a directory or file the runner creates in the run dir")
    return parts[0]


class ManifestError(ValueError):
    """The manifest is malformed; ``errors`` lists every problem found."""

    def __init__(self, path: str, errors: list[str]):
        self.path = path
        self.errors = errors
        super().__init__(f"{path}: invalid {SCHEMA_VERSION}:\n" + "\n".join(f"  - {e}" for e in errors))


@dataclass(frozen=True)
class CacheSpec:
    name: str
    path: str


@dataclass(frozen=True)
class ImageSpec:
    dockerfile: str
    caches: tuple[CacheSpec, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    network: str = "none"


@dataclass(frozen=True)
class RepoManifest:
    """A validated ``repo-eval.yaml``. Every path is relative to the repository root."""

    path: str
    id: str
    guidance_globs: tuple[str, ...]
    # None in a guidance-only manifest: enough for `scan` and `reach`, not for running tasks
    eval_dir: str | None = None
    entry_points: dict[str, str] = field(default_factory=dict)
    tasks: str | None = None
    also_scan: tuple[str, ...] = ()
    source_url: str | None = None
    image: ImageSpec | None = None
    explore_tasks: str | None = None
    build_systems: tuple[str, ...] = ()
    process_metrics: dict[str, Counter] = field(default_factory=dict)
    probes: dict[str, tuple[str, ...]] = field(default_factory=dict)  # target -> patterns (repos/probes.py)
    label_host: bool = False  # `repo run` runs a task the host misses, and records the miss (contract §4.3)
    # `guidance.instructions: all`: guidance_globs then holds `declared_globs` and the instruction globs after them
    instructions_all: bool = False
    declared_globs: tuple[str, ...] = ()

    @property
    def written_globs(self) -> tuple[str, ...]:
        """The globs the manifest spells itself: the ones a glob that matches no file is reported for."""
        return self.declared_globs if self.instructions_all else self.guidance_globs

    @property
    def runnable(self) -> bool:
        """Whether the manifest declares tasks to run, or only the guidance to check."""
        return self.eval_dir is not None

    def run_paths(self) -> tuple[str, str]:
        """``(eval_dir, tasks)``; a guidance-only manifest raises :class:`ManifestError`."""
        if self.eval_dir is None or self.tasks is None:
            raise ManifestError(self.path, [
                "guidance-only manifest: running tasks needs eval_dir and tasks "
                "(docs/repo-evaluation-contract.md §2)"
            ])
        return self.eval_dir, self.tasks

    def in_eval_dir(self, path: str) -> bool:
        return self.eval_dir is not None and is_within(path, self.eval_dir)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "id": self.id,
            "manifest": self.path,
            "source_url": self.source_url,
            "eval_dir": self.eval_dir,
            "guidance": {
                **({"instructions": "all"} if self.instructions_all else {}),
                **({"globs": list(self.written_globs)} if self.written_globs or not self.instructions_all else {}),
                "also_scan": list(self.also_scan),
            },
            "image": None if self.image is None else {
                "dockerfile": self.image.dockerfile,
                "caches": [c.__dict__ for c in self.image.caches],
                "env": dict(self.image.env),
                "network": self.image.network,
            },
            "entry_points": dict(self.entry_points),
            "tasks": self.tasks,
            "explore_tasks": self.explore_tasks,
            "build_systems": list(self.build_systems),
            "process_metrics": {name: {"regex": c.pattern.pattern, "match": c.field}
                                for name, c in self.process_metrics.items()},
            **({"probes": {t: list(p) for t, p in self.probes.items()}} if self.probes else {}),
            **({"label_host": True} if self.label_host else {}),
        }


@dataclass
class TaskSummary:
    id: str
    family: str
    base: str
    grader: str
    gate: tuple[str, ...]
    score: dict[str, Any] | None = None
    egress: tuple[str, ...] = ()
    setup_patches: tuple[str, ...] = ()  # their paths in the eval tree


@dataclass
class RepoCheckReport:
    """Outcome of :func:`check_repo`. ``ok`` means no errors; warnings do not fail."""

    tree: str
    manifest: RepoManifest
    tasks: list[TaskSummary] = field(default_factory=list)
    guidance_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # guidance file count per task base, filled when the bases were readable
    guidance_by_base: dict[str, int] | None = None
    # a task patch link that no run can open (#1275): an input the command refuses, not a failed check
    refused: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        families: dict[str, int] = {}
        for task in self.tasks:
            families[task.family] = families.get(task.family, 0) + 1
        return {
            "tree": self.tree,
            "ok": self.ok,
            "manifest": self.manifest.to_dict(),
            "guidance_files": self.guidance_files,
            "guidance_by_base": self.guidance_by_base,
            "tasks": {"count": len(self.tasks), "by_family": dict(sorted(families.items()))},
            "errors": self.errors,
            "warnings": self.warnings,
            "notes": self.notes,
        }


def _is_file(tree: RepoTree, path: str) -> bool:
    """``tree.is_file``, with a path whose links loop counted as no file (#1300); a path that leaves the tree still raises."""
    try:
        return tree.is_file(path)
    except LinkLoopError:
        return False


def _file_problem(tree: RepoTree, path: str, what: str, name: str, report: RepoCheckReport | None) -> str | None:
    """Why ``path`` is no file to read, or None; a link out of the repository also marks ``report`` refused (#1275)."""
    try:
        if _is_file(tree, path):
            return None
    except (OSError, SourceArgumentError, _NoSuchPath) as exc:  # a link that leaves the repository, dangles or loops; a failed git show propagates
        if report is not None and str(exc).startswith("path escapes the repository: "):
            report.refused = True
        return f"{what} {name!r}: {exc}"
    return f"{what} does not exist: {name}"


def load_manifest(tree: RepoTree, path: str = DEFAULT_MANIFEST_PATH) -> RepoManifest:
    """Read and validate the manifest at ``path`` inside ``tree``."""
    if not (is_file := _is_file(tree, path)) and path not in tree.files():
        raise ManifestError(path, [f"manifest not found in {tree.label}"])
    try:  # a listed path that is no file is a link to nothing, a directory or a loop: resolve's error names which
        raw = yaml.safe_load(tree.read_text(path if is_file else tree.resolve(path)))
    except yaml.YAMLError as exc:
        raise ManifestError(path, [f"not valid YAML: {exc}"]) from exc
    except (OSError, UnicodeDecodeError, RecursionError) as exc:  # unreadable, not UTF-8, deeply nested `[`
        raise ManifestError(path, [f"cannot read: {exc}"]) from exc
    except SourceError as exc:
        if not is_file:
            raise ManifestError(path, [str(exc)]) from exc
        raise  # a failed read (git show) or a path that leaves the tree: SourceError is a ValueError
    except ValueError as exc:  # a date PyYAML cannot build, such as 2026-99-99: not a YAML syntax error
        raise ManifestError(path, [f"not valid YAML: {exc}"]) from exc
    return parse_manifest(raw, path)


def parse_manifest(raw: Any, path: str = "<manifest>") -> RepoManifest:
    """Validate an already-parsed manifest mapping."""
    # The schema says this too (dependentRequired); said first, in the manifest's own terms.
    # A runnable manifest needs eval_dir and tasks; a guidance-only one, none of the run keys (contract §2).
    run_keys = [k for k in _RUN_KEYS if k in raw] if isinstance(raw, dict) else []
    missing = [k for k in _REQUIRED_RUN_KEYS if k not in raw] if run_keys else []
    if missing:
        raise ManifestError(path, [f"{', '.join(run_keys)} without {', '.join(missing)}: a manifest "
                                   "that runs tasks needs eval_dir and tasks; entry_points, when present, needs both"])
    needs_eval = [k for k in ("image", "explore_tasks", "process_metrics", "label_host")
                  if isinstance(raw, dict) and k in raw and not run_keys]
    if needs_eval:
        raise ManifestError(path, [f"{', '.join(needs_eval)} without eval_dir and tasks: "
                                   "only a manifest that runs tasks uses them"])
    errors = schema_errors(SCHEMA_VERSION, raw) or _guidance_problems(raw)
    if errors:
        raise ManifestError(path, errors)

    for key, value in _path_fields(raw):
        problem = _path_problem(value)
        if problem:
            errors.append(f"{key}: {problem}: {value!r}")
    if "eval_dir" in raw and _norm(raw["eval_dir"]) == ".":
        errors.append("eval_dir: must be a subdirectory; it is deleted from every workspace")
    image = raw.get("image") or {}
    templates = [(f"entry_points/{k}", v) for k, v in (raw.get("entry_points") or {}).items()]
    templates += [(f"image/env/{k}", v) for k, v in (image.get("env") or {}).items()]
    for key, value in templates:
        found = set(_PLACEHOLDER_RE.findall(value))
        unknown = sorted(found - PLACEHOLDERS)
        if unknown:
            errors.append(f"{key}: unknown placeholder(s) {unknown}; allowed: {sorted(PLACEHOLDERS)}")
        if "source_dir" in found and key not in _SOURCE_DIR_ENTRY_POINTS:
            errors.append(f"{key}: {{source_dir}} holds the full history and is only for grade and oracle")
        errors += _test_entry_problems(key, found)
    if any("{source_dir}" in v for _, v in templates) and not (raw.get("source") or {}).get("url"):
        errors.append("source/url: required when an entry point uses {source_dir}, which clones it")
    for key, value in (image.get("env") or {}).items():
        try:
            scratch_name(value)
        except ValueError as exc:
            errors.append(f"image/env/{key}: {exc}")
    cache_names = [c["name"] for c in image.get("caches") or []]
    duplicates = sorted({n for n in cache_names if cache_names.count(n) > 1})
    if duplicates:
        errors.append(f"image/caches: duplicate cache name(s) {duplicates}")
    counters = parse_counters(raw.get("process_metrics") or {}, errors)
    probes = parse_probes(raw.get("probes"), errors)
    if errors:
        raise ManifestError(path, errors)

    return RepoManifest(
        path=path,
        id=raw["id"],
        eval_dir=_norm(raw["eval_dir"]) if "eval_dir" in raw else None,
        **_guidance_fields(raw["guidance"]),
        also_scan=tuple(raw["guidance"].get("also_scan") or ()),
        entry_points=dict(raw.get("entry_points") or {}),
        tasks=_norm(raw["tasks"]) if "tasks" in raw else None,
        source_url=(raw.get("source") or {}).get("url"),
        image=None if not image else ImageSpec(
            dockerfile=_norm(image["dockerfile"]),
            caches=tuple(CacheSpec(c["name"], c["path"]) for c in image.get("caches") or ()),
            env=dict(image.get("env") or {}),
            network=image.get("network", "none"),
        ),
        explore_tasks=_norm(raw["explore_tasks"]) if raw.get("explore_tasks") else None,
        build_systems=tuple(raw.get("build_systems") or ()),
        process_metrics=counters,
        probes=probes,
        label_host=bool(raw.get("label_host", False)),
    )


def _guidance_problems(raw: dict[str, Any]) -> list[str]:
    """The schema leaves ``globs`` optional, so a version widened in place stays valid: one of the two is needed here."""
    return [] if {"globs", "instructions"} & raw["guidance"].keys() else ["guidance: give globs, or instructions: all (contract §2)"]


def _guidance_fields(guidance: dict[str, Any]) -> dict[str, Any]:
    """The manifest fields of ``guidance``: with ``instructions: all`` the instruction globs follow the declared ones."""
    declared = tuple(guidance.get("globs") or ())
    if guidance.get("instructions") != "all":
        return {"guidance_globs": declared}
    return {"guidance_globs": expand_instruction_globs(declared), "instructions_all": True, "declared_globs": declared}


def _test_entry_problems(key: str, found: set[str]) -> list[str]:
    """``{tests}`` belongs to ``entry_points.test`` alone, which must name it and ``{out}``, its report."""
    if key != _TEST_ENTRY_POINT:
        return [f"{key}: {{tests}} is only for entry_points.test"] if "tests" in found else []
    return [f"{key}: must name {{{p}}} ({why})" for p, why in
            (("tests", "the hidden test files"), ("out", "the JUnit XML report it writes")) if p not in found]


def check_repo(tree: RepoTree, manifest: RepoManifest,
               open_base: Callable[[str], RepoTree] | None = None) -> RepoCheckReport:
    """Check ``manifest`` against the snapshot in ``tree``.

    With ``open_base`` (a task ``base`` to its tree), every base must resolve,
    and guidance globs are evaluated at each base too (contract §2).
    """
    report = RepoCheckReport(tree=tree.label, manifest=manifest)
    if manifest.eval_dir is None or manifest.tasks is None:
        report.warnings.extend(f"guidance glob matches no file: {p}"
                               for p in _check_guidance(tree, manifest, report))
        report.notes.append("guidance-only manifest: no eval_dir or tasks, "
                            "so `repo scan` and `repo reach` apply and `repo run` does not")
        return report
    _check_eval_paths(tree, manifest, report)

    files = tree.files()
    unmatched = _check_guidance(tree, manifest, report)
    inside_eval = [f for f in report.guidance_files if manifest.in_eval_dir(f)]
    if inside_eval:
        report.warnings.append(
            f"guidance files inside eval_dir are removed from every workspace: {inside_eval}"
        )

    if tree.is_dir(manifest.tasks):
        _check_tasks(tree, manifest, files, report)
        report.errors.extend(grade_problems(manifest, report.tasks))
    else:
        report.errors.append(f"tasks directory does not exist: {manifest.tasks}")
    if open_base is None:
        report.warnings.extend(f"guidance glob matches no file: {p}" for p in unmatched)
        _check_mcp_at_tree(tree, report)
    else:
        from .bases import check_bases

        check_bases(report, open_base, unmatched, tree)
    return report


def grade_problems(manifest: RepoManifest, tasks: list[TaskSummary]) -> list[str]:
    """``entry_points.grade`` is required only when some task's grader is not a built-in ``dokimi:`` one, and
    ``entry_points.test`` when some task's is ``dokimi:hidden_tests``."""
    problems = []
    own = sorted(t.id for t in tasks if not t.grader.startswith(BUILTIN_PREFIX))
    if own and not manifest.entry_points.get("grade"):
        problems.append(f"entry_points/grade: required, since these tasks use the repository's own grader "
                        f"(not {BUILTIN_PREFIX}*): {', '.join(own)}")
    hidden = sorted(t.id for t in tasks if t.grader == f"{BUILTIN_PREFIX}hidden_tests")
    if hidden and not manifest.entry_points.get("test"):
        problems.append(f"entry_points/test: required, since these tasks run their hidden tests with it "
                        f"({BUILTIN_PREFIX}hidden_tests): {', '.join(hidden)}")
    return problems


def _check_mcp_at_tree(tree: RepoTree, report: RepoCheckReport) -> None:
    """Warn about a malformed ``.mcp.json`` at the snapshot (no task base to read); ``repo run`` is what refuses it."""
    from .bases import MCP_CONFIG, tree_mcp_error

    problem = tree_mcp_error(tree)
    if problem:
        report.warnings.append(f"{MCP_CONFIG} at the eval tree is {problem}; `repo run --tools all` would fail "
                               "every cell as a task failure")


def _check_eval_paths(tree: RepoTree, manifest: RepoManifest, report: RepoCheckReport) -> None:
    """The eval_dir, image Dockerfile and explore_tasks the manifest names exist, and stay inside eval_dir."""
    eval_dir = manifest.eval_dir
    if eval_dir is None:
        return
    if not tree.is_dir(eval_dir):
        report.errors.append(f"eval_dir does not exist: {eval_dir}")
    elif not is_within(manifest.path, eval_dir):
        report.warnings.append(
            f"manifest {manifest.path} is outside eval_dir {eval_dir}, "
            "so it stays visible to the agent"
        )
    if manifest.image is not None and (found := _file_problem(tree, manifest.image.dockerfile, "image/dockerfile", manifest.image.dockerfile, report)):
        report.errors.append(found)
    if manifest.explore_tasks and not tree.is_dir(manifest.explore_tasks):
        report.errors.append(f"explore_tasks does not exist: {manifest.explore_tasks}")
    elif manifest.explore_tasks and not is_within(manifest.explore_tasks, eval_dir):
        report.errors.append(
            f"explore_tasks {manifest.explore_tasks} is outside eval_dir {eval_dir}; "
            "its reference answers would be visible to the agent"
        )


def require_runnable(manifest: RepoManifest) -> None:
    """Refuse a guidance-only manifest where tasks are about to be prepared or run."""
    manifest.run_paths()


def _check_guidance(tree: RepoTree, manifest: RepoManifest, report: RepoCheckReport) -> list[str]:
    """Fill ``report.guidance_files``; return the globs that matched nothing."""
    files = tree.files()
    unmatched = []
    written = manifest.written_globs
    for pattern in manifest.guidance_globs:
        matched = [f for f in files if glob_selects(manifest.guidance_globs, pattern, f)]
        if not matched and pattern in written:
            unmatched.append(pattern)
        for m in matched:
            if m in report.guidance_files:
                continue
            report.guidance_files.append(m)  # `repo reach` lists the ones it cannot follow, so the list keeps them
            why = unreadable_guidance(tree, m)
            if why:
                report.warnings.append(f"guidance file not scanned: {m}: {why}")
    for pattern in manifest.also_scan:
        if not any(match_glob(pattern, f) for f in files):
            report.warnings.append(f"guidance/also_scan matches no file: {pattern}")
    return unmatched


def unreadable_guidance(tree: RepoTree, path: str) -> str | None:
    """Why a guidance glob match is no file to read (a link to a directory, a loop), or None (#1304)."""
    try:
        tree.resolve(path)  # as `repo scan` does
    except (OSError, SourceError) as exc:  # a stat on an unsearchable directory raises PermissionError
        return str(exc)
    return None


def _missing_patch(tree: RepoTree, path: str, patch: str) -> str:
    """The message for a patch the tree has no file for; a path under a submodule says so (#1304)."""
    if isinstance(tree, GitTree):
        linked = tree.gitlinks()
        real = path
        try:
            real = tree._follow(path)  # a directory link may lead into the submodule; its files are not listed
        except SourceError:
            pass
        for parent in [*reversed(PurePosixPath(real).parents), *reversed(PurePosixPath(path).parents)]:
            if parent.as_posix() in linked:
                return (f"patch file does not exist: {patch}: {parent.as_posix()} is a submodule, "
                        "and its contents are not part of the commit")
    return f"patch file does not exist: {patch}"


def _check_tasks(tree: RepoTree, manifest: RepoManifest, files: list[str], report: RepoCheckReport) -> None:
    eval_dir, tasks = manifest.run_paths()
    if not is_within(tasks, eval_dir):
        report.errors.append(
            f"tasks {manifest.tasks} is outside eval_dir {manifest.eval_dir}; "
            "task content would be visible to the agent"
        )
    task_dirs = sorted({
        PurePosixPath(f).parent.as_posix() for f in files
        if PurePosixPath(f).name == "task.json"
        and PurePosixPath(f).parent.parent.as_posix() == manifest.tasks
    })
    if not task_dirs:
        report.errors.append(f"no <task>/task.json found under {manifest.tasks}")
    for task_dir in task_dirs:
        _check_task(tree, task_dir, report)


def _expected_skill_problems(raw: dict) -> list[str]:
    expected = raw.get("expected_skill")
    if expected is not None and not (isinstance(expected, str) and expected and "/" not in expected):
        return ["expected_skill must be a skill name (its directory name)"]
    return []


def _read_task_json(tree: RepoTree, where: str) -> tuple[Any, str]:
    """The parsed task.json and "", or None and what is wrong with it."""
    try:
        return json.loads(tree.read_text(tree.resolve(where))), ""
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        return None, f"not valid JSON: {exc}"
    except (OSError, SourceArgumentError, _NoSuchPath) as exc:  # a link that loops, names a directory or nothing (also past an absent directory), or leaves the tree; a failed git show is raised
        return None, f"cannot read task.json: {exc}"
    except SourceError:  # a failed git show, itself a ValueError
        raise
    except ValueError as exc:  # a number past the digit limit
        return None, f"not valid JSON: {exc}"


def task_key_problems(raw: dict[str, Any], name: str) -> list[str]:
    """What is wrong with the required keys of a ``task.json`` in the directory ``name``: one rule for
    ``eval check`` and for ``repo run`` (#1301)."""
    problems = [f"missing or empty required key '{k}'" for k in TASK_REQUIRED
                if not isinstance(raw.get(k), str) or not raw[k].strip()]
    if isinstance(raw.get("id"), str) and raw["id"] != name:
        problems.append(f"id {raw['id']!r} does not equal the directory name {name!r}")
    return problems


def _patch_file_problem(tree: RepoTree, task_dir: str, patch: str) -> tuple[str, bool] | None:
    """What stops a run from opening ``patch``, or None; the flag is true for a link the run refuses. As
    ``_task_file`` in ``workspace.py`` (#1275): the file the path names, links followed, must be a file inside the
    task directory."""
    path = f"{task_dir}/{patch}"
    try:
        if not tree.is_file(path):
            return _missing_patch(tree, path, patch), False
        target = tree.resolve(path)
        real_dir = tree.resolve(task_dir, dirs=True)  # the task directory may itself be reached through a link
    except (OSError, SourceError) as exc:  # a link that leaves the repository (also past its own name), dangles or loops
        # only an escape is a refusal; a dangling or looping link is an ordinary error, reported with the error's own
        # words (``GitTree`` raises the same SourceArgumentError for a dangling link, so the type cannot tell them apart)
        return f"patch {patch!r}: {exc}", str(exc).startswith("path escapes the repository: ")
    if not target.startswith(f"{real_dir}/"):
        return f"patch {patch!r} is not a file in the task directory: it links to {target}", True
    return None


def _check_task(tree: RepoTree, task_dir: str, report: RepoCheckReport) -> None:
    name = PurePosixPath(task_dir).name
    where = f"{task_dir}/task.json"
    if re.search(r"[\s,]", name):
        # tasks, smoke-tasks and exclude-tasks are lists of ids split on whitespace and commas, so an id
        # containing either could never be named there
        report.errors.append(f"{where}: task id {name!r} contains whitespace or a comma; task ids are "
                             "split on whitespace and commas in the workflow's tasks, smoke-tasks and exclude-tasks inputs")
        return
    raw, unreadable = _read_task_json(tree, where)
    if unreadable:
        report.errors.append(f"{where}: {unreadable}")
        return
    if not isinstance(raw, dict):
        report.errors.append(f"{where}: must be a JSON object")
        return
    problems = task_key_problems(raw, name)

    if "setup_patch" in raw and "setup_patches" in raw:
        problems.append("give setup_patch or setup_patches, not both")
    patches = raw.get("setup_patches", [raw["setup_patch"]] if "setup_patch" in raw else [])
    if not isinstance(patches, list) or not all(isinstance(p, str) for p in patches):
        problems.append("setup_patches must be a list of paths")
        patches = []
    setup = tuple(f"{task_dir}/{p}" for p in patches)
    if "review_patch" in raw:
        if isinstance(raw["review_patch"], str):
            patches = [*patches, raw["review_patch"]]
        else:
            problems.append("review_patch must be a path")
    for patch in patches:
        problem = _path_problem(patch)
        if problem:
            problems.append(f"patch {patch!r}: {problem}")
        elif found := _patch_file_problem(tree, task_dir, patch):
            problems.append(found[0])
            report.refused = report.refused or found[1]
    grader = raw.get("grader")
    if isinstance(grader, str) and grader.startswith(BUILTIN_PREFIX):
        problems += _builtin_problems(tree, task_dir, raw, grader[len(BUILTIN_PREFIX):], report)

    base = raw.get("base")
    if isinstance(base, str) and base.strip():
        match = _BASE_RE.match(base)
        if not match:
            problems.append(f"base {base!r} must be a commit SHA, optionally followed by '^'; "
                            "branches, tags and HEAD are refused")
        elif len(match.group(1)) < 40:
            sha, parent = match.groups()
            report.warnings.append(f"{where}: base {base!r}: SHA {sha!r} has {len(sha)} characters; use all 40"
                                   + (" (the trailing '^' is fine)" if parent else ""))

    gate, gate_problem = _parse_gate(raw.get("gate", ["pass"]))
    if gate_problem:
        problems.append(gate_problem)
    score = raw.get("score")
    if score is not None and not (
        isinstance(score, dict) and set(score) == {"metric", "max"}
        and isinstance(score["metric"], str) and score["metric"]
        and as_float(score["max"], SCORE_BOUND) is not None  # `repo report` refuses a cell past the bound
    ):
        problems.append("score must be {\"metric\": <name>, \"max\": <number>}")
    egress = raw.get("egress", [])
    if not (isinstance(egress, list) and all(isinstance(h, str) and _HOST_RE.match(h) for h in egress)):
        problems.append("egress must be a list of hosts (DNS labels, `*` for one whole label, the last two literal, optional :port)")
        egress = []
    problems += _expected_skill_problems(raw)
    for key in ("timeout_s", "max_turns", "budget_usd"):
        value = raw.get(key)
        if value is not None and not _positive(value):
            problems.append(f"{key} must be a positive, finite number")

    try:
        parse_host(raw.get("host"), name)
    except HostSpecError as exc:
        problems.append(str(exc).split("task.json ", 1)[-1])
    problems += _useful_problems(raw)
    problems += _provenance_problems(raw)
    report.errors.extend(f"{where}: {p}" for p in problems)
    if not problems:
        report.tasks.append(TaskSummary(
            id=raw["id"], family=raw["family"], base=raw["base"], grader=raw["grader"],
            gate=gate, score=score, egress=tuple(egress), setup_patches=setup,
        ))


def _parse_gate(gate: Any) -> tuple[tuple[str, ...], str | None]:
    """Gate entries as display strings: ``name`` for a boolean metric, ``name>=min`` for a numeric one."""
    problem = "gate must be a non-empty list of metric names or {\"metric\": <name>, \"min\": <number>}"
    if not isinstance(gate, list) or not gate:
        return ("pass",), problem
    out = []
    for entry in gate:
        if isinstance(entry, str) and entry:
            out.append(entry)
        elif (isinstance(entry, dict) and set(entry) == {"metric", "min"}
              and isinstance(entry["metric"], str) and entry["metric"] and is_finite(entry["min"])):
            out.append(f"{entry['metric']}>={entry['min']}")
        else:
            return ("pass",), problem
    return tuple(out), None


def _positive(value: Any) -> bool:
    """A finite number > 0: JSON ``NaN`` passes ``<= 0`` checks and would disable a cap; an int past the
    float range is no number a cap can hold."""
    num = as_float(value)
    return num is not None and num > 0


def _useful_problems(raw: dict[str, Any]) -> list[str]:
    """The ``useful`` key's shape problem, if it has one (contract §3)."""
    try:
        parse_useful(raw.get("useful"))
    except UsefulSpecError as exc:
        return [str(exc)]
    return []


def _provenance_problems(raw: dict[str, Any]) -> list[str]:
    """The ``version`` and ``provenance`` keys' shape problems, if any; both are optional (dokimi.provenance)."""
    for key in ("version", "provenance"):
        if key in raw and raw[key] is None:
            return [f"{key} is null: omit the key instead"]
    try:
        parse_version(raw.get("version"))
        parse_provenance(raw.get("provenance"))
    except ProvenanceError as exc:
        return [str(exc)]
    return []


def _hidden_file_problem(tree: RepoTree, task_dir: str, rel: str) -> str | None:
    """Why ``hidden/<rel>`` is not a file the grade can copy: it is missing, or a symbolic link (contract §4.5)."""
    prefix = f"{task_dir}/{HIDDEN_DIR}/"

    def present(name: str) -> bool:
        path = prefix + name
        return tree.is_file(path) or path in tree.files()

    try:
        src = hidden_source(rel, present)
        if src is None:
            return f"hidden file does not exist: {HIDDEN_DIR}/{rel}"
        path = prefix + src
        linked = not tree.is_file(path) or tree.resolve(path) != path
    except SourceError:  # a link loop
        linked = True
    return f"hidden file is a symbolic link: {HIDDEN_DIR}/{rel}" if linked else None


def _builtin_problems(tree: RepoTree, task_dir: str, raw: dict[str, Any], name: str, report: RepoCheckReport | None = None) -> list[str]:
    """A ``dokimi:`` grader must be one the framework has, and its data file must be in the task directory."""
    if name not in BUILTIN_NAMES:
        return [f"unknown built-in grader {BUILTIN_PREFIX + name!r}; known: "
                + ", ".join(BUILTIN_PREFIX + n for n in BUILTIN_NAMES)]
    if name in TASK_PROBLEMS:
        problems = TASK_PROBLEMS[name](raw)
        if name in ("hidden_tests", "command") and not problems:  # the files the grade copies into the workspace
            problems = [q for p in hidden_files(raw) if (q := _hidden_file_problem(tree, task_dir, p))]
        if name == "mutation" and not problems:
            prefix = f"{task_dir}/"
            paths = (path.removeprefix(prefix) for path in tree.files() if path.startswith(prefix))
            problems = mutation_file_problems(raw, paths, lambda path: tree.is_file(prefix + path))
        return problems
    key, default = DATA_FILES[name]
    path = raw.get(key, default)
    if not isinstance(path, str):
        return [f"{key} must be a path"]
    problem = _path_problem(path)
    if problem:
        return [f"{key} {path!r}: {problem}"]
    if found := _file_problem(tree, f"{task_dir}/{path}", f"{key} file", path, report):
        return [found]
    if name == "review_replay" and not _positive(raw.get("window", 5)):  # review.py compares lines to it
        return [f"window must be a positive number, not {raw.get('window')!r}"]
    return []


def _path_fields(raw: dict[str, Any]) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = [(key, raw[key]) for key in ("eval_dir", "tasks") if key in raw]
    if raw.get("explore_tasks"):
        fields.append(("explore_tasks", raw["explore_tasks"]))
    if raw.get("image"):
        fields.append(("image/dockerfile", raw["image"]["dockerfile"]))
    guidance = raw["guidance"]
    fields += [(f"guidance/globs/{i}", g) for i, g in enumerate(guidance.get("globs") or [])]
    fields += [(f"guidance/also_scan/{i}", g) for i, g in enumerate(guidance.get("also_scan") or [])]
    return fields


def _path_problem(value: str) -> str | None:
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value):
        return "must be relative to the repository root"
    if "\\" in value:
        return "must use '/' separators"
    if ".." in PurePosixPath(value).parts:
        return "must not contain '..'"
    return None


def _norm(path: str) -> str:
    return PurePosixPath(path).as_posix().removeprefix("./").rstrip("/") or "."


def is_within(path: str, directory: str) -> bool:
    return directory == "." or path == directory or path.startswith(directory.rstrip("/") + "/")
