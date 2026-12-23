# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Refuse in-place schema edits that would reject artifacts already written.

An artifact schema file is a version: ``task_runs.v1.json`` is what every ``task_runs.v1``
artifact on disk was validated against. Editing it in place is fine while the edit only
*widens* what is accepted -- a new enum value, a looser bound or type, a new optional field
on a closed object (``additionalProperties: false``). An edit that narrows it (a new required
field, a tightened type, enum or bound, a property removed from a closed object) makes
artifacts that were valid when written fail to load, and is a new version instead: add
``<kind>.v<N+1>.json``, point :data:`dokimi.artifacts.SCHEMA_VERSIONS` at it and
list the old one in ``SUPERSEDED_VERSIONS``.

An open object (``additionalProperties`` absent, ``true`` or a schema) already accepted any
key, so a new typed property on it narrows too: ``"errored": "n/a"`` was valid and is not
any more. Almost every object in these schemas is open, so failing on each such addition
would fail most schema PRs and make the override label routine. The check therefore fails
only when an existing producer is known to write the key -- it appears at that path in the
base revision's fixture for the schema (``tests/fixtures/artifacts/<schema>``) -- and prints
a WARNING otherwise. Removing a property from an open object leaves its key accepted by
``additionalProperties``; that is compared against the old property schema, and warned about.

A changed ``description`` is reported as a note, not a failure: no validator can tell
whether a field kept its meaning, and a field whose meaning changed under the same version
is the break this check cannot see.

Usage::

    python -m dokimi.schema_compat --base origin/main

Exits 0 when nothing breaks, 1 after a breaking change, 2 when git cannot read ``--base``.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.console import tolerate_console_encoding
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.process_io import exact_path_text, path_text

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

# Lower bounds a newer schema may not raise, upper bounds it may not lower.
_LOWER = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
_UPPER = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")
# Keywords whose value must not change (or appear) in place.
_FIXED = ("const", "pattern", "$ref", "propertyNames")
# Keywords compare() reasons about, and annotations that never reject anything (``format``
# included: validate_artifact runs without a format checker). Any other keyword that appears
# or changes (if/then/else, not, dependentSchemas, patternProperties, unevaluatedProperties,
# prefixItems, contains, multipleOf, ...) is reported as breaking: fail closed, not open.
_MODELLED = frozenset((
    "type", "enum", "required", "properties", "additionalProperties", "items", "$defs",
    "definitions", "anyOf", "allOf", "uniqueItems", "description", "dependentRequired",
    *_LOWER, *_UPPER, *_FIXED,
))
_ANNOTATIONS = frozenset((
    "title", "$comment", "examples", "default", "deprecated", "readOnly", "writeOnly",
    "$schema", "$id", "format", "contentMediaType", "contentEncoding",
))


@dataclass
class Diff:
    breaking: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Narrowings no known artifact hits: printed, never fail the check.
    warnings: list[str] = field(default_factory=list)


_NO_FIXTURE = object()


def _types(schema: dict) -> set[str] | None:
    t = schema.get("type")
    if t is None:
        return None
    types = {t} if isinstance(t, str) else set(t)
    return types | {"integer"} if "number" in types else types


def _unconstrained(schema: Any) -> bool:
    return schema is True or (isinstance(schema, dict) and set(schema) <= _ANNOTATIONS
                              | {"description"})


@dataclass
class _Walk:
    """State one comparison shares across its nodes: the findings so far, and ``refs``, the
    fixture values that reach each ``$defs`` entry through a ``$ref``, so a definition is
    checked against what flows into it."""

    diff: Diff
    refs: dict[str, list[Any]]


@dataclass(frozen=True)
class _Node:
    """One ``(old, new)`` pair under ``path``. ``seen``: the fixture's values at this node."""

    path: str
    old: Any
    new: Any
    seen: list[Any]

    @property
    def where(self) -> str:
        return self.path or "<root>"


def compare(old: Any, new: Any, path: str = "", diff: Diff | None = None, *,
            fixture: Any = _NO_FIXTURE) -> Diff:
    """Every way ``new`` rejects something ``old`` accepted, plus description notes.

    ``fixture`` is an artifact written under ``old`` (the base revision's fixture). It
    decides whether a new typed property on an open object is breaking (the fixture writes
    that key) or a warning (it does not, or there is no fixture).
    """
    diff = diff if diff is not None else Diff()
    _compare(_Walk(diff, {}), _Node(path, old, new, [] if fixture is _NO_FIXTURE else [fixture]))
    return diff


def _compare(walk: _Walk, node: _Node) -> None:
    """Run each keyword's check on one pair of nodes, in the order their findings are reported."""
    old, new = node.old, node.new
    if isinstance(old, bool) or isinstance(new, bool):
        _check_bool(walk, node)
        return
    if not isinstance(old, dict) or not isinstance(new, dict):
        return
    ref = new.get("$ref")
    if isinstance(ref, str):
        for prefix in ("#/$defs/", "#/definitions/"):
            if ref.startswith(prefix):
                walk.refs.setdefault(ref[len(prefix):], []).extend(node.seen)
    _check_description(walk, node)
    _check_type(walk, node)
    _check_enum(walk, node)
    _check_fixed(walk, node)
    _check_bounds(walk, node)
    _check_unique_items(walk, node)
    _check_required(walk, node)
    _check_dependent_required(walk, node)
    _check_properties(walk, node)
    _check_additional_properties(walk, node)
    _check_items(walk, node)
    _check_defs(walk, node)
    _check_any_of(walk, node)
    _check_all_of(walk, node)
    _check_unmodelled(walk, node)


def _objects(values: list[Any]) -> list[dict]:
    return [v for v in values if isinstance(v, dict)]


def _values(objs: list[dict], name: str) -> list[Any]:
    return [o[name] for o in objs if name in o]


def _check_bool(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    if new is False and old is not False:
        walk.diff.breaking.append(f"{node.where}: now rejects everything")
    elif old is True and isinstance(new, dict) and new:
        walk.diff.breaking.append(f"{node.where}: was unconstrained, now constrained")


def _check_description(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    if old.get("description") != new.get("description") and "description" in new:
        walk.diff.notes.append(
            f"{node.where}: description {'changed' if 'description' in old else 'added'}")


def _check_type(walk: _Walk, node: _Node) -> None:
    old_types, new_types = _types(node.old), _types(node.new)
    if new_types is not None and (old_types is None or not old_types <= new_types):
        walk.diff.breaking.append(
            f"{node.where}: type narrowed from {sorted(old_types) if old_types else 'any'} "
            f"to {sorted(new_types)}"
        )


def _check_enum(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    if "enum" in new:
        dropped = (
            ["(was unrestricted)"] if "enum" not in old
            else [v for v in old["enum"] if v not in new["enum"]]
        )
        if dropped:
            walk.diff.breaking.append(f"{node.where}: enum no longer accepts {dropped}")


def _check_fixed(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    for key in _FIXED:
        if key in new and old.get(key) != new[key]:
            walk.diff.breaking.append(
                f"{node.where}: {key} changed from {old.get(key)!r} to {new[key]!r}")


def _check_bounds(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    for keys, tighter, verb in ((_LOWER, lambda n, o: n > o, "raised"),
                                (_UPPER, lambda n, o: n < o, "lowered")):
        for key in keys:
            if key not in new:
                continue
            if key not in old:
                walk.diff.breaking.append(f"{node.where}: {key} {new[key]} added")
            elif tighter(new[key], old[key]):
                walk.diff.breaking.append(
                    f"{node.where}: {key} {verb} from {old[key]} to {new[key]}")


def _check_unique_items(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    if new.get("uniqueItems") and not old.get("uniqueItems"):
        walk.diff.breaking.append(f"{node.where}: uniqueItems now required")


def _check_required(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    for name in sorted(set(new.get("required", [])) - set(old.get("required", []))):
        walk.diff.breaking.append(f"{node.where}: {name!r} is now required")


def _check_dependent_required(walk: _Walk, node: _Node) -> None:
    # `key` present requires `deps`: it rejects nothing the old schema accepted when each dep
    # was required outright there, or already required by the same key.
    old, new = node.old, node.new
    old_required, old_deps = set(old.get("required", [])), old.get("dependentRequired", {})
    for key, deps in sorted(new.get("dependentRequired", {}).items()):
        added = sorted(set(deps) - old_required - set(old_deps.get(key, [])))
        if added:
            walk.diff.breaking.append(f"{node.where}: {key!r} now requires {added}")


def _check_properties(walk: _Walk, node: _Node) -> None:
    old, new, path = node.old, node.new, node.path
    old_props, new_props = old.get("properties", {}), new.get("properties", {})
    old_extra = old.get("additionalProperties", True)
    new_extra = new.get("additionalProperties", True)
    objs = _objects(node.seen)
    for name in sorted(old_props):
        if name in new_props:
            _compare(walk, _Node(f"{path}/{name}", old_props[name], new_props[name],
                                 _values(objs, name)))
        elif new_extra is False:
            walk.diff.breaking.append(f"{node.where}: property {name!r} removed")
        else:
            # Still accepted, now as an additional property.
            _compare(walk, _Node(f"{path}/{name}", old_props[name], new_extra,
                                 _values(objs, name)))
            walk.diff.warnings.append(f"{node.where}: property {name!r} removed from an open "
                                      "object; artifacts may still carry it")
    for name in sorted(set(new_props) - set(old_props)):
        if old_extra is False or _unconstrained(new_props[name]):
            continue  # a closed object never accepted the key; an empty schema rejects nothing
        sub = Diff()
        _compare(_Walk(sub, {}), _Node(f"{path}/{name}", old_extra, new_props[name],
                                       _values(objs, name)))
        for line in sub.breaking:
            if _values(objs, name):
                walk.diff.breaking.append(f"{line} (new property on an open object, and the base "
                                          f"fixture writes {name!r})")
            else:
                walk.diff.warnings.append(f"{line} (new property on an open object; no base "
                                          f"fixture writes {name!r})")


def _check_additional_properties(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    old_props = old.get("properties", {})
    extra_seen = [v for o in _objects(node.seen) for k, v in o.items() if k not in old_props]
    _compare(walk, _Node(f"{node.path}/<additionalProperties>",
                         old.get("additionalProperties", True),
                         new.get("additionalProperties", True), extra_seen))


def _check_items(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    if "items" in old or "items" in new:
        items_seen = [x for v in node.seen if isinstance(v, list) for x in v]
        _compare(walk, _Node(f"{node.path}[]", old.get("items", True), new.get("items", True),
                             items_seen))


def _check_defs(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    for defs in ("$defs", "definitions"):
        old_defs, new_defs = old.get(defs, {}), new.get(defs, {})
        for name in sorted(old_defs):
            if name not in new_defs:
                walk.diff.breaking.append(f"{node.where}: {defs}/{name} removed")
            else:
                _compare(walk, _Node(f"{node.path}/{defs}/{name}", old_defs[name],
                                     new_defs[name], walk.refs.get(name, [])))


def _check_any_of(walk: _Walk, node: _Node) -> None:
    # anyOf only: widening a oneOf branch, or adding one, can make a value match two and so
    # reject it. oneOf is left unmodelled, so any change to it fails closed.
    old_opts, new_opts = node.old.get("anyOf", []), node.new.get("anyOf", [])
    if len(new_opts) < len(old_opts) or (new_opts and not old_opts):
        walk.diff.breaking.append(f"{node.where}: anyOf has fewer alternatives")
    for i, (o, n) in enumerate(zip(old_opts, new_opts, strict=False)):
        _compare(walk, _Node(f"{node.path}/anyOf[{i}]", o, n, node.seen))


def _check_all_of(walk: _Walk, node: _Node) -> None:
    old_all, new_all = node.old.get("allOf", []), node.new.get("allOf", [])
    if len(new_all) > len(old_all):
        walk.diff.breaking.append(f"{node.where}: allOf gained a constraint")
    for i, (o, n) in enumerate(zip(old_all, new_all, strict=False)):
        _compare(walk, _Node(f"{node.path}/allOf[{i}]", o, n, node.seen))


def _check_unmodelled(walk: _Walk, node: _Node) -> None:
    old, new = node.old, node.new
    for key in sorted(set(new) - _MODELLED - _ANNOTATIONS):
        if old.get(key) != new[key]:
            walk.diff.breaking.append(
                f"{node.where}: {key} {'changed' if key in old else 'added'} "
                "(not modelled here, so it cannot be shown to widen)")


class GitError(RuntimeError):
    """A git command that failed or timed out."""


class GitPathMissing(GitError):
    """``git show <rev>:<path>`` for a path the revision does not have. Only this failure
    means "not there": a timeout or any other error says nothing about the revision."""


# git's messages for a <rev>:<path> it does not have (outside the repository, it cannot);
# LC_ALL=C keeps them untranslated.
_PATH_MISSING = ("' does not exist in '", "' exists on disk, but not in '", "' is outside repository at '")
_GIT_ENV = process.Env.inherit({"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})


def _git(*args: str) -> str:
    return _git_proc(*args).stdout


def _git_proc(*args: str) -> process.Completed:
    """``git <args>`` run in the schemas directory; :func:`_git` gives its stdout."""
    proc = process.git(*args, cwd=SCHEMA_DIR, timeout=60, env=_GIT_ENV)
    if proc.timed_out:
        raise GitError(f"git {' '.join(args)}: timed out")
    if not proc.ok:
        error = GitPathMissing if any(m in proc.stderr for m in _PATH_MISSING) else GitError
        raise error(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc


FIXTURE_DIR = "../../tests/fixtures/artifacts"


def _renamed_from(base: str, rel: str) -> str | None:
    """Where the directory ``rel`` (relative to the schemas) lived at ``base``, if it was moved.

    A change that moves the schemas (renaming the project directory or package) leaves nothing
    at the current path in ``base``, and listing that path would compare zero schemas and pass.
    git's rename detection says where the files came from: the first renamed file under the
    directory gives the old directory, as a path from the repository root with a trailing ``/``.
    """
    # By path_text, as SCHEMA_DIR.resolve() names it on POSIX, less git's newline only: a final "\r" or space stays.
    out = path_text(_git_proc("rev-parse", "--show-toplevel").stdout_bytes).removesuffix("\n")
    if not out:  # git before 2.25, outside a work tree, prints nothing and exits 0
        raise GitError("git rev-parse --show-toplevel: printed no work tree to follow moved schemas in")
    top = Path(out).resolve()
    prefix = (SCHEMA_DIR / rel).resolve().relative_to(top).as_posix() + "/"
    fields = _git_proc("-C", str(top), "diff", "--name-status", "-M", "-z", base).nul_fields()
    i = 0
    while i < len(fields) - 2:
        status = fields[i]
        if status.startswith(("R", "C")):
            old, new = fields[i + 1], fields[i + 2]
            tail = new[len(prefix):]
            if new.startswith(prefix) and old.endswith("/" + tail):
                return old[: len(old) - len(tail)]
            i += 3
        else:
            i += 2
    return None


def _ls_tree_blobs(*args: str) -> list[tuple[str, str]]:
    """The ``(name, object id)`` of each entry ``git ls-tree -z <args>`` lists: the name unquoted, with a
    ``\\r``, a space or a non-ASCII byte as git stores it. The object id reads the entry whatever its
    name decodes to, as a name with U+FFFD in it (Windows) names no path to ``git show``.

    On Windows a ``.json`` name that is not valid UTF-8, or an encoded lone surrogate, raises :class:`GitError`
    naming its bytes: it reads with U+FFFD, so it cannot be matched to a work-tree file, and a removal of it
    would pass."""
    entries = _git_proc("ls-tree", "-z", *args).stdout_bytes.split(b"\0")
    blobs = []
    for meta, _, name in (entry.partition(b"\t") for entry in entries):
        if not name:
            continue
        if name.endswith(b".json") and exact_path_text(name) != path_text(name):
            raise GitError(f"the schema {name!r} is not valid UTF-8, so on Windows it cannot be matched to a "
                           "file in the work tree: compare on a platform that keeps its bytes")
        blobs.append((path_text(name), meta.split()[2].decode("ascii")))
    return blobs


def _base_has_schemas(base: str) -> bool:
    """Whether ``base`` has schemas here, or at a path git says they were moved from."""
    if any(n.endswith(".json") for n, _ in _ls_tree_blobs(base, "./")):
        return True
    return _renamed_from(base, ".") is not None


def _base_fixture(base: str, name: str, fixture_dir: str = f"./{FIXTURE_DIR}/") -> Any:
    """The artifact fixture for schema ``name`` as of ``base``, if it had one."""
    try:
        return json.loads(_git("show", f"{base}:{fixture_dir}{name}"))  # digits-ok: dokimi's own schema fixtures
    except (GitPathMissing, json.JSONDecodeError):
        return _NO_FIXTURE


def compare_against(base: str) -> dict[str, Diff]:
    """Diff every schema that exists at ``base`` against the working tree.

    If the schemas were moved since ``base``, the base side is read from where they were.
    """
    fixture_dir = f"./{FIXTURE_DIR}/"
    blobs = [(n, oid) for n, oid in _ls_tree_blobs(base, "./") if n.endswith(".json")]
    if not blobs and (moved := _renamed_from(base, ".")):
        fixture_dir = _renamed_from(base, FIXTURE_DIR) or fixture_dir
        blobs = [(n, oid) for n, oid in _ls_tree_blobs("--full-tree", f"{base}:{moved}") if n.endswith(".json")]
    results: dict[str, Diff] = {}
    for name, oid in blobs:
        old = json.loads(_git("cat-file", "blob", oid))
        current = SCHEMA_DIR / name
        if not current.exists():
            results[name] = Diff(breaking=["schema file removed: artifacts written under it "
                                           "can no longer be validated"])
            continue
        diff = compare(old, json.loads(current.read_text(encoding="utf-8")),
                       fixture=_base_fixture(base, name, fixture_dir))
        if diff.breaking or diff.notes or diff.warnings:
            results[name] = diff
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dokimi.schema_compat",
                                     description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True, help="git revision to compare against")
    args = parser.parse_args(argv)
    tolerate_console_encoding()  # a schema name that is not UTF-8 prints with "?", not UnicodeEncodeError

    try:
        results = compare_against(args.base)
        no_base_schemas = not results and not _base_has_schemas(args.base)
    except GitError as exc:
        print(f"cannot diff against {args.base}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    n_breaking = 0
    if no_base_schemas and any(SCHEMA_DIR.glob("*.json")):
        print(f"WARNING  - no schemas found at {args.base} to compare against: nothing was "
              "checked. If the schemas moved, git did not detect the move.")
    for name, diff in sorted(results.items()):
        for line in diff.breaking:
            print(f"BREAKING {name} {line}")
        for line in diff.warnings:
            print(f"WARNING  {name} {line}")
        for line in diff.notes:
            print(f"note     {name} {line}")
        n_breaking += len(diff.breaking)
    if n_breaking:
        print(f"\n{n_breaking} breaking change(s) to existing schema versions. Add "
              "<kind>.v<N+1>.json instead of editing a version in place (see this "
              "module's docstring).", file=sys.stderr)
        return EXIT_FAILURE
    if any(d.warnings for d in results.values()):
        print("\nWarnings are narrowings no known artifact hits. If some producer does write "
              "such a key, it is a new version.")
    if any(d.notes for d in results.values()):
        print("\nDescriptions changed. If an existing field changed meaning, that is a new "
              "version even though every old artifact still validates.")
    print(f"schema compatibility vs {args.base}: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
