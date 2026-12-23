# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Load agent skills from ``SKILL.md`` packages.

A skill follows the Claude Code / Agent Skills convention: a ``SKILL.md`` file
with YAML frontmatter (at least ``name`` and ``description``) followed by a
Markdown body of instructions. Optional bundled files (scripts, references),
beside ``SKILL.md`` or nested in subdirectories,
live alongside it and are recorded but not executed by the loader — executing
bundled scripts is the job of the agentic task track, not this loader.
"""

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, NoReturn, Optional, Tuple

import yaml

from dokimi.digest_entries import listed_entries
from dokimi.frontmatter import describe_yaml_error, parse_frontmatter, parse_frontmatter_strict

SKILL_CONTEXT_MAX_CHARS = 12_000

# Directory names that hold a scaffold to copy, not a skill to use (see discover_skills).
TEMPLATE_DIR_NAMES = frozenset({"template", "templates"})
# Directory names that hold version control, installed dependencies or virtualenvs: a
# SKILL.md there is a vendored copy of someone else's skill, not one of the catalog's.
VENDORED_DIR_NAMES = frozenset({".git", ".hg", ".svn", "node_modules", "site-packages",
                                ".venv", "venv", ".tox", ".nox", "__pycache__"})


@dataclass
class Skill:
    """A loaded skill package.

    Attributes:
        name: Skill identifier from frontmatter (falls back to the directory name).
        description: One-line description (used as the trigger hint).
        body: Markdown instruction body with frontmatter stripped.
        path: Path to the ``SKILL.md`` file.
        resources: Sibling files bundled with the skill (scripts, references).
    """

    name: str
    description: str
    body: str
    path: Path
    resources: List[Path] = field(default_factory=list)

    def as_context(self, max_chars: int = SKILL_CONTEXT_MAX_CHARS) -> str:
        """Render the skill as an injectable context block, capped at *max_chars*.

        The 12,000-char default (≈3k tokens) is an inherited convention, not a tuned
        value: it arrived with this loader and no design note or commit justifies the figure.
        Treat it as a guardrail against a fixture that would dominate the prompt, and
        change it only deliberately — every channel must cap at the *same* number, or
        a ``profile:`` arm and a ``skill:`` arm stop being comparable.

        Three channels carry this cap, and only two of them are *injected*:
        ``SKILL.md`` bodies (here) and profile bodies (``AgentProfile.as_prompt``).
        ``tests/test_agent_profiles.py`` fails once either crosses 95%, so growth is
        caught before it truncates anything. The third is
        ``ViewSkillTool``, which serves bundled resource files at the same cap; there a
        committed resource is already over it, so the test allowlists what is known to be
        truncated rather than pretending the cap is unreached. Truncation is recorded in
        every channel — see ``SkillTreatment`` and ``ViewSkillTool.telemetry_metadata``.
        """
        body = self.body.strip()
        if len(body) > max_chars:
            body = body[:max_chars].rstrip() + "\n…"
        return f"# Skill: {self.name}\n{self.description}\n\n{body}"

    def resource_manifest(self, max_files: int = 200) -> str:
        """List the skill's bundled files, as paths relative to ``SKILL.md``.

        This is the skill's *inventory*, not its content: a judge shown only the
        answer cannot tell a real bundled path from an invented one, and scores a
        correctly-cited `patterns/simd.md` down as a fabrication. Measured on the
        81-question perf set: 17 of 81 skill-arm answers were marked
        "fabricated"/"non-existent" for citing files that all exist, costing the
        arm 22.5 aggregate points on those questions — enough to invert the
        arm comparison. Paths only; the bodies would not fit the judge's budget,
        and existence is what the judge cannot otherwise check.
        """
        root = self.path.parent
        rels = []
        for p in self.resources[:max_files]:
            try:
                rels.append(p.relative_to(root).as_posix())
            except ValueError:  # pragma: no cover - resources are collected under root
                rels.append(p.name)
        if not rels:
            return ""
        more = len(self.resources) - len(rels)
        lines = [f"Files bundled with skill '{self.name}' (these all exist):"]
        lines += [f"  {r}" for r in rels]
        if more > 0:
            lines.append(f"  … and {more} more")
        return "\n".join(lines)


def resolve_skill_file(path: Path) -> Path:
    """Resolve a skill reference (file or directory) to its ``SKILL.md`` file."""
    if path.is_dir():
        candidate = path / "SKILL.md"
        if not candidate.is_file():
            raise FileNotFoundError(f"No SKILL.md found in skill directory: {path}")
        return candidate
    if path.is_file():
        if path.name != "SKILL.md":
            raise ValueError(f"Expected a SKILL.md file, got: {path}")
        return path
    raise FileNotFoundError(f"Skill path does not exist: {path}")


def _skill_name(meta: Dict[str, Any], skill_file: Path) -> str:
    """The skill's name: frontmatter ``name``, else the directory's name."""
    return str(meta.get("name") or skill_file.parent.name).strip()


def _read_frontmatter(skill_file: Path) -> Tuple[Dict[str, Any], str]:
    """The frontmatter and body of a ``SKILL.md``; broken YAML raises, naming the line.

    The lenient parser reads broken YAML as no metadata, so the caller would report a missing
    ``description`` and never show the parse error.
    """
    try:
        return parse_frontmatter_strict(skill_file.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(
            f"Skill at '{skill_file}' has invalid YAML in its frontmatter: {describe_yaml_error(exc)}"
        ) from exc


def _frontmatter_block_problem(skill_file: Path) -> Optional[str]:
    """What is wrong with the frontmatter block of ``skill_file``, as the rest of a load error sentence.

    None when there is a closed block (the description is then missing from it). Only read on the
    error path, so the file is read a second time at most.
    """
    lines = skill_file.read_text(encoding="utf-8").lstrip("\ufeff").splitlines()
    if not lines or lines[0].rstrip() != "---":
        return (
            "no frontmatter: the file does not start with a '---' line, so it has no name or "
            "description. Add a YAML block between two '---' lines."
        )
    if not any(line.strip() == "---" for line in lines[1:]):
        return "an unclosed frontmatter block: there is no closing '---' line."
    return None


def _not_listed_as_resource(path: Path) -> bool:
    """``__pycache__``, and a dot-named or vendored directory that cannot be listed: not skill content, as
    ``novelty.bundle`` leaves it out, so it does not make the skill fail to load. Any other directory that
    cannot be listed raises from :func:`load_skill`."""
    if path.name == "__pycache__":
        return True
    if not (path.name.startswith(".") or path.name in VENDORED_DIR_NAMES) or not path.is_dir():
        return False
    try:
        with os.scandir(path):
            return False
    except OSError:
        return True


def load_skill(path) -> Skill:
    """Load a single skill from a ``SKILL.md`` file or its containing directory.

    Args:
        path: Path to a ``SKILL.md`` file or a directory containing one.

    Returns:
        A :class:`Skill`.

    Raises:
        FileNotFoundError: If no ``SKILL.md`` can be located.
        ValueError: If required frontmatter fields are missing, the frontmatter repeats a key, or
            ``description`` is not a string.
        OSError: If a directory of the skill cannot be listed (its resources would be a smaller set); a
            dot-named or vendored one (``.git``, ``venv``, ``node_modules``) is left out instead.
    """
    skill_file = resolve_skill_file(Path(path))
    meta, body = _read_frontmatter(skill_file)

    name = _skill_name(meta, skill_file)
    if not name:
        raise ValueError(f"Skill at '{skill_file}' has an empty 'name' after normalization.")
    raw_description = meta.get("description")
    if raw_description is not None and not isinstance(raw_description, str):
        raise ValueError(
            f"Skill '{name}' ({skill_file}) has a 'description' that is a "
            f"{type(raw_description).__name__}, not a string; the spec says a string of 1 to 1024 characters."
        )
    description = (raw_description or "").strip()
    if not description:
        problem = _frontmatter_block_problem(skill_file)
        if problem is not None:
            raise ValueError(f"Skill '{name}' ({skill_file}) has {problem}")
        raise ValueError(
            f"Skill '{name}' ({skill_file}) is missing a 'description' in its "
            "frontmatter; the description is the skill's trigger hint."
        )

    # Recurse: skills commonly keep their detail in subdirectories
    # (``references/``, ``patterns/``, ``scripts/``) and load them on demand, so a
    # flat scan would report no resources and silently disable the file picker.
    root = skill_file.parent
    resources = sorted(
        p for p in listed_entries(root, drop=lambda p: p == root / ".git" or _not_listed_as_resource(p))
        if p.is_file() and p != skill_file
    )
    return Skill(
        name=name,
        description=description,
        body=body,
        path=skill_file,
        resources=resources,
    )


def _raise(exc: OSError) -> NoReturn:
    raise exc


def walk_skill_files(root: Path, onerror: Optional[Callable[[OSError], object]] = None) -> List[Path]:
    """Every entry named ``SKILL.md`` below *root*, sorted, without walking :data:`VENDORED_DIR_NAMES`.

    A dangling symlink or a directory is kept: ``catalog check`` reports it as an error row.
    A directory that cannot be listed raises its ``OSError`` (``filename`` names the directory), since a skill under it
    would be missing from the result; with *onerror* the walk calls that instead and goes on without the directory.
    """
    found: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror or _raise):
        dirnames[:] = [d for d in dirnames if d not in VENDORED_DIR_NAMES]
        if "SKILL.md" in filenames or "SKILL.md" in dirnames:
            found.append(Path(dirpath) / "SKILL.md")
    return sorted(found)


def _load_names(skill_file: Path, directory: Path) -> bool:
    """Whether :func:`load_skill` of *skill_file* fails because it cannot list *directory*."""
    try:
        load_skill(skill_file)
    except OSError as exc:
        return exc.filename is not None and Path(str(exc.filename)) == directory
    except (ValueError, RecursionError):
        return False
    return False


def unlisted_dirs(failed: List[OSError], skill_files: List[Path], root: Path) -> Dict[Path, OSError]:
    """The directories of *failed* (the ``OSError`` s :func:`walk_skill_files` handed to its *onerror*) that stand for
    skills that may be missing, by path.

    One under a ``template`` directory is a scaffold's, and one inside a directory of a skill in *skill_files* is
    that skill's own only when that skill's load error names it. A hidden one the loader leaves out, or one under a
    skill that fails on its frontmatter first, is not named by any row, so it stays.
    """
    dirs = {Path(str(exc.filename)): exc for exc in failed}
    return {
        d: exc for d, exc in dirs.items()
        if not _in_template(d, root)
        and not any(d.is_relative_to(skill_file.parent) and _load_names(skill_file, d) for skill_file in skill_files)
    }


def _in_template(directory: Path, root: Path) -> bool:
    return bool(TEMPLATE_DIR_NAMES.intersection(directory.relative_to(root).parts))


def _walk_but_templates(root: Path) -> List[Path]:
    """:func:`walk_skill_files`, but a directory under a ``template`` directory that cannot be listed is left out:
    it is a scaffold's, and no skill of :func:`skill_files` could be in it."""
    failed: List[OSError] = []
    walked = walk_skill_files(root, onerror=failed.append)
    for exc in failed:
        if not _in_template(Path(str(exc.filename)), root):
            raise exc
    return walked


def discover_skills(root, *, notes: Optional[List[str]] = None, include_mirrors: bool = False) -> List[Skill]:
    """Load every skill under *root* (each subdirectory with a ``SKILL.md``).

    Three kinds of ``SKILL.md`` are not skills of *root* and are left out:

    - one under a version-control, dependency or virtualenv directory
      (:data:`VENDORED_DIR_NAMES`: ``.git``, ``node_modules``, ``site-packages``,
      ``.venv`` ...) below *root*, a vendored copy of a package's skill that would
      otherwise load as a skill of its own. Those directories are not walked;
    - one under a ``template`` or ``templates`` directory at any depth below *root*, a
      scaffold to copy (anthropics/skills keeps a blank one at ``template/SKILL.md``).
      A real skill kept under such a directory is left out too;
    - a mirror, a ``SKILL.md`` byte-identical to another one under *root* that loads
      under the same skill name (a plugin's copy of the ``skills/`` tree). Without a
      frontmatter ``name`` the name is the directory's, so identical text in two
      differently named directories is two skills. The copy with the fewest path parts
      stands for the group; ties go to the path that sorts first.

    Args:
        root: Directory to scan.
        notes: When given, one line per skipped template or mirror is appended to it.
            Vendored directories are skipped without a note.
        include_mirrors: Keep byte-identical mirrors so the caller can classify the copies.

    Returns:
        The skills, in path order.

    Raises:
        OSError: a directory under *root* cannot be listed; a skill under it would be missing. One under a
            ``template`` directory is not an error: no skill of the result could be in it.
    """
    return [load_skill(f) for f in skill_files(root, notes=notes, include_mirrors=include_mirrors)]


def skill_files(root, *, notes: Optional[List[str]] = None, include_mirrors: bool = False) -> List[Path]:
    """The ``SKILL.md`` files :func:`discover_skills` loads, in path order, unloaded."""
    root = Path(root)
    found: List[Path] = []
    for skill_file in _walk_but_templates(root):
        if not skill_file.is_file():
            continue
        if TEMPLATE_DIR_NAMES.intersection(skill_file.relative_to(root).parts[:-1]):
            if notes is not None:
                notes.append(f"left out {skill_file}: a template, not a skill")
            continue
        found.append(skill_file)
    if include_mirrors:
        return found

    key_of: Dict[Path, Tuple[str, str]] = {}
    copies_of: Dict[Tuple[str, str], List[Path]] = {}
    for skill_file in found:
        data = skill_file.read_bytes()
        meta, _ = parse_frontmatter(data.decode("utf-8", errors="replace"))  # the name only groups mirrors
        key = (_skill_name(meta, skill_file), hashlib.sha256(data).hexdigest())
        key_of[skill_file] = key
        copies_of.setdefault(key, []).append(skill_file)
    keeper = {
        group: min(copies, key=lambda p: (len(p.parts), p.as_posix()))
        for group, copies in copies_of.items()
    }

    kept_files: List[Path] = []
    for skill_file in found:
        kept = keeper[key_of[skill_file]]
        if kept != skill_file:
            if notes is not None:
                notes.append(f"left out {skill_file}: identical to {kept}")
            continue
        kept_files.append(skill_file)
    return kept_files
