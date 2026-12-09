# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tell a fix PR that it rewrites lines a recent fix wrote (#1707).

A fix PR that changes code an earlier fix wrote is, most often, the same bug class
reached by another input, case or caller. The notice says so, so that the author
lists the input shapes of the class and tests them, and the reviewer checks the list.

    python scripts/fix_notice.py --base origin/main [--head HEAD] [--title TEXT]

The PR is a fix when its title (``--title``, else ``PR_TITLE`` when not empty, else
the subject of the oldest commit of ``base..head``) starts with the word ``fix`` in any case (``fix:``, ``Fix/x``, ``fix the reader``; not
``fixes`` or ``fixture``). The earlier commit's subject is read the same way.
The package lines (``dokimi/dokimi/*.py``) it deletes or rewrites are blamed at the
merge base (``git blame -w -M -C``), blank and comment-only lines not counted. When
those give no counted line (the diff only adds lines, or rewrites only blank and
comment lines), the two lines at each added hunk's place are blamed instead (a range
that runs past the end of the file is cut there by git). An old line counts once,
however many hunks reach it: two insertions one line apart blame it twice, and count it once.
The notice fires when the commit that wrote most of the counted lines (ties: the
newest) wrote 3 or more of them, is a ``fix`` and was committed at most 14 calendar
days before ``head``. This is the rule the numbers of #1707 were measured with: a
fix that wrote some of the lines while another commit wrote most of them is not it.

The first line is ``fix notice: none``, ``fix notice: 1`` (the sentence follows) or
``fix notice: not a fix PR``; the metrics read it from the step's log. Under GitHub
Actions the sentence is also an annotation and a step summary. It never fails
for what it finds: exit 0 for every run that could decide, 2 for a usage error or a ref
git does not know (a call to fix, not to hide). It needs git only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGE_PATHSPEC = "dokimi/dokimi/*.py"
MIN_LINES = 3
MAX_DAYS = 14
_FIX = re.compile(r"fix\b", re.IGNORECASE)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
_BLAME_HEADER = re.compile(r"^([0-9a-f]{40}) \d+ (\d+)")
_UNCOUNTED = re.compile(r"^\s*(#.*)?$")
_PR_NUMBER = re.compile(r"\(#(\d+)\)\s*$")


class GitError(Exception):
    """A ref or repository git cannot use."""


def _git(*args: str) -> str:
    done = subprocess.run(["git", "--no-replace-objects", "-c", "core.quotepath=off", *args], cwd=REPO, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", check=False)
    if done.returncode != 0:
        raise GitError(done.stderr.strip().splitlines()[-1] if done.stderr.strip() else f"git {args[0]} failed")
    return done.stdout


def is_fix(title: str) -> bool:
    return _FIX.match(title.strip()) is not None


def pr_title(cli_title: str | None, base: str, head: str) -> str:
    """``--title``, else ``PR_TITLE``, else the subject of the oldest commit of ``base..head``."""
    for text in (cli_title, os.environ.get("PR_TITLE")):
        if text and text.strip():
            return text
    subjects = _git("log", "--reverse", "--format=%s", f"{base}..{head}").splitlines()
    return subjects[0] if subjects else ""


def changed_hunks(fork: str, head: str) -> list[tuple[str, int, int]]:
    """(old path, first old line, old line count) per hunk of the package's Python files.

    A count of 0 is a hunk that only adds, after old line ``first``.
    """
    diff = _git("diff", "-U0", "-M", "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/",
                fork, head, "--", PACKAGE_PATHSPEC)
    hunks: list[tuple[str, int, int]] = []
    old_path: str | None = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            name = line[4:].split("\t")[0]
            old_path = name[2:] if name.startswith("a/") else None
        elif old_path and (m := _HUNK.match(line)):
            hunks.append((old_path, int(m.group(1)), 1 if m.group(2) is None else int(m.group(2))))
    return hunks


def blame_counts(fork: str, path: str, first: int, last: int) -> dict[int, str]:
    """Commit per counted old line among lines ``first..last`` of ``path`` at ``fork``."""
    owners: dict[int, str] = {}
    try:
        out = _git("blame", "-w", "-M", "-C", "--ignore-revs-file=", "--line-porcelain", "-L", f"{first},{last}",
                   fork, "--", path)
    except GitError:
        return owners  # a range that starts past the end of the file, or a file the base does not have
    sha, number = None, 0
    for line in out.splitlines():
        if line.startswith("\t"):
            if sha and not _UNCOUNTED.match(line[1:]):
                owners[number] = sha
            sha = None
        elif m := _BLAME_HEADER.match(line):
            sha, number = m.group(1), int(m.group(2))
    return owners


def blamed_lines(fork: str, head: str) -> Counter[str]:
    """Counted lines per commit, each old line of each file once however many hunks reach it."""
    hunks = changed_hunks(fork, head)
    owners: dict[tuple[str, int], str] = {}
    for path, first, count in hunks:
        if count > 0:
            owners.update({(path, n): sha for n, sha in blame_counts(fork, path, first, first + count - 1).items()})
    if not owners:
        for path, first, _ in hunks:
            start = max(first, 1)
            owners.update({(path, n): sha for n, sha in blame_counts(fork, path, start, start + 1).items()})
    return Counter(owners.values())


def commit_facts(rev: str) -> tuple[int, date, str, str]:
    """(committer timestamp, committer calendar date, subject, full sha) of ``rev``."""
    stamp, day, sha, subject = _git("log", "-1", "--format=%ct%n%cs%n%H%n%s", rev).split("\n")[:4]
    return int(stamp), date.fromisoformat(day), subject, sha


def earlier_fix(fork: str, head: str) -> tuple[int, int, str, str] | None:
    """(lines, days, subject, sha) of the commit that wrote most of the rewritten lines when it is a recent fix."""
    counts = blamed_lines(fork, head)
    if not counts:
        return None
    facts = {sha: commit_facts(sha) for sha in counts}
    top = max(counts, key=lambda sha: (counts[sha], facts[sha][0]))
    _, written, subject, _ = facts[top]
    days = (commit_facts(head)[1] - written).days
    if counts[top] < MIN_LINES or not is_fix(subject) or not 0 <= days <= MAX_DAYS:
        return None
    return counts[top], days, subject, top


def sentence(lines: int, days: int, subject: str, sha: str) -> str:
    number = _PR_NUMBER.search(subject)
    name = f"#{number.group(1)}" if number else sha[:7]
    unit = "day" if days == 1 else "days"
    return (f"This PR rewrites {lines} lines that {name} wrote {days} {unit} ago ({subject}). "
            "If it handles another input of the same code, list the input shapes of the class and test them.")


def _annotation(text: str) -> str:
    escaped = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::notice title=Fix notice::{escaped}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--title", help="the PR title; else PR_TITLE, else the first commit's subject")
    args = parser.parse_args(argv)
    try:
        for ref in (args.base, args.head):
            _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        fork = _git("merge-base", args.base, args.head).strip()
        if not is_fix(pr_title(args.title, args.base, args.head)):
            print("fix notice: not a fix PR")
            return 0
        found = earlier_fix(fork, args.head)
    except GitError as exc:
        print(f"fix notice: cannot read {args.base}..{args.head}: {exc}", file=sys.stderr)
        return 2
    if found is None:
        print("fix notice: none")
        return 0
    text = sentence(*found[:3], found[3])
    print("fix notice: 1")
    print(text)
    if os.environ.get("GITHUB_ACTIONS"):
        print(_annotation(text))
        if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write(f"## Fix notice\n\n{text}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
