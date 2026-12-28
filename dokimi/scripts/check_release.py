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
from bisect import bisect_right
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:  # run as a script from CI, not installed
    sys.path.insert(0, str(PROJECT))

from markdown_it import MarkdownIt  # noqa: E402 - after the sys.path line, like the import below
from markdown_it.common import html_re  # noqa: E402 - as above
from markdown_it.token import Token  # noqa: E402 - as above

from dokimi.markdown_blocks import Blocks, fenced_lines, read as read_blocks  # noqa: E402 - use the source checkout

_PARAGRAPHS = MarkdownIt("commonmark").disable(["inline", "text_join"])   # the block rules give the paragraphs' lines

# A release section has entries, not just a category heading.
_ENTRY = re.compile(r"^\s*[-*] \S")


# A closed HTML comment. A ``<!--`` inside a tag or a raw-text element opens none.
_COMMENT = r"<!--(?:-?>|.*?-->)"
_NAME = r"(?P<element>(?ai:script|style|textarea|title))"

# Markdown text takes CommonMark's raw HTML, from markdown-it: what is no tag there is text, so its ``<!--`` is one.
_MD_ELEMENT = rf"<{_NAME}{html_re.attribute}*\s*/?>.*?</(?ai:(?P=element))\s*>"
_MD_HELD = "|".join((html_re.open_tag, html_re.processing, html_re.declaration, html_re.cdata))
# There an escape or a code span comes first too; a code span does not cross a blank line.
_INLINE = re.compile(
    rf"\\.|(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)|{_COMMENT}|{_MD_ELEMENT}|{_MD_HELD}", re.DOTALL)

# Raw HTML is read by the browser: _REST is a tag after its name, _BOGUS what it takes for a comment up to a ``>``.
# A ``<`` outside quotes ends the reading, which also keeps a run of unclosed tags linear.
_REST = r"(?>=[\t\n\f\r ]*+(?>\"[^\"]*+\"|'[^']*+')|[^<>])*+>"   # only a quoted value holds a ``<`` or ``>``
_TAG = rf"</?[A-Za-z]{_REST}"
_BOGUS = r"<(?:\?|!(?!--)|/(?![A-Za-z>]))[^>]*+>"
# An element left open runs to the end, and the ``<!--`` that is left opens a comment.
_ELEMENT = rf"<{_NAME}(?=[\t\n\f\r />]){_REST}.*?(?:</(?ai:(?P=element))(?=[\t\n\f\r />]){_REST}|\Z)"
_HTML = re.compile(rf"{_COMMENT}|{_ELEMENT}|{_TAG}|{_BOGUS}|(?P<opener><!--)", re.DOTALL)
# The block quote and list markers a block's first line starts with.
_MARKERS = re.compile(r"\A(?:[ \t]*(?:>|(?:[-+*]|\d{1,9}[.)])[ \t]))*")


def _unquoted(rows: list[str]) -> str:
    """``rows`` joined, their block quote markers blanked at the same offsets: a ``>`` of one ends no tag."""
    depth = "".join(_MARKERS.findall(rows[0])).count(">")
    quote = re.compile(rf"(?:[ \t]*>){{0,{depth}}}")
    return "\n".join(quote.sub(lambda found: " " * len(found[0]), row, count=1) for row in rows)


def _opener(text: str) -> int | None:
    """Where raw HTML ``text`` opens a comment it does not close, or None."""
    return next((found.start() for found in _HTML.finditer(text) if found.lastgroup == "opener"), None)


def _strip(rows: list[str], pattern: re.Pattern[str], code_spans: bool) -> tuple[list[str], set[int]]:
    """``rows`` without their closed comments, and the rows that start inside one; ``code_spans`` keeps their text."""
    text = "\n".join(rows)
    starts = [0]
    for row in rows[:-1]:
        starts.append(starts[-1] + len(row) + 1)
    inside: set[int] = set()
    kept: list[str] = []
    done = 0
    for found in pattern.finditer(_unquoted(rows)):
        covered = text[found.start():found.end()]
        if covered.startswith("`") and not code_spans:
            covered = re.sub(r"[^\n]", "x", covered)   # a code span's text is no entry
        elif covered.startswith("<!--") and found.lastgroup != "opener":
            inside.update(range(bisect_right(starts, found.start()), bisect_right(starts, found.end() - 1)))
            covered = "\n" * covered.count("\n")
        kept += text[done:found.start()], covered
        done = found.end()
    return "".join([*kept, text[done:]]).split("\n"), inside


def _raw_html(blocks: Blocks) -> set[int]:
    """The rows of the HTML blocks that are no comment: raw HTML, where a heading or a bullet is text."""
    return set().union(*blocks.html) - set().union(*blocks.comments)


def _left_open(tokens: list[Token], lines: list[str], code: set[int]) -> dict[int, int]:
    """The rows past a top-level HTML block that leaves a comment open, up to the next ``-->`` as in the page, each
    with the number of its characters that are inside that comment."""
    # ``<!-- a --> <!-- b``, or ``<details>`` then ``<!-- b``.
    inside: dict[int, int] = {}
    for tok in tokens:
        if tok.type == "html_block" and tok.level == 0 and tok.map and _opener(tok.content) is not None:
            for row in range(tok.map[1], len(lines)):
                closes = row not in code and "-->" in lines[row]
                inside[row] = lines[row].index("-->") + 3 if closes else len(lines[row])
                if closes:
                    break
    return inside


def _read(lines: list[str], comments_only: bool = False) -> tuple[list[bool], list[str]]:
    """For each line, whether it starts outside fenced code, indented code and an HTML comment, and its text.

    A fence or a comment inside a block quote or a list item is one too. ``markdown_blocks.read`` has the blocks.
    The text of a line has each closed comment removed, also a multi-line one that is inline in a paragraph, and
    the rest of a comment block that is not closed (it runs to the end of its container); a code span, an escape, a
    tag or a raw-text element hides a ``<!--`` from this. A code span's characters are ``x``. A line in code or in a
    raw HTML block has no text.
    With ``comments_only`` the texts lose their comments alone, those of headings and raw HTML blocks too.
    """
    source = "\n".join(line.replace("\r", "") for line in lines)
    blocks = read_blocks(source)
    code = fenced_lines(blocks.fences).union(*blocks.indented)
    shown = ["" if row in code and not comments_only else line.replace("\r", "") for row, line in enumerate(lines)]
    # A comment opened in a paragraph closes only inside it (a heading or a bullet ends the paragraph), and a comment
    # block's line may hold text after its comment.
    tokens = _PARAGRAPHS.parse(source)
    kinds = ("paragraph_open", "heading_open") if comments_only else ("paragraph_open",)
    spans = [range(*tok.map) for tok in tokens if tok.type in kinds and tok.map]
    held = blocks.html if comments_only else blocks.comments
    past = _left_open(tokens, source.split("\n"), code)
    inside = set(past)   # the rows that start inside a comment
    if comments_only:   # blank what that comment holds before the spans are read; block markers stay for _unquoted
        for row, held_to in past.items():
            markers = _MARKERS.findall(shown[row][:held_to])[0]
            shown[row] = markers + " " * (held_to - len(markers)) + shown[row][held_to:]
    raw_html = _HTML if comments_only else _INLINE   # a backtick in an HTML block opens no code span
    for span, pattern in (*((span, _INLINE) for span in spans), *((span, raw_html) for span in held)):
        stripped, rows = _strip(shown[span.start:span.stop], pattern, comments_only)
        shown[span.start:span.stop] = stripped
        inside.update(span.start + row for row in rows)
    for span in held:
        text = _unquoted(shown[span.start:span.stop])
        at = _opener(text)
        if at is not None:
            cut = span.start + text.count("\n", 0, at)
            shown[cut] = shown[cut][:at - text.rfind("\n", 0, at) - 1]
            inside.update(span[span.index(cut) + 1:])
            shown[cut + 1:span.stop] = [""] * (span.stop - cut - 1)
    if comments_only:
        for row, held_to in past.items():
            shown[row] = shown[row][held_to:]
    else:   # a line of an HTML block that is no comment is raw HTML, so a bullet in it is no entry
        for row in _raw_html(blocks):
            shown[row] = ""
    visible = [row not in code and row not in inside for row in range(len(lines))]
    if comments_only:
        return visible, shown
    return visible, [line if shown_ else "" for line, shown_ in zip(shown, visible, strict=True)]


def uncommented(text: str) -> str:
    """``text`` without its HTML comments as CommonMark reads them; code, code spans and raw HTML stay."""
    return "\n".join(_read(text.split("\n"), comments_only=True)[1])


def _visible(lines: list[str]) -> list[bool]:
    """For each line, whether it starts outside fenced code, indented code and HTML comments, as CommonMark reads them."""
    return _read(lines)[0]


def _markup(lines: list[str]) -> list[bool]:
    """For each line, whether a heading or a bullet may start on it: visible, and not in a raw HTML block."""
    raw = _raw_html(read_blocks("\n".join(line.replace("\r", "") for line in lines)))
    return [shown and row not in raw for row, shown in enumerate(_visible(lines))]


def _section(changelog: str, version: str) -> tuple[list[str], int, int, list[str]] | None:
    lines = changelog.split("\n")
    visible, texts = _read(lines)
    start = re.compile(rf"^## \[{re.escape(version)}\]")
    begin = next((i for i, line in enumerate(lines) if visible[i] and start.match(line)), None)
    if begin is None:
        return None
    end = next((i for i in range(begin + 1, len(lines))
                if visible[i] and lines[i].startswith(("## ", "<a id="))), len(lines))
    return lines, begin, end, texts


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


def _entries(texts: list[str]) -> bool:
    return any(_ENTRY.match(text) for text in texts)


def _has_entry(notes: str) -> bool:
    """Whether the notes hold a bullet outside HTML comments and fenced code blocks."""
    return _entries(_read(notes.split("\n"))[1])


def _section_has_entry(changelog: str, version: str) -> bool:
    """Whether the section holds a bullet outside HTML comments and fenced code blocks, as the whole file reads them."""
    section = _section(changelog, version)
    if section is None:
        return False
    _, begin, end, texts = section
    return _entries(texts[begin + 1:end])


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
