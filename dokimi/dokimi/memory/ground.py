# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Resolve explicit repository references recorded in a Claude Code memory snapshot."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Literal, TypedDict
from urllib.parse import unquote

from dokimi import process
from dokimi.files import InputError
from dokimi.memory.store import MemoryEntry, MemoryStore, decode_link_destination, inline_link_destination, prose_lines

Verdict = Literal["live", "stale", "unverifiable"]

_REFERENCE = re.compile(
    r"(?<![\w./-])(?:"
    r"https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<repo>(?!\.\.?/)[\w.-]+)/"
    r"(?P<endpoint>issues|pull)/(?P<number>[1-9][0-9]*)(?![\w/])"
    r"(?:[?#][^\s<>)\]`\"']*)?"
    r"|(?<=<)repo:(?P<angle_file>[^<>\r\n]+)(?=>)"
    r"|repo:(?P<file>[^\s`<>\])]+)"
    r"|commit:(?P<sha>[0-9a-fA-F]{7,64})(?!\w))",
    re.ASCII,
)
_DEFINITION = re.compile(r" {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*")
_ASSERTION = re.compile(r"[)>`]*\s+is\s+(open|closed|merged)\b", re.IGNORECASE)


class Check(TypedDict):
    line: int
    kind: str
    target: str
    expected: str | None
    verdict: Verdict
    observed: str


class Note(TypedDict):
    verdict: Verdict
    references: list[Check]


class GroundReport(TypedDict):
    commit: str | None
    counts: dict[str, int]
    notes: dict[str, Note]


@dataclass(frozen=True)
class Reference:
    kind: str
    target: str
    expected: str | None = None


@dataclass(frozen=True)
class Resolution:
    verdict: Verdict
    observed: str


def _references(entry: MemoryEntry) -> list[tuple[int, Reference]]:
    references = []
    body_start = entry.text.count("\n") - entry.body.count("\n")
    for number, line in enumerate(prose_lines(entry.body), start=body_start + 1):
        for match in _REFERENCE.finditer(line):
            references.append((number, _reference(match, line)))
    return references


def _reference(match: re.Match[str], line: str) -> Reference:
    link = inline_link_destination(line, match.start())
    if link is not None and link[0].startswith("repo:"):
        return Reference("file", _path(link[0]))
    if target := match["angle_file"]:
        return Reference("file", _path(decode_link_destination(target)))
    if target := match["file"]:
        definition = _DEFINITION.match(line)
        if definition is not None and definition.end() == match.start():
            return Reference("file", _path(decode_link_destination(line[match.start():].split(maxsplit=1)[0])))
        return Reference("file", target.rstrip(",.;:!?\"'"))
    if sha := match["sha"]:
        return Reference("commit", sha.lower())
    endpoint = "pulls" if match["endpoint"] == "pull" else "issues"
    target = f"{match['owner']}/{match['repo']}/{endpoint}/{match['number']}"
    assertion = _ASSERTION.match(line, link[1] if link is not None else match.end())
    return Reference("github", target, assertion[1].lower() if assertion else None)


def _path(destination: str) -> str:
    """A decoded Markdown ``repo:`` destination as a tree path: fragment dropped, percent-encoding decoded."""
    return unquote(destination.removeprefix("repo:").split("#", 1)[0])


def _git(repo: Path, *args: str) -> process.Completed:
    env = process.git_env_unpinned(extra={"GIT_NO_LAZY_FETCH": "1"})
    return process.git("-C", str(repo), *args, env=env)


def _valid_file(path: str) -> bool:
    return ("\\" not in path and "\x00" not in path and not PureWindowsPath(path).drive
            and not {"", ".", ".."}.intersection(path.split("/")))


def _local_resolution(ref: Reference, repo: Path | None, head: str) -> Resolution:
    if ref.kind == "file" and not _valid_file(ref.target):
        return Resolution("unverifiable", "invalid repo-relative path")
    if repo is None:
        return Resolution("unverifiable", "no repository supplied")
    if ref.kind == "commit":
        return _commit_resolution(repo, ref.target)
    result = _git(repo, "--literal-pathspecs", "ls-tree", "--full-tree", "--name-only", "-z", head, "--", ref.target)
    if result.returncode:
        return Resolution("unverifiable", "repository check failed")
    if ref.target in result.stdout.split("\x00"):
        return Resolution("live", "present at HEAD")
    return Resolution("stale", "absent at HEAD")


def _commit_resolution(repo: Path, prefix: str) -> Resolution:
    result = _git(repo, "rev-parse", f"--disambiguate={prefix}")
    objects = result.stdout.splitlines()
    if result.returncode == 0 and len(objects) == 1:
        oid = objects[0]
        kind = _git(repo, "cat-file", "-t", oid)
        if kind.returncode == 0 and kind.stdout.strip() == "commit":
            return Resolution("live", oid)
    return Resolution("unverifiable", "commit unavailable locally")


def _github_state(target: str) -> str | None:
    owner, repo, endpoint, number = target.split("/")
    result = process.run(["gh", "api", "--hostname", "github.com", f"repos/{owner}/{repo}/{endpoint}/{number}"],
                         timeout=20, env=process.Env.inherit({"GH_PROMPT_DISABLED": "1"}))
    if result.returncode:
        return None
    try:
        value = json.loads(result.stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or value.get("state") not in ("open", "closed"):
        return None
    return "merged" if value.get("merged") is True else str(value["state"])


def _online_resolution(ref: Reference, states: dict[str, str | None], online: bool) -> Resolution:
    if not online:
        return Resolution("unverifiable", "GitHub lookup disabled")
    if ref.target not in states:
        try:
            states[ref.target] = _github_state(ref.target)
        except OSError:
            states[ref.target] = None
    state = states[ref.target]
    if state is None:
        return Resolution("unverifiable", "GitHub state unavailable")
    matches = ref.expected is None or ref.expected == state
    return Resolution("live" if matches else "stale", state)


def report(store: MemoryStore, repo: Path | None, *, online: bool = False) -> GroundReport:
    return _report(store, repo, repository_head(repo), online, {}, {})


def report_pair(before: MemoryStore, after: MemoryStore, repo: Path | None,
                *, online: bool = False) -> tuple[GroundReport, GroundReport]:
    head = repository_head(repo)
    states: dict[str, str | None] = {}
    local: dict[Reference, Resolution] = {}
    return (_report(before, repo, head, online, states, local),
            _report(after, repo, head, online, states, local))


def _report(store: MemoryStore, repo: Path | None, head: str, online: bool,
            states: dict[str, str | None], local: dict[Reference, Resolution]) -> GroundReport:
    notes: dict[str, Note] = {}
    totals: Counter[str] = Counter()
    entries = [*store.entries, store.index] if store.index is not None else store.entries
    for entry in sorted(entries, key=lambda note: note.path):
        checks: list[Check] = []
        for line, ref in _references(entry):
            if ref.kind == "github":
                result = _online_resolution(ref, states, online)
            else:
                if ref not in local:
                    local[ref] = _local_resolution(ref, repo, head)
                result = local[ref]
            checks.append({"line": line, "kind": ref.kind, "target": ref.target, "expected": ref.expected,
                           "verdict": result.verdict, "observed": result.observed})
        verdict = _entry_verdict(checks)
        totals[verdict] += 1
        notes[entry.path] = {"verdict": verdict, "references": checks}
    return {"commit": head or None, "counts": dict(sorted(totals.items())), "notes": notes}


def repository_head(repo: Path | None) -> str:
    if repo is None:
        return ""
    result = _git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    if result.returncode:
        raise InputError(f"--repo {repo}: {process.git_failure(result)}")
    return result.stdout.strip()


def _entry_verdict(checks: list[Check]) -> Verdict:
    verdicts = {check["verdict"] for check in checks}
    if "stale" in verdicts:
        return "stale"
    if not verdicts or "unverifiable" in verdicts:
        return "unverifiable"
    return "live"
