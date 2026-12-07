# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Benchmark spec loading, JSON Schema validation, and golden-manifest selection.

The runtime contract for a benchmark spec is declared in
``dokimi/runner/spec.schema.json``. This module enforces that contract at load
time (not only in CI/Make) and resolves the document set from the spec's
``golden_manifest`` instead of a hardcoded ``docs/`` glob.
"""

from __future__ import annotations

import errno
import fnmatch
import itertools
import os
from pathlib import Path

import yaml

# Shipped next to this module (package data), so it resolves the same from a
# checkout and from an installed wheel, whatever the working directory.
DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent / "spec.schema.json"


class SpecValidationError(ValueError):
    """Raised when a spec fails JSON Schema validation."""


class DocSelectionError(ValueError):
    """Raised when a ``golden_manifest`` glob is unusable or matches a document count outside its bounds."""


def is_full_spec(spec: dict) -> bool:
    """Return True if ``spec`` is a complete v1 spec (vs. a minimal/legacy one).

    Minimal specs (used by some unit tests and ad-hoc runs) only carry
    ``weights``/``metrics`` and are not schema-validated. A spec opts into full
    schema validation by declaring ``version: 1``. (Manifest *usage* is keyed
    separately off the presence of ``golden_manifest`` in the runner.)
    """
    return spec.get("version") == 1


def validate_spec(spec: dict, schema_path: Path | None = None) -> None:
    """Validate ``spec`` against the JSON Schema, raising on the first errors.

    Errors are aggregated into a single human-readable message.
    """
    import json

    from dokimi.artifacts import schema_errors

    schema_path = schema_path or DEFAULT_SCHEMA_PATH
    try:
        errors = schema_errors(Path(schema_path), spec)
    except OSError as exc:
        raise SpecValidationError(f"Failed to read spec schema: {schema_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise SpecValidationError(f"Invalid JSON in spec schema: {schema_path}: {exc}") from exc

    if errors:
        details = "\n".join(f"  - {e}" for e in errors)
        raise SpecValidationError(f"Benchmark spec validation failed:\n{details}")


def load_spec(spec_path: Path, *, validate: bool = True) -> dict:
    """Read a spec YAML and, for full v1 specs, validate it against the schema."""
    try:
        content = Path(spec_path).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:  # ValueError covers bad UTF-8
        raise RuntimeError(f"Failed to read spec file: {spec_path}: {exc}") from exc

    try:
        data = yaml.safe_load(content)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:  # ValueError: a bad date; RecursionError: deep nesting
        raise RuntimeError(f"Invalid YAML in spec file: {spec_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise RuntimeError(f"Spec root must be a mapping/object: {spec_path}")

    if validate and is_full_spec(data):
        validate_spec(data)

    return data


def _zero_dir_forms(pattern: str) -> set[str]:
    """The fnmatch forms of an exclude ``pattern``, where ``**`` matches zero or more directories.

    fnmatch's ``*`` already crosses ``/``, so a ``**`` segment is kept as ``*`` (one or more directories) and, as a
    second form, dropped (zero directories). Dropping a trailing ``**`` gives the directory itself:
    ``**/archive/**`` matches ``archive``.
    """
    segs = pattern.split("/")
    stars = [i for i, seg in enumerate(segs) if seg == "**"]
    forms = set()
    for drop in itertools.product((False, True), repeat=len(stars)):
        gone = {i for i, dropped in zip(stars, drop, strict=True) if dropped}
        forms.add("/".join(seg for i, seg in enumerate(segs) if i not in gone).replace("**", "*"))
    return forms


def _is_excluded(rel_path: str, patterns: list[str]) -> bool:
    """Match a repo-relative posix path against exclude glob patterns.

    Supports both file globs (``docs/*.md``) and directory-recursive patterns
    (``docs/archive/**``), the latter excluding everything beneath the prefix.
    A ``**`` segment also matches zero directories: ``docs/**/draft.md`` excludes ``docs/draft.md``.
    """
    for pattern in patterns:
        if any(fnmatch.fnmatch(rel_path, form) for form in _zero_dir_forms(pattern)):
            return True
        prefix = pattern.rstrip("/").removesuffix("/**").rstrip("/")
        if prefix and (rel_path == prefix or rel_path.startswith(prefix + "/")):
            return True
    return False


def _literal_prefix(root: Path, pattern: str) -> Path:
    """The leading path of ``pattern`` without wildcards, cut at the first part that is a symlink."""
    base = Path()
    for part in Path(pattern).parts:
        if any(c in part for c in "*?["):
            break
        base /= part
        if (root / base).is_symlink():
            break
    return base


def _could_match(parts: tuple[str, ...], pattern_parts: tuple[str, ...]) -> bool:
    """Whether files below the directory ``parts`` can match the include pattern."""
    if not parts:
        return bool(pattern_parts)
    if not pattern_parts:
        return False
    if pattern_parts[0] == "**":
        return True
    return fnmatch.fnmatch(parts[0], pattern_parts[0]) and _could_match(parts[1:], pattern_parts[1:])


def _leaves_root(root_resolved: Path, path: Path) -> bool:
    """Whether ``path`` is a link that leads out of the root; a link loop (RuntimeError before Python 3.13) leads nowhere."""
    if not path.is_symlink():
        return False
    try:
        return not path.resolve().is_relative_to(root_resolved)
    except (RuntimeError, OSError):
        return False


def _outside_links(root: Path, include: list[str], exclude: list[str]) -> list[str]:
    """Directory links that lead out of ``root`` where an include pattern looks: they are never entered.

    Only links on a branch the pattern can match and the exclude list leaves in are reported.
    """
    root_resolved = root.resolve()
    links: list[str] = []
    for pattern in include:
        pattern_parts = Path(pattern).parts
        base = _literal_prefix(root, pattern)
        if (root / base).is_symlink():
            if _leaves_root(root_resolved, root / base):
                if not _is_excluded(base.as_posix(), exclude):
                    links.append(base.as_posix())
                continue
            # a link that stays inside the root is followed, so look below it too
        for here, dirs, _files in os.walk(root / base):  # a wildcard does not descend into directory links
            for d in list(dirs):
                rel = (Path(here) / d).relative_to(root)
                if _is_excluded(rel.as_posix(), exclude) or not _could_match(rel.parts, pattern_parts):
                    dirs.remove(d)
                elif _leaves_root(root_resolved, Path(here) / d):
                    links.append(rel.as_posix())
    return sorted(set(links))[:3]


def _symlink_note(root: Path, include: list[str], exclude: list[str], escaped: list[str]) -> str:
    """Why existing Markdown files may not have matched: links that leave ``root`` are never scored (#1307)."""
    notes = []
    if escaped:
        shown = ", ".join(escaped[:3]) + (", ..." if len(escaped) > 3 else "")
        notes.append(f"{len(escaped)} symlinked file(s) skipped, e.g. {shown}")
    notes += [f"{link} is a symlink to a path outside the root, so its files are skipped"
              for link in _outside_links(root, include, exclude)]
    return (" " + "; ".join(notes) + ".") if notes else ""


def _refuse_unlistable(root: Path, pattern: str) -> None:
    """Raise :class:`DocSelectionError` for a directory the include ``pattern`` has to list and cannot (#1383).

    ``Path.glob`` skips such a directory, so the documents under it would be missing from a set that is then
    counted against ``min_docs``. Only a directory a wildcard part lists is an error: one outside ``root``, one only
    named (a literal part, however it is reached) and a path that is not there are not. The ``exclude`` list does not
    excuse a directory: it is judged on the resolved name of a document, and a link in a directory that cannot be
    listed, which may lead to a document the list leaves in, cannot be seen. A literal part is followed also outside
    ``root``, since ``..`` or a link can lead back in.
    """
    _walk_pattern(root, pattern, None)


def _named_last_parts(root: Path, pattern: str) -> list[Path]:
    """The paths whose last part is a plain name that exists, found by a lookup and not by listing its directory.

    ``Path.glob`` lists that directory up to 3.12 and looks the name up from 3.13, so on an older Python a document in a
    directory that cannot be listed (mode 111) is missing from its result; ``select_docs`` adds these.
    """
    found: list[Path] = []
    if not pattern.endswith(("/", os.sep)):  # a trailing separator names directories only, as in Path.glob
        _walk_pattern(root, pattern, found)
    return found


def _walk_pattern(root: Path, pattern: str, named: list[Path] | None) -> None:
    """Walk ``pattern`` from ``root`` as ``Path.glob`` does; ``named`` collects the last plain names that exist."""
    root_resolved = root.resolve()
    seen: set[tuple[Path, tuple[str, ...]]] = set()

    def walk(directory: Path, parts: tuple[str, ...]) -> None:
        try:
            real = directory.resolve()
        except (RuntimeError, OSError):  # a loop of links leads nowhere
            return
        lists = any(c in parts[0] for c in "*?[")  # a name is only looked up
        # mutation-ok[drop-clause]: ``seen`` only keeps ``**/**`` from walking a directory twice
        if (lists and not real.is_relative_to(root_resolved)) or (real, parts) in seen:  # outside: never selected
            return
        seen.add((real, parts))  # mutation-ok[delete-statement]: see above
        if named is not None and len(parts) == 1 and not lists and (directory / parts[0]).exists():
            named.append(directory / parts[0])
        for child, remaining in _next_steps(directory, parts):
            walk(child, remaining)

    walk(root, Path(pattern).parts)


def _next_steps(directory: Path, parts: tuple[str, ...]) -> list[tuple[Path, tuple[str, ...]]]:
    """Where ``Path.glob`` goes from ``directory`` with ``parts``: a name is entered, a wildcard lists, ``**`` skips links."""
    head, rest = parts[0], parts[1:]
    recursive = head == "**"
    if not any(c in head for c in "*?["):  # ``**`` has a ``*``
        return [(directory / head, rest)] if rest else []  # the last name is looked up, not listed
    steps = []
    for entry in _scan(directory):
        if recursive and _is_dir(entry, follow_symlinks=False):
            steps.append((Path(entry.path), parts))
        elif not recursive and rest and fnmatch.fnmatch(entry.name, head) and _is_dir(entry):
            steps.append((Path(entry.path), rest))
    # mutation-ok[drop-clause]: a wildcard part walking its own directory again lists only what it listed already
    if recursive and rest:  # ``**`` also matches no directory
        steps.append((directory, rest))
    return steps


def _scan(directory: Path) -> list[os.DirEntry[str]]:
    """The entries of ``directory``; none for a path that is not there, :class:`DocSelectionError` if it cannot be listed."""
    try:
        with os.scandir(directory) as entries:
            return list(entries)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return []
        raise DocSelectionError(f"cannot list {exc.filename}: {exc.strerror}") from exc


def _is_dir(entry: os.DirEntry[str], follow_symlinks: bool = True) -> bool:
    """``entry.is_dir``, false for a link whose target cannot be reached (``Path.glob`` leaves it out too)."""
    try:
        return entry.is_dir(follow_symlinks=follow_symlinks)
    except OSError:
        return False  # mutation-ok[return-none]: None is as false as False


def select_docs(root: Path, manifest: dict) -> list[Path]:
    """Resolve and bound the document set from a ``golden_manifest``.

    Applies ``include``/``exclude`` globs (relative to ``root``) and enforces
    ``min_docs``/``max_docs``. Raises :class:`DocSelectionError` if a pattern
    is unusable or the resulting count violates the manifest bounds.
    """
    root = Path(root)
    root_resolved = root.resolve()
    include = manifest.get("include") or ["docs/**/*.md"]
    exclude = manifest.get("exclude") or []

    selected: set[Path] = set()
    escaped: list[str] = []
    for pattern in include:
        try:
            matches = list(root.glob(pattern))
        except (ValueError, NotImplementedError) as exc:  # an empty or absolute pattern
            raise DocSelectionError(f"golden_manifest include pattern {pattern!r}: {exc}") from exc
        _refuse_unlistable(root, pattern)
        for p in dict.fromkeys([*matches, *_named_last_parts(root, pattern)]):
            # Reject matches that escape root (e.g. via ".." in a pattern).
            if not p.is_file():
                continue
            if p.resolve().is_relative_to(root_resolved):
                selected.add(p)
            elif p.is_symlink() and not _is_excluded(p.relative_to(root).as_posix(), exclude):
                escaped.append(p.relative_to(root).as_posix())

    docs = sorted(
        p for p in selected
        if not _is_excluded(p.resolve().relative_to(root_resolved).as_posix(), exclude)
    )

    n = len(docs)
    min_docs = manifest.get("min_docs")
    max_docs = manifest.get("max_docs")
    if min_docs is not None and n < min_docs:
        raise DocSelectionError(
            f"golden_manifest violation: matched {n} document(s) under {root}, "
            f"fewer than min_docs={min_docs}. include={include} exclude={exclude}"
            + _symlink_note(root, include, exclude, sorted(set(escaped)))
        )
    if max_docs is not None and n > max_docs:
        raise DocSelectionError(
            f"golden_manifest violation: matched {n} document(s) under {root}, "
            f"more than max_docs={max_docs}. include={include} exclude={exclude}"
        )

    return docs
