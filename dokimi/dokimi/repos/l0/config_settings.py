# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Parsing a repository's scan settings, ``scan.toml``: the ``[[ignore]]`` and ``[[unscanned]]`` entries and the policies.

Split out of :mod:`.config`, which imports it and documents the settings and the baseline.
"""

from __future__ import annotations

import fnmatch
import re
import tomllib
from dataclasses import dataclass, field, replace
from typing import Any

from ..source import SourceError

CONFIG_PATHS = (".github/dokimi/scan.toml", ".dokimi/scan.toml")  # the lookup order of the repository config (#318)
CONFIG_PATH = CONFIG_PATHS[1]
STRAY_CONFIG_DIRS = ("dokimi", ".dokimi", ".github/dokimi", ".github")  # root-anchored: a fixture sits deeper (#1929)
STRAY_CONFIG_NAMES = ("scan.toml", "scan.yaml", "scan.yml")
STRAY_CONFIG_PATHS = tuple(f"{d}/{n}" for d in STRAY_CONFIG_DIRS for n in STRAY_CONFIG_NAMES if f"{d}/{n}" not in CONFIG_PATHS)
IDENTIFIER_POLICIES = ("unresolved", "fail")
GITIGNORED_POLICIES = ("unresolved", "ignore")
GENERATED_POLICIES = ("unresolved", "ignore")
DEPENDENCIES_POLICIES = ("unresolved", "ignore")
IGNORE_HEADER = re.compile(r"\s*\[\[ignore\]\]\s*(#.*)?")
UNSCANNED_HEADER = re.compile(r"\s*\[\[unscanned\]\]\s*(#.*)?")
ONE_LINE_STRING = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'")


@dataclass(frozen=True)
class Ignore:
    pattern: str
    reason: str
    kind: str | None = None
    line: int | None = None  # the line of its [[ignore]] header, None when the text's headers do not map to entries

    def matches(self, claim: dict[str, Any]) -> bool:
        return (self.kind is None or claim.get("kind") == self.kind) and fnmatch.fnmatchcase(
            str(claim.get("claim")), self.pattern)


@dataclass(frozen=True)
class Unscanned:
    """An ``[[unscanned]]`` entry (#1753): a doc or instruction file the scan does not read, left out on purpose."""

    path: str  # fnmatch on the tree path, as an [[ignore]] pattern is on the claim text
    reason: str
    line: int | None = None  # the line of its [[unscanned]] header, None when the text's headers do not map to entries

    def matches(self, path: str) -> bool:
        return fnmatch.fnmatchcase(path, self.path)


@dataclass(frozen=True)
class ScanConfig:
    identifiers: str = "unresolved"
    ignore: tuple[Ignore, ...] = ()
    source: str | None = None  # the file it was read from, None when the tree has none
    errors: tuple[str, ...] = field(default=())
    gitignored: str = "unresolved"
    generated: str = "unresolved"
    dependencies: str = "unresolved"
    warnings: tuple[str, ...] = field(default=())  # said, never a reason for an incomplete scan
    unscanned: tuple[Unscanned, ...] = ()


def _parse_ignores(raw: Any, source: str, errors: list[str]) -> list[Ignore]:
    """The ``[[ignore]]`` entries of ``raw``; each mistake goes to ``errors`` and drops its entry."""
    ignores: list[Ignore] = []
    if not isinstance(raw, list):
        errors.append(f"{source}: ignore must be a list of [[ignore]] tables, not {type(raw).__name__}")
        raw = []
    for i, entry in enumerate(raw, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("pattern"), str) or not entry["pattern"]:
            errors.append(f"{source}: ignore entry {i} needs a non-empty pattern")
            continue
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            errors.append(f"{source}: ignore entry {i} ({entry['pattern']!r}) needs a reason")
            continue
        if unknown := sorted(set(entry) - {"pattern", "kind", "reason"}):  # a typo such as kindd must not widen a rule
            errors.append(f"{source}: ignore entry {i} ({entry['pattern']!r}) has unknown key(s) {', '.join(unknown)}")
            continue
        kind = entry.get("kind")
        if kind is not None and not isinstance(kind, str):  # None would match every kind: a typo must not widen it
            errors.append(f"{source}: ignore entry {i} ({entry['pattern']!r}) kind must be a string, not {kind!r}")
            continue
        ignores.append(Ignore(entry["pattern"], entry["reason"].strip(), kind))
    return ignores


def _parse_unscanned(raw: Any, source: str, errors: list[str], text: str) -> list[Unscanned]:
    """The ``[[unscanned]]`` entries of ``raw`` (#1753), each at its header's line as an ``[[ignore]]`` entry is; each
    mistake goes to ``errors`` and drops its entry."""
    if not isinstance(raw, list):
        errors.append(f"{source}: unscanned must be a list of [[unscanned]] tables, not {type(raw).__name__}")
        return []
    entries: list[Unscanned] = []
    for i, entry in enumerate(raw, 1):
        if problem := _unscanned_problem(entry):
            errors.append(f"{source}: unscanned entry {i} {problem}")
        else:
            entries.append(Unscanned(entry["path"], entry["reason"].strip()))
    headers = _ignore_header_lines(text, UNSCANNED_HEADER)
    if len(headers) == len(entries):  # as for [[ignore]]: no line rather than a wrong one
        # mutation-ok[flip-bool]: the length guard above makes strict=True never differ from strict=False
        entries = [replace(entry, line=n) for entry, n in zip(entries, headers, strict=True)]
    return entries


def _unscanned_problem(entry: Any) -> str | None:
    """What is wrong with one ``[[unscanned]]`` table, as the error names it; None when nothing is."""
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"]:
        return "needs a non-empty path"
    if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
        return f"({entry['path']!r}) needs a reason"
    if unknown := sorted(set(entry) - {"path", "reason"}):  # a typo such as reasons must not pass unread
        return f"({entry['path']!r}) has unknown key(s) {', '.join(unknown)}"
    return None


def _ignore_header_lines(text: str, header: re.Pattern[str] = IGNORE_HEADER) -> list[int]:
    """The 1-based lines of ``text`` that are a ``header`` (``[[ignore]]``, ``[[unscanned]]``): a line that starts
    outside a multi-line string."""
    found: list[int] = []
    delimiter = ""  # the open multi-line string's delimiter, "" outside one
    for n, line in enumerate(text.split("\n"), 1):  # TOML ends a line at LF only: U+2028 may sit in a string
        if not delimiter and header.fullmatch(line):
            found.append(n)
        i = 0
        while i < len(line):
            if delimiter:
                j = line.find(delimiter, i)
                if j < 0:
                    break
                if delimiter == '"""' and (len(line[:j]) - len(line[:j].rstrip("\\"))) % 2:
                    i = j + 1  # an escaped quote does not close it
                    continue
                delimiter, i = "", j + 3
            elif line[i] == "#":
                break
            elif line.startswith(('"""', "'''"), i):
                delimiter, i = line[i:i + 3], i + 3
            elif string := ONE_LINE_STRING.match(line, i):
                i = string.end()
            else:
                i += 1
    return found


def parse_config(text: str, source: str = CONFIG_PATH) -> ScanConfig:
    """The settings in ``text``; a file with any error keeps the defaults and says why in ``errors``."""
    try:
        data = tomllib.loads(text)
    except ValueError as exc:  # TOMLDecodeError, or a number over the digit limit
        return ScanConfig(source=source, errors=(f"{source}: {exc}",))
    except RecursionError:  # deep nesting
        return ScanConfig(source=source, errors=(f"{source}: nested too deeply to parse",))
    errors: list[str] = []
    identifiers = data.get("identifiers", "unresolved")
    if identifiers not in IDENTIFIER_POLICIES:
        errors.append(f"{source}: identifiers must be one of {', '.join(IDENTIFIER_POLICIES)}, not {identifiers!r}")
        identifiers = "unresolved"
    gitignored = data.get("gitignored", "unresolved")
    if gitignored not in GITIGNORED_POLICIES:
        errors.append(f"{source}: gitignored must be one of {', '.join(GITIGNORED_POLICIES)}, not {gitignored!r}")
        gitignored = "unresolved"
    generated = data.get("generated", "unresolved")
    if generated not in GENERATED_POLICIES:
        errors.append(f"{source}: generated must be one of {', '.join(GENERATED_POLICIES)}, not {generated!r}")
        generated = "unresolved"
    dependencies = data.get("dependencies", "unresolved")
    if dependencies not in DEPENDENCIES_POLICIES:
        errors.append(f"{source}: dependencies must be one of {', '.join(DEPENDENCIES_POLICIES)}, not {dependencies!r}")
        dependencies = "unresolved"
    ignores = _parse_ignores(data.get("ignore", []), source, errors)
    headers = _ignore_header_lines(text)
    if len(headers) == len(ignores):  # an inline `ignore = [...]` or a miss of the scan leaves no line, not a wrong one
        # mutation-ok[flip-bool]: the length guard above makes strict=True never differ from strict=False
        ignores = [replace(ignore, line=n) for ignore, n in zip(ignores, headers, strict=True)]
    unscanned = _parse_unscanned(data.get("unscanned", []), source, errors, text)
    unknown = sorted(set(data) - {"identifiers", "gitignored", "generated", "dependencies", "ignore", "unscanned"})
    if unknown:
        errors.append(f"{source}: unknown key(s) {', '.join(unknown)}")
    if errors:  # one mistake discards every setting, so a half-read file never changes a verdict
        return ScanConfig(source=source, errors=tuple(errors))
    return ScanConfig(identifiers, tuple(ignores), source, gitignored=gitignored, generated=generated,
                      dependencies=dependencies, unscanned=tuple(unscanned))


def load_config(tree: Any) -> ScanConfig:
    """The first of :data:`CONFIG_PATHS` the tree lists, or the defaults when it has none.

    One file is read, and its errors are the verdict: a broken first file does not fall back to the second. When the
    tree lists both, the settings of the second are left out and ``warnings`` says so. A listed file of
    :data:`STRAY_CONFIG_PATHS` is never read, and ``warnings`` names it (#1929).
    """
    listed = set(tree.files())
    found = [p for p in CONFIG_PATHS if p in listed]
    stray = tuple(f"{p} is not read: the scan reads {' or '.join(CONFIG_PATHS)}" for p in sorted(STRAY_CONFIG_PATHS) if p in listed)
    if not found:
        return ScanConfig(warnings=stray)
    path = found[0]
    try:
        config = parse_config(tree.read_text(path), path)
    except (OSError, UnicodeDecodeError, SourceError, RuntimeError) as exc:  # SourceError: a dangling or escaping
        # symlink; RuntimeError: a symlink loop, which Path.resolve() raises before Python 3.13
        config = ScanConfig(source=path, errors=(f"{path}: {exc}",))
    both = (f"{' and '.join(found)} both exist: {path} is read, the settings in {found[1]} are not applied",) if len(found) > 1 else ()
    return replace(config, warnings=both + stray)
