# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A run's trace graph: the ordered steps of its main thread, from ``events.jsonl``.

Every event of the normalized trace (:mod:`dokimi.repos.events`) becomes zero or more labels:

* a ``command`` is split at its unquoted ``&&``, ``||``, ``;``, ``|`` and newlines (:func:`split_script`);
  each part gets one phase label (``inspect``, ``checkout``, ``install``, ``test``, ``build``, ``run``,
  ``author``, ``inspect``, ``other``); noise (``echo``, ``cd``, ``export``, loop keywords) gets none. A
  heredoc body is not read, only its head; a pure file read (``cat``, ``sed -n``, ``head``) gets no label,
  its ``read`` event carries the step.
* a ``read`` is ``read``; an ``edit`` is ``author``;
* a ``tool`` maps by name (:data:`TOOL_LABELS`); a ``Skill`` call is ``load_skill``.

``probe`` and ``choice`` events repeat a command and add no step. Events a subagent made (``agent``) are not
the main thread's graph and are left out.

The path is the label sequence with consecutive repeats collapsed. ``hops`` is its length, ``loops`` the
number of hops that revisit a label already on the path. The shape is a comparison aid, not a verdict: the
trace gate (:mod:`dokimi.gate.trace_gate`) decides whether a shorter path kept the steps a task needs.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from dokimi.repos.shell_split import split_script

NOISE = frozenset({"echo", "cd", "set", "export", "unset", "true", ":", "mkdir", "exit", "for", "while", "done",
                    "fi", "if", "printf", "shopt", "trap", "wait", "sleep", "local", "return", "break"})
LEAD = re.compile(r"^(?:do|then|else)\s+")
HEREDOC = re.compile(r"<<-?\s*['\"]?\w+['\"]?")
QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")
DEV_NULL = re.compile(r"\d*>>?\s*/dev/null|&>\s*/dev/null|\d*>&\d+")

# First match wins. ``test`` comes before ``build`` so that ``make test`` is a test.
PHASES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("inspect", re.compile(r"(?:^|\s)(?:--version|-V|--help)(?:\s|$)")),
    ("checkout", re.compile(r"\bgit\s+(?:clone|checkout|fetch|switch|pull|worktree)\b")),
    ("install", re.compile(r"\b(?:pip3?|uv|conda|mamba|apt(?:-get)?|npm|pnpm|yarn|brew|cargo|poetry|bundle|gem)"
                           r"\s+(?:-\S+\s+)*(?:install|add|sync|env\s+create)\b")),
    ("test", re.compile(r"\b(?:pytest|py\.test|ctest|unittest|tox|nox|vitest|jest|rspec|go\s+test|cargo\s+test"
                        r"|bazel\s+test|(?:npm|yarn|pnpm)\s+(?:run\s+)?test|mvn\s+test|gradle\s+test"
                        r"|make\s+(?:-\S+\s+)*(?:check|test)|python3?\s+-m\s+(?:pytest|unittest))\b")),
    ("build", re.compile(r"\b(?:make|cmake|ninja|bazel\s+build|go\s+build|cargo\s+build|mvn|gradle|tsc|gcc|g\+\+"
                         r"|clang\+*|meson|configure|python3?\s+-m\s+build|npm\s+run\s+build)\b")),
    ("run", re.compile(r"(?:^|\s)(?:python3?|node|java|ruby|perl)\s|(?:^|\s)(?:bash|sh)\s+[^-\s]|(?:^|\s)\./\S")),
    ("author", re.compile(r"\d*>{1,2}(?!&)|\btee\b|\bsed\s+-i|\bpatch\b|\bgit\s+apply\b|\bcp\b|\bmv\b|\btouch\b"
                          r"|\bchmod\b|\brm\b")),
    ("inspect", re.compile(r"\b(?:git\s+(?:status|log|diff|show|blame|branch|ls-files)|ls|find|grep|rg|wc|file|stat"
                           r"|tree|which|nproc|uname|env|pwd|lscpu|readlink|diff|cmp|id)\b")),
)
READ_ONLY = re.compile(r"^\s*(?:cat|head|tail|nl|sed\s+-n|less|more)\b")
# a read command that writes is not a pure read: a redirect, sed in-place, sed's ``w`` command
WRITES_FILE = re.compile(r"\d*>{1,2}(?!&)|\s-[a-zA-Z]*i|--in-place|(?:^|[\s;'\"{}])w\s")

TOOL_LABELS: dict[str, str] = {
    "skill": "load_skill",
    "read": "read", "view": "read", "readfile": "read", "read_file": "read", "notebookread": "read",
    "grep": "search", "glob": "search", "ls": "search", "rg": "search", "search": "search", "find": "search",
    "write": "author", "edit": "author", "multiedit": "author", "multi_edit": "author",
    "str_replace_editor": "author", "str_replace": "author", "create": "author", "notebookedit": "author",
}


def phase_of(part: str) -> str | None:
    """The phase label of one command part, or ``None`` for noise and pure reads."""
    text = LEAD.sub("", part.strip()).lstrip("({").rstrip(")}").rstrip()  # a subshell's parens are not words
    head = HEREDOC.sub(" ", text)  # the operator goes; a redirect after it stays
    words = head.split()
    if not words or words[0] in NOISE:
        return None
    unquoted = DEV_NULL.sub(" ", head)
    scan = QUOTED.sub('""', unquoted)
    if READ_ONLY.match(scan):
        # a pure read is no step, whatever file it names (pytest.ini, ./src/x.py); a read that writes is an author step
        return "author" if WRITES_FILE.search(unquoted) else None
    for label, pattern in PHASES:
        if pattern.search(scan):
            return label
    return "other"


WRAPPED = re.compile(r"""^\s*(?:bash|sh|zsh)\s+-l?c\s+(?:'(?P<s>[^']*)'|"(?P<d>(?:[^"\\]|\\.)*)")\s*$""", re.S)


HEREDOC_OPEN = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")


def strip_heredocs(text: str) -> str:
    """The command with each heredoc body removed: its head stays, the lines up to the delimiter go."""
    lines = text.split("\n")
    out: list[str] = []
    end: str | None = None
    for line in lines:
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        out.append(line)
        match = HEREDOC_OPEN.search(line)
        if match:
            end = match.group(2)
    return "\n".join(out)


def pipe_stages(text: str) -> list[str]:
    """The stages of a pipeline: ``text`` split at its unquoted single ``|`` (``||`` is not a pipe)."""
    masked = QUOTED.sub(lambda m: " " * len(m.group(0)), text)  # same length, so the offsets agree
    stages: list[str] = []
    start = 0
    for i, ch in enumerate(masked):
        if ch != "|":
            continue
        if (i + 1 < len(masked) and masked[i + 1] == "|") or (i > 0 and masked[i - 1] == "|"):
            continue
        stages.append(text[start:i])
        start = i + 1
    stages.append(text[start:])
    return stages


def command_labels(text: str) -> list[str]:
    """The labels of one command event; ``bash -c '...'`` counts as the command it runs."""
    labels: list[str] = []
    for part in split_script(strip_heredocs(text)):
        wrapped = WRAPPED.match(part.text)
        if wrapped:
            labels.extend(command_labels(wrapped.group("s") if wrapped.group("s") is not None
                                         else wrapped.group("d")))
            continue
        for stage in pipe_stages(part.text):  # ``cat log | pytest`` is a read and a test
            label = phase_of(stage)
            if label is not None:
                labels.append(label)
    return labels


def event_labels(event: dict[str, Any]) -> list[str]:
    """The labels one event adds to the main thread's graph (empty for noise and for probes)."""
    if event.get("denied"):
        return []  # a refused call ran nothing, whatever its kind
    kind = event.get("kind")
    if kind == "command":
        return command_labels(str(event.get("text") or ""))
    if kind == "read":
        return ["read"]
    if kind == "edit":
        return ["author"]
    if kind == "tool":
        name = str(event.get("name") or "").lower()
        return [TOOL_LABELS.get(name, name or "tool")]
    return []


def trace_path(events: Iterable[dict[str, Any]]) -> list[str]:
    """The main thread's labels in order, consecutive repeats collapsed."""
    path: list[str] = []
    for event in events:
        if event.get("agent") is not None:
            continue
        for label in event_labels(event):
            if not path or path[-1] != label:
                path.append(label)
    return path


def shape(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The graph of one run: its path, hops, loops and how many labelled steps it took before collapsing."""
    events = list(events)
    steps = sum(len(event_labels(e)) for e in events if e.get("agent") is None)
    path = trace_path(events)
    counts = Counter(path)
    return {
        "path": path,
        "hops": len(path),
        "loops": len(path) - len(counts),
        "steps": steps,
        "labels": dict(counts.most_common()),
    }


