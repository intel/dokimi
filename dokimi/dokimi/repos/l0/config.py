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
``fail_regressed`` (#1857, #1729). A baseline failure held now by weaker settings is ``demoted``, not ``fixed`` (#2108),
and one in a guidance file the head no longer scans is ``no_longer_scanned`` (#2224).
"""

from __future__ import annotations

import builtins
import re
from collections import Counter, defaultdict
from functools import partial
from pathlib import PurePosixPath
from collections.abc import Callable, Iterable
from typing import Any

from ..static import status_class
from . import dotted_names
from .config_settings import CONFIG_PATH, Ignore, ScanConfig
from .config_settings import CONFIG_PATHS, STRAY_CONFIG_DIRS, STRAY_CONFIG_NAMES, STRAY_CONFIG_PATHS, Unscanned, load_config, parse_config  # noqa: F401 - re-exported: importers read the settings from here
from .doc_files import is_doc
from .identifier_claims import first_wildcard_match
from .lost_claims import OMITTED, restore_declined, scanned_less
from .settings_drift import settings_drift

SETTINGS = ("gitignored", "generated", "dependencies")  # the settings that settle an unresolved claim, in the order they apply
NOT_FOUND = "not found in tracked non-doc files"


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
                 is_file: Callable[[str], bool] | None = None, headers: CHeaders | None = None) -> dict[str, Any]:
    """Apply the identifier policy and the ignores to ``claims`` in place; the ``scan_config`` block of the report.

    ``is_file`` tells whether a path is a file of the tree, as the scan does (a link to a directory included); without
    it, ``files`` are the paths. ``headers`` are those :func:`name_settler` read the scan's braces with, so the block's
    warnings say once why they could not be read, whichever claim needed them first.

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
    stems, dirs, headers = file_stems(listed), dir_names(listed), headers or CHeaders()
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


def name_settler(files: list[str], headers: CHeaders) -> Callable[[str], tuple[str, str] | None]:
    """``(status, why)`` of a missing bare name that :func:`_settle_name` settles, else ``None``: for the alternatives of
    a brace, which :func:`apply_config` sees as one claim. ``files`` are read on the first lookup, once; ``headers`` are the scan's."""
    facts: list[tuple[dict[str, str], dict[str, str]]] = []

    def settle(name: str) -> tuple[str, str] | None:
        if not facts:
            facts.append((file_stems(files), dir_names(files)))
        claim = {"kind": "identifier", "claim": name, "status": "fail"}
        return (claim["status"], claim["why"]) if _settle_name(claim, "fail", *facts[0], headers) else None

    return settle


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


def _meants(claims: list[dict[str, Any]], keep: Callable[[dict[str, Any]], bool]) -> dict[tuple[str, str, str], list[tuple[int, dict[str, Any]]]]:
    """For each key, the claims ``keep`` selects as (their place among all the claims of the key, the file or files each meant: :func:`_target`, empty for none)."""
    out: dict[tuple[str, str, str], list[tuple[int, dict[str, Any]]]] = {}
    seen: Counter = Counter()
    for c in claims:
        key = _key(c)
        seen[key] += 1
        if keep(c):
            out.setdefault(key, []).append((seen[key] - 1, _target(c)))
    return out


def _position(entries: list[tuple[int, dict[str, Any]]], place: int, default: int) -> int:
    """The position in ``entries`` of the one at ``place`` among the claims of its key, else ``default``."""
    return next((i for i, (p, _) in enumerate(entries) if p == place), default)


def _spends(claim: dict[str, Any]) -> bool:
    """Whether ``claim`` holds the baseline occurrence of its place: it resolves, or it is put back (#2201) before :func:`_regress` runs."""
    status = str(claim.get("status", ""))
    return status_class(status) == "ok" or status == "fail_regressed"


def _still_ok(claims: list[dict[str, Any]], old: list[dict[str, Any]]) -> Counter:
    """Per key, the claims that resolve now, or were put back as ``fail_regressed``, and did not fail at the baseline in their own place:
    each covers an occurrence the baseline resolved. A claim that resolves where the baseline held a failure is that failure fixed, and covers none."""
    before: dict[tuple[str, str, str], list[str]] = {}
    for c in old:
        before.setdefault(_key(c), []).append(status_class(str(c.get("status", ""))))
    out: Counter = Counter()
    seen: Counter = Counter()
    for c in claims:
        key = _key(c)
        seen[key] += 1
        classes = before.get(key, [])
        if _spends(c) and not (seen[key] <= len(classes) and classes[seen[key] - 1] == "fail"):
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


def _reservations(claims: list[dict[str, Any]], meant: dict[tuple[str, str, str], list[tuple[int, dict[str, Any]]]]) -> tuple[
        dict[tuple[str, str, str], set[int]], dict[tuple[str, str, str], set[int]]]:
    """Per key, the entries of ``meant`` a claim that :func:`_spends` its place keeps (its own place's), and the places of the
    unresolved claims, whose own entry no other claim takes."""
    used: dict[tuple[str, str, str], set[int]] = defaultdict(set)
    reserved: dict[tuple[str, str, str], set[int]] = defaultdict(set)
    own = {key: {p: i for i, (p, _) in enumerate(entries)} for key, entries in meant.items()}  # place -> entry, one lookup per claim
    counted: Counter = Counter()
    for claim in claims:
        key = _key(claim)
        counted[key] += 1
        if _turnable(claim):
            reserved[key].add(counted[key] - 1)
        elif _spends(claim) and (entry := own.get(key, {}).get(counted[key] - 1)) is not None:
            used[key].add(entry)
    return used, reserved


def _keep_target(payload: dict[str, Any], baseline: dict[str, Any]) -> None:
    """Make a claim that fails on its own now, where the baseline held a ``fail_regressed`` claim in its place, that
    claim again: it keeps the file or files it meant, so a report used as the next baseline still finds them gone."""
    held = _meants(baseline.get("claims") or [], lambda c: c.get("status") == "fail_regressed")
    seen: Counter = Counter()
    for claim in payload["claims"]:
        key = _key(claim)
        seen[key] += 1
        if claim.get("status") != "fail":
            continue
        target = next((m for p, m in held.get(key, []) if p == seen[key] - 1), {})
        if target:
            claim["status"] = "fail_regressed"
            claim.update(target)
            claim["why"] = f"fails, as at the baseline, where it had stopped resolving {target.get('match') or _listed(_files(target))}; {claim.get('why')}"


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
            target = held[key].pop(pick)[1]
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
            target = entries[pick][1]
            ok_left[key] -= 1
            claim["baselined"] = False
            claim["why"] = f"resolved at the baseline ({why[key]}), resolves nowhere now; {claim.get('why')}"
        else:
            continue
        _count_as_fail(payload, claim, claim["status"])
        claim["status"] = "fail_regressed"
        claim.update(target)  # the file or files meant stay, so a report used as the next baseline still finds them gone (see :func:`_moved`)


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


def _files(claim: dict[str, Any]) -> list[str]:
    """The files a glob claim matched (its ``matches``): none for a claim that is no glob, one past the cap or an older report's."""
    found = claim.get("matches")
    return [str(f) for f in found] if isinstance(found, list) else []


def _target(claim: dict[str, Any]) -> dict[str, Any]:
    """What a claim of the baseline meant, as the fields a claim turned ``fail_regressed`` keeps: ``match`` (:func:`_meant`) or ``matches``; empty for neither."""
    if meant := _meant(claim):
        return {"match": meant}
    return {"matches": files} if (files := _files(claim)) else {}


def _listed(files: list[str]) -> str:
    """``files`` for a reason: each of up to three, else the first and how many more."""
    return ", ".join(files) if len(files) <= 3 else f"{files[0]} and {len(files) - 1} more"


def _same_name(old: dict[str, Any], was: list[str], now: list[str]) -> bool:
    """Whether the glob claim ``old`` was a guess with one match (``was``) and the glob names a file of that name ``now``: the same file, moved."""
    return (old.get("status") in ("ok_basename", "ok_suffix") and len(was) == 1 and not _ambiguous(old)
            and PurePosixPath(was[0]).name in {PurePosixPath(f).name for f in now})


def _gone(claim: dict[str, Any], old: dict[str, Any], held: Callable[[str], bool],
          fragment: Callable[[str], str | None]) -> tuple[dict[str, Any], str, str] | None:
    """For a claim that resolves now, what it meant at the baseline (:func:`_target` of ``old``) when the tree holds none of it, with
    that and what the claim resolves to now as text; None when it is held, or the claim is not turned (:func:`_moved`)."""
    target = _target(old)
    if match := target.get("match"):
        now = claim.get("match")
        return None if not now or held(match) or _same_module(claim, match, now) else (target, match, now)
    was, found = _files(target), _files(claim) or re.findall(r"e\.g\. (.+)", str(claim.get("why")))  # past the cap only the reason names a match
    every = getattr(claim, "found", None) or found  # a scan's own claim holds the files past the cap too
    if not found or any(map(held, was)) or all(map(fragment, was)) or _same_name(old, was, every):  # `all`: also when the baseline lists no file
        return None
    return target, _listed(was), _listed(found)


def _held(match: str, files: set[str], dirs: set[str], is_link: Callable[[str], bool], is_dir: Callable[[str], bool] | None = None) -> bool:
    """Whether the tree holds ``match``: a tracked file, a directory of one, or a path below a tracked symlink (the listing cannot follow it).

    A tracked path above ``match`` that is a regular file holds nothing below it. ``is_dir``, given for a directory, decides alone."""
    if is_dir:
        return is_dir(match.rstrip("/"))
    parts = match.rstrip("/").split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return prefixes[-1] in files or prefixes[-1] in dirs or any(p in files and is_link(p) for p in prefixes[:-1])


def _as_directory(claim: dict[str, Any], dirs: set[str], is_dir: Callable[[str], bool] | None) -> Callable[[str], bool] | None:
    """What alone holds the file of a ``claim`` written as a directory (a trailing ``/``): ``is_dir``, else a directory of ``dirs``. ``None`` for any other claim."""
    return is_dir or dirs.__contains__ if str(claim.get("claim")).endswith("/") else None


def _gone_from(claim: dict[str, Any], match: str, files: set[str], dirs: set[str], is_link: Callable[[str], bool],
               is_dir: Callable[[str], bool] | None) -> bool:
    """Whether the tree no longer holds ``match`` as ``claim`` names it (:func:`_held`, :func:`_as_directory`)."""
    return not _held(match, files, dirs, is_link, _as_directory(claim, dirs, is_dir))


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
    name = str(claim.get("claim"))
    if not re.fullmatch(r"\w+(?:\.\w+)*", name):
        return False  # a path claim names a file, which is no module in two forms
    base = name.replace(".", "/")  # a module named `__main__` loses its `.py` only, not its name

    def stem(path: str) -> str:
        return next((path[: -len(end)] for end in (".py", "/__main__.py", "/__init__.py") if path.endswith(base + end)), path)

    return stem(old) == stem(now)


def _moved(payload: dict[str, Any], baseline: dict[str, Any], files: Iterable[str], left: Counter,
           is_link: Callable[[str], bool], held_dirs: Iterable[str] = (), fragment: Callable[[str], str | None] = lambda _path: None,
           is_dir: Callable[[str], bool] | None = None) -> None:
    """Turn each claim that resolves now into ``fail_regressed`` when the file it meant at the baseline is gone (#1884, #1914), or every file a glob matched there (#2217).

    The baseline's claim of the same key (the n-th one, as the claims are in order) names the file in its ``match``; when
    the tree holds neither it nor a directory of that name and the claim resolves to another file now, the claim is a new
    failure, whose ``match`` stays the file meant, so a report used as the next baseline finds it still gone and holds it
    known (``left``: the baseline's failures not failed now). A baseline without ``match`` turns nothing. Every occurrence of
    a key counts in both reports, whatever its status, so the n-th claim is paired with the n-th claim of the baseline.

    A claim written with a trailing ``/`` is held by a directory or a link to one only (``is_dir``).

    A glob claim names its files in ``matches``, and one of them left is enough. It is not turned when all of them are changelog
    fragments (``fragment``), which a release deletes, nor when it was a guess with one match that moved (:func:`_same_name`)."""
    tracked = set(files)
    dirs = {str(p) for f in tracked for p in PurePosixPath(f).parents} | set(held_dirs)
    olds: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for c in baseline.get("claims") or []:
        status = str(c.get("status", ""))
        olds.setdefault(_key(c), []).append(c if status_class(status) == "ok" or status == "fail_regressed" else {})
    seen: Counter = Counter()
    for claim in payload["claims"]:
        key = _key(claim)
        seen[key] += 1
        if status_class(str(claim.get("status", ""))) != "ok":
            continue
        entries = olds.get(key, [])
        before = entries[seen[key] - 1] if seen[key] <= len(entries) else {}
        gone = _gone(claim, before, partial(_held, files=tracked, dirs=dirs, is_link=is_link, is_dir=_as_directory(claim, dirs, is_dir)), fragment)
        if gone is None or _ignore_regression(payload, claim, *gone[1:]):
            continue
        target, old, now = gone
        known = before.get("status") == "fail_regressed" and left[key] > 0
        left[key] -= known
        claim["baselined"] = known
        claim["why"] = f"resolved at the baseline to {old}, which the tree no longer holds; resolves now to {now}; {claim.get('why')}"
        _count_as_fail(payload, claim, claim["status"])
        claim["status"] = "fail_regressed"
        claim.update(target)


def apply_baseline(payload: dict[str, Any], baseline: dict[str, Any], source: str,
                   files: Iterable[str] | None = None, is_link: Callable[[str], bool] = lambda _path: False,
                   held_dirs: Iterable[str] = (), fragment: Callable[[str], str | None] = lambda _path: None,
                   is_dir: Callable[[str], bool] | None = None, declined: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """Mark each ``fail`` claim the baseline report also fails ``baselined``; the ``baseline`` block of the report.

    A claim the baseline resolved and that is ``unresolved`` now becomes the new failure ``fail_regressed``, and the
    counts of the report follow. With the head's ``files``, so does one whose ``match`` at the baseline left the tree
    while it resolves to another file now; ``is_link`` says whether a tracked path is a symlink, the only kind of file a path below it can be held by,
    and ``held_dirs`` are the directories the scan counts as present that hold no tracked file (a submodule's).
    ``is_dir`` says whether a path is a directory or a link to one, for a claim written as a directory; without it, only a directory of ``files`` or ``held_dirs`` is.
    :func:`.settings_drift.settings_drift` compares the settings both reports applied, changing no verdict, and :func:`.lost_claims.scanned_less` the files they scanned; ``fragment`` gives the note of a changelog fragment's path (:func:`_regress`).
    A claim the scan ``declined`` (:mod:`.declined`) whose file at the baseline is gone comes back as ``fail_regressed`` (#2201)."""
    files, held_dirs = None if files is None else set(files), set(held_dirs)  # each is read more than once
    old = Counter(_key(c) for c in baseline.get("claims") or [] if str(c.get("status", "")).startswith("fail"))
    now_fail = [c for c in payload["claims"] if str(c.get("status", "")).startswith("fail")]
    left = Counter(old)  # a key the baseline holds n times covers n claims; the rest are new
    for claim in now_fail:
        claim["baselined"] = left[_key(claim)] > 0
        if claim["baselined"]:
            left[_key(claim)] -= 1
    if files is not None:  # first: the claims that come back take their places among those of their key
        dirs = {str(p) for f in files for p in PurePosixPath(f).parents} | held_dirs
        gone = partial(_gone_from, files=files, dirs=dirs, is_link=is_link, is_dir=is_dir)
        restore_declined(payload, baseline, left, list(declined), _key, _meant, gone, _ignore_regression, _count_as_fail)
    _keep_target(payload, baseline)
    _regress(payload, baseline, left, fragment)
    if files is not None:
        _moved(payload, baseline, files, left, is_link, held_dirs, fragment, is_dir)
    placed = payload["claims"]  # with each omitted note at its place, for the pairing below
    failing = [c for c in placed if str(c.get("status", "")).startswith("fail")]
    block = {"source": source, "known": sum(c["baselined"] for c in failing),
             "new": sum(not c["baselined"] for c in failing), "fixed": sum(left.values()),
             **settings_drift(payload, baseline, left, _key, Ignore, _settler, SETTINGS),
             **scanned_less(payload, baseline, left, _key, files),
             **claim_drift(placed, baseline.get("claims") or [])}
    block["fixed"] -= block.get("no_longer_scanned", 0)
    payload["claims"] = [c for c in placed if c.get("status") != OMITTED]
    payload["baseline"] = block
    return block


def _entry(claim: dict[str, Any]) -> dict[str, Any]:
    return {"file": claim.get("file"), "line": claim.get("line"), "kind": claim.get("kind"), "claim": claim.get("claim")}


def claim_drift(claims: list[dict[str, Any]], old: list[dict[str, Any]]) -> dict[str, Any]:
    """The claims added, gone and changed in status between the baseline's ``old`` and ``claims`` (#1886): the lists and their counts.

    A claim is matched to the baseline's by :func:`_key` and its order among the claims of that key, not by line, so an
    edit above it moves it without making it gone and added. ``changed`` compares the final statuses (``old``, ``new``) and
    ``changed_by`` counts them per ``"<old> -> <new>"``. An ``OMITTED`` note holds its place, and the baseline's claim there is gone."""
    before: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for c in old:
        before.setdefault(_key(c), []).append(c)
    seen: Counter = Counter()
    added, changed, left_out = [], [], []
    for c in claims:
        key = _key(c)
        seen[key] += 1
        if c.get("status") == OMITTED:
            left_out.append(before[key][seen[key] - 1])  # :mod:`.lost_claims` keeps one only at a place of the baseline
        elif seen[key] > len(before.get(key, [])):
            added.append({**_entry(c), "status": c.get("status")})
        elif (was := before[key][seen[key] - 1].get("status")) != c.get("status"):
            changed.append({**_entry(c), "old": was, "new": c.get("status")})
    left_out += [c for key, cs in before.items() for c in cs[seen[key]:]]
    gone = [{**_entry(c), "status": c.get("status")} for c in left_out]
    by = Counter(f"{c['old']} -> {c['new']}" for c in changed)
    return {"n_added": len(added), "n_gone": len(gone), "n_changed": len(changed), "changed_by": dict(by),
            "added": added, "gone": gone, "changed": changed}


def new_failures(payload: dict[str, Any]) -> int:
    """The ``fail`` claims a gate counts: every one, or with a baseline only those it does not hold."""
    if "claims" not in payload:
        return int((payload.get("counts") or {}).get("fail") or 0)
    return sum(1 for c in payload["claims"] if str(c.get("status", "")).startswith("fail") and not c.get("baselined"))
