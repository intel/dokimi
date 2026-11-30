# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``dokimi:command``: the task's argv commands, run in one grading container, decide the grade (contract §4.5).

task.json: ``commands`` (non-empty; each ``{"argv": [...], "name"?}``) must all exit 0 and not time out; ``regression``
(the same shape) is run too and reported as ``regress_pass``; ``cleanup`` runs last and is not graded. Every command runs
in full whatever an earlier one did, in the order commands, regression, cleanup. ``artifact``, a workspace-relative glob,
must match a regular file under the run directory for ``pass``. ``root_cause`` (``file`` with ``must_contain`` and/or
``must_not_contain``) is reported as ``root_cause_fixed`` only. ``hidden_files`` are copied from ``hidden/`` into the
workspace before the commands run. ``forbid_commands`` (words such as ``bazel``) fails ``pass`` when the agent's own
trace ran one of them as a command. ``answer_must_contain`` (strings) fails ``pass`` unless each occurs in the agent's
final answer: it is what makes an empty answer fail a task whose commands pass on the base anyway. ``oracle_answer``
is the reference answer the oracle writes.

The host runs all the argv lists in one container, as a script of steps (:func:`steps`,
:func:`dokimi.repos.grading._run_commands`), and records each exit in :data:`RECORD`; this module reads the record. The
argv lists are not shell words: each is quoted word by word, nothing is substituted or expanded.

The reference patches (:func:`reference_patches`) are applied by the host, with git, before the oracle runs
(:func:`dokimi.repos.grading._apply_reference`): a grader in the container does not start processes. Standard
library only, Python 3.8: it runs on the image's ``python3``.
"""

from __future__ import annotations

import importlib
import json
import os
import posixpath
import re
from pathlib import Path
from typing import Any

if __package__:
    from . import hidden_tests
else:  # a script under -I, loaded by main.py, which put this directory on sys.path
    hidden_tests = importlib.import_module("hidden_tests")

# Bump when a result for the same inputs changes (a metric or ``pass``).
VERSION = "1"
RECORD = "commands.json"  # run dir: what the host ran, written by the framework: {"problem", "groups": {...}}
LOG_DIR = "commands"  # run dir: the stdout and stderr of each argv, one pair per entry
GROUPS = ("commands", "regression", "cleanup")
TIMED_OUT = (124, 137)  # coreutils ``timeout``: its own code, and the code of the KILL sent after ``-k``
_KEYS = {"argv", "name"}


def _argv_problem(where: str, entry: Any) -> list[str]:
    if not isinstance(entry, dict):
        return [f"{where} must be an object"]
    problems = [f"{where} has unknown keys: {', '.join(sorted(set(entry) - _KEYS))}"] if set(entry) - _KEYS else []
    argv = entry.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a and "\0" not in a for a in argv):
        problems.append(f"{where}.argv must be a non-empty list of strings")
    if "name" in entry and not (isinstance(entry["name"], str) and entry["name"]):
        problems.append(f"{where}.name must be a non-empty string")
    return problems


def _group_problems(raw: dict[str, Any], key: str, required: bool) -> list[str]:
    value = raw.get(key)
    if value is None and not required:
        return []
    if not isinstance(value, list) or (required or key in raw) and not value:
        return [f"{key} must be a non-empty list of commands"]
    return [p for i, entry in enumerate(value) for p in _argv_problem(f"{key}[{i}]", entry)]


def _safe_rel(path: object) -> bool:
    if not isinstance(path, str) or not path or path.startswith("/") or "\0" in path:
        return False
    norm = posixpath.normpath(path)
    return norm != "." and norm != ".." and not norm.startswith("../")


def task_problems(raw: dict[str, Any]) -> list[str]:
    """Problems with a ``dokimi:command`` task's own fields (checked by ``eval check``, and before any grade)."""
    problems = _group_problems(raw, "commands", True)
    problems += _group_problems(raw, "regression", False) + _group_problems(raw, "cleanup", False)
    problems += hidden_problems(raw)
    if "artifact" in raw and not _safe_rel(raw["artifact"]):
        problems.append("artifact must be a workspace-relative glob, without '..' or a leading '/'")
    rc = raw.get("root_cause")
    if rc is not None:
        if not isinstance(rc, dict) or not _safe_rel(rc.get("file")):
            problems.append("root_cause must be {\"file\": <workspace-relative path>, ...}")
        elif not ({"must_contain", "must_not_contain"} & set(rc)) or not all(
                isinstance(rc[k], str) for k in ("must_contain", "must_not_contain") if k in rc):
            problems.append("root_cause needs must_contain or must_not_contain, as strings")
    if "oracle_patch" in raw and not _safe_rel(raw["oracle_patch"]):
        problems.append("oracle_patch must be a task-relative file path")
    setup = [raw["setup_patch"]] if raw.get("setup_patch") else []  # null and absent mean none, as reference_patches
    if isinstance(raw.get("setup_patches"), list):
        setup += raw["setup_patches"]
    if not all(_safe_rel(p) for p in setup) or (raw.get("setup_patches") is not None and not isinstance(
            raw["setup_patches"], list)):
        problems.append("setup_patch and setup_patches must be task-relative file paths (setup_patches a list)")
    ac = raw.get("answer_must_contain")
    if ac is not None and (not isinstance(ac, list) or not ac or not all(isinstance(x, str) and x for x in ac)):
        problems.append("answer_must_contain must be a non-empty list of non-empty strings")
    if "oracle_answer" in raw and not isinstance(raw["oracle_answer"], str):
        problems.append("oracle_answer must be a string")
    fc = raw.get("forbid_commands")
    if fc is not None and (not isinstance(fc, list) or not fc or not all(
            isinstance(w, str) and w and not any(c in w for c in " \t;&|()/") for w in fc)):
        problems.append("forbid_commands must be a non-empty list of command words (no spaces or path separators)")
    return problems


def hidden_problems(raw: dict[str, Any]) -> list[str]:
    """Why ``hidden_files`` is not a list of distinct workspace-relative paths (none when absent or valid)."""
    key = "hidden_files" if raw.get("hidden_files") else "hidden_tests"  # hidden_files() falls back to hidden_tests
    return [p] if (p := hidden_tests._paths_problem(raw, key, False)) else []


def steps(raw: dict[str, Any]) -> list[tuple[str, int, str, list[str]]]:
    """The argv lists to run, in order: ``(group, index in its group, name, argv)``."""
    out = []
    for group in GROUPS:
        for k, entry in enumerate(raw.get(group) or []):
            out.append((group, k, entry.get("name") or f"{group}-{k}", list(entry["argv"])))
    return out


def _record(run_dir: Path) -> dict[str, list[dict[str, Any]]]:
    path = run_dir / RECORD
    if not path.is_file():
        raise ValueError(f"no {RECORD}: the commands did not run")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{RECORD} is not an object")
    if doc.get("problem"):  # the framework could not stage the hidden files
        raise ValueError(str(doc["problem"]))
    groups = doc.get("groups")
    if not isinstance(groups, dict):
        raise ValueError(f"{RECORD} has no groups")
    return {g: list(groups.get(g) or []) for g in GROUPS}


def _forbidden_run(run_dir: Path, words: list[str] | None) -> bool | None:
    """Whether the agent's trace ran one of ``words`` as a command; ``None`` when there is nothing to forbid."""
    if not words:
        return None
    path = run_dir / "events.jsonl"
    if not path.is_file():
        raise ValueError("no events.jsonl: the agent's commands cannot be checked for forbid_commands")
    banned = set(words)
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("kind") == "command" and isinstance(event.get("text"), str):
            if any(os.path.basename(tok) in banned for tok in re.split(r"[\s;&|()]+", event["text"]) if tok):
                return True
    return False


def _passed(entries: list[dict[str, Any]]) -> bool:
    return all(e.get("rc") == 0 and e.get("timed_out") is not True for e in entries)


def _inside(path: Path, root: Path) -> bool:
    return os.path.commonpath([os.path.realpath(path), os.path.realpath(root)]) == os.path.realpath(root)


def _artifact(run_dir: Path, pattern: str) -> str | None:
    """The first match of the workspace glob that is a regular file inside the run directory, as a relative path."""
    workspace = run_dir / "workspace"
    for hit in sorted(workspace.glob(pattern)):
        if hit.is_file() and _inside(hit, run_dir):
            return hit.relative_to(workspace).as_posix()
    return None


def _root_cause(run_dir: Path, rc: dict[str, Any]) -> bool:
    path = run_dir / "workspace" / rc["file"]
    if not path.is_file() or path.is_symlink():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    return ("must_contain" not in rc or rc["must_contain"] in text) and (
        "must_not_contain" not in rc or rc["must_not_contain"] not in text)


def grade(task: dict[str, Any], task_dir: Path, answer: str, run_dir: Path | None = None) -> dict[str, Any]:
    """The recorded commands of ``run_dir`` as the grader's result dict."""
    del task_dir  # the record, the workspace and the answer are the subject
    problems = task_problems(task)
    if problems:
        raise ValueError("; ".join(problems))
    rd = Path(run_dir or "/eval/run")
    groups = _record(rd)
    commands_pass = _passed(groups["commands"]) and len(groups["commands"]) == len(task["commands"])
    regress_pass = (_passed(groups["regression"]) and len(groups["regression"]) == len(task["regression"])
                    if task.get("regression") else None)
    artifact = _artifact(rd, task["artifact"]) if task.get("artifact") else None
    artifact_ok = None if not task.get("artifact") else artifact is not None
    forbidden = _forbidden_run(rd, task.get("forbid_commands"))
    answer_ok = None if not task.get("answer_must_contain") else all(
        x in (answer or "") for x in task["answer_must_contain"])
    rc = task.get("root_cause")
    timed_out = sum(e.get("timed_out") is True for g in GROUPS for e in groups[g])
    summary = {g: [{"name": e.get("name"), "argv": e.get("argv"), "rc": e.get("rc"), "timed_out": e.get("timed_out")}
                   for e in groups[g]] for g in GROUPS}
    clean = artifact_ok is not False and forbidden is not True and answer_ok is not False
    return {
        "pass": commands_pass and clean,
        "commands_pass": commands_pass,
        "regress_pass": regress_pass,
        "strict_pass": commands_pass and clean and regress_pass is not False,
        "artifact_ok": artifact_ok,
        "forbidden_run": forbidden,
        "answer_ok": answer_ok,
        "root_cause_fixed": None if rc is None else _root_cause(rd, rc),
        "n_commands": len(task["commands"]),
        "n_timed_out": timed_out,
        "run": summary,
        **({"artifact": artifact} if artifact else {}),  # a None here would be read as a metric
    }


def reference_patches(raw: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """The task's reference patches in the order to apply them, each with the ``git apply`` flags: ``oracle_patch``
    applied, else the ``setup_patch`` / ``setup_patches`` reversed (the workspace holds them applied)."""
    if raw.get("oracle_patch"):
        return [(raw["oracle_patch"], [])]
    setup = raw.get("setup_patches") or ([raw["setup_patch"]] if raw.get("setup_patch") else [])
    return [(rel, ["-R"]) for rel in reversed(setup)]


def oracle(task: dict[str, Any], task_dir: Path, run_dir: Path | None = None) -> str:
    """The task's ``oracle_answer`` (empty when none): the patches were applied by the host. Checks the task and its
    patch files."""
    problems = task_problems(task)
    if problems:
        raise ValueError("; ".join(problems))
    for rel, _flags in reference_patches(task):
        if not (task_dir / rel).is_file():
            raise ValueError(f"reference patch {rel} is not in the task")
    return str(task.get("oracle_answer") or "")


GRADERS = {"command": grade}
ORACLES = {"command": oracle}
