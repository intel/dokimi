# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The command line and baseline file the per-file ratchets in ``scripts/`` share.

A ratchet keeps a JSON baseline of per-file counts that may only shrink: ``--update`` lowers or drops
entries and never raises or adds one (a file renamed since the fork point, as ``git diff -M`` sees it, takes over
the entry of its old name), and the check fails when a file's count is above its baseline, or below
it (a stale entry would let a fixed problem come back: lower it with ``--update``).
``--init`` writes the current counts; it is for a ratchet that has no baseline file yet.

The baseline in the checkout is the candidate's own copy, so the check also compares it with the baseline
at the commit the branch forked from (``check_growth.base_ref()``: ``DOKIMI_GROWTH_BASE``, which
``ci_local.py`` sets from ``--remote``/``--base``, else the PR's base branch, else ``origin/main``). An entry
added or raised there fails, and a new site needs its in-line waiver instead; deleting a baseline the base
branch has fails too (an exhausted ratchet keeps an empty file), and a baseline must be a regular file. The comparison is skipped when git or the ref is missing, or the base has no baseline yet.

A failing check says only what is new, in plain words: a file over its baseline has ``count - baseline`` new
sites, taken from the lines the branch added where git can say (else the last lines of the file), so the
grandfathered ones are never listed. Each check prints at most ``ANNOTATIONS_PER_CHECK`` one-line ``::error``
annotations and puts the rest in a collapsed log group. When ``RATCHET_RESULTS`` names a directory, every check
also writes its result there as ``<check>.json`` for ``scripts/ratchet_report.py``, which builds the one short
step summary and PR comment.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import stat
import subprocess
import sys
import tokenize
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
# the ref every base comparison uses: ci_local.py resolves --remote/--base into it, PR CI sets GITHUB_BASE_REF
from check_growth import base_ref  # noqa: E402 - scripts/ is not a package; imported by path


ANNOTATIONS_PER_CHECK = 5
PROJECT_DIR = Path(__file__).resolve().parents[1].name  # annotation paths are relative to the repository root
REPO_ROOT = Path(__file__).resolve().parents[2]


def repo_path(path: Path) -> str:
    """``path`` as an annotation names it: relative to the repository root, else its bare name."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except (OSError, ValueError):
        return path.name


def py_files(top: Path) -> list[Path]:
    """Every ``.py`` under ``top``, sorted (none when ``top`` is not a directory). A directory that cannot be listed raises its ``OSError``: ``rglob``
    would skip it, and a scan of a smaller tree would pass, or ``--update`` would drop its baseline entries."""
    found: list[Path] = []
    try:  # not ``is_dir()``: from Python 3.14 it answers False for a folder it may not enter
        is_dir = stat.S_ISDIR(os.stat(top).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        is_dir = False  # nothing there to list (a tree without ``scripts/``), as ``rglob`` finds nothing
    if not is_dir:
        return found

    def fail(error: OSError) -> None:
        raise error

    for folder, _dirs, names in os.walk(top, onerror=fail):
        found += [Path(folder) / n for n in names if os.path.normcase(n).endswith(".py")]
    return sorted(found)


def waived_lines(text: str, waiver: re.Pattern[str]) -> set[int]:
    """The lines whose own ``#`` comment matches ``waiver``. A string that reads like a waiver is not one."""
    out: set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT and waiver.search(tok.string):
                out.add(tok.start[0])
    except (tokenize.TokenError, IndentationError):
        pass
    return out


class BaselineError(Exception):
    """A baseline the base comparison cannot trust."""


# what can be wrong with a baseline file; ratchet_report.py and the comment workflow word each kind
BASELINE_KINDS = ("raised", "stale", "deleted", "invalid")


class Finding(NamedTuple):
    """One new problem. ``line`` is 0 for a problem with a whole file; ``baseline`` names the kind of a problem
    with the baseline file itself rather than a site in the code (``BASELINE_KINDS``), and is empty otherwise."""

    path: str
    line: int
    what: str
    fix: str
    baseline: str = ""

    def annotation(self) -> str:
        where = f"file={self.path},line={self.line}" if self.line else f"file={self.path}"
        return f"::error {where}::{self.what}. Fix: {self.fix}"


def _fork_point(cwd: Path, ref: str) -> str:
    fork = subprocess.run(["git", "merge-base", "HEAD", ref], cwd=cwd, capture_output=True, text=True, check=False)
    return fork.stdout.strip() if fork.returncode == 0 else ref


def moved_from(root: Path) -> dict[str, str]:
    """``{new: old}`` for the files under ``root`` the working tree renamed since the commit HEAD forked from the
    base, both relative to ``root`` (empty when git or the ref is missing). A renamed file keeps its baseline count."""
    try:
        diff = subprocess.run(["git", "diff", "-M", "--name-status", "--diff-filter=R", "--relative",
                               _fork_point(root, base_ref()), "--", "."], cwd=root, capture_output=True, text=True,
                              check=False)
    except OSError:
        return {}
    if diff.returncode != 0:
        return {}
    out: dict[str, str] = {}
    for line in diff.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            out[parts[2]] = parts[1]
    return out


def allowed(base: Mapping[str, int], file: str, moves: Mapping[str, str]) -> int:
    """What ``base`` allows ``file``: its own entry, else the entry of the file it was renamed from."""
    return base.get(file, base.get(moves.get(file, ""), 0))


def added_lines(root: Path, rel: str) -> set[int]:
    """Line numbers of ``rel`` that the working tree added over the commit HEAD forked from the base; empty
    when git or the ref is missing or the file is new to git."""
    try:
        diff = subprocess.run(["git", "diff", "-U0", _fork_point(root, base_ref()), "--", rel], cwd=root,
                              capture_output=True, text=True, check=False).stdout
    except OSError:
        return set()
    added: set[int] = set()
    for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        start = int(m.group(1))
        added.update(range(start, start + (1 if m.group(2) is None else int(m.group(2)))))
    return added


def pick_new(root: Path, rel: str, found: Sequence[Finding], n: int) -> list[Finding]:
    """The ``n`` of ``found`` most likely to be the branch's: the ones on added lines, then the last in the file."""
    added = added_lines(root, rel) if n < len(found) else set()
    ranked = sorted(found, key=lambda f: (f.line not in added, -f.line))
    return sorted(ranked[:n], key=lambda f: f.line)


def publish(check: str, sites: int, findings: Sequence[Finding]) -> None:
    """Print the new problems of ``check`` (``sites`` is how many it finds in all) and record them for the report."""
    for f in findings[:ANNOTATIONS_PER_CHECK]:
        print(f.annotation())
    rest = findings[ANNOTATIONS_PER_CHECK:]
    if rest:
        print(f"{len(rest)} more new problems of this kind, listed in the collapsed group below.")
        print(f"::group::{len(rest)} more")
        for f in rest:
            print(f"{f.path}:{f.line}  {f.what}")
        print("::endgroup::")
    results = os.environ.get("RATCHET_RESULTS")
    if results:
        out = Path(results)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{check}.json").write_text(
            json.dumps({"check": check, "sites": sites, "new": [f._asdict() for f in findings]}), encoding="utf-8")


def base_text(path: Path, ref: str | None = None) -> str | None:
    """``path`` as it was at the commit HEAD forked from ``ref``, or None when that cannot be read.

    A baseline is a regular file: a symlink would be read through its target here but looked up by its own
    path at the base, so it is refused rather than compared."""
    if path.is_symlink():
        raise BaselineError(f"{path.name} is a symlink; a baseline must be a regular file")
    ref = ref or base_ref()
    cwd = path.absolute().parent
    try:
        point = _fork_point(cwd, ref)
        shown = subprocess.run(["git", "show", f"{point}:./{path.name}"], cwd=cwd, capture_output=True,
                               text=True, check=False)
    except OSError:
        return None
    return shown.stdout if shown.returncode == 0 else None


def load_counts(text: str, name: str) -> dict[str, int]:
    """A baseline's ``{file: count}``; anything else (``NaN``, a bool, a negative or fractional count, a list)
    would compare false both ways and switch the check off, so it is refused."""
    def refuse(const: str) -> None:
        raise BaselineError(f"{name} holds {const}; a count is a whole number of at least 0")

    try:
        data = json.loads(text, parse_constant=refuse)
    except json.JSONDecodeError as e:
        raise BaselineError(f"{name} is not valid JSON ({e.msg}, line {e.lineno})") from None
    if not isinstance(data, dict):
        raise BaselineError(f"{name} is not a JSON object of file: count")
    for f, n in data.items():
        if type(n) is not int or n < 0:
            raise BaselineError(f"{name} gives {f} the count {n!r}; a count is a whole number of at least 0")
    return data


def grown_past_base(current: Mapping[str, int], base: Mapping[str, int],
                    moves: Mapping[str, str] | None = None) -> list[str]:
    """Entries of ``current`` that are absent from ``base`` or above it; a renamed file is compared with the entry
    of the file it was renamed from (``moves``: ``{new: old}``)."""
    out = []
    for f, n in sorted(current.items()):
        old = f if f in base else (moves or {}).get(f)
        if old not in base:
            out.append(f"{f}: added to the baseline at {n}")
        elif n > base[old]:
            out.append(f"{f}: raised in the baseline from {base[old]} to {n}")
    return out


def against_base(baseline: Path, current: Mapping[str, int],
                 moves: Mapping[str, str] | None = None) -> list[Finding]:
    """What this branch did to ``baseline`` against the base: deleted it, added to it or raised it."""
    where = repo_path(baseline)
    try:
        old = base_text(baseline)
        before = load_counts(old, f"{baseline.name} on the base branch") if old is not None else {}
    except BaselineError as e:
        return [Finding(where, 0, str(e), "make it a regular file of whole-number counts",
                        baseline="invalid")]
    if old is None:
        return []
    if not baseline.exists():
        return [Finding(where, 0, "The list of known old problems exists on the base branch and this "
                        "branch deletes it", "keep the file, even when it is empty ({}), so a later list cannot "
                        "start over", baseline="deleted")]
    return [Finding(where, 0, f"The list of known old problems was edited to allow a new one ({line})",
                    "fix the new site (or use this check's in-line waiver, where it has one) instead of raising "
                    "the entry; the list may only shrink", baseline="raised")
            for line in grown_past_base(current, before, moves)]


def stale(base: Mapping[str, int], found: Mapping[str, Sequence]) -> list[Finding]:
    """Baseline entries above what the scan finds: left in place, they would let a fixed problem come back."""
    return [Finding(f"{PROJECT_DIR}/{file}", 0, f"The list of known old problems still allows {n} here and "
                    f"the check now finds {len(found.get(file, ()))}",
                    "run this check with --update to lower the list, and commit it", baseline="stale")
            for file, n in sorted(base.items()) if len(found.get(file, ())) < n]


def _write_baseline(ap: argparse.ArgumentParser, args: argparse.Namespace,
                    found: Mapping[str, Sequence], moves: Mapping[str, str]) -> None:
    """``--init``: write the current counts; ``--update``: lower or drop entries, never raise or add one. A renamed
    file takes over the entry of the file it was renamed from."""
    if args.baseline.is_symlink():  # the write would go through it to another file
        ap.error(f"{args.baseline} is a symlink; a baseline must be a regular file")
    if args.init:
        if args.baseline.exists():
            ap.error(f"{args.baseline} exists; --init is only for a ratchet with no baseline yet, use --update")
        new = {f: len(v) for f, v in found.items()}
    else:
        if not args.baseline.exists():
            ap.error(f"{args.baseline} does not exist; write the first one with --init")
        try:
            base = load_counts(args.baseline.read_text(), args.baseline.name)
        except BaselineError as e:
            ap.error(str(e))
        new = {f: min(len(v), allowed(base, f, moves)) for f, v in found.items() if allowed(base, f, moves)}
    args.baseline.write_text(json.dumps(dict(sorted(new.items())), indent=1) + "\n")


def ratchet_main(
    baseline_name: str,
    scan: Callable[[Path], Mapping[str, Sequence]],
    describe: Callable[[str, object], tuple[int, str, str]],
    argv: list[str] | None = None,
) -> int:
    """Run one per-file ratchet: ``scan(root)`` gives ``{file: hits}``; ``describe(file, hit)`` gives the
    ``(line, what, fix)`` of one hit: plain words, one line each, for the annotation."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--baseline", type=Path, default=Path(__file__).with_name(baseline_name))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="lower or drop entries; never raises or adds one")
    mode.add_argument("--init", action="store_true", help="write the current counts (no baseline file yet)")
    args = ap.parse_args(argv)
    try:
        found = scan(args.root)
    except (OSError, SyntaxError) as e:  # a partial scan must not be checked against, or written as, a baseline
        print(f"::error::{baseline_name}: cannot scan {args.root}: {e}", file=sys.stderr)
        return 2
    moves = moved_from(args.root)
    if args.init or args.update:
        _write_baseline(ap, args, found, moves)
        return 0
    try:
        base = load_counts(args.baseline.read_text(), args.baseline.name) if args.baseline.exists() else {}
    except BaselineError as e:
        publish(baseline_name.removesuffix("_baseline.json"), sum(len(v) for v in found.values()),
                [Finding(repo_path(args.baseline), 0, str(e), "restore the count the check last wrote", baseline="invalid")])
        return 1
    findings: list[Finding] = []
    for file, hits in found.items():
        excess = len(hits) - allowed(base, file, moves)
        if excess > 0:
            described = [Finding(f"{PROJECT_DIR}/{file}", *describe(file, h)) for h in hits]
            findings += pick_new(args.root, file, described, excess)
    findings += stale(base, found)
    findings += against_base(args.baseline, base, moves)
    publish(baseline_name.removesuffix("_baseline.json"), sum(len(v) for v in found.values()), findings)
    return 1 if findings else 0
