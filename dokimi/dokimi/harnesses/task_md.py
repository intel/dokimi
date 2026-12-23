# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reading a ``task.md``: its YAML frontmatter, its prompt section and the BenchFlow-document check.

Split out of :mod:`.tasks`, which imports it; the layouts and :func:`~.tasks.load_task` are documented there.
"""

from __future__ import annotations

import datetime
import re
import warnings
from pathlib import Path
from typing import Any

import yaml

from dokimi.yaml_safe import YamlRefused, load_no_alias_yaml


def _has_frontmatter(path: Path) -> bool:
    with path.open(encoding="utf-8", errors="replace") as fh:
        return fh.readline().strip() == "---"


# Top-level keys of a BenchFlow 0.7.8 task.md (its TaskConfig, document and authoring keys), plus the
# pre-1.3 'environment' spelling of 'sandbox' that load_task accepts.
_BENCHFLOW_KEYS = frozenset(
    {
        "schema_version", "version", "task", "metadata", "verifier", "agent", "sandbox",
        "environment", "oracle", "solution", "source", "reward",
        "multi_step_reward_strategy", "steps", "artifacts",
        "agents", "benchflow", "scenes", "user",
        "image", "name", "profile", "profiles",
    }
)
# Of those, the tables BenchFlow only accepts as mappings.
_BENCHFLOW_TABLES = frozenset({"task", "metadata", "agent", "sandbox", "environment"})

# task_format runs several times per directory (discovery, load_task,
# read_task_config); warn about each ignored file once per process.
_WARNED: set[str] = set()


def _warn_once(message: str) -> None:
    if message not in _WARNED:
        _WARNED.add(message)
        warnings.warn(message, stacklevel=3)


def _is_benchflow_task_md(path: Path) -> bool:
    """Whether a ``task.md`` next to a ``task.toml`` is the task (see task_format)."""
    if not _has_frontmatter(path):
        return False  # plain notes: nothing to say
    try:
        data = _split_frontmatter(path)[0]
    except ValueError as exc:
        _warn_once(f"ignoring task.md next to task.toml, loading task.toml: {exc}")
        return False
    unknown = sorted(str(k) for k in data if k not in _BENCHFLOW_KEYS)
    not_tables = sorted(k for k in _BENCHFLOW_TABLES if k in data and not isinstance(data[k], dict))
    if data and not unknown and not not_tables:
        return True
    if not data:
        why = "its frontmatter is empty"
    elif unknown:
        why = f"its frontmatter has keys BenchFlow does not know ({', '.join(unknown)})"
    else:
        why = f"its frontmatter has non-table {', '.join(not_tables)}"
    _warn_once(f"ignoring task.md next to task.toml, loading task.toml: {why}: {path}")
    return False


def _read_task_md(path: Path) -> tuple[dict[str, Any], str]:
    """Split a ``task.md`` into its YAML frontmatter and its instruction body."""

    data, body = _split_frontmatter(path)
    _reject_authoring_shorthands(data, path)
    return _plain(data), _prompt_section(body, path)


def _split_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    """A ``task.md``'s frontmatter mapping and its raw body; ``ValueError`` if malformed."""

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"task.md has no YAML frontmatter: {path}")
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            break
    else:
        raise ValueError(f"task.md frontmatter is not closed with '---': {path}")
    try:
        data = load_no_alias_yaml("".join(lines[1:end]))
    except YamlRefused as exc:
        if exc.too_deep:
            raise ValueError(f"task.md frontmatter is nested too deeply: {path}") from exc
        raise ValueError(f"task.md frontmatter uses a YAML alias, which is refused: {path}: {exc}") from exc
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: an integer past the digit limit
        raise ValueError(f"task.md frontmatter is not valid YAML: {path}: {exc}") from exc
    if data is None:  # empty or comment-only frontmatter
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"task.md frontmatter must be a mapping: {path}")
    return data, "".join(lines[end + 1:]).lstrip("\n")


# BenchFlow's reserved body headings: only ``## prompt`` (or the text before the first heading) is the
# agent's instruction; the role, scene and user-persona sections must not reach the solver.
_SECTION_RE = re.compile(
    r"^##\s+(prompt|role:[A-Za-z0-9_.-]+|scene:[A-Za-z0-9_.-]+|user-persona)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_ESCAPED_SECTION_RE = re.compile(
    r"^\\(##\s+(?:prompt|role:[A-Za-z0-9_.-]+|scene:[A-Za-z0-9_.-]+|user-persona)\s*)$",
    re.IGNORECASE | re.MULTILINE,
)


def _prompt_section(body: str, path: Path) -> str:
    """The instruction BenchFlow would give the agent for this body."""

    matches = list(_SECTION_RE.finditer(body))
    if not matches:
        return body.strip()  # BenchFlow strips the prompt on every path
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        prefix, sep, suffix = match.group(1).strip().partition(":")
        key = f"{prefix.lower()}{sep}{suffix}"
        if key in sections:
            raise ValueError(f"task.md has duplicate section '## {key}': {path}")
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        sections[key] = body[match.end():stop].strip()
    instruction = sections.get("prompt", body[: matches[0].start()].strip())
    return _ESCAPED_SECTION_RE.sub(r"\1", instruction)


def _reject_authoring_shorthands(data: dict[str, Any], path: Path) -> None:
    """Refuse five BenchFlow frontmatter shorthands by name.

    BenchFlow expands ``verifier: <path>``, ``oracle: <path>``, ``image:`` and
    ``profile:``/``profiles:`` into the canonical tables (a grader directory,
    an image, presets for network, workdir and timeouts); reading past them
    would grade the task under other rules than BenchFlow's. Only these five
    are refused. Other keys BenchFlow acts on (``agent.prompt_prefix``,
    multi-role ``agents``/``scenes``/``user``, ``verifier.type``,
    ``solution:``, ``sandbox.image``, ...) are still read past without an
    error; checking the whole frontmatter against BenchFlow's ``TaskConfig``
    is a follow-up.
    """

    for key in ("verifier", "oracle"):
        if data.get(key) is not None and not isinstance(data[key], dict):
            raise ValueError(
                f"task.md '{key}: <path>' shorthand is not supported; use a "
                f"'{key}' table and the conventional '{key}/' directory: {path}"
            )
    for key in ("image", "profile", "profiles"):
        if key in data:
            raise ValueError(
                f"task.md '{key}:' shorthand is not supported; write the "
                f"canonical sandbox/agent/verifier tables instead: {path}"
            )


def _plain(value: Any) -> Any:
    """Make a parsed config JSON-serialisable, whichever layout it came from.

    YAML turns an unquoted ``2024-01-02`` into a ``date`` (also as a mapping
    key) and ``!!set`` into a ``set``; TOML has date, time and datetime
    values. The run artifact's ``json.dumps`` rejects all of them, after every
    cell has already run. Dates and times become ISO 8601 strings (a datetime
    as ``2024-01-02T10:30:00``), keys are converted the same way, and sets
    become sorted lists.
    """
    if isinstance(value, dict):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_plain(v) for v in value), key=str)
    if isinstance(value, (datetime.date, datetime.time)):  # datetime is a date
        return value.isoformat()
    return value
