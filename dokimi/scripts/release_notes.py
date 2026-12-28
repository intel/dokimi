#!/usr/bin/env python
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The next version and the GitHub Release body, from changelog notes. Standard library only.

    python scripts/release_notes.py next-version              # from the fragments in changelog.d/
    python scripts/release_notes.py body X.Y.Z --repo intel/dokimi > notes.md

The version follows docs/releasing.md: before 1.0 a ``Breaking``, ``Removed``, ``Changed``,
``Deprecated`` or ``Added`` entry is a minor bump and anything else a patch; from 1.0 ``Breaking``
and ``Removed`` are major. The body is the CHANGELOG.md section in the first of four forms that fits
``BUDGET`` characters (GitHub refuses a Release body over 125,000): everything; the must-read
categories in full and the rest as their bold lead-ins; the same with ``Fixed`` as a count and a
link; the same with ``Added`` and ``Documentation`` as counts too. Every shortened category links
to the full section, so nothing is lost. When even the last form is too long, ``body`` prints the
characters per category to stderr and exits 1.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_release import _markup, release_notes, uncommented  # noqa: E402  - after the sys.path line that finds this sibling script

PROJECT = Path(__file__).resolve().parents[1]
GITHUB_LIMIT = 125_000
BUDGET = 100_000
# Always in full: what a user must read before upgrading.
MUST_READ = ("Breaking", "Removed", "Changed", "Deprecated", "Security")
MINOR_BEFORE_1 = ("Breaking", "Removed", "Changed", "Deprecated", "Added")
MAJOR_FROM_1 = ("Breaking", "Removed")
MINOR_FROM_1 = ("Changed", "Deprecated", "Added")
_BULLET = re.compile(r"^( {0,3})[-*] (?=\S)")
_LEAD = re.compile(r"^[-*] \*\*(.+?)\*\*")
_HEADING = re.compile(r"^### (\S.*?)\s*$")
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
LEAD_FALLBACK = 160


@dataclass
class Section:
    """A CHANGELOG section: the text before the first category, then entries per category in order, and the text
    a category opens with before its first entry."""
    preamble: str = ""
    categories: dict[str, list[str]] = field(default_factory=dict)
    leads: dict[str, str] = field(default_factory=dict)


def categories() -> list[str]:
    """The categories of ``[tool.scriv]``, in their configured order."""
    with (PROJECT / "pyproject.toml").open("rb") as handle:
        return list(tomllib.load(handle)["tool"]["scriv"]["categories"])


def parse(markdown: str) -> Section:
    """Split markdown into ``### Category`` groups of top-level bullets; a bullet runs to the next one.

    A top-level bullet may be indented up to three spaces (as ``check_release`` accepts it); one indented further
    than the entry it follows is nested in it. Text between a heading and its first bullet is the category's lead.
    Headings and bullets inside fenced code or HTML comments, in a block quote or a list item too, do not count
    (``check_release._visible``), nor do those in a raw HTML block (``check_release._markup``).
    """
    lines = markdown.split("\n")
    shown = _markup(lines)
    groups: dict[str, list[list[str]]] = {}
    leads: dict[str, list[str]] = {}
    preamble: list[str] = []
    current: str | None = None
    entry: list[str] | None = None
    indent = 0
    for visible, line in zip(shown, lines, strict=True):
        heading = _HEADING.match(line) if visible else None
        bullet = _BULLET.match(line) if visible else None
        if heading:
            current, entry = heading.group(1), None
            groups.setdefault(current, [])
        elif current is None:
            preamble.append(line)
        elif bullet and (entry is None or len(bullet.group(1)) <= indent):
            indent = len(bullet.group(1))
            entry = [line[indent:]]
            groups[current].append(entry)
        elif entry is not None:
            entry.append(line[indent:] if line[:indent].isspace() else line)
        else:
            leads.setdefault(current, []).append(line)
    lead_text = {name: "\n".join(text).strip() for name, text in leads.items() if "\n".join(text).strip()}
    return Section("\n".join(preamble).strip(),
                   {name: ["\n".join(e).rstrip() for e in entries] for name, entries in groups.items()
                    if entries or name in lead_text},
                   lead_text)


def fragment_entries(text: str) -> dict[str, list[str]]:
    """The entries per category of a fragment, without comments; a bullet that holds only a comment is none.

    ``text`` is parsed as written: with a comment gone first, what follows it on its line reads as a fence or a bullet.
    """
    found: dict[str, list[str]] = {}
    for heading, entries in parse(text).categories.items():
        shown = (uncommented(entry).strip() for entry in entries)
        found.setdefault(uncommented(heading).strip(), []).extend(e for e in shown if e not in ("", "-", "*"))
    return found


def fragment_categories(directory: Path) -> dict[str, int]:
    """Entries per category over the fragments in ``directory`` (``README.md`` and templates excluded)."""
    counts: dict[str, int] = {}
    for path in sorted(directory.glob("*.md")):
        if path.name == "README.md":
            continue
        for name, entries in fragment_entries(path.read_text(encoding="utf-8")).items():
            counts[name] = counts.get(name, 0) + len(entries)
    return counts


def next_version(current: str, counts: dict[str, int]) -> str | None:
    """The version after ``current`` for notes with these per-category counts; None when there is none."""
    match = _VERSION.match(current)
    if not match:
        raise ValueError(f"not an X.Y.Z version: {current!r}")
    major, minor, patch = (int(part) for part in match.groups())
    present = {name for name, count in counts.items() if count}
    if not present:
        return None
    if major == 0:
        return f"0.{minor + 1}.0" if present & set(MINOR_BEFORE_1) else f"0.{minor}.{patch + 1}"
    if present & set(MAJOR_FROM_1):
        return f"{major + 1}.0.0"
    return f"{major}.{minor + 1}.0" if present & set(MINOR_FROM_1) else f"{major}.{minor}.{patch + 1}"


def bump_reason(counts: dict[str, int]) -> str:
    """Which categories decided the bump, for the release PR."""
    decisive = [name for name in (*MINOR_BEFORE_1,) if counts.get(name)]
    return ", ".join(f"{counts[n]} {n}" for n in decisive) or "fixes, security and documentation only"


def has_lead(entry: str) -> bool:
    """Whether the entry opens with a bold lead-in, as changelog.d/README.md asks."""
    return bool(_LEAD.match(" ".join(line.strip() for line in entry.split("\n"))))


def lead(entry: str) -> str:
    """The bold lead-in of an entry, else its first sentence cut at ``LEAD_FALLBACK`` characters."""
    joined = " ".join(line.strip() for line in entry.split("\n"))
    bold = _LEAD.match(joined)
    if bold:
        return bold.group(1).strip()
    text = joined[2:].strip()
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return sentence if len(sentence) <= LEAD_FALLBACK else sentence[:LEAD_FALLBACK - 1].rstrip() + "…"


def _more(count: int, noun: str, link: str) -> str:
    return f"_{count} {noun} in full: [CHANGELOG.md]({link})._"


def render(section: Section, order: list[str], form: int, link: str, header: str = "") -> str:
    """The body in ``form`` 1 to 4 (see the module docstring), ``header`` first."""
    parts = [text for text in (header, section.preamble) if text]
    counted = {3: ("Fixed",), 4: ("Fixed", "Added", "Documentation")}.get(form, ())
    names = [n for n in order if n in section.categories] + [n for n in section.categories if n not in order]
    for name in names:
        entries = section.categories[name]
        parts.append(f"### {name}")
        if name in section.leads:   # what the category opens with is shown in every form
            parts.append(section.leads[name])
        if not entries:
            continue
        if form == 1 or name in MUST_READ:
            parts.append("\n\n".join(entries))
        elif name in counted:
            parts.append(_more(len(entries), "entries" if len(entries) != 1 else "entry", link))
        else:
            parts.append("\n".join(f"- {lead(e)}" for e in entries))
            parts.append(_more(len(entries), "entries" if len(entries) != 1 else "entry", link))
    return "\n\n".join(parts).strip() + "\n"


def fitted(section: Section, order: list[str], link: str, budget: int = BUDGET,
           header: str = "") -> tuple[str, int | None]:
    """The first form that fits ``budget`` and its number, or the last form and None when none does."""
    body = ""
    for form in (1, 2, 3, 4):
        body = render(section, order, form, link, header)
        if len(body) <= budget:
            return body, form
    return body, None


def sizes(section: Section) -> dict[str, int]:
    """Characters per category in full, for the message when no form fits."""
    return {name: sum(len(e) + 2 for e in entries) + len(section.leads.get(name, ""))
            for name, entries in section.categories.items()}


def compare_line(repo: str, previous: str, version: str) -> str:
    return (f"Full list of changes: [v{previous}...v{version}]"
            f"(https://github.com/{repo}/compare/v{previous}...v{version}).")


def changelog_link(repo: str, version: str) -> str:
    return f"https://github.com/{repo}/blob/v{version}/dokimi/CHANGELOG.md#changelog-{version}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("next-version", help="print the version the fragments in changelog.d/ call for")
    body = sub.add_parser("body", help="print the GitHub Release body for VERSION's CHANGELOG.md section")
    body.add_argument("version")
    body.add_argument("--repo", default="intel/dokimi")
    body.add_argument("--budget", type=int, default=BUDGET)
    args = parser.parse_args(argv)
    if args.command == "next-version":
        with (PROJECT / "pyproject.toml").open("rb") as handle:
            current = tomllib.load(handle)["project"]["version"]
        found = next_version(current, fragment_categories(PROJECT / "changelog.d"))
        if found is None:
            print("no changelog fragment with an entry: nothing to release", file=sys.stderr)
            return 3
        print(found)
        return 0
    notes = release_notes((PROJECT / "CHANGELOG.md").read_text(encoding="utf-8"), args.version)
    if not notes:
        print(f"::error::CHANGELOG.md has no '## [{args.version}]' section", file=sys.stderr)
        return 1
    section = parse(notes)
    text, form = fitted(section, categories(), changelog_link(args.repo, args.version), args.budget)
    if form is None:
        table = ", ".join(f"{name} {size:,}" for name, size in sizes(section).items())
        print(f"::error::the release notes do not fit {args.budget:,} characters even with Fixed, Added and "
              f"Documentation as counts ({len(text):,}). Shorten the longest entries of the must-read categories "
              f"in CHANGELOG.md. Characters per category: {table}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    print(f"release notes: form {form}, {len(text):,} characters", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
