# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Skills of the ``repo run`` arms: what step 5 of workspace preparation installs (contract §3).

The arm grammar is :class:`dokimi.repos.workspace.Arm`; a guidance part may be joined with skill parts:

- ``skill:<path>``: one Claude Code skill directory (it holds ``SKILL.md``),
  installed at ``.claude/skills/<dir name>/``;
- ``skill-catalog:<dir>``: every subdirectory of ``<dir>`` with a ``SKILL.md``,
  each installed the same way; the agent has to pick the one the task needs.

A relative skill path is relative to the manifest's ``eval_dir`` (the exported
``{eval_dir}`` on the host) and must stay inside it; an absolute path is a host
path. The directory name of a skill is its name, and the name in its ``SKILL.md``
frontmatter has to be the same.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from dokimi.skills.formats import SPEC_NAME_MAX
from dokimi.digest_entries import listed_entries
from dokimi.repos.event_format import followed_path
from dokimi.repos.shell_glob import shell_glob_listed

from dokimi import process

SKILL_KINDS = ("skill", "skill-catalog")
SKILLS_DIR = ".claude/skills"
GUIDANCE_SUFFIX = "-guidance"


def slug(text: str) -> str:
    """``text`` as a file-system-safe name: the result directory of a cell, the cell name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "x"


def guidance_skill_name(repo_id: str) -> str:
    """The name of the skill ``guidance:as-skill`` writes for a repository: the Agent Skills name rule (lowercase
    letters, digits and single hyphens, at most ``SPEC_NAME_MAX``), so ``numpy.dev`` gives ``numpy-dev-guidance``."""
    words = re.sub(r"[^a-z0-9]+", "-", repo_id.lower()).strip("-")[:SPEC_NAME_MAX - len(GUIDANCE_SUFFIX)]
    return f"{words.rstrip('-') or 'repo'}{GUIDANCE_SUFFIX}"


class ArmError(ValueError):
    """An arm that does not parse, or whose skills cannot be found."""


@dataclass(frozen=True)
class Skill:
    """One skill to install: its directory name (the name Claude Code knows it by) and host directory."""

    name: str
    dir: Path

    @property
    def target(self) -> str:
        return f"{SKILLS_DIR}/{self.name}"


def resolve_skills(arm: Any, content_dir: Path) -> list[Skill]:
    """The skills ``arm`` (a :class:`.workspace.Arm`) installs, found on the host; two with one name are refused."""
    found: list[Skill] = []
    for kind, path in arm.skills:
        root = _skill_path(path, content_dir)
        if PurePosixPath(path).name != root.name:  # the arm is named from the written leaf, the install from root
            raise ArmError(f"arm {arm.spec!r}: {path} resolves to a directory named {root.name!r}, not "
                           f"{PurePosixPath(path).name!r}; point at the directory itself, as its name names the arm")
        if kind == "skill":
            if not (root / "SKILL.md").is_file():
                raise ArmError(f"arm {arm.spec!r}: no SKILL.md in {path}")
            found.append(_named(arm, root, path))
        else:
            found += _catalog_skills(arm, root, path)
    _check_installable(arm, found)
    return found


def _catalog_skills(arm: Any, root: Path, path: str) -> list[Skill]:
    """The skills in the subdirectories of the catalog ``root`` (written as ``path``)."""
    if not root.is_dir():
        raise ArmError(f"arm {arm.spec!r}: skill-catalog {path} is not a directory")
    subs = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or not (d / "SKILL.md").is_file():
            continue
        if not d.resolve().is_relative_to(root.resolve()):
            raise ArmError(f"arm {arm.spec!r}: {d.name} in {path} links outside it")
        subs.append(_named(arm, d, path))
    if not subs:
        raise ArmError(f"arm {arm.spec!r}: no subdirectory of {path} holds a SKILL.md")
    return subs


def _check_installable(arm: Any, found: list[Skill]) -> None:
    """Refuse a skill the copy cannot take, and two skills of one name."""
    for skill in found:
        bad = _uncopyable(skill.dir)
        if bad:
            path, why = bad
            raise ArmError(f"arm {arm.spec!r}: {path.relative_to(skill.dir)} in skill {skill.name} {why}")
    names = [s.name for s in found]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ArmError(f"arm {arm.spec!r}: more than one skill named {', '.join(dupes)}")


def _named(arm: Any, directory: Path, written: str) -> Skill:
    """The skill in ``directory``; its ``SKILL.md`` ``name`` (when it has one) has to be the directory's name,
    as it is the name the agent's ``Skill`` call carries and the one the install path and usage match on."""
    declared = _frontmatter_name(directory / "SKILL.md")
    if declared is not None and declared != directory.name:
        raise ArmError(f"arm {arm.spec!r}: the SKILL.md in {written} is named {declared!r}, but its directory "
                       f"is {directory.name!r}; rename one, as the agent calls the skill by its name")
    return Skill(directory.name, directory)


def _frontmatter_name(skill_md: Path) -> str | None:
    """Top-level ``name`` in the YAML frontmatter of ``skill_md``, ``None`` without one (or unreadable YAML)."""
    lines = skill_md.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    block: list[str] = []
    for line in lines[1:]:
        if line.rstrip() == "---":
            break
        block.append(line)
    try:
        meta = yaml.safe_load("\n".join(block))
        name = meta.get("name") if isinstance(meta, dict) else None
        return str(name).strip() or None if name is not None else None
    except (yaml.YAMLError, ValueError, RecursionError):
        # ValueError: `name: 2024-13-45` resolves as a timestamp that does not exist, `name: 0xfff...` has too many digits
        # RecursionError: deeply nested `[`
        return None


def _raise(error: OSError) -> None:
    """``os.walk``'s ``onerror``: a directory it cannot list is an error, not a subtree left unchecked."""
    raise error


def _uncopyable(skill_dir: Path) -> tuple[Path, str] | None:
    """What under ``skill_dir`` the copy into the workspace cannot take, with the reason: a link out of the
    skill (the copy would take the host's bytes), a dangling or looping link, a link to a directory (the copy
    would recurse), or a file that is not regular (a FIFO would block the copy). A directory that cannot be listed
    raises its OSError: a link in it would go unchecked."""
    root = skill_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(skill_dir, onerror=_raise):
        for name in dirnames + filenames:
            path = Path(dirpath, name)
            if path.is_symlink():
                try:
                    target = path.resolve(strict=True)
                except (OSError, RuntimeError):
                    return path, "is a dangling or looping link"
                if not target.is_relative_to(root):
                    return path, "links outside it"
                if target.is_dir():
                    return path, "links to a directory"
            elif not path.is_file() and not path.is_dir():
                return path, "is not a regular file"
    return None


def _skill_path(path: str, content_dir: Path) -> Path:
    if Path(path).is_absolute():
        return Path(path).resolve()
    root = content_dir.resolve()
    full = (root / PurePosixPath(path)).resolve()
    if not full.is_relative_to(root):
        raise ArmError(f"skill path {path} leaves eval_dir")
    return full


def _base_skill_files(git_dir: Path, base: str) -> tuple[list[str], list[str]]:
    """The files the commit ``base`` tracks under ``.claude/skills``, and which of ``.claude`` and
    ``.claude/skills`` it tracks as a symlink (one ``git ls-tree`` per base)."""
    proc = process.run(["git", "-C", str(git_dir), "ls-tree", "-r", "-z", base, "--", ".claude", ".claude/skills"],
                       env=process.git_env_unpinned(), timeout=60, capture_limit=None)
    if proc.returncode != 0:
        return [], []
    files, links = [], []
    for entry in proc.nul_fields():  # `<mode> <type> <sha>\t<path>`; -r lists a link, never what is behind it
        meta, _, path = entry.partition("\t")
        if meta.startswith("120000 ") and path in (".claude", ".claude/skills"):
            links.append(path)
        elif path.startswith(".claude/skills/"):
            files.append(path)
    return files, links


def check_arms(arms: list[Any], content_dir: Path, tasks: list[Any], git_dir: Path | None = None,
               guidance_globs: tuple[str, ...] | list[str] = (), repo_id: str | None = None,
               base_dirs: Mapping[str, Path | None] = {}) -> None:
    """Find the skills of every parsed arm before anything runs; a catalog must hold each task's
    ``expected_skill``. Two arms that would share a name or a result directory are refused, and so is a skill
    the base of a task (in ``git_dir``) already ships, which preparing the workspace would refuse cell by cell.
    As preparation does, a ``guidance:none``, ``guidance:as-skill`` or pinned-revision arm first drops the base's
    files that match ``guidance_globs``: only what is left under the skill's directory counts as shipped. A revision
    arm then writes back its revision's files that match them, so those count as shipped too. A ``guidance:as-skill``
    arm writes its own skill, ``.claude/skills/<repo_id>-guidance``: a skill of the arm with that name, or a file the
    base tracks under it, is refused here (``repo_id`` given). The files of a ``patch:``
    arm's patch and of a task's ``setup_patches`` are not read: a skill directory they add is refused only in
    preparation. ``base_dirs`` maps a suite task to the git dir of its base: that base is read there, and a task
    mapped to None (its repository is missing) is not read."""
    own = [(t, base_dirs[t.id] if t.id in base_dirs else git_dir) for t in tasks]  # (task, git dir of its base)
    cells: dict[str, str] = {}  # cell-name slug of an arm -> the arm spec that owns it
    shipped: dict[tuple[Path, str], tuple[list[str], list[str]]] = {}  # (git dir, commit) -> (tracked files under .claude/skills, its links)
    for arm in arms:
        cell = slug(str(arm).replace(":", "-"))
        if cells.setdefault(cell, arm.spec) != arm.spec:
            raise ArmError(f"arms {cells[cell]!r} and {arm.spec!r} would share one result directory ({cell})")
        skills = resolve_skills(arm, content_dir)
        names = {s.name for s in skills}
        generated = None  # the skill preparation installs beside the catalog's; its usage is scored apart
        if repo_id is not None and arm.patch is None and arm.base == "guidance:as-skill":
            _check_generated_skill(arm, skills, repo_id, own, git_dir, shipped)
            generated = guidance_skill_name(repo_id)
        drops = arm.patch is None and (arm.base in ("guidance:none", "guidance:as-skill") or arm.rev is not None)
        rev = (arm.rev_sha or arm.rev) if arm.patch is None else None
        if skills and git_dir is not None:
            for task, base_dir in own:
                if base_dir is not None:
                    _check_shipped(arm, skills, task, (git_dir, base_dir), shipped, (drops, rev, guidance_globs))
        if any(kind == "skill-catalog" for kind, _ in arm.skills):
            _check_expected_skills(arm, tasks, names, generated)


def _check_generated_skill(arm: Any, skills: list[Skill], repo_id: str, tasks: list[tuple[Any, Path | None]],
                           git_dir: Path | None, shipped: dict[tuple[Path, str], tuple[list[str], list[str]]]) -> None:
    """Refuse a ``guidance:as-skill`` arm whose generated skill directory is a skill of the arm, or is tracked by the
    base of a task, or whose base links ``.claude`` or ``.claude/skills`` (preparation installs through both): it
    would fail cell by cell, not here. A ``shipped`` cache entry holds the base's files and links."""
    target = f"{SKILLS_DIR}/{guidance_skill_name(repo_id)}"
    for skill in skills:
        if skill.target == target:
            raise ArmError(f"arm {arm.spec!r}: its generated guidance skill {target} is also one of its skills")
    if git_dir is None:
        return
    for task, base_dir in tasks:
        if base_dir is None:
            continue
        files, links = _cached_shipped(base_dir, task.base, shipped)
        for path in files:
            if path == target or path.startswith(target + "/"):
                raise ArmError(f"arm {arm.spec!r}: the base of task {task.id} already has {target}")
        for link in links:
            raise ArmError(f"arm {arm.spec!r}: the base of task {task.id} tracks {link} as a symlink; "
                           f"refusing to install {target} through it")


def _check_shipped(arm: Any, skills: list[Skill], task: Any, git_dirs: tuple[Path, Path],
                   shipped: dict[tuple[Path, str], tuple[list[str], list[str]]],
                   dropping: tuple[bool, str | None, tuple[str, ...] | list[str]]) -> None:
    """Refuse ``skills`` that the base of ``task`` (or the arm's guidance revision) already ships, or a link that
    preparation would refuse to install through; ``git_dirs`` is the git dir of the guidance revision and that of
    the task's base; ``shipped`` caches ``_base_skill_files`` per git dir and commit."""
    from dokimi.repos.guidance_globs import matches_guidance

    drops, rev, guidance_globs = dropping
    git_dir, base_dir = git_dirs
    base_files, base_links = _cached_shipped(base_dir, task.base, shipped)
    if rev is not None:
        rev_files = _cached_shipped(git_dir, rev, shipped)[0]
    left = [p for p in base_files if not (drops and matches_guidance(guidance_globs, p))]
    written = [p for p in rev_files if matches_guidance(guidance_globs, p)] if rev else []
    for link in base_links:  # preparation refuses to install through a link, cell by cell
        raise ArmError(f"arm {arm.spec!r}: the base of task {task.id} tracks {link} as a symlink; "
                       f"refusing to install {skills[0].name} through it")
    for skill in skills:
        for where, files in ((f"the base of task {task.id}", left), (f"guidance revision {rev}", written)):
            if any(p.startswith(skill.target.rstrip("/") + "/") or p == skill.target for p in files):
                raise ArmError(f"arm {arm.spec!r}: {where} already has {skill.target}")


def _cached_shipped(git_dir: Path, commit: str,
                    shipped: dict[tuple[Path, str], tuple[list[str], list[str]]]) -> tuple[list[str], list[str]]:
    """``_base_skill_files`` of a commit, one ``git ls-tree`` per git dir and commit for the whole check."""
    if (git_dir, commit) not in shipped:
        shipped[git_dir, commit] = _base_skill_files(git_dir, commit)
    return shipped[git_dir, commit]


def _check_expected_skills(arm: Any, tasks: list[Any], names: set[str], generated: str | None = None) -> None:
    """A catalog arm has to install the ``expected_skill`` of every task that names one. The generated guidance
    skill of a ``guidance:as-skill`` arm (``generated``) is refused as one: its usage is recorded apart from the
    catalog's (``guidance_skill_loaded``), so the catalog's usage would read it as never invoked."""
    for task in tasks:
        expected = task.raw.get("expected_skill")
        if expected and expected == generated:
            raise ArmError(f"arm {arm.spec!r}: task {task.id}'s expected_skill {expected!r} is the generated guidance "
                           f"skill of the arm; name a skill of the catalog instead")
        if expected and expected not in names:
            raise ArmError(f"arm {arm.spec!r}: task {task.id}'s expected_skill {expected!r} is not installed "
                           f"(installed: {', '.join(sorted(names))})")


def tree_sha256(root: Path) -> str:
    """sha256 over the relative paths and bytes of the files under ``root``; a directory that cannot be listed raises."""
    h = hashlib.sha256()
    for path in sorted(p for p in listed_entries(root) if p.is_file()):
        h.update(os.fsencode(path.relative_to(root).as_posix()) + b"\0")
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def skill_unmeasured(installed: list[str], expected: str | None) -> dict[str, Any]:
    """The usage of a cell whose trace could not be read: unknown, not "did not use the skill" (``None``)."""
    return {"measured": False, "skills_installed": installed, "skills_used": [], "expected_skill": expected,
            "skill_invoked": None, "skill_selected_correct": None}


def skill_usage(events: list[dict[str, Any]], installed: list[str], expected: str | None,
                resolve: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """Which installed skills the agent used: a ``Skill`` tool call naming it, a read of its ``SKILL.md``, or a command
    whose glob operand (``globbed``: ``cat .claude/skills/x/*``) matches its ``SKILL.md`` as the shell matches it
    (:func:`~dokimi.repos.shell_glob.shell_glob_listed`). A refused call counts for nothing, a failed one only for the
    ``globbed`` its command event kept. ``resolve`` follows the workspace's links for a read path with a ``..`` in it.

    ``skill_invoked``: the expected skill was used (any installed one when the task names none);
    ``skill_selected_correct``: the expected skill was the first one used, ``None`` without one.
    """
    used: list[str] = []
    for e in events:
        # a refused or failed call ran or showed no skill; a command's ``globbed`` is already left off one whose exit says
        # its files were not shown (cli_traces.failed_glob)
        if e.get("denied") or (e.get("rc") not in (0, None) and e.get("kind") != "command"):
            continue
        for name in _event_skills(e, installed, resolve):
            if name not in used:
                used.append(name)
    out: dict[str, Any] = {"measured": True, "skills_installed": installed, "skills_used": used,
                           "expected_skill": expected,
                           "skill_invoked": (expected in used) if expected else bool(used),
                           "skill_selected_correct": (used[:1] == [expected]) if expected else None}
    return out


def _event_skills(e: dict[str, Any], installed: list[str], resolve: Callable[[str], str | None] | None) -> list[str]:
    """The installed skills one event shows: a ``Skill`` call's, a read ``SKILL.md``'s, or those whose ``SKILL.md`` a glob
    of a command matches, in the order the shell lists them (:func:`~dokimi.repos.shell_glob.shell_glob_listed`): each
    operand's comma-brace alternatives in the order written, the skills of one by name, the operands in the command's order."""
    name = None
    if e.get("kind") == "tool" and e.get("name") == "Skill":  # mutation-ok[drop-clause]: only a Skill event has a skill (events._tool_event)
        name = str(e.get("skill") or "").split(":")[-1]  # a plugin skill is plugin:name
    elif e.get("kind") == "read":
        parts = PurePosixPath(followed_path(str(e.get("path") or ""), resolve)).parts
        if len(parts) == 4 and "/".join(parts[:2]) == SKILLS_DIR and parts[3] == "SKILL.md":
            name = parts[2]
    elif e.get("kind") == "command" and isinstance(globs := e.get("globbed"), list):
        files = {f"{SKILLS_DIR}/{s}/SKILL.md": s for s in sorted(installed)}
        return [files[p] for g in globs for p in shell_glob_listed(str(g), list(files), resolve)]
    return [name] if name in installed else []
