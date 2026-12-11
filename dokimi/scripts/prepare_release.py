#!/usr/bin/env python
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Turn the changelog fragments into a release: the step the release PR is made of.

    python scripts/prepare_release.py --notes-out notes.md --summary-out summary.json [--version X.Y.Z]

Picks the version (``release_notes.next_version``, or ``--version``), writes it to
``project.version`` of pyproject.toml and ``package.version`` of ../conda-recipe/meta.yaml, runs
``scriv collect``, writes the GitHub Release body (``release_notes.fitted``) to ``--notes-out`` and a
JSON summary for the release PR to ``--summary-out``, then runs ``check_release.problems``. The
release-pr workflow runs it on a fresh copy of main; a maintainer can run it the same way on a fork.

Exit 0: ready. 1: prepared, but a check failed (the summary lists it). 2: bad invocation or a
command failed. 3: no fragment has an entry, so there is nothing to release.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_notes  # noqa: E402  - after the sys.path line that finds this sibling script
from check_release import _section, problems, release_notes as section_of  # noqa: E402  - after the sys.path line that finds this sibling script

PROJECT = Path(__file__).resolve().parents[1]
RECIPE = PROJECT.parent / "conda-recipe" / "meta.yaml"
_PYPROJECT_VERSION = re.compile(r'^(version = ")(\d+\.\d+\.\d+)(")$', re.MULTILINE)
_RECIPE_VERSION = re.compile(r"^(    version: )(\S+)$", re.MULTILINE)


def current_version(project: Path = PROJECT) -> str:
    with (project / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)["project"]["version"]


def set_version(version: str, project: Path = PROJECT, recipe: Path = RECIPE) -> None:
    """Write ``version`` to both files; each must hold exactly one version line to replace."""
    for path, pattern in ((project / "pyproject.toml", _PYPROJECT_VERSION), (recipe, _RECIPE_VERSION)):
        text = path.read_text(encoding="utf-8")
        tail = r"\g<3>" if pattern.groups == 3 else ""
        new, count = pattern.subn(rf"\g<1>{version}{tail}", text)
        if count != 1:
            raise ValueError(f"{path}: expected one version line, found {count}")
        path.write_text(new, encoding="utf-8")


def released_version(project: Path = PROJECT) -> str | None:
    """The version of the newest ``v*`` tag below HEAD, or None when git knows none."""
    done = subprocess.run(["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "HEAD"], cwd=project,
                          capture_output=True, text=True, check=False)
    return done.stdout.strip().removeprefix("v") if done.returncode == 0 and done.stdout.strip() else None


def reopen(version: str, project: Path = PROJECT) -> None:
    """Turn the CHANGELOG.md section of an untagged ``version`` back into a fragment, so it is released with what
    came after it (a blocked release, then a new release PR)."""
    path = project / "CHANGELOG.md"
    section = _section(path.read_text(encoding="utf-8"), version)
    if section is None:
        return
    lines, begin, end, _ = section
    first = begin - 1 if begin and lines[begin - 1].startswith("<a id=") else begin
    body = "\n".join(lines[begin + 1:end]).strip()
    if body and not body.startswith("### "):   # a fragment holds categories only: refuse before touching a file
        raise ValueError(f"the unreleased {version} section of CHANGELOG.md has text above its first category "
                         f"({body.partition(chr(10))[0][:80]!r}): move it under a category on main, then run again")
    (project / "changelog.d" / f"00000000_000000_unreleased_{version}.md").write_text(body + "\n", encoding="utf-8")
    path.write_text("\n".join(lines[:first] + lines[end:]), encoding="utf-8")


def collect(version: str, project: Path = PROJECT) -> None:
    subprocess.run([sys.executable, "-m", "scriv", "collect", "--version", version], cwd=project, check=True)


def prepare(version: str | None, repo: str, project: Path = PROJECT, recipe: Path = RECIPE) -> tuple[dict, str]:
    """Bump, collect and build the notes; returns the summary and the Release body."""
    previous = current_version(project)
    released = released_version(project)
    if released and released != previous:   # main holds a version never tagged: a blocked release
        reopen(previous, project)
        previous = released
    counts = release_notes.fragment_categories(project / "changelog.d")
    chosen = version or release_notes.next_version(previous, counts)
    if chosen is None:
        raise LookupError("no changelog fragment has an entry: nothing to release")
    set_version(chosen, project, recipe)
    collect(chosen, project)
    changelog = (project / "CHANGELOG.md").read_text(encoding="utf-8")
    section = release_notes.parse(section_of(changelog, chosen) or "")
    link = release_notes.changelog_link(repo, chosen)
    header = release_notes.compare_line(repo, previous, chosen)
    body, form = release_notes.fitted(section, release_notes.categories(), link, header=header)
    found, _ = problems(f"v{chosen}", project)
    if form is None:
        table = ", ".join(f"{name} {size:,}" for name, size in release_notes.sizes(section).items())
        found.append(f"the release notes do not fit {release_notes.BUDGET:,} characters in any form "
                     f"({len(body):,}); shorten the longest must-read entries. Characters per category: {table}")
    leadless = sum(1 for entries in section.categories.values() for e in entries if not release_notes.has_lead(e))
    summary = {
        "version": chosen,
        "previous": previous,
        "bump": "chosen" if version else release_notes.bump_reason(counts),
        "counts": {name: len(entries) for name, entries in section.categories.items()},
        "form": form,
        "characters": len(body),
        "budget": release_notes.BUDGET,
        "entries_without_lead_in": leadless,
        "problems": found,
    }
    return summary, body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", help="release this version instead of the one the fragments call for")
    parser.add_argument("--repo", default="intel/dokimi")
    parser.add_argument("--notes-out", type=Path, required=True)
    parser.add_argument("--summary-out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.version and not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        parser.error(f"--version takes X.Y.Z, got {args.version!r}")
    try:
        summary, body = prepare(args.version, args.repo)
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    args.notes_out.write_text(body, encoding="utf-8")
    args.summary_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for problem in summary["problems"]:
        print(f"::error::{problem}", file=sys.stderr)
    print(f"prepared {summary['version']} (was {summary['previous']}): {summary['bump']}; "
          f"notes form {summary['form']}, {summary['characters']:,} characters")
    return 1 if summary["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
