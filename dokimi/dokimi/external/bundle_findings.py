# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The link and path checks on the body of a ``SKILL.md`` (``catalog check``): missing targets, or targets outside it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Optional

from dokimi.skills import Skill

from .bundle_paths import mask_non_input_paths, path_missing, sibling_input_paths
from .finding_lines import body_view, link_line, path_needles, text_line, view_line
from .findings import Finding
from .link_files import _file_ref
from .paths import _exists, _in_checkout, _inside, _resolved
from .skill_markdown import labelled_paragraphs, link_pieces


def _link_finding(raw: str, skill_dir: Path, source_root: Path, real_dir: Path) -> Optional[Finding]:
    """The finding for one link destination (inline or reference), or None when it is fine."""
    text = _file_ref(raw, link=True)
    if text is None:
        return None
    named = skill_dir / text
    if not _inside(named, skill_dir):
        return _escapes_link(raw)
    target = _resolved(named)
    if target is not None and not target.is_relative_to(real_dir):
        return _escapes_link(raw)
    if target is not None and _exists(target):
        return None
    from_root = ""
    rooted = _in_checkout(source_root / text, source_root)
    if rooted is not None and _exists(rooted):
        from_root = " (it exists from the catalog root: the base is wrong)"
    return Finding("warn", "link-missing",
                   f"link {raw!r} names no file relative to the skill directory{from_root}; "
                   "fix the link or add the file")


def _span_finding(raw: str, skill_dir: Path, source_root: Path, real_dir: Path) -> Optional[Finding]:
    """The finding for a code span that names an existing file outside the skill (``../``), or None."""
    text = _file_ref(raw)
    if text is None or not raw.startswith("../") or all(part == ".." for part in Path(raw).parts):
        return None
    target = _in_checkout(skill_dir / text, source_root)
    if target is None or not _exists(target) or target.is_relative_to(real_dir):
        return None  # outside the checkout, as written or resolved: not read
    return Finding(
        "warn",
        "path-escapes-skill",
        f"{raw!r} points outside the skill directory; it breaks when the skill "
        "is installed alone",
    )


def bundle_findings(skill: Skill, source_root: Path) -> list[Finding]:
    """Link and path checks on the body of ``skill``: missing targets, or targets outside it.

    A target is classed by its written name, then by where it resolves, before any file is read:
    one outside the skill directory is ``link-escapes-skill`` whether or not it exists, and one
    outside the catalog checkout (through a symlink too) is never stat-ed. The body is read once, from the file, so
    a finding and its line come from the same view (:func:`body_view`).
    """
    skill_dir = skill.path.parent
    real_dir = skill_dir.resolve()
    text = skill.path.read_text(encoding="utf-8")
    targets, spans = link_pieces([line for _, line in body_view(text)])
    found = [_link_finding(raw, skill_dir, source_root, real_dir) for raw in targets]
    found += [_span_finding(raw, skill_dir, source_root, real_dir) for raw in spans]
    linked = frozenset(text.removeprefix("./") for text in (_file_ref(raw, link=True) for raw in targets) if text)
    # The line is the first line of SKILL.md that holds the written link or span (its quoted form for a path).
    lines = [link_line(text, raw) for raw in targets] + [text_line(text, f"`{raw}`", raw) for raw in spans]
    located = [replace(f, line=line) for f, line in zip(found, lines, strict=True) if f is not None]
    view = body_view(mask_non_input_paths(text))
    sibling_missing = sibling_input_paths(view, skill_dir, source_root)
    located.extend(Finding("warn", "path-missing", message, line=number) for number, message in sibling_missing)
    spans = link_pieces([line for _, line in view])[1]
    # A line is searched only for the spans it has that are checked, so a link's label that names the same path
    # (``[`templates/a.md`](../templates/a.md)``) does not stand for the instruction that needs the file.
    missing = path_missing(spans, skill_dir, source_root, real_dir, linked)
    checked = _without_labels(view) if missing else []
    return located + [
        Finding("warn", "path-missing", message,
                line=view_line(checked, *path_needles(message)) or view_line(view, *path_needles(message)))
        for message in missing
    ]



def _without_labels(view: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """``view`` with each link label that describes its destination blanked, read as the whole body is (a reference
    definition elsewhere, a label wrapped over lines), so a line is found for a span that is checked."""
    out = list(view)
    for first, paragraph, labels in labelled_paragraphs([line for _, line in view]):
        if not labels:
            continue
        chars = list(paragraph)
        for a, b in labels:
            chars[a:b] = ["\n" if c == "\n" else " " for c in chars[a:b]]  # a wrapped label keeps its lines
        for offset, line in enumerate("".join(chars).split("\n")):
            out[first + offset] = (out[first + offset][0], line)
    return out


def _escapes_link(raw: str) -> Finding:
    return Finding(
        "warn",
        "link-escapes-skill",
        f"link {raw!r} points outside the skill directory; it breaks when the skill is installed alone",
    )
