# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A repository's own scan settings, ``.github/dokimi/scan.toml`` or ``.dokimi/scan.toml``, and the baseline of a gate (#851).

The repository owns its noise: names it knows are external go in ``[[ignore]]``, with a reason,
and no dokimi release is needed to quiet them. A bare identifier the tree lacks is ``unresolved``
by default (a name may be an external API, a sibling package or a builtin); ``identifiers =
"fail"`` opts back in to failing on it.

```toml
identifiers = "unresolved"   # or "fail"
gitignored = "unresolved"    # or "ignore": a claim a tracked .gitignore ignores counts as ignored
generated = "unresolved"     # or "ignore": a claim a build file declares as an output counts as ignored
dependencies = "unresolved"  # or "ignore": a path inside a dependency of pyproject.toml counts as ignored
[[ignore]]
pattern = "mkl_*"            # fnmatch on the claim text
kind = "identifier"          # optional: only claims of this kind
reason = "sibling packages in other repositories"
[[unscanned]]
path = "CHANGELOG.md"        # fnmatch on the tree path of a doc or instruction file the scan does not read
reason = "release history, old paths on purpose"
```

A baseline is an earlier ``repo_readiness.v1`` report (``repo scan --out``). With it, a gate
fails only on a ``fail`` claim the baseline does not hold: drift a change introduced, not the
state the repository started from. A claim the baseline resolved (``ok``, ``ok_basename``, ...) and that is
``unresolved`` now, a path under a renamed directory or a bare name whose file is gone, is such a claim too:
``fail_regressed`` (#1857, #1729). A baseline failure held now by weaker settings is ``demoted``, not ``fixed`` (#2108).
"""

from __future__ import annotations

import builtins
import fnmatch
import re
import tomllib
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from dataclasses import dataclass, field, replace
from collections.abc import Callable, Iterable
from typing import Any

from ..source import SourceError
from ..static import status_class
from . import dotted_names
from .doc_files import is_doc
from .identifier_claims import first_wildcard_match
from .settings_drift import settings_drift

CONFIG_PATHS = (".github/dokimi/scan.toml", ".dokimi/scan.toml")  # the lookup order of the repository config (#318)
CONFIG_PATH = CONFIG_PATHS[1]
STRAY_CONFIG_DIRS = ("dokimi", ".dokimi", ".github/dokimi", ".github")  # root-anchored: a fixture sits deeper (#1929)
STRAY_CONFIG_NAMES = ("scan.toml", "scan.yaml", "scan.yml")
STRAY_CONFIG_PATHS = tuple(f"{d}/{n}" for d in STRAY_CONFIG_DIRS for n in STRAY_CONFIG_NAMES if f"{d}/{n}" not in CONFIG_PATHS)
IDENTIFIER_POLICIES = ("unresolved", "fail")
GITIGNORED_POLICIES = ("unresolved", "ignore")
GENERATED_POLICIES = ("unresolved", "ignore")
DEPENDENCIES_POLICIES = ("unresolved", "ignore")
SETTINGS = ("gitignored", "generated", "dependencies")  # the settings that settle an unresolved claim, in the order they apply
NOT_FOUND = "not found in tracked non-doc files"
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


def _in_package(claim: dict[str, Any], is_file: Callable[[str], bool]) -> bool:
    """Whether ``claim`` is a dotted name that starts at a package of the tree, at the root or inside one at the base its guidance file reads it at (#2088): no bare name; one on a root module (``app.log``) is.

    A ``{a,b}`` brace is judged by the alternative the verdict names, else by any alternative.
    """
    name = str(claim.get("claim"))
    alts = dotted_names.alternatives(name) or [name]
    why = str(claim.get("why"))
    failing = [a for a in alts if why.startswith(f"{a}: ")] or alts
    return any(_starts_in_package(a, str(claim.get("file", "")), is_file) for a in failing)


def _starts_in_package(name: str, file: str, is_file: Callable[[str], bool]) -> bool:
    first = name.split(".")[0]
    base = dotted_names.head_base(is_file, file, first)
    return "." in name and base is not None and (base != "" or is_file(first + "/__init__.py"))


def apply_config(claims: list[dict[str, Any]], config: ScanConfig, files: Iterable[str] = (),
                 is_file: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """Apply the identifier policy and the ignores to ``claims`` in place; the ``scan_config`` block of the report.

    ``is_file`` tells whether a path is a file of the tree, as the scan does (a link to a directory included); without
    it, ``files`` are the paths.

    A bare identifier the tree's code lacks but that names a tracked file (``bench_fftnd`` for ``bench_fftnd.py``)
    is ``ok_stem``; one that is a name of the running Python's ``builtins`` (``ImportError``) is ``ok_builtin``, with
    either ``identifiers`` setting and before the ignores, so an ``[[ignore]]`` entry for it matches nothing.
    An ignored claim that is not ``ok``, or is ``ok_comment``, becomes ``unresolved_ignored``: still listed, never a failure.
    """
    where = config.source or CONFIG_PATH  # no source: the defaults, which only the identifier hint names
    hits = [0] * len(config.ignore)
    needed = [False] * len(config.ignore)  # the entry matched a claim that no setting that is "ignore" settles
    rules: list[str | None] = [None] * len(config.ignore)  # the first .gitignore rule of a claim the entry matched
    first_by: list[tuple[str, str] | None] = [None] * len(config.ignore)  # the setting and rule of its first settled match
    on = {s for s in SETTINGS if getattr(config, s) == "ignore"}
    demoted = 0
    settled = dict.fromkeys(SETTINGS, 0)
    opened = dict.fromkeys(SETTINGS, 0)  # unresolved claims a setting that is off would settle
    listed = list(files)  # one pass: a one-shot iterable is read once
    stems, dirs, headers = file_stems(listed), dir_names(listed), CHeaders()
    is_file = is_file or set(listed).__contains__
    for claim in claims:
        status = str(claim.get("status", ""))
        framework = claim.get("source", "framework") == "framework"  # a repository's own verdict is not re-read
        if framework and _settle_name(claim, status, stems, dirs, headers):
            continue
        if framework and config.identifiers == "unresolved" and claim.get("kind") == "identifier" and status == "fail" \
                and NOT_FOUND in str(claim.get("why")) and not _in_package(claim, is_file):
            claim["status"] = "unresolved_identifier"
            claim["why"] = (f"{claim['why']}; a bare name may be external (an API, a sibling package, a builtin), "
                            f"so it does not fail unless {where} sets identifiers = \"fail\"")
            demoted += 1
            status = claim["status"]
        if status.startswith("ok") and status != "ok_comment":  # an entry may declare a name only a comment has (#1863)
            continue
        by = _settler(claim, framework, status, on)
        for i, rule in enumerate(config.ignore):
            if rule.matches(claim):
                hits[i] += 1
                if by is None:
                    needed[i] = True
                else:
                    first_by[i] = first_by[i] or by
                    rules[i] = rules[i] or (by[1] if by[0] == "gitignored" else None)
                claim["status"] = "unresolved_ignored"
                claim["why"] = f"ignored by {where} (`{rule.pattern}`: {rule.reason}); was: {claim.get('why')}"
                break
        else:  # an [[ignore]] entry that matched has the claim already: it counts for one rule only
            if by is not None:
                _settle(claim, where, *by)
                settled[by[0]] += 1
            elif would := _settler(claim, framework, status, SETTINGS):
                opened[would[0]] += 1  # none was on, so the first that would settle it is off
    return {"source": config.source, "identifiers": config.identifiers, "identifiers_demoted": demoted,
            "gitignored": config.gitignored, "gitignored_hits": settled["gitignored"],
            "gitignored_open": opened["gitignored"],
            "generated": config.generated, "generated_hits": settled["generated"],
            "generated_open": opened["generated"],
            "dependencies": config.dependencies, "dependencies_hits": settled["dependencies"],
            "dependencies_open": opened["dependencies"],
            "ignore": [{"pattern": r.pattern, "kind": r.kind, "reason": r.reason, "hits": n, "line": r.line,
                        "redundant": n > 0 and not need, "gitignore": None if need else rule,
                        "settled_by": None if need or by is None else {"setting": by[0], "rule": by[1]}}
                       # mutation-ok[flip-bool]: the five lists are built with one length, so strict=True never differs
                       for r, n, need, rule, by in zip(config.ignore, hits, needed, rules, first_by, strict=True)],
            "errors": list(config.errors), "warnings": [*config.warnings, *headers.problems]}


def _settle_name(claim: dict[str, Any], status: str, stems: dict[str, str], dirs: dict[str, str],
                 headers: CHeaders) -> bool:
    """Make a bare identifier claim that is not ``ok`` ``ok_stem`` (it names a tracked file or a directory of the tree)
    or ``ok_builtin`` (a Python builtin, or a C API name the CPython headers declare); whether it did."""
    text = str(claim.get("claim"))
    if claim.get("kind") != "identifier" or status.startswith("ok") or "." in text or ("::" in text and "*" not in text):
        # a dotted name is no bare name: a file stem or a builtin does not settle `pkg.gone.name`, nor a directory
        # `sycl::onemkl_gemv` the name `sycl::onemkl_gemv`; a qualified wildcard (`ns::bench_*`) is matched on its last segment
        return False  # mutation-ok[return-none]: the one caller only tests the result for truth, so None reads as False
    name = str(claim.get("claim"))
    if stem := stems.get(name):
        claim["status"], claim["why"] = "ok_stem", f"`{name}` names {stem} (no extension)"
        return True
    if "*" in name and (found := first_wildcard_match(name, stems.keys())):
        claim["status"], claim["why"] = "ok_stem", f"`{name}` matches {stems[found]} (no extension)"
        return True
    if folder := dirs.get(str(claim.get("claim"))):
        claim["status"], claim["why"] = "ok_stem", f"`{claim['claim']}` names the directory {folder}"
        return True
    if _is_builtin(claim.get("claim")):
        claim["status"], claim["why"] = "ok_builtin", f"`{claim['claim']}` is a Python builtin"
        return True
    if C_API_NAME.fullmatch(str(claim.get("claim"))) and (header := headers.header(str(claim.get("claim")))):
        claim["status"], claim["why"] = "ok_builtin", f"`{claim['claim']}` is declared by the CPython headers ({header})"
        return True
    return False


def _settler(claim: dict[str, Any], framework: bool, status: str, on: Iterable[str]) -> tuple[str, str] | None:
    """The setting of ``on`` that settles ``claim`` and the rule it names, by the order ``gitignored``, ``generated``,
    ``dependencies``; None when none does. Only an ``unresolved`` claim of the scan itself is settled."""
    if not framework or status != "unresolved":
        return None
    on = set(on)
    if "gitignored" in on and claim.get("gitignore"):
        return "gitignored", str(claim["gitignore"])
    if "generated" in on and claim.get("generated"):
        return "generated", str(claim["generated"])
    if "dependencies" in on and claim.get("dependency"):
        return "dependencies", f"{claim['dependency']['name']} ({claim['dependency']['source']})"
    return None


def _settle(claim: dict[str, Any], where: str, setting: str, rule: str) -> None:
    """Make ``claim`` ``unresolved_ignored`` by ``setting``, with the rule in its reason."""
    detail = rule
    if setting == "dependencies":
        detail = f"{claim['dependency']['name']} is a dependency declared in {claim['dependency']['source']}"
    claim["status"] = "unresolved_ignored"
    claim["why"] = f"ignored by {where} (`{setting} = \"ignore\"`): {detail}; was: {claim.get('why')}"


def _is_builtin(name: Any) -> bool:
    """Whether ``name`` is, whole, a name in the ``builtins`` module of the running Python."""
    return isinstance(name, str) and name in dir(builtins)  # mutation-ok[drop-clause]: dir() holds only strings, so a non-string name is never in it


def file_stems(files: list[str]) -> dict[str, str]:
    """Each tracked non-doc file's name without its last extension, to the first such file: `bench_fftnd` for
    `bench_fftnd.py`. A doc file is left out, as the identifier check does not read it."""
    out: dict[str, str] = {}
    for f in files:
        stem = PurePosixPath(f).stem
        if stem and not is_doc(f):
            out.setdefault(stem, f)
    return out


def dir_names(files: list[str]) -> dict[str, str]:
    """The last segment of each directory of the tree, one that holds a tracked file (a doc file too) or an ancestor of
    one, to the first such directory in sorted order: `onemkl_gemv` for `examples/pybind11/onemkl_gemv/` (#2107)."""
    out: dict[str, str] = {}
    for d in sorted({str(p) for f in files for p in PurePosixPath(f).parents} - {"."}):
        out.setdefault(PurePosixPath(d).name, d)
    return out


_C_API_SHAPE = r"_?(?:Py(?:_[A-Za-z]|[A-Z])|PY_[A-Za-z])\w*"  # `PyDict_GetItemRef`, `PyBUF_WRITABLE`, `Py_INCREF`, `PY_SSIZE_T_CLEAN`
C_API_NAME = re.compile(_C_API_SHAPE)
_C_API_WORD = re.compile(rf"(?<!\w){_C_API_SHAPE}")


class CHeaders:
    """The C API names the running Python's headers (``sysconfig.get_path("include")``) declare, read on the first
    lookup and once; ``problems`` says why they could not be read (#1875)."""

    def __init__(self) -> None:
        self._names: dict[str, str] | None = None
        self.problems: list[str] = []

    def header(self, name: str) -> str | None:
        """The first header, in sorted order and relative to the include directory, that holds the word ``name``."""
        if self._names is None:
            self._names = self._read()
        return self._names.get(name)

    def _read(self) -> dict[str, str]:
        import os
        import sysconfig

        include = sysconfig.get_path("include")
        keeps = "so a C API name keeps its verdict"
        if not include or not os.path.isfile(os.path.join(include, "Python.h")):
            self.problems.append(f"CPython headers not read: {include or 'the running Python names no include directory'}"
                                 f"{' has no Python.h' if include else ''}, {keeps}")
            return {}
        failed: list[OSError] = []
        headers = sorted(os.path.relpath(os.path.join(top, n), include).replace(os.sep, "/")
                         for top, _, names in os.walk(include, onerror=failed.append) for n in names if n.endswith(".h"))
        names: dict[str, str] = {}
        try:
            for rel in headers:
                with open(os.path.join(include, rel), encoding="utf-8", errors="replace") as fh:
                    for word in _C_API_WORD.findall(fh.read()):
                        names.setdefault(word, rel)
        except OSError as exc:
            failed.append(exc)
        if failed:
            self.problems.append(f"CPython headers not read: {failed[0].filename} under {include} cannot be read "
                                 f"({failed[0].strerror}), {keeps}")
            return {}
        return names


def _key(claim: dict[str, Any]) -> tuple[str, str, str]:
    """A claim's identity across commits: file, kind and text. The line is left out, so an edit above it does not
    make an old failure new."""
    return str(claim.get("file")), str(claim.get("kind")), str(claim.get("claim"))


def _count_as_fail(payload: dict[str, Any], claim: dict[str, Any], old: str, new: str = "fail") -> None:
    """Move ``claim`` from the status ``old`` to the class ``new`` (``fail``, or ``unresolved`` for an ignored one) in the counts of the report, its groups included.

    ``ok_basename`` and ``ok_suffix`` also leave their sub-count (``basename``, ``suffix``), which the writer omits at 0;
    an ignored claim enters ``ignored``, a subset of ``unresolved``."""
    tables = (payload.get("counts"), (payload.get("by_source") or {}).get(claim.get("source")),
              (payload.get("by_kind") or {}).get(str(claim.get("kind") or "unknown")), (payload.get("by_file") or {}).get(str(claim.get("file") or "unknown")))
    sub = {"ok_basename": "basename", "ok_suffix": "suffix"}.get(old, "")
    for table in tables:
        if table:
            table[status_class(old)] -= 1
            table[new] += 1
            if new == "unresolved":
                table["ignored"] = table.get("ignored", 0) + 1
            if sub in table:
                table[sub] -= 1
                if not table[sub]:
                    del table[sub]


def _turnable(claim: dict[str, Any]) -> bool:
    """A plain ``unresolved`` claim nothing settles: the only reading that can turn, or match one at the baseline."""
    return claim.get("status") == "unresolved" and claim.get("kind") != "python_fence" and not (
        claim.get("gitignore") or claim.get("generated") or claim.get("dependency"))


def _meants(claims: list[dict[str, Any]], keep: Callable[[dict[str, Any]], bool]) -> dict[tuple[str, str, str], list[tuple[int, str]]]:
    """For each key, the claims ``keep`` selects as (their place among all the claims of the key, the file each meant: :func:`_meant`, empty for none)."""
    out: dict[tuple[str, str, str], list[tuple[int, str]]] = {}
    seen: Counter = Counter()
    for c in claims:
        key = _key(c)
        seen[key] += 1
        if keep(c):
            out.setdefault(key, []).append((seen[key] - 1, _meant(c) or ""))
    return out


def _position(entries: list[tuple[int, str]], place: int, default: int) -> int:
    """The position in ``entries`` of the one at ``place`` among the claims of its key, else ``default``."""
    return next((i for i, (p, _) in enumerate(entries) if p == place), default)


def _still_ok(claims: list[dict[str, Any]], old: list[dict[str, Any]]) -> Counter:
    """Per key, the claims that resolve now and did not fail at the baseline in their own place: a claim that resolves
    where the baseline held a failure is that failure fixed, and covers no occurrence the baseline resolved."""
    before: dict[tuple[str, str, str], list[str]] = {}
    for c in old:
        before.setdefault(_key(c), []).append(status_class(str(c.get("status", ""))))
    out: Counter = Counter()
    seen: Counter = Counter()
    for c in claims:
        key = _key(c)
        seen[key] += 1
        classes = before.get(key, [])
        if status_class(str(c.get("status", ""))) == "ok" and not (seen[key] <= len(classes) and classes[seen[key] - 1] == "fail"):
            out[key] += 1
    return out


def _extra_ok(claims: list[dict[str, Any]], old: list[dict[str, Any]]) -> Counter:
    """Per key, the claims that resolve now past the last occurrence of the key at the baseline: new mentions, which match no occurrence of their own place."""
    before = Counter(_key(c) for c in old)
    out: Counter = Counter()
    seen: Counter = Counter()
    for c in claims:
        key = _key(c)
        seen[key] += 1
        if seen[key] > before[key] and status_class(str(c.get("status", ""))) == "ok":
            out[key] += 1
    return out


def _reservations(claims: list[dict[str, Any]], meant: dict[tuple[str, str, str], list[tuple[int, str]]]) -> tuple[
        dict[tuple[str, str, str], set[int]], dict[tuple[str, str, str], set[int]]]:
    """Per key, the entries of ``meant`` a claim that still resolves keeps (its own place's), and the places of the
    unresolved claims, whose own entry no other claim takes."""
    used: dict[tuple[str, str, str], set[int]] = defaultdict(set)
    reserved: dict[tuple[str, str, str], set[int]] = defaultdict(set)
    counted: Counter = Counter()
    for claim in claims:
        key = _key(claim)
        counted[key] += 1
        if _turnable(claim):
            reserved[key].add(counted[key] - 1)
        elif status_class(str(claim.get("status", ""))) == "ok":
            used[key].update(i for i, (p, _) in enumerate(meant.get(key, [])) if p == counted[key] - 1)
    return used, reserved


def _keep_target(payload: dict[str, Any], baseline: dict[str, Any]) -> None:
    """Make a claim that fails on its own now, where the baseline held a ``fail_regressed`` claim in its place, that
    claim again: it keeps the file it meant, so a report used as the next baseline still finds the file gone."""
    held = _meants(baseline.get("claims") or [], lambda c: c.get("status") == "fail_regressed")
    seen: Counter = Counter()
    for claim in payload["claims"]:
        key = _key(claim)
        seen[key] += 1
        if claim.get("status") != "fail":
            continue
        target = next((m for p, m in held.get(key, []) if p == seen[key] - 1), "")
        if target:
            claim["status"], claim["match"] = "fail_regressed", target
            claim["why"] = f"fails, as at the baseline, where it had stopped resolving {target}; {claim.get('why')}"


def _regress(payload: dict[str, Any], baseline: dict[str, Any], left: Counter,
             fragment: Callable[[str], str | None] = lambda _path: None) -> None:
    """Turn each ``unresolved`` claim whose key the baseline resolved into ``fail_regressed`` (#1857, #1729).

    A key the baseline resolved n times turns at most n claims, as a new failure. A key the baseline holds as
    ``fail_regressed`` keeps a claim that is still ``unresolved`` known, and ``left`` (the baseline's failures not
    failed now) gives it up, one baseline failure covering at most one claim. A claim a ``.gitignore`` rule
    (``gitignore``), a build rule (``generated``) or a declared dependency (``dependency``) settles keeps its
    reading, and so does an ``unresolved_*`` one and a ``python_fence``, whose ``unresolved`` means not
    type-checked (no ``--python-env``, an older tool, a module the environment lacks), not gone. So does a claim
    that resolved at the baseline to a changelog fragment, which a release deletes (``fragment``, :func:`_kept_fragment`, #2112)."""
    claims = baseline.get("claims") or []
    resolved = [c for c in claims if status_class(str(c.get("status", ""))) == "ok"]
    reached = _reached(claims)
    why = {_key(c): str(c.get("why")) for c in resolved}
    ok_left = Counter(_key(c) for c in resolved)
    ok_left.subtract(_still_ok(payload["claims"], claims))  # an occurrence that still resolves is matched first; only the rest can regress
    extra = _extra_ok(payload["claims"], claims)
    unresolved_left = Counter(_key(c) for c in claims if _turnable(c))  # an exempt duplicate matches only itself
    meant = _meants(claims, lambda c: status_class(str(c.get("status", ""))) == "ok")
    held = _meants(claims, lambda c: c.get("status") == "fail_regressed")
    total = Counter(_key(c) for c in payload["claims"])
    used, reserved = _reservations(payload["claims"], meant)
    places: Counter = Counter()
    for claim in payload["claims"]:
        key = _key(claim)
        places[key] += 1
        place = places[key] - 1  # a claim keeps the file its own occurrence meant, whichever others still resolve
        if not _turnable(claim):
            continue
        if _kept_fragment(claim, reached.get(key, {}).get(place), fragment):
            if extra[key] > 0:
                extra[key] -= 1  # a new mention that resolves took this occurrence already (the one exempt from failing goes first)
            else:
                ok_left[key] = max(ok_left[key] - 1, 0)  # the occurrence it kept is spent: a later duplicate cannot regress on it
            continue
        entries = held.get(key, [])
        # an entry at a place of another claim now is that claim's (see :func:`_moved`); only one past the last claim is free
        spare = next((i for i, (p, _) in enumerate(entries) if p >= total[key]), None)
        pick = _position(entries, place, spare if spare is not None else -1)
        if pick >= 0 and left[key] > 0:
            match = held[key].pop(pick)[1]
            left[key] -= 1
            claim["baselined"] = True
            claim["why"] = f"resolves nowhere, as at the baseline, where it had stopped resolving; {claim.get('why')}"
        elif unresolved_left[key] > 0 and not any(p == place for p, _ in meant.get(key, [])):
            unresolved_left[key] -= 1  # unresolved at the baseline too: unchanged (a claim whose own place resolved there turns first)
            continue
        elif ok_left[key] > 0:
            entries = meant[key]
            pick = _position(entries, place, -1)  # mutation-ok[bump-int]: any negative default reads as no entry of its place
            if pick < 0 or pick in used[key]:  # no entry of its own place: one no later unresolved claim's place reserves, else any left
                free = [i for i in range(len(entries)) if i not in used[key]]
                pick = next((i for i in free if entries[i][0] not in reserved[key]), free[0])
            used[key].add(pick)
            match = entries[pick][1]
            ok_left[key] -= 1
            claim["baselined"] = False
            claim["why"] = f"resolved at the baseline ({why[key]}), resolves nowhere now; {claim.get('why')}"
        else:
            continue
        _count_as_fail(payload, claim, claim["status"])
        claim["status"] = "fail_regressed"
        if match:
            claim["match"] = match  # the file meant stays, so a report used as the next baseline still finds it gone (see :func:`_moved`)


def _reached(claims: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[int, str]]:
    """Per key and place among the claims of the key, the file the baseline's resolved claim there reached: its ``match``, else (a report older than ``match``) the bare path its ``why`` holds (:func:`_meant`)."""
    out: dict[tuple[str, str, str], dict[int, str]] = {}
    seen: Counter = Counter()
    for c in claims:
        key = _key(c)
        seen[key] += 1
        if status_class(str(c.get("status", ""))) == "ok" and (path := (c.get("match") if "match" in c else _meant(c))):
            out.setdefault(key, {})[seen[key] - 1] = str(path)
    return out


def _kept_fragment(claim: dict[str, Any], path: str | None, fragment: Callable[[str], str | None]) -> bool:
    """Whether the file ``claim`` reached at the baseline, in its own place (``path``), is a changelog fragment (#2112), its note then put in the claim's ``why``.

    A claim written as a directory (a trailing ``/``) reached no fragment, which is a file."""
    if path is None or str(claim.get("claim")).endswith("/") or not (note := fragment(path)):
        return False
    claim["why"] = f"resolved at the baseline ({path}), {note}; {claim.get('why')}"
    return True


def _ambiguous(claim: dict[str, Any]) -> bool:
    """Whether a baseline claim read as a guess (``ok_basename``, ``ok_suffix``) had several matches, as its reason says."""
    found = re.search(r"(\d+) match\(es\)", str(claim.get("why")))
    return found is not None and int(found[1]) > 1


def _meant(claim: dict[str, Any]) -> str | None:
    """The file the guidance meant at the baseline: the claim's ``match``, but of a guess only when it had several
    matches (a name that had one and moved is the same file).

    A path or ``pytest_path`` claim of a report with no ``match`` field (older, and only the scan's own claims) that was
    ``ok`` has its ``why`` read as the file when that is a bare path: the other reasons of an ``ok`` path claim hold a
    space (a glob, an Action, a directory a placeholder stands for, a branch)."""
    if "match" not in claim:
        why = str(claim.get("why"))
        old = claim.get("kind") in ("path", "pytest_path") and claim.get("status") == "ok" and claim.get("source") == "framework"
        return why if old and why and " " not in why else None
    guess = claim.get("status") in ("ok_basename", "ok_suffix")
    return str(claim["match"]) if claim["match"] and (not guess or _ambiguous(claim)) else None


def _held(match: str, files: set[str], dirs: set[str], is_link: Callable[[str], bool]) -> bool:
    """Whether the tree holds ``match``: a tracked file, a directory of one, or a path below a tracked symlink (the listing cannot follow it).

    A tracked path above ``match`` that is a regular file holds nothing below it."""
    parts = match.rstrip("/").split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return prefixes[-1] in files or prefixes[-1] in dirs or any(p in files and is_link(p) for p in prefixes[:-1])


def _ignore_regression(payload: dict[str, Any], claim: dict[str, Any], old: str, now: str) -> bool:
    """Make ``claim``, a resolving claim whose file at the baseline is gone, ``unresolved_ignored`` when an ``[[ignore]]``
    entry of the report's ``scan_config`` matches it, as :func:`apply_config` does for a claim that is not ``ok``; whether it did.
    The entry counts the hit and is not redundant."""
    block = payload.get("scan_config") or {}
    for entry in block.get("ignore") or []:
        if not Ignore(entry["pattern"], entry["reason"], entry.get("kind")).matches(claim):
            continue
        entry["hits"] += 1
        entry["redundant"], entry["gitignore"], entry["settled_by"] = False, None, None
        _count_as_fail(payload, claim, claim["status"], "unresolved")
        claim["status"] = "unresolved_ignored"
        claim["why"] = (f"ignored by {block.get('source') or CONFIG_PATH} (`{entry['pattern']}`: {entry['reason']}); was: "
                        f"resolved at the baseline to {old}, which the tree no longer holds; resolves now to {now}; {claim.get('why')}")
        return True
    return False


def _same_module(claim: dict[str, Any], old: str, now: str) -> bool:
    """Whether a module claim (``python -m``, ``pytest --pyargs``) meant the same module at the baseline: ``pkg/tool.py`` and
    ``pkg/tool/__main__.py`` or ``pkg/tool/__init__.py`` are one module in two forms, and what Python imports is unchanged."""
    if claim.get("kind") not in ("script_path", "pytest_module"):
        return False
    stem = re.compile(r"(?:\.py|/__main__\.py|/__init__\.py)$")
    return stem.sub("", old) == stem.sub("", now)


def _moved(payload: dict[str, Any], baseline: dict[str, Any], files: Iterable[str], left: Counter,
           is_link: Callable[[str], bool], held_dirs: Iterable[str] = ()) -> None:
    """Turn each claim that resolves now into ``fail_regressed`` when the file it meant at the baseline is gone (#1884, #1914).

    The baseline's claim of the same key (the n-th one, as the claims are in order) names the file in its ``match``; when
    the tree holds neither it nor a directory of that name and the claim resolves to another file now, the claim is a new
    failure, whose ``match`` stays the file meant, so a report used as the next baseline finds it still gone and holds it
    known (``left``: the baseline's failures not failed now). A baseline without ``match`` turns nothing. Every occurrence of
    a key counts in both reports, whatever its status, so the n-th claim is paired with the n-th claim of the baseline."""
    tracked = set(files)
    dirs = {str(p) for f in tracked for p in PurePosixPath(f).parents} | set(held_dirs)
    olds: dict[tuple[str, str, str], list[tuple[str | None, bool]]] = {}
    for c in baseline.get("claims") or []:
        status = str(c.get("status", ""))
        meant = _meant(c) if status_class(status) == "ok" or status == "fail_regressed" else None
        olds.setdefault(_key(c), []).append((meant, status == "fail_regressed"))
    seen: Counter = Counter()
    for claim in payload["claims"]:
        key = _key(claim)
        seen[key] += 1
        if status_class(str(claim.get("status", ""))) != "ok":
            continue
        entries = olds.get(key, [])
        old, was_failed = entries[seen[key] - 1] if seen[key] <= len(entries) else (None, False)
        now = claim.get("match")
        if not old or not now or _held(old, tracked, dirs, is_link) or _same_module(claim, old, now):
            continue
        if _ignore_regression(payload, claim, old, now):
            continue
        known = was_failed and left[key] > 0
        left[key] -= known
        claim["baselined"] = known
        claim["why"] = f"resolved at the baseline to {old}, which the tree no longer holds; resolves now to {now}; {claim.get('why')}"
        _count_as_fail(payload, claim, claim["status"])
        claim["status"], claim["match"] = "fail_regressed", old


def apply_baseline(payload: dict[str, Any], baseline: dict[str, Any], source: str,
                   files: Iterable[str] | None = None, is_link: Callable[[str], bool] = lambda _path: False,
                   held_dirs: Iterable[str] = (), fragment: Callable[[str], str | None] = lambda _path: None) -> dict[str, Any]:
    """Mark each ``fail`` claim the baseline report also fails ``baselined``; the ``baseline`` block of the report.

    A claim the baseline resolved and that is ``unresolved`` now becomes the new failure ``fail_regressed``, and the
    counts of the report follow. With the head's ``files``, so does one whose ``match`` at the baseline left the tree
    while it resolves to another file now; ``is_link`` says whether a tracked path is a symlink, the only kind of file a path below it can be held by,
    and ``held_dirs`` are the directories the scan counts as present that hold no tracked file (a submodule's).
    :func:`.settings_drift.settings_drift` compares the settings both reports applied, changing no verdict; ``fragment`` gives the note of a changelog fragment's path (:func:`_regress`)."""
    old = Counter(_key(c) for c in baseline.get("claims") or [] if str(c.get("status", "")).startswith("fail"))
    now_fail = [c for c in payload["claims"] if str(c.get("status", "")).startswith("fail")]
    left = Counter(old)  # a key the baseline holds n times covers n claims; the rest are new
    for claim in now_fail:
        claim["baselined"] = left[_key(claim)] > 0
        if claim["baselined"]:
            left[_key(claim)] -= 1
    _keep_target(payload, baseline)
    _regress(payload, baseline, left, fragment)
    if files is not None:
        _moved(payload, baseline, files, left, is_link, held_dirs)
    failing = [c for c in payload["claims"] if str(c.get("status", "")).startswith("fail")]
    block = {"source": source, "known": sum(c["baselined"] for c in failing),
             "new": sum(not c["baselined"] for c in failing), "fixed": sum(left.values()),
             **settings_drift(payload, baseline, left, _key, Ignore, _settler, SETTINGS),
             **claim_drift(payload["claims"], baseline.get("claims") or [])}
    payload["baseline"] = block
    return block


def _entry(claim: dict[str, Any]) -> dict[str, Any]:
    return {"file": claim.get("file"), "line": claim.get("line"), "kind": claim.get("kind"), "claim": claim.get("claim")}


def claim_drift(claims: list[dict[str, Any]], old: list[dict[str, Any]]) -> dict[str, Any]:
    """The claims added, gone and changed in status between the baseline's ``old`` and ``claims`` (#1886): the lists and their counts.

    A claim is matched to the baseline's by :func:`_key` and its order among the claims of that key, not by line, so an
    edit above it moves it without making it gone and added. ``changed`` compares the final statuses (``old``, ``new``) and
    ``changed_by`` counts them per ``"<old> -> <new>"``."""
    before: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for c in old:
        before.setdefault(_key(c), []).append(c)
    seen: Counter = Counter()
    added, changed = [], []
    for c in claims:
        key = _key(c)
        seen[key] += 1
        if seen[key] > len(before.get(key, [])):
            added.append({**_entry(c), "status": c.get("status")})
        elif (was := before[key][seen[key] - 1].get("status")) != c.get("status"):
            changed.append({**_entry(c), "old": was, "new": c.get("status")})
    gone = [{**_entry(c), "status": c.get("status")} for key, cs in before.items() for c in cs[seen[key]:]]
    by = Counter(f"{c['old']} -> {c['new']}" for c in changed)
    return {"n_added": len(added), "n_gone": len(gone), "n_changed": len(changed), "changed_by": dict(by),
            "added": added, "gone": gone, "changed": changed}


def new_failures(payload: dict[str, Any]) -> int:
    """The ``fail`` claims a gate counts: every one, or with a baseline only those it does not hold."""
    if "claims" not in payload:
        return int((payload.get("counts") or {}).get("fail") or 0)
    return sum(1 for c in payload["claims"] if str(c.get("status", "")).startswith("fail") and not c.get("baselined"))
