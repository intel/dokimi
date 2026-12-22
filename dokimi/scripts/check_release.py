#!/usr/bin/env python
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Check that the tree is ready to release as the given tag, and print its notes.

    python scripts/check_release.py v0.1.0              # check, exit non-zero on a problem
    python scripts/check_release.py v0.1.0 --notes      # also print the CHANGELOG section

Ready means: the tag is ``v`` + ``project.version`` of pyproject.toml,
CHANGELOG.md has a ``## [X.Y.Z]`` section with entries, and changelog.d/ holds
no fragment that ``scriv collect`` has not folded in yet. The release workflow
runs it before building; run it on the release PR first. See docs/releasing.md.

It finds the fenced code and HTML comment blocks of CHANGELOG.md with ``dokimi.markdown_blocks`` (markdown-it-py, in
requirements-ci.lock.txt) from this checkout, so a fence or a comment in a block quote or a list item counts as one.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:  # run as a script from CI, not installed
    sys.path.insert(0, str(PROJECT))

from dokimi.markdown_blocks import fenced_lines, read as read_blocks  # noqa: E402 - use the source checkout

# A release section has entries, not just a category heading.
_ENTRY = re.compile(r"^\s*[-*] \S")


def _visible(lines: list[str]) -> list[bool]:
    """For each line, whether it is outside fenced code, indented code and HTML comment blocks, as CommonMark reads them.

    A fence or a comment inside a block quote or a list item is one too, and a comment block that is not closed
    runs to the end of its container. ``markdown_blocks.read`` has the blocks; a line it does not list is visible.
    """
    blocks = read_blocks("\n".join(line.replace("\r", "") for line in lines))
    hidden = fenced_lines(blocks.fences).union(*blocks.indented, *blocks.comments)
    return [row not in hidden for row in range(len(lines))]


def _section(changelog: str, version: str) -> tuple[list[str], int, int, list[bool]] | None:
    lines = changelog.split("\n")
    visible = _visible(lines)
    start = re.compile(rf"^## \[{re.escape(version)}\]")
    begin = next((i for i, line in enumerate(lines) if visible[i] and start.match(line)), None)
    if begin is None:
        return None
    end = next((i for i in range(begin + 1, len(lines))
                if visible[i] and lines[i].startswith(("## ", "<a id="))), len(lines))
    return lines, begin, end, visible


def release_notes(changelog: str, version: str) -> str | None:
    """The body of the ``## [version]`` section, or None if there is none.

    The section ends at the next heading or at the ``<a id=...>`` anchor scriv
    writes above each version. A heading or anchor inside a fenced code block
    or an HTML comment does not end it.
    """
    section = _section(changelog, version)
    if section is None:
        return None
    lines, begin, end, _ = section
    body = "\n".join(lines[begin + 1:end])
    return re.sub(r"\A(?:[ \t]*\n)+", "", body).rstrip()   # keep the first line's indent


def _entries(lines: list[str], visible: list[bool]) -> bool:
    return any(_ENTRY.match(line) for line, shown in zip(lines, visible, strict=True) if shown)


def _has_entry(notes: str) -> bool:
    """Whether the notes hold a bullet outside HTML comments and fenced code blocks."""
    lines = notes.split("\n")
    return _entries(lines, _visible(lines))


def _section_has_entry(changelog: str, version: str) -> bool:
    """Whether the section holds a bullet outside HTML comments and fenced code blocks, as the whole file reads them."""
    section = _section(changelog, version)
    if section is None:
        return False
    lines, begin, end, visible = section
    return _entries(lines[begin + 1:end], visible[begin + 1:end])


def problems(tag: str, project: Path = PROJECT) -> tuple[list[str], str | None]:
    pyproject = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    found = []
    if tag != f"v{version}":
        found.append(f"tag {tag!r} does not match project.version {version!r} (want v{version})")
    changelog = (project / "CHANGELOG.md").read_text(encoding="utf-8")
    notes = release_notes(changelog, version)
    if not notes or not _section_has_entry(changelog, version):
        found.append(f"CHANGELOG.md has no entries under '## [{version}]': "
                     f"run `scriv collect --version {version}`")
    pending = sorted(p.name for p in (project / "changelog.d").glob("*.md") if p.name != "README.md")
    if pending:
        found.append(f"changelog.d/ has uncollected fragments: {', '.join(pending)}")
    recipe = project.parent / "conda-recipe" / "meta.yaml"
    if recipe.is_file():
        recipe_version = re.search(r"^    version: (\S+)$", recipe.read_text(encoding="utf-8"), re.MULTILINE)
        if not recipe_version or recipe_version.group(1) != version:
            found.append(f"conda-recipe/meta.yaml package.version is "
                         f"{recipe_version.group(1) if recipe_version else 'missing'}, not {version}")
    released = _last_release(version, project)
    if notes:
        found += _notes_problems(notes, version, released)
    if released:
        found += _stale_docs(released, project)
    return found, notes


def _notes_problems(notes: str, version: str, released: str | None) -> list[str]:
    """The notes fit a Release in some form, and the version is not below what they call for after ``released``."""
    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    import release_notes as forms   # here: release_notes imports this module

    found = []
    section = forms.parse(notes)
    body, form = forms.fitted(section, forms.categories(), forms.changelog_link("intel/dokimi", version))
    if form is None:
        found.append(f"the release notes do not fit {forms.BUDGET:,} characters in any form ({len(body):,}): "
                     "run scripts/release_notes.py body for the characters per category")
    if released:
        found += _bump_problems(version, released, {name: len(e) for name, e in section.categories.items()}, forms)
    return found


def _last_release(version: str, project: Path) -> str | None:
    """The newest release tag before ``version``, without its ``v``; None outside git or before the first."""
    import subprocess

    # --exclude: a Release published by hand has tagged HEAD with this version; compare with the one before.
    done = subprocess.run(["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "--exclude", f"v{version}",
                           "HEAD"], cwd=project, capture_output=True, text=True, check=False)
    released = done.stdout.strip().removeprefix("v")
    return None if done.returncode or not released or released == version else released


# Wording true only until the next release: main set against the last one, or a feature that waits for one.
_UNTIL_RELEASED = re.compile(r"\bmain\b|until a release|not yet released|next release", re.IGNORECASE)


def _stale_docs(released: str, project: Path) -> list[str]:
    """Lines of the user docs that tie a change to main against ``released``: this release makes them untrue."""
    named = re.compile(rf"(?<![\w.]){re.escape(released)}(?!\w|\.\d)")
    docs = [project.parent / "README.md", project / "README.md", *sorted((project / "docs").rglob("*.md"))]
    found = []
    for path in docs:
        if not path.is_file() or path.name == "releasing.md":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if (named.search(line) and _UNTIL_RELEASED.search(line)) or "source checkout of main" in line:
                found.append(f"{path.relative_to(project.parent)}:{number} sets main against v{released}, "
                             "which this release makes untrue: say which release has the change (docs/releasing.md)")
    return found


def _bump_problems(version: str, released: str, counts: dict[str, int], forms) -> list[str]:
    """A version below what the notes call for (a Changed entry in a patch release) is a problem; above it is a choice."""
    expected = forms.next_version(released, counts)
    if expected and tuple(map(int, version.split("."))) < tuple(map(int, expected.split("."))):
        return [f"v{version} is below what the notes call for after v{released}: {expected} "
                f"(docs/releasing.md, Version numbers)"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag", help="the release tag, e.g. v0.1.0")
    parser.add_argument("--notes", action="store_true", help="print the release notes")
    args = parser.parse_args(argv)
    found, notes = problems(args.tag, PROJECT)
    for problem in found:
        print(f"::error::{problem}", file=sys.stderr)
    if found:
        return 1
    if args.notes:
        print(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
