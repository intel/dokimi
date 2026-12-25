# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Eval coverage of a subject's problem space (issue #331).

The problem space is the need graph (``need_graph.v1``, written by ``eval graph``). Each eval is
mapped to the graph nodes it grades by :mod:`dokimi.eval_coverage_map`, and that map lives in a
dokimi-owned sidecar, never in the user's files. :func:`coverage_report` is a pure function of the
graph and the map, so the same map always gives the same report.

Relevance of one eval: ``relevant_core`` (maps to a core or rare_critical node),
``relevant_peripheral`` (only branch or supporting nodes), ``out_of_scope`` (only nodes the graph
marks out of scope), ``orphan`` (maps to no node of the graph). Evals with no map entry are left out of the report.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict

from dokimi.artifacts import load_artifact
from dokimi.digest_entries import listed_entries
from dokimi.harnesses import tbench_v1
from dokimi.harnesses.tasks import (
    FORMAT_TASK_MD,
    is_task_dir,
    read_task_config,
    read_task_instruction,
    task_format,
    task_verifier_dir,
    task_verifier_dirs,
)
from dokimi.markdown_cell import cell
from dokimi.novelty.needs import PATH_WEIGHTS

CRITICAL = ("core", "rare_critical")
CLASSES = ("core", "rare_critical", "branch", "supporting", "out_of_scope")
#: Longest text one eval contributes to the mapper's prompt.
MAPPER_TEXT_LIMIT = 4000
_VERIFIER_TEXT_LIMIT = MAPPER_TEXT_LIMIT // 2
_VERIFIER_TEXT_EXTENSIONS = {".sh", ".bat", ".ps1", ".py", ".js", ".ts", ".rb", ".json", ".yaml", ".yml", ".toml"}
_EXPECTATION_KEYS = ("expectations", "assertions", "checks")

#: Measured for issue #331 by building the graph of the same skill again and mapping the same evals to it.
GRAPH_NOISE_NOTE = ("These figures hold for this graph only: rebuilding the graph of the same skill moved weighted coverage "
                    "by about 0.08 (mean range over 5 skills, 3 builds each) and named other gaps. Compare suites on "
                    "one saved graph.")

MapKey = tuple[str, str] | tuple[str, str, str] | tuple[str, str, str, str]


@dataclass(frozen=True)
class EvalRow:
    """One eval as the mapper reads it: its id, where it came from, that text, and the digest that keys the map."""

    id: str
    source: str  # "evals.json" or "task"
    text: str
    digest: str
    files: tuple[Path, ...] = ()
    grader: str = ""
    verifier_dirs: tuple[Path, ...] = ()
    source_path: str | None = None
    graph_path: str | None = None
    graph_file_id: str | None = None

    @property
    def map_key(self) -> MapKey:
        if self.source_path is None:
            return self.source, self.id
        if self.graph_path is not None:
            return self.source, self.id, self.source_path, self.graph_path
        return self.source, self.id, self.source_path

    @property
    def legacy_keys(self) -> tuple[MapKey, ...]:
        """The keys older maps saved this row under, newest first."""
        if self.source_path is None:
            return ()
        if self.graph_path is None:
            return ((self.source, self.id),)
        return (self.source, self.id, self.source_path), (self.source, self.id)


@dataclass(frozen=True)
class Mapping:
    """The graph nodes one eval grades, who said so, and how the mapper's draws agreed (None when a person did)."""

    id: str
    source: str
    nodes: tuple[str, ...]
    confirmed_by: str = "model"
    agreement: float | None = None


def load_graph(path: Path) -> dict:
    """Read and validate a ``need_graph.v1`` file (an unstamped file is valid).

    Raises ``ValueError`` when two nodes share an id: ids are what the map's entries join on.
    """
    graph = load_artifact("need_graph", Path(path))
    ids = [n["id"] for n in graph["nodes"]]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"{path}: duplicate node ids {dupes}")
    return graph


def graph_digest(graph: dict) -> str:
    """sha256 of each node's id, text, type, path_class and confirmed_by, defaults filled in.

    Other keys and node order do not change it; a confirmation does.
    """
    nodes = sorted(({"id": n["id"], "text": n["text"], "type": n.get("type", "intent"),
                     "path_class": n["path_class"],
                     "confirmed_by": n.get("confirmed_by", "hypothesis")}
                    for n in graph["nodes"]), key=lambda n: n["id"])
    blob = json.dumps(nodes, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()


def read_evals_rows(path: Path) -> list[Any]:
    """The ``evals`` list of one skill-creator ``evals.json``. Raises ``ValueError`` on an unreadable or malformed file."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8")).get("evals", [])
    except (OSError, ValueError, AttributeError, RecursionError) as exc:  # RecursionError: nested too deeply
        raise ValueError(f"{path}: not a skill-creator evals.json ({exc})") from exc
    if not isinstance(rows, list):
        raise ValueError(f"{path}: \"evals\" is not a list")
    return rows


def unread_evals_notes(root: Path) -> list[str]:
    """One line for each ``evals.json`` under ``root`` that has keys but no ``evals``: rows under another key are not read."""
    notes = []
    for path in _evals_files(root):
        data = json.loads(path.read_text(encoding="utf-8"))  # read_evals_rows refused an unreadable file before this
        if data and "evals" not in data:
            keys = ", ".join(sorted(map(repr, data))[:5])
            notes.append(f'{path} has no "evals" list (top-level keys: {keys}), so no eval was read from it')
    return notes


def _evals_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return [p for p in (root / "evals.json", root / "evals" / "evals.json") if p.is_file()]


# every task file a task reader may parse: Harbor / BenchFlow (task.toml, task.md, instruction.md, which load_task
# runs), terminal-bench v1 (task.yaml, compose)
_TASK_FILES = ("task.toml", "task.md", "instruction.md", tbench_v1.CONFIG, tbench_v1.COMPOSE)


def _is_task(path: Path) -> bool:
    """A task directory the way discover_tasks counts it: a lone task.md without frontmatter is an author's note."""
    if not is_task_dir(path):
        return False
    if task_format(path) != FORMAT_TASK_MD:
        return True
    with (path / "task.md").open(encoding="utf-8", errors="replace") as fh:
        return fh.readline().strip() == "---"


def _task_config_files(task_dir: Path) -> list[Path]:
    return [task_dir / name for name in _TASK_FILES if (task_dir / name).is_file()]


def input_files(root: Path, rows: list[EvalRow] | None = None) -> list[Path]:
    """The manifests and task definitions under the root, plus files read by any supplied rows."""
    files = _evals_files(root)
    if rows is not None:
        files += [path for row in rows for path in row.files]
    elif root.is_dir():  # skill coverage uses the definitions and enumerates its own checks
        for task_dir in (p for p in root.iterdir() if _is_task(p)):
            files += _task_config_files(task_dir)
    return [p.resolve() for p in files]


def exact_shares(report: dict) -> dict[str, float | None]:
    """The three coverage figures computed from the report's counts and weights, unrounded. A floor is judged
    on these: the report rounds its own figures for display only."""
    by_class, weights = report["coverage"]["by_class"], report["coverage"]["weights"]
    scope = [c for c in CLASSES if c != "out_of_scope"]
    weight = sum(weights[c] * by_class[c]["total"] for c in scope)

    def share(classes: tuple[str, ...]) -> float | None:
        total = sum(by_class[c]["total"] for c in classes)
        return sum(by_class[c]["covered"] for c in classes) / total if total else None

    return {
        "weighted": sum(weights[c] * by_class[c]["covered"] for c in scope) / weight if weight else None,
        "core_rare_critical": share(CRITICAL),
        "rare_critical": share(("rare_critical",)),
    }


def _text_of(row: dict) -> str:
    """What the mapper reads of one evals.json row: its prompt, expected output, expectations and file names."""
    parts = [f"prompt: {row.get('prompt', '')}", f"expected output: {row.get('expected_output', '')}"]
    for key in _EXPECTATION_KEYS:
        if row.get(key):
            parts.append(f"{key}: {json.dumps(row[key], ensure_ascii=False)}")
    if isinstance(row.get("files"), list):
        parts.append("files: " + ", ".join(str(f) for f in row["files"]))
    return "\n".join(parts)  # whole text: the digest must see every edit (the mapper prompt is cut)


def _local_file(base: Path, name: str) -> Path | None:
    """Resolve a named fixture only when it stays inside its eval directory."""
    try:
        path = (base / name).resolve(strict=True)
        if path.is_file() and base.resolve() in path.parents:
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _file_digest(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        return None


def _digest(text: str, files: list[tuple[str, str | None]]) -> str:
    blob = json.dumps({"text": text, "files": files}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()


def _task_text(task_dir: Path) -> str:
    try:
        read_task_config(task_dir)  # an unreadable task is refused, as every task reader refuses it
        instruction = read_task_instruction(task_dir)  # the loader's own instruction for this format
    except (ValueError, OSError) as exc:
        raise ValueError(f"{task_dir}: unreadable task ({exc})") from exc
    if instruction is not None:
        return "task instruction: " + instruction
    return f"task: {task_dir.name}"


def _verifier_files(task_dir: Path, fmt: str | None) -> list[Path]:
    files = [task_dir / "check.py"]
    if fmt == tbench_v1.FORMAT:
        files.append(task_dir / "run-tests.sh")
    if fmt is not None:
        verifier = task_verifier_dir(task_dir, fmt)
        resolved, root = verifier.resolve(), task_dir.resolve()
        if resolved.is_dir() and root in resolved.parents:
            files.extend(verifier / path.relative_to(resolved) for path in listed_entries(resolved))
    return sorted(path for path in files if path.is_file())


def _verifier_text(files: list[tuple[str, Path | None]]) -> str:
    """A bounded excerpt of textual checks. The digest still covers every verifier file."""
    excerpts: list[str] = []
    budget = _VERIFIER_TEXT_LIMIT
    for name, path in files:
        if path is None or path.suffix.lower() not in _VERIFIER_TEXT_EXTENSIONS:
            continue
        header = f"{name}:\n"
        if budget <= len(header):
            break
        with path.open(encoding="utf-8", errors="replace") as handle:
            excerpt = header + handle.read(budget - len(header))
        excerpts.append(excerpt)
        budget -= len(excerpt) + 1
    return "\n".join(excerpts)


def relative_map_path(path: Path, source_root: Path | None) -> str | None:
    """Use a portable path inside a map when the paths share a drive."""
    if source_root is None:
        return None
    try:
        return Path(os.path.relpath(path, source_root)).as_posix()
    except ValueError:  # Windows paths on different drives have no relative path.
        return path.as_posix()


class _GraphLocation(TypedDict):
    graph_path: str | None
    graph_file_id: str | None


def _graph_location(graph_path: Path | None, map_path: Path | None) -> tuple[Path | None, _GraphLocation]:
    """The graph is relative to the map. A file identity can follow it when the map stays behind."""
    if graph_path is None:
        return None, {"graph_path": None, "graph_file_id": None}
    path = graph_path.resolve()
    map_root = map_path.resolve().parent if map_path is not None else path.parent
    identity = None
    if path.parent != map_root:
        stat = path.stat()
        if stat.st_ino:
            identity = f"{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}"
    return path.parent, {"graph_path": relative_map_path(path, map_root), "graph_file_id": identity}


def _task_row(task_dir: Path, source_root: Path | None, graph_location: _GraphLocation) -> EvalRow:
    text = _task_text(task_dir)
    configs = _task_config_files(task_dir)
    fmt = task_format(task_dir)
    checks = _verifier_files(task_dir, fmt)
    files = [(p.relative_to(task_dir).as_posix(), _local_file(task_dir, p.relative_to(task_dir).as_posix()))
             for p in [*configs, *checks]]
    digest = _digest(text, [(name, _file_digest(path)) for name, path in files])
    grader = _verifier_text(files[len(configs):])
    verifier_dirs = tuple(directory.resolve() for directory in task_verifier_dirs(task_dir, fmt)) if fmt else ()
    source_path = relative_map_path(task_dir.parent.resolve() / task_dir.name, source_root)
    return EvalRow(task_dir.name, "task", text, digest, tuple(p.resolve() for p in [*configs, *checks]),
                   grader, verifier_dirs, source_path=source_path, **graph_location)


def _manifest_path(path: Path) -> Path:
    base = path.parent.parent if path.parent.name == "evals" else path.parent
    return base.resolve() / path.relative_to(base)


def _legacy_group(key: MapKey) -> tuple[str, ...]:
    return (key[0], key[2]) if len(key) == 3 else (key[0],)


def _removed_legacy_keys(rows: list[EvalRow], saved: tuple[dict[MapKey, dict], ...], digest: str) -> set[MapKey]:
    """Legacy records of a source that is this input's (a row still matches one by digest) whose eval is gone."""
    row_digests = {key: row.digest for row in rows for key in row.legacy_keys}
    legacy = [(key, entry) for records in saved for key, entry in records.items() if len(key) < 4]
    owned = {_legacy_group(key) for key, entry in legacy
             if entry.get("graph_digest") == digest and entry.get("row_digest") == row_digests.get(key)}
    # One key can have both a completed mapping and pending draws. Keep both if either cannot be attributed.
    retained = {key for key, entry in legacy if entry.get("graph_digest") != digest or entry.get("confirmed_by") == "user"}
    return {key for key, _ in legacy if key not in row_digests and key not in retained and _legacy_group(key) in owned}


def removed_map_keys(root: Path, graph_path: Path, rows: list[EvalRow], saved: tuple[dict[MapKey, dict], ...],
                     digest: str) -> frozenset[MapKey]:
    """Rows deleted from this input and graph. Other inputs and legacy records of unproven origin stay in the map."""
    graph_path = graph_path.resolve()
    source_root = graph_path.parent
    graph_key = rows[0].graph_path
    is_directory = root.is_dir()
    task_root = relative_map_path(root.resolve(), source_root) if is_directory else None
    manifests = [root / "evals.json", root / "evals" / "evals.json"] if is_directory else [root]
    manifest_paths = {relative_map_path(_manifest_path(path), source_root) for path in manifests}
    observed = {row.map_key for row in rows}
    return frozenset(
        key for records in saved for key in records.keys() - observed if len(key) == 4 and key[3] == graph_key and (
            PurePosixPath(key[2]).parent.as_posix() == task_root if key[0] == "task" else key[2] in manifest_paths
        )
    ) | _removed_legacy_keys(rows, saved, digest)


def read_eval_rows(root: Path, *, graph_path: Path | None = None, map_path: Path | None = None) -> list[EvalRow]:
    """Every eval under ``root``: skill-creator ``evals.json`` rows, then tasks.

    ``root`` is an ``evals.json`` file, a skill directory (its ``evals/evals.json``) or a tasks
    root whose child directories are tasks. Raises ``ValueError`` on an unreadable ``evals.json``
    or task. The graph's directory anchors each row's source path. The map file anchors the graph path.
    """
    out: list[EvalRow] = []
    source_root, graph_location = _graph_location(graph_path, map_path)
    for path in _evals_files(root):
        base = path.parent.parent if path.parent.name == "evals" else path.parent
        source_path = relative_map_path(_manifest_path(path), source_root)
        for index, row in enumerate(read_evals_rows(path)):
            if not isinstance(row, dict):
                continue
            text = _text_of(row)
            names = [f for f in row["files"] if isinstance(f, str)] if isinstance(row.get("files"), list) else []
            files = [(name, _local_file(base, name)) for name in names]
            out.append(EvalRow(str(row.get("id", index)), path.name, text,
                               _digest(text, [(name, _file_digest(file)) for name, file in files]),
                               tuple(file for _, file in files if file is not None), source_path=source_path,
                               **graph_location))
    if root.is_dir():
        for task_dir in sorted(p for p in root.iterdir() if _is_task(p)):
            out.append(_task_row(task_dir, source_root, graph_location))
    return out


def expectation_key(root: Path) -> str | None:
    """The key the user's evals.json rows keep their expectations under: the one most rows use. None when no row has one."""
    counts: Counter[str] = Counter()
    for path in _evals_files(root):
        for row in read_evals_rows(path):
            if isinstance(row, dict):
                counts.update(key for key in _EXPECTATION_KEYS if key in row)
    return counts.most_common(1)[0][0] if counts else None


def draft_eval_row(row: dict, row_id: str) -> EvalRow:
    """A draft eval (``eval draft-evals``) as the mapper reads an evals.json row: the same text and digest rules."""
    text = _text_of(row)
    return EvalRow(row_id, "draft", text, _digest(text, []))


def _relevance(nodes: tuple[str, ...], classes: dict[str, str]) -> str:
    named = [classes[n] for n in nodes if n in classes]
    if not named:
        return "orphan"
    if any(c in CRITICAL for c in named):
        return "relevant_core"
    if any(c != "out_of_scope" for c in named):
        return "relevant_peripheral"
    return "out_of_scope"


def _share(nodes: list[dict], covered: set[str]) -> float | None:
    return round(sum(n["id"] in covered for n in nodes) / len(nodes), 4) if nodes else None


def coverage_report(graph: dict, mappings: list[Mapping], evals_root: str, *, map_info: dict,
                    mapper: dict) -> dict:
    """The ``eval_coverage.v2`` payload (unstamped) for ``graph`` and the mapped evals."""
    classes = {n["id"]: n["path_class"] for n in graph["nodes"]}
    covered = {n for m in mappings for n in m.nodes if n in classes}
    scope = [n for n in graph["nodes"] if n["path_class"] != "out_of_scope"]
    weight = sum(PATH_WEIGHTS[n["path_class"]] for n in scope)
    critical = [n for n in scope if n["path_class"] in CRITICAL]
    uncovered = [n for n in scope if n["id"] not in covered]
    return {
        "evals_root": evals_root,
        "graph": {
            "artifact_name": graph["artifact_name"],
            "digest": graph_digest(graph),
            "nodes": len(graph["nodes"]),
            "in_scope": len(scope),
            "hypotheses": sum(n.get("confirmed_by", "hypothesis") == "hypothesis"
                              for n in graph["nodes"]),
        },
        "map": map_info,
        "coverage": {
            "weights": {c: PATH_WEIGHTS[c] for c in CLASSES},
            "weighted": round(sum(PATH_WEIGHTS[n["path_class"]] for n in scope
                                  if n["id"] in covered) / weight, 4) if weight else None,
            "core_rare_critical": _share(critical, covered),
            "rare_critical": _share([n for n in scope if n["path_class"] == "rare_critical"], covered),
            "by_class": {c: {"covered": sum(n["id"] in covered for n in graph["nodes"]
                                            if n["path_class"] == c),
                             "total": sum(n["path_class"] == c for n in graph["nodes"])}
                         for c in CLASSES},
        },
        "gaps": [{"id": n["id"], "path_class": n["path_class"], "text": n["text"],
                  "confirmed_by": n.get("confirmed_by", "hypothesis")} for n in critical if n["id"] not in covered],
        "uncovered": [{"id": n["id"], "path_class": n["path_class"], "text": n["text"]} for n in uncovered],
        "orphans": [m.id for m in mappings if _relevance(m.nodes, classes) == "orphan"],
        "evals": [{"id": m.id, "source": m.source, "nodes": list(m.nodes),
                   "relevance": _relevance(m.nodes, classes), "confirmed_by": m.confirmed_by,
                   "agreement": m.agreement} for m in mappings],
        "mapper": mapper,
    }


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _cell(text: str) -> str:
    """A Markdown table cell: pipes escaped, line breaks flattened so the row stays one line."""
    return cell(text)


def render_markdown(report: dict) -> str:
    """The report as Markdown, for a suite's README or the PR that changes the suite."""
    g, c, m = report["graph"], report["coverage"], report["mapper"]
    lines = [
        f"## Eval coverage: {g['artifact_name']} (graph {g['digest'][:12]})",
        "",
        f"Weighted coverage {_pct(c['weighted'])}; core + rare_critical "
        f"{_pct(c['core_rare_critical'])}; rare_critical {_pct(c['rare_critical'])}. "
        f"{g['hypotheses']} of {g['nodes']} nodes are unconfirmed hypotheses.",
        "",
        GRAPH_NOISE_NOTE,
        "",
        f"Mapper: {m['draws']} draw(s), agreement {_pct(m['mean_agreement'])}, "
        f"{len(m['split_evals'])} eval(s) split between draws, noise {_pct(m['noise'])}, "
        f"{m['user_confirmed']} confirmed by a person. Orphan evals: {len(report['orphans'])}.",
        "",
    ]
    if m["stopped"] or m["unmapped"]:
        reason = {
            "call_cap": "the call cap stopped the run",
            "spend_cap": "the spend cap stopped the run",
            "no_price": "a call without a known price stopped the run",
            "permanent_error": "a provider error stopped the run",
            "stopped": "the run was interrupted",
        }.get(m["stopped"], "some mapper calls failed")
        lines += [f"Partial: {reason}; {m['unmapped']} eval(s) are unmapped and not counted. Rerun to map them.", ""]
    if controls := report.get("controls"):
        mix = controls["source_mix"]
        lines += [
            "| Checker control evidence | Result |",
            "|---|---|",
            f"| Verified tasks | {mix['real']} real, {mix['modified real']} modified real, and {mix['synthetic']} synthetic |",
            f"| Excluded evals | {controls['excluded']} |",
            f"| Mostly synthetic | {'Yes' if controls['mostly_synthetic'] else 'No'} |",
            "",
        ]
    lines += [
        "| Eval | Source | Nodes | Relevance | Confirmed by |",
        "|---|---|---|---|---|",
    ]
    lines += [f"| {_cell(e['id'])} | {_cell(e['source'])} | {_cell(', '.join(e['nodes']) or '-')} | "
              f"{e['relevance']} | {e['confirmed_by']} |" for e in report["evals"]]
    lines += ["", "Gaps (core and rare_critical nodes no eval grades; hints to check by hand, not confirmed gaps):"]
    lines += [f"- {n['id']} [{n['path_class']}, {n['confirmed_by']}] {n['text']}"
              for n in report["gaps"]] or ["- none"]
    return "\n".join(lines) + "\n"
