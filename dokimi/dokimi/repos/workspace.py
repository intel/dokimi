# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Workspace preparation (contract §3) and the trees an evaluation run reads (§1.1).

Every task runs in ``<run_dir>/workspace``, made from the task's ``base``:

1. ``<base>``'s tree into the workspace, as git stores it (``read-tree`` and
   ``checkout-index`` with no user configuration: unlike ``git archive``, no
   ``core.autocrlf`` of the host and no ``export-ignore`` / ``export-subst``)
2. delete ``eval_dir``
3. ``git init`` and commit (no history, so an upstream fix cannot leak)
4. apply ``setup_patches``
5. apply the arm (``guidance:none`` | ``guidance:raw`` | ``guidance:bridge`` |
   ``guidance:as-skill`` | ``guidance:overlay`` | ``guidance:format=<fmt>`` | ``guidance:rev:<sha>`` |
   ``patch:<name>@<digest>``, see :class:`Arm`), then its
   skills into ``.claude/skills/`` (:mod:`.arms`)
6. amend the commit
7. apply ``review_patch`` with ``git am`` under a neutral author
8. expire the reflog and prune unreachable objects, so the commits steps 6
   and 7 replaced (the unpatched code, the removed guidance, the upstream
   author) are not in the object store. Prep's git never runs ``gc --auto``
   (a detached one would pack those objects mid-prep, where ``prune`` cannot
   reach them), and a pack that is there anyway is rewritten first

Commits are made with a fixed identity and date and with the user's git
configuration ignored, so repetitions of one task start from the same
``start_sha``. The eval tree's ``eval_dir`` is exported once per batch to a
directory outside every workspace (``{eval_dir}``), and the image build context
is the eval tree minus the tasks directory.

An arm that brings content (another revision's guidance, a patch) writes files
into the workspace, as a checkout would: no object of the source's git dir is
copied, so the workspace's object store gains only the blobs of the files it
holds, and step 8 drops the ones the arm replaced.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from dokimi import process
from dokimi.process_io import exact_path_text

from .arms import ArmError, Skill, resolve_skills, tree_sha256
from .bases import _patch_paths
from .errors import PrepError, TaskPathEscapeError
from .export_skips import refuse_skipped
from .guidance_arms import GUIDANCE_SKILL_DESCRIPTION, _apply_as_skill, _apply_format  # noqa: F401
from .guidance_format import FORMATS
from .guidance_history import arm_rev_history, record_imports
from .harness_profile import HarnessProfile
from .manifest import RepoManifest, is_within, match_glob, task_key_problems
from .overlay_paths import check_removable, overlay_targets, path_hits, supplies_a_file
from .overlays import overlay_names, overlay_of
from .skill_dirs import only_empty_dirs
from .source import (GitTree, RepoSource, RepoTree, SourceError, cache_path, clone_once, default_cache_dir,
                     isolated_git_env, resolve_rev)
from .uptake import MCP_CONFIG, base_servers, mcp_servers
from .useful_spec import Useful, parse_useful
from dokimi.treatments.specs import COMBINE, split_parts

ARMS = ("guidance:none", "guidance:raw", "guidance:bridge", "guidance:as-skill", "guidance:overlay")  # the guidance parts
OVERLAY_ARM = "guidance:overlay"  # base + the profile's AGENTS.<overlay>.md, other overlays removed (repos/overlays.py)
REV_ARM, PATCH_ARM, FORMAT_ARM = "guidance:rev:", "patch:", "guidance:format="
#: Every form ``repo run --arm`` takes
ARM_FORMS = (*ARMS, f"{REV_ARM}<rev>", f"{PATCH_ARM}<file>", f"{FORMAT_ARM}<{'|'.join(FORMATS)}>",
             "skill:<dir>", "skill-catalog:<dir>")
SKILL_JOIN = COMBINE  # the one '+' of treatments/specs.py
_SKILL_PREFIXES = ("skill:", "skill-catalog:")
SNAPSHOT_AUTHOR = ("dokimi", "dokimi@example.invalid")
REVIEW_AUTHOR = ("Contributor", "contributor@example.invalid")
FIXED_DATE = "2000-01-01T00:00:00+00:00"
_GIT_TIMEOUT_S = 1800
# No leading "-" (never read as a git option) and no "," (the --arm separator); "/" is allowed
# (origin/main), as the arm is renamed to the SHA it resolves to.
_ARM_REV_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/^~-]*$")
_FULL_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class Arm(str):
    """An arm under the name cells, ``meta.json`` and ``repo compare`` use, with what prep needs to apply it.

    The name names the content and holds no ``/`` (``repo compare`` reads ``BATCH/ARM``) and no ``,``
    (the ``--arm`` separator). ``guidance:rev:<rev>`` is renamed ``guidance:rev:<full sha>`` by
    :func:`pin_arm`, so a branch that moved gives a new arm rather than more cells of the old one.
    ``patch:<file>`` is named ``patch:<file name>@<first 12 hex of its sha256>``; the file is read
    once, so every cell applies the same bytes, and its path and full digest go to ``meta.json``.

    A guidance part may be joined with skills by ``+`` (``guidance:none+skill:lint``): ``skill:<path>``
    installs one skill directory (it holds ``SKILL.md``) at ``.claude/skills/<dir name>/``,
    ``skill-catalog:<dir>`` every subdirectory of ``<dir>`` that holds one. The arm is named by the
    directory names (``skill:lint``), so it holds no ``/`` whatever the path is; ``skills`` keeps the
    paths as written, ``base`` is the guidance part alone (``guidance:raw`` when none is written).
    """

    spec: str
    rev: str | None
    rev_sha: str | None
    patch: bytes | None
    patch_path: str | None
    patch_sha256: str | None
    skills: tuple[tuple[str, str], ...]  # (kind, path) as written
    base: str

    def __new__(cls, name: str, *, spec: str | None = None, rev: str | None = None, rev_sha: str | None = None,
                patch: bytes | None = None, patch_path: str | None = None,
                skills: tuple[tuple[str, str], ...] = (), base: str | None = None) -> Arm:
        self = super().__new__(cls, name)
        self.spec = spec or name
        self.skills, self.base = skills, base or name
        self.rev, self.rev_sha = rev, rev_sha
        self.patch, self.patch_path = patch, patch_path
        self.patch_sha256 = hashlib.sha256(patch).hexdigest() if patch is not None else None
        return self


def parse_arm(spec: str) -> Arm:
    """``spec`` as ``repo run --arm`` takes it: a guidance part, skill parts, or both joined with ``+``.
    A patch file is read here; a revision is resolved by :func:`pin_arm`, which needs the source's git dir."""
    if isinstance(spec, Arm):
        return spec
    parts = split_parts(spec, _starts_part, strip=False)  # a patch path may hold a "+"
    skills = tuple((p.partition(":")[0], p.partition(":")[2]) for p in parts if p.startswith(_SKILL_PREFIXES))
    guidance = [p for p in parts if not p.startswith(_SKILL_PREFIXES)]
    if not skills:
        return _parse_guidance(spec)
    if len(guidance) > 1:
        raise PrepError(f"arm {spec!r}: more than one guidance part")
    base = _parse_guidance(guidance[0]) if guidance else Arm("guidance:raw")
    names = []
    for kind, path in skills:
        leaf = PurePosixPath(path).name if path else ""
        if leaf in ("", ".", ".."):
            raise PrepError(f"arm {spec!r}: {kind}: needs the path of a directory (its name names the arm)")
        names.append(f"{kind}:{leaf}")
    name = SKILL_JOIN.join(([str(base)] if guidance else []) + names)
    return Arm(name, spec=spec, rev=base.rev, patch=base.patch, patch_path=base.patch_path, skills=skills,
               base=str(base))


def _starts_part(text: str) -> bool:
    return text in ARMS or text.startswith((REV_ARM, PATCH_ARM, FORMAT_ARM, *_SKILL_PREFIXES))


def _parse_guidance(spec: str) -> Arm:
    """A guidance part: ``guidance:none|raw|bridge|as-skill|overlay``, ``guidance:format=<fmt>``,
    ``guidance:rev:<rev>`` or ``patch:<file>``."""
    if spec in ARMS:
        return Arm(spec)
    if spec.startswith(FORMAT_ARM):
        fmt = spec[len(FORMAT_ARM):]
        if fmt not in FORMATS:  # markdown is guidance:raw, a second name for it would be a duplicate arm
            raise PrepError(f"arm {spec!r}: {fmt!r} is not a guidance format (known: {', '.join(FORMATS)})")
        return Arm(spec)
    if spec.startswith(REV_ARM):
        rev = spec[len(REV_ARM):]
        if not _ARM_REV_RE.match(rev) or ".." in rev:
            raise PrepError(f"arm {spec!r}: {rev!r} is not a revision (a SHA, tag or branch of the source)")
        return Arm(spec, rev=rev)
    if spec.startswith(PATCH_ARM):
        try:
            path = Path(spec[len(PATCH_ARM):]).expanduser()
            data = path.read_bytes()
        except (OSError, RuntimeError) as exc:  # RuntimeError: "~user" names no home directory
            raise PrepError(f"arm {spec!r}: cannot read the patch: {exc}") from exc
        if not data.strip():
            raise PrepError(f"arm {spec!r}: the patch is empty")
        # one "_" at most in a row: cell names join their parts with "__"
        name = re.sub(r"[^A-Za-z0-9.-]+", "_", path.name).strip("_") or "patch"
        # Cap the name to prevent filesystem errors (ENAMETOOLONG). The digest keeps it unique.
        name = name[:40].rstrip("_") or "patch"  # a cut ending in "_" would put "__" in the cell name
        digest = hashlib.sha256(data).hexdigest()
        return Arm(f"{PATCH_ARM}{name}@{digest[:12]}", spec=spec, patch=data, patch_path=str(path.resolve()))
    raise PrepError(f"unknown arm {spec!r} (known: {', '.join(ARM_FORMS)})")


def pin_arm(arm: Arm, git_dir: Path, fetch: bool = False, worktree_dir: Path | None = None) -> Arm:
    """``guidance:rev:<rev>`` renamed ``guidance:rev:<full sha>``; any other arm as it is.

    ``fetch`` is for a remote source's cached clone: a branch or tag is fetched first, so it
    names the remote's commit of now and not the one of the clone's last fetch, and a SHA the
    clone lacks is fetched. A local repository is only read.

    If ``worktree_dir`` is provided and the rev is HEAD (or a worktree-specific ref), it is
    resolved in that worktree, not the main worktree.
    """
    if arm.rev is None or arm.rev_sha is not None:
        return arm
    if fetch and not (_FULL_SHA_RE.match(arm.rev) and _has_commit(git_dir, arm.rev)):
        refs = [arm.rev] if _FULL_SHA_RE.match(arm.rev) else ["+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"]
        _run(["git", "-C", str(git_dir), "fetch", "origin", "--", *refs])
    # For refs like HEAD that differ per worktree, use the worktree dir if available
    work_dir = worktree_dir or git_dir
    proc = process.git("-C", str(work_dir), "rev-parse", "--verify", "--quiet", f"{arm.rev}^{{commit}}",
                       timeout=_GIT_TIMEOUT_S, env=process.git_env_unpinned())
    if proc.timed_out:
        raise PrepError(f"git rev-parse: timed out after {_GIT_TIMEOUT_S} seconds")
    sha = proc.stdout.strip() if proc.ok else ""
    if not _FULL_SHA_RE.match(sha):
        raise PrepError(f"arm {arm.spec}: no commit {arm.rev!r} in {git_dir}")
    tail = str(arm)[len(arm.base):] if str(arm).startswith(arm.base) else ""  # the skill parts
    return Arm(REV_ARM + sha + tail, spec=arm.spec, rev=arm.rev, rev_sha=sha, skills=arm.skills,
               base=REV_ARM + sha)


@dataclass(frozen=True)
class Task:
    """A ``task.json`` as the runner reads it; ``dir`` is the task's directory in the exported eval dir."""

    id: str
    raw: dict[str, Any]
    dir: Path

    @property
    def base(self) -> str:
        return str(self.raw["base"])

    @property
    def family(self) -> str:
        return str(self.raw.get("family", ""))

    @property
    def setup_patches(self) -> list[str]:
        if "setup_patch" in self.raw:
            return [self.raw["setup_patch"]]
        return list(self.raw.get("setup_patches") or [])

    @property
    def review_patch(self) -> str | None:
        return self.raw.get("review_patch")

    @property
    def egress(self) -> tuple[str, ...]:
        return tuple(self.raw.get("egress") or ())

    @property
    def expected_skill(self) -> str | None:
        return self.raw.get("expected_skill") or None

    @property
    def score(self) -> dict[str, Any] | None:
        return self.raw.get("score")

    @property
    def useful(self) -> Useful | None:
        """The ``useful`` definition (contract §3); :class:`UsefulSpecError` on a bad shape."""
        return parse_useful(self.raw.get("useful"))


def load_tasks(content_dir: Path, manifest: RepoManifest, ids: list[str] | None = None, *, check_keys: bool = True) -> list[Task]:
    """Tasks of the exported eval dir; ``ids`` selects (and must name existing tasks).

    A task.json failing the required-key rule of ``eval check`` is a ``PrepError`` (#1301) unless ``check_keys=False``.
    No task at all is refused: a check or run over none would report 0/0 as a pass."""
    eval_dir, tasks = manifest.run_paths()
    tasks_dir = content_dir / PurePosixPath(tasks).relative_to(eval_dir)
    paths = sorted(tasks_dir.glob("*/task.json"))
    found_paths = {path.parent.name: path for path in paths}
    if not found_paths:
        raise PrepError(f"no task under {manifest.tasks} (no */task.json): nothing to check or run")
    wanted = ids or sorted(found_paths)
    missing = [task_id for task_id in wanted if task_id not in found_paths]
    if missing:
        raise PrepError(f"no such task(s) under {manifest.tasks}: {', '.join(missing)}")

    content_root = content_dir.resolve()
    wanted_set = set(wanted)
    found: dict[str, tuple[Path, Path]] = {}
    for task_id, path in found_paths.items():
        shown = f"{manifest.tasks}/{task_id}/task.json"
        try:
            # Non-strict resolution still reveals an escaping symlink whose target is missing.
            resolved = path.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            # A broken or looping link in an unselected task must not block a selected task.
            if task_id not in wanted_set:
                continue
            raise PrepError(f"{shown}: cannot resolve task.json: {exc}") from exc
        if not resolved.is_relative_to(content_root):
            # Remove the escaping link from the exported artifacts as well. The
            # candidate may be task.json itself or a symlinked task directory.
            for candidate in (path, *path.parents):
                if candidate == content_root:
                    break
                if candidate.is_symlink():
                    candidate.unlink()
                    break
            raise TaskPathEscapeError(
                f"{shown}: path escapes the repository (resolves outside the exported eval tree)"
            )
        if task_id not in wanted_set:
            continue
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise PrepError(f"{shown}: cannot resolve task.json: {exc}") from exc
        found[task_id] = (path, resolved)

    raws = {task_id: _read_task_json(found[task_id][1], f"{manifest.tasks}/{task_id}/task.json")
            for task_id in wanted}
    for task_id, raw in (raws.items() if check_keys else ()):  # the checks of `eval check --schema-only`, before a cell depends on them (#1301)
        problems = task_key_problems(raw, task_id) if isinstance(raw, dict) else ["must be a JSON object"]
        if problems:
            raise PrepError(f"{manifest.tasks}/{task_id}/task.json: {'; '.join(problems)}")
    return [Task(task_id, raws[task_id], found[task_id][0].parent) for task_id in wanted]


def _read_task_json(path: Path, shown: str) -> Any:
    """The parsed ``task.json``; one that is not JSON, not UTF-8 or nested too deeply is a ``PrepError`` naming it as ``shown``, its path in the repo (#975)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as exc:
        raise PrepError(f"{shown}: cannot read task.json: {type(exc).__name__}: {str(exc)[:200]}") from exc


def source_git_dir(source: RepoSource, tree: RepoTree, cache_dir: Path | None = None) -> Path:
    """A git directory with full history and blobs for ``source``: task bases are checked out from it.

    A local repository is used as it is (its common git dir, so a linked worktree works). A
    remote is cloned once more, bare and with blobs, because a checkout in a blob-less
    clone fetches each blob separately and ``{source_dir}`` must hold every file.
    """
    if not source.remote:
        root = Path(source.location)
        out = _run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"])
        return Path(out.strip())
    git_dir = cache_path(source.location, cache_dir or default_cache_dir()).with_suffix(".full.git")
    clone_once(git_dir, lambda tmp: _run(["git", "clone", "--bare", "--", source.location, str(tmp)]), _GIT_TIMEOUT_S)
    sha = getattr(tree, "sha", None)
    if sha and not _has_commit(git_dir, sha):
        _run(["git", "-C", str(git_dir), "fetch", "origin", "--", sha])
    return git_dir


def export_eval_dir(tree: RepoTree, manifest: RepoManifest, dest: Path) -> Path:
    """Copy ``eval_dir`` of the eval tree to ``dest`` (the host side of ``{eval_dir}``)."""
    _export(tree, dest, manifest.run_paths()[0], exclude=None)
    return dest


def export_build_context(tree: RepoTree, manifest: RepoManifest, dest: Path) -> Path:
    """The image build context: the eval tree's root without the tasks directory (contract §1.1)."""
    _export(tree, dest, None, exclude=manifest.run_paths()[1])
    return dest


def _export(tree: RepoTree, dest: Path, only: str | None, exclude: str | None) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    tmp = dest.with_name(dest.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    if isinstance(tree, GitTree):
        if only and not _has_object(tree.git_dir, f"{tree.sha}:{only}"):
            raise PrepError(f"{only} is not in {tree.label}")
        checkout_tree(tree.git_dir, f"{tree.sha}:{only}" if only else tree.sha, tmp, prefix=only)
    else:
        root = Path(tree.label)
        files = tree.files()  # fills ``tree.skipped``
        refuse_skipped(tree, only, exclude, tmp)  # a workspace that silently lacks files would run an agent on a partial repo
        for rel in files:
            if only and not is_within(rel, only):
                continue
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, target, follow_symlinks=False)  # a link stays a link, as in git
    if exclude:
        shutil.rmtree(tmp / exclude, ignore_errors=True)
    if only:
        inner = tmp / only
        if not inner.is_dir():
            raise PrepError(f"{only} is not in {tree.label}")
        inner.rename(dest)
        shutil.rmtree(tmp)
    else:
        tmp.rename(dest)


def _apply_setup_patches(ws: Path, env: Any, task: Task) -> list[dict[str, str]]:
    """Apply the task's ``setup_patches`` to ``ws`` (step 4); the record of each for ``meta.json``."""
    patches = []
    for rel in task.setup_patches:
        path = _task_file(task, rel)
        try:
            _git(ws, env, "apply", "--whitespace=nowarn", str(path))
        except PrepError as exc:
            raise PrepError(f"task {task.id}: setup patch {rel} does not apply: {exc}") from exc
        patches.append({"path": rel, "sha256": _sha256(path)})
    return patches


def _apply_review_patch(ws: Path, task: Task, patches: list[dict[str, str]]) -> None:
    """Apply the task's ``review_patch`` as a commit on ``ws`` (step 7) and append its record to ``patches``."""
    if not task.review_patch:
        return
    path = _task_file(task, task.review_patch)
    review_env = _git_env(REVIEW_AUTHOR)
    try:
        _git(ws, review_env, "am", "-q", "--no-gpg-sign", str(path))
    except PrepError as exc:
        _git(ws, review_env, "am", "--abort", check=False)
        raise PrepError(f"task {task.id}: review patch {task.review_patch} does not apply: {exc}") from exc
    # the patch's own author would name the upstream contributor
    _git(ws, review_env, "commit", "-q", "--no-gpg-sign", "--no-verify", "--amend", "--no-edit", "--reset-author")
    patches.append({"path": task.review_patch, "sha256": _sha256(path)})


def prepare_workspace(git_dir: Path, manifest: RepoManifest, task: Task, arm: str, run_dir: Path,
                      profile: HarnessProfile | None = None, content_dir: Path | None = None,
                      base_git_dir: Path | None = None) -> dict[str, Any]:
    """Steps 1-7 into ``run_dir/workspace``; returns the ``meta.json`` fields prep owns.

    The base is checked out from ``base_git_dir`` (default ``git_dir``): a suite task's base is in another
    repository, while the arm's revisions and guidance are still read from ``git_dir``.

    ``arm`` is an :class:`Arm` (``repo run`` parses and pins each once per batch) or an arm
    string, parsed and pinned here. ``content_dir`` (the exported ``{eval_dir}``) is where
    relative skill paths of the arm are found.
    """
    arm = pin_arm(parse_arm(arm), git_dir)
    try:
        skills = resolve_skills(arm, content_dir or _content_dir(manifest, task)) if arm.skills else []
    except ArmError as exc:
        raise PrepError(str(exc)) from exc
    bridge = profile.bridge if profile is not None else None
    if arm.base == "guidance:bridge" and not bridge:
        name = profile.name if profile is not None else "no harness"
        raise PrepError(f"guidance:bridge needs a harness profile with a `bridge` key; {name} has none")
    overlay = profile.overlay if profile is not None else None
    if arm.base == OVERLAY_ARM and not overlay:
        name = profile.name if profile is not None else "no harness"
        raise PrepError(f"guidance:overlay needs a harness profile with an `overlay` key; {name} has none")
    if arm.base == OVERLAY_ARM and overlay not in overlay_names():
        names = ", ".join(sorted(overlay_names()))
        raise PrepError(f"guidance:overlay: overlay {overlay!r} is not a builtin overlay name ({names})")
    base_dir = base_git_dir or git_dir
    try:
        base_sha = resolve_rev(base_dir, task.base)
    except SourceError as exc:
        raise PrepError(f"task {task.id}: base {task.base!r} is not in {base_dir}: {exc}") from exc
    base_date = _run(["git", "-C", str(base_dir), "log", "-1", "--format=%cI", base_sha]).strip()

    ws = run_dir / "workspace"
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    checkout_tree(base_dir, base_sha, ws)                                                   # 1
    shutil.rmtree(ws / manifest.run_paths()[0], ignore_errors=True)                          # 2
    env = _git_env(SNAPSHOT_AUTHOR)
    _git(ws, env, "init", "-q")                                                               # 3
    _git(ws, env, "add", "-A")
    _git(ws, env, "commit", "-q", "--no-gpg-sign", "--allow-empty", "--no-verify", "-m", "snapshot")
    patches = _apply_setup_patches(ws, env, task)                                            # 4
    try:
        arm_files, arm_meta = _apply_arm(ws, env, git_dir, manifest, arm, bridge, overlay)   # 5
    except PrepError as exc:
        raise PrepError(f"task {task.id}: {exc}") from exc
    installed = _install_skills(ws, task, skills)  # the catalog's skills; a guidance:as-skill skill is in arm_meta
    _git(ws, env, "add", "-A")                                                                # 6
    _git(ws, env, "commit", "-q", "--no-gpg-sign", "--no-verify", "--amend", "--allow-empty", "-m", "snapshot")
    _apply_review_patch(ws, task, patches)                                                    # 7
    record_imports(arm_meta, ws, arm_files, profile, lambda: _workspace_files(ws, env))  # as the agent gets it
    _forget(ws, env)                                                                          # 8
    start_sha = _git(ws, env, "rev-parse", "HEAD").strip()
    meta: dict[str, Any] = {
        "task": task.id, "arm": str(arm), "base_rev": task.base, "base_sha": base_sha, "base_date": base_date,
        "patches": patches, "start_sha": start_sha, "arm_files": arm_files, **arm_meta,
    }
    if installed:
        meta["skills"] = installed
    return meta


def _content_dir(manifest: RepoManifest, task: Task) -> Path:
    """The exported eval dir a task directory of :func:`load_tasks` is in."""
    eval_dir, tasks = manifest.run_paths()
    return task.dir.parents[len(PurePosixPath(tasks).relative_to(eval_dir).parts)]


def _install_skills(ws: Path, task: Task, skills: list[Skill]) -> list[dict[str, str]]:
    """Copy each skill to ``.claude/skills/<name>/``; a skill the repository already has there is refused,
    as replacing it would change what the guidance arm measures."""
    out = []
    for skill in skills:
        dest = ws / skill.target
        for part in (ws / ".claude", ws / ".claude" / "skills"):  # a repository link would write to the host
            if part.is_symlink():
                raise PrepError(f"task {task.id}: {part.relative_to(ws)} is a symlink in the repository; "
                                f"refusing to install {skill.name} through it")
        if only_empty_dirs(dest):
            shutil.rmtree(dest)  # what dropping the guidance of a skill the base ships left: its emptied directory
        if dest.exists() or dest.is_symlink():
            raise PrepError(f"task {task.id}: the workspace already has {skill.target}")
        if not dest.parent.resolve().is_relative_to(ws.resolve()):
            raise PrepError(f"task {task.id}: {skill.target} resolves outside the workspace")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(skill.dir, dest, symlinks=False)  # resolve_skills refused any link out of the skill
        out.append({"name": skill.name, "path": skill.target, "sha256": tree_sha256(dest)})
    return out


def _forget(ws: Path, env: dict[str, str]) -> None:
    """Drop what prep replaced: the pre-amend commits in the reflog (the unpatched code, the removed
    guidance, the review patch's upstream author) and every object only they reached."""
    (ws / ".git" / "ORIG_HEAD").unlink(missing_ok=True)
    _git(ws, env, "reflog", "expire", "--expire=now", "--all")  # the agent starts from HEAD; it needs no reflog
    if any((ws / ".git" / "objects" / "pack").glob("*.pack")):  # prune only removes loose objects
        _git(ws, env, "repack", "-a", "-d", "-q")
    _git(ws, env, "prune", "--expire=now")


def _apply_arm(ws: Path, env: dict[str, str], git_dir: Path, manifest: RepoManifest, arm: Arm,
               bridge: dict[str, str] | None, overlay: str | None = None) -> tuple[list[str], dict[str, Any]]:
    """The files the arm removed (none), wrote (bridge, rev) or changed (patch), and its other
    ``meta.json`` fields: bridge targets left alone, the revision, the patch file, the overlay kept."""
    if arm.base == "guidance:raw":
        return [], {}
    if arm.patch is not None:
        return _apply_patch(ws, env, manifest, arm)
    if arm.base == OVERLAY_ARM:
        return _apply_overlay(ws, _workspace_files(ws, env), overlay or "")
    # the workspace, not the index: a setup patch's added file is untracked and its deleted one still indexed (#495)
    matched = sorted(p for p in _workspace_files(ws, env) if any(match_glob(g, p) for g in manifest.guidance_globs))
    if arm.base.startswith(FORMAT_ARM):
        return _apply_format(ws, matched, arm.base[len(FORMAT_ARM):])
    if arm.base in ("guidance:none", "guidance:as-skill") or arm.rev_sha is not None:
        return _apply_removal(ws, env, git_dir, manifest, arm, matched)
    assert bridge is not None
    return _apply_bridge(ws, matched, bridge)


def _dropped_overlays(ws: Path, env: dict[str, str], matched: list[str], arm: str) -> dict[Path, str]:
    """The overlays the globs miss (a setup patch's too), by canonical path; refused before any unlink."""
    return overlay_targets(ws, [p for p in _workspace_files(ws, env)
                               if overlay_of(p) is not None and p not in matched], arm)


def _apply_removal(ws: Path, env: dict[str, str], git_dir: Path, manifest: RepoManifest, arm: Arm,
                   matched: list[str]) -> tuple[list[str], dict[str, Any]]:
    """``guidance:none`` and ``guidance:as-skill`` (the matched files and every overlay removed, as-skill packaging
    the matched ones) or a pinned revision (the matched files replaced, the overlays kept)."""
    dropped = _dropped_overlays(ws, env, matched, arm.base) if arm.rev_sha is None else {}
    meta: dict[str, Any] = {}
    if arm.base == "guidance:as-skill":
        meta = _apply_as_skill(ws, manifest, matched)[1]  # it removes the matched files
    else:
        for rel in matched:
            (ws / rel).unlink()
    for canon in dropped:
        canon.unlink()
    if arm.rev_sha is None:
        return sorted([*matched, *dropped.values()]), meta
    return _apply_rev(ws, git_dir, manifest, arm, matched)


def _apply_rev(ws: Path, git_dir: Path, manifest: RepoManifest, arm: Arm,
               removed: list[str]) -> tuple[list[str], dict[str, Any]]:
    """The guidance files of ``arm.rev_sha`` into ``ws``, whose own were ``removed``."""
    assert arm.rev_sha is not None
    written, links, chains = _guidance_at(git_dir, manifest, arm.rev_sha)
    files = [p for p in written if p not in links]
    if files:  # checked out as files, as in step 1: no object of the source is copied
        checkout_tree(git_dir, arm.rev_sha, ws, paths=files)
    for rel, target in links.items():  # the target's blob as bytes at the link's path; the base's own copy of it stays
        dest_path = ws / rel
        # Reject symlinked destination components to prevent escaping the workspace
        for p in dest_path.parents:
            if p == ws:
                break
            if p.is_symlink():
                raise PrepError(f"arm {arm}: guidance {rel} at {arm.rev_sha[:12]} would write through symlink {p}")
        try:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # a base file where the revision has a directory
            raise PrepError(f"arm {arm}: guidance {rel} at {arm.rev_sha[:12]} cannot be written: {exc}") from exc
        # Check again in case a parent component was created as a symlink
        if dest_path.is_symlink():
            raise PrepError(f"arm {arm}: guidance {rel} at {arm.rev_sha[:12]} exists as a symlink in base")
        # Get the blob and write it as raw bytes (not decoded text) to preserve line endings and encoding
        proc = process.run(["git", "-C", str(git_dir), "cat-file", "blob", f"{arm.rev_sha}:{target}"],
                          env=process.Env.only((), {**_git_env(SNAPSHOT_AUTHOR), "GIT_TERMINAL_PROMPT": "0"}),
                          timeout=_GIT_TIMEOUT_S, capture_limit=None)
        if proc.returncode != 0:
            raise PrepError(f"arm {arm}: cannot read target {target}: {proc.stdout}")
        try:
            dest_path.write_bytes(proc.stdout_bytes)
        except OSError as exc:
            raise PrepError(f"arm {arm}: guidance {rel} at {arm.rev_sha[:12]} cannot be written: {exc}") from exc
        # git tracks one mode bit: the copy is executable when the target blob is
        mode = _run(["git", "-C", str(git_dir), "ls-tree", "--full-tree", arm.rev_sha, "--", target],
                    env=_git_env(SNAPSHOT_AUTHOR)).split(" ", 1)[0]
        if mode == "100755":
            dest_path.chmod(dest_path.stat().st_mode | 0o111)
    # arm_files: the files it wrote and the base's guidance it deleted (contract §3 meta.json)
    history = arm_rev_history(git_dir, manifest.guidance_globs, manifest.run_paths()[0], arm.rev_sha, written, chains)
    return sorted(set(written) | set(removed)), {"arm_rev": {"rev": arm.rev, "sha": arm.rev_sha,
                                                             "removed": sorted(set(removed) - set(written)), **history}}


def _apply_bridge(ws: Path, matched: list[str], bridge: dict[str, str]) -> tuple[list[str], dict[str, Any]]:
    written, skipped = [], []
    for rel in matched:
        if PurePosixPath(rel).name != bridge["for"]:
            continue
        target = PurePosixPath(rel).parent / bridge["write"]
        if (ws / target).exists():
            skipped.append(target.as_posix())  # the repository's own file wins; recorded in meta.json
            continue
        (ws / target).write_text(bridge["content"] + "\n", encoding="utf-8")
        written.append(target.as_posix())
    return written, ({"bridge_skipped": skipped} if skipped else {})


def _workspace_files(ws: Path, env: dict[str, str]) -> list[str]:
    """The paths the workspace holds now: the indexed ones and the untracked ones (ignored ones too), since a setup
    patch applied with ``git apply`` changes the tree and not the index. A path that is gone is no path."""
    listed = _git_proc(ws, env, "ls-files", "-z", "--cached", "--others").nul_fields()
    return sorted({p for p in listed if p and os.path.lexists(ws / p)})


def _kept_overlays(ws: Path, tracked: list[str], own: str) -> list[str]:
    """The overlay ``own`` of the base, which the arm keeps; refused without the base ``AGENTS.md`` or without that
    overlay. Each kept file must supply a file: a dangling, cyclic or directory link does not."""
    if "AGENTS.md" not in tracked:
        raise PrepError("guidance:overlay: the base has no AGENTS.md to keep")
    kept = sorted(p for p in tracked if overlay_of(p) == own)
    if not kept:
        raise PrepError(f"guidance:overlay: the base has no AGENTS.{own}.md to keep")
    for rel in kept:  # the arm keeps it, so it must supply a file: a dangling, cyclic or directory link does not
        if not supplies_a_file(ws, rel):
            raise PrepError(f"guidance:overlay: {rel} does not resolve to a usable file in the workspace")
    return kept


def _refuse_dangling(ws: Path, tracked: list[str], listed: set[str], gone: set[Path]) -> None:
    """Refuse a path of the base that runs through an overlay the arm removes: the base would dangle."""
    for rel in tracked:
        if rel not in listed and path_hits(ws, rel, gone):
            raise PrepError(f"guidance:overlay: {rel} resolves through an overlay the arm removes; "
                            "the base would dangle")


def _apply_overlay(ws: Path, tracked: list[str], own: str) -> tuple[list[str], dict[str, Any]]:
    """Remove the overlays of other agents, keeping the base ``AGENTS.md`` and the ``own`` overlay; refused without
    either (the arm's cell would be the base alone, or an overlay with no base to sit beside)."""
    kept = _kept_overlays(ws, tracked, own)
    listed = [p for p in tracked if overlay_of(p) not in (None, own)]
    targets = overlay_targets(ws, listed)
    if targets:  # the walk is only needed when some overlay is removed
        _refuse_dangling(ws, tracked, set(listed), set(targets))
    check_removable(ws, targets)
    # Each canonical path has real directories only as its parents, so removing one leaves the others valid, whatever
    # order the aliases sort in (a name under a link is unlinked by its canonical path, not through the link)
    for canon in targets:
        canon.unlink()
    return sorted(targets.values()), {"arm_overlay": {"name": own, "kept": kept}}


def _guidance_at(git_dir: Path, manifest: RepoManifest,
                 sha: str) -> tuple[list[str], dict[str, str], dict[str, list[str]]]:
    """The files of commit ``sha`` the guidance globs match, outside ``eval_dir`` (step 2 deletes it), and for each
    one that is a symbolic link the file it resolves to in that commit and every path its resolution goes through
    (:func:`_link_chain`). A link out of the tree, into ``eval_dir`` or to nothing is refused."""
    eval_dir = manifest.run_paths()[0]
    listing = _run_proc(["git", "-C", str(git_dir), "ls-tree", "-r", "-z", "--full-tree", sha], env=_git_env(SNAPSHOT_AUTHOR))
    entries = {}
    for entry in filter(None, listing.stdout_bytes.split(b"\0")):
        info, _, raw_path = entry.partition(b"\t")
        mode, kind, oid = info.decode("ascii").split()
        # a name Windows cannot decode would take the key of the real file its replacement characters spell
        if kind == "blob" and (path := exact_path_text(raw_path)) is not None:
            entries[path] = (mode, oid)
    found = sorted(p for p in entries if not is_within(p, eval_dir)
                   and any(match_glob(g, p) for g in manifest.guidance_globs))
    links, chains = {}, {}
    for path in found:
        if chain := _link_chain(git_dir, entries, path, sha, eval_dir):
            links[path], chains[path] = chain[-1], chain
    return found, links, chains


def _link_chain(git_dir: Path, entries: dict[str, tuple[str, str]], path: str, sha: str, eval_dir: str) -> list[str]:
    """The paths guidance ``path`` resolves through in commit ``sha`` (``entries``: its blobs' mode and id): each
    link after ``path`` and, last, the file it resolves to; empty when ``path`` is a file."""
    chain: list[str] = []
    target = path
    for _ in range(8):  # a chain of links; a loop runs out
        mode, oid = entries.get(target, ("", ""))
        if mode != "120000":
            break
        blob = _run_proc(["git", "-C", str(git_dir), "cat-file", "blob", oid], env=_git_env(SNAPSHOT_AUTHOR))
        dest = exact_path_text(blob.stdout_bytes)  # as the ls-tree entries are keyed
        if dest is None:  # no entry is keyed by a name Windows cannot decode, so the link reaches no file
            raise PrepError(f"guidance {path} at {sha[:12]} links to a name that is not UTF-8")
        target = posixpath.normpath(posixpath.join(posixpath.dirname(target), dest))
        if dest.startswith("/") or target == ".." or target.startswith("../"):
            raise PrepError(f"guidance {path} at {sha[:12]} links out of the tree ({dest})")
        if is_within(target, eval_dir):
            raise PrepError(f"guidance {path} at {sha[:12]} links into eval_dir {eval_dir}")
        chain.append(target)
    # the final entry is a file: still a link after the loop is a cycle, no entry a dangling link
    if entries.get(target, ("",))[0] in ("", "120000"):
        raise PrepError(f"guidance {path} at {sha[:12]} links to {target}, which is not a file there")
    return chain


def _apply_patch(ws: Path, env: dict[str, str], manifest: RepoManifest, arm: Arm) -> tuple[list[str], dict[str, Any]]:
    """``git apply`` of the arm's patch on the raw workspace; the files it changed."""
    assert arm.patch is not None
    _git(ws, env, "add", "-A")
    before = _git(ws, env, "write-tree").strip()  # after the setup patches; unreachable once step 6 commits
    with tempfile.TemporaryDirectory() as tmp:  # the bytes read once per batch, not the file as it is now
        path = Path(tmp) / "arm.patch"
        path.write_bytes(arm.patch)
        try:
            touched = _patch_paths(_git_proc(ws, env, "apply", "--numstat", "-z", str(path)).nul_fields())
            _git(ws, env, "apply", "--whitespace=nowarn", str(path))
        except PrepError as exc:
            raise PrepError(f"arm {arm}: patch {arm.patch_path} does not apply: {exc}") from exc
    _git(ws, env, "add", "-A")
    status = _git_proc(ws, env, "diff", "--cached", "--name-status", "--no-renames", "-z", before).nul_fields()
    changed = sorted(p for p in status[1::2] if p)
    eval_dir = manifest.run_paths()[0]
    # the patch's own paths too: a file .gitignore hides is written but never staged
    inside = sorted(p for p in set(changed) | touched if is_within(p, eval_dir))
    if inside:  # the agent must not see an eval_dir, not even a patched-in one
        raise PrepError(f"arm {arm}: patch {arm.patch_path} writes into eval_dir {eval_dir}: {', '.join(inside)}")
    # a written file .gitignore hides is in the workspace, not in start_sha: still a file the arm wrote
    files = sorted(set(changed) | touched)
    # -z output ends in a NUL, so the split has one trailing "" the pairing drops
    new = {p for k, p in zip(status[::2], status[1::2], strict=False) if k == "A"}
    new |= {p for p in touched - set(changed) if (ws / p).is_file()}
    # what an agent can use (uptake): a file the patch added, not a guidance file; the servers of its .mcp.json
    # .mcp.json is not one: reading the config is not using a server, whose calls are counted as mcp_calls
    added = sorted(p for p in new if p != MCP_CONFIG and not any(match_glob(g, p) for g in manifest.guidance_globs))
    try:  # the servers the base already declared are not the arm's
        base = base_servers(_git(ws, env, "show", f"{before}:{MCP_CONFIG}"))
    except PrepError:
        base = set()
    return files, {"arm_patch": {"path": arm.patch_path, "sha256": arm.patch_sha256, "added": added,
                                 "mcp_servers": mcp_servers(ws, files, base)}}


def _task_file(task: Task, rel: str) -> Path:
    path = (task.dir / rel).resolve()
    if not path.is_relative_to(task.dir.resolve()) or not path.is_file():
        raise PrepError(f"task {task.id}: {rel} is not a file in the task directory")
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _has_commit(git_dir: Path, sha: str) -> bool:
    return _has_object(git_dir, f"{sha}^{{commit}}")


def _has_object(git_dir: Path, rev: str) -> bool:
    proc = process.git("-C", str(git_dir), "cat-file", "-e", rev, timeout=_GIT_TIMEOUT_S,
                       env=process.git_env_unpinned())
    if proc.timed_out:  # a hang is not an answer: "absent" would trigger a fetch or a wrong "not in tree"
        raise PrepError(f"git cat-file: timed out after {_GIT_TIMEOUT_S} seconds")
    return proc.ok


def _git_env(author: tuple[str, str]) -> dict[str, str]:
    """git with no user or system configuration (:func:`~.source.isolated_git_env`) and a fixed identity and date."""
    name, email = author
    return {**isolated_git_env(), "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_DATE": FIXED_DATE, "GIT_COMMITTER_DATE": FIXED_DATE}


def _git(ws: Path, env: dict[str, str], *args: str, check: bool = True) -> str:
    return _git_proc(ws, env, *args, check=check).stdout


def _git_proc(ws: Path, env: dict[str, str], *args: str, check: bool = True) -> process.Completed:
    # no gc --auto: on a large tree a commit starts a detached one that packs what _forget must drop
    argv = ["git", "-C", str(ws), "-c", "init.defaultBranch=main", "-c", "core.autocrlf=false",
            "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args]
    return _run_proc(argv, env=env, check=check)


def _run(argv: list[str], env: dict[str, str] | None = None, check: bool = True) -> str:
    return _run_proc(argv, env=env, check=check).stdout


def _run_proc(argv: list[str], env: dict[str, str] | None = None, check: bool = True) -> process.Completed:
    """``argv`` (a git command) with exactly ``env``, or the caller's env without the repository overrides
    when it is ``None`` (a clone or fetch needs its credential helpers); git never prompts either way.
    :func:`_run` gives its stdout."""
    policy = (process.git_env_unpinned() if env is None
              else process.Env.only((), {**env, "GIT_TERMINAL_PROMPT": "0"}))
    try:
        proc = process.run(argv, env=policy, timeout=_GIT_TIMEOUT_S, capture_limit=None)  # e.g. ls-files
    except OSError as exc:
        raise PrepError(f"{' '.join(argv[:4])}: {exc}") from exc
    if proc.timed_out:
        raise PrepError(f"{' '.join(argv[:4])}: timed out after {_GIT_TIMEOUT_S} seconds")
    if check and proc.returncode:
        why = process.git_failure(proc)
        lines = [ln.strip() for ln in (proc.stderr or proc.stdout).splitlines() if ln.strip()]
        if why in lines:  # no hint: the last lines, as a patch failing on two files names both
            why = " | ".join(lines[-3:])
        raise PrepError(f"{' '.join(argv[:5])} exited {proc.returncode}: {why}")
    return proc


def checkout_tree(git_dir: Path, treeish: str, dest: Path, prefix: str | None = None,
                   paths: list[str] | None = None) -> None:
    """``treeish`` (only ``paths`` of it, if given) written into ``dest`` (under ``prefix``) through a
    throwaway index, with no user or system git configuration and no line-ending conversion: the
    same bytes on every host. Unlike ``git archive``, ``export-ignore`` drops no tracked file and
    ``export-subst`` rewrites none."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**_git_env(SNAPSHOT_AUTHOR), "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git = ["git", "-C", str(git_dir), f"--work-tree={dest.resolve()}", "--no-replace-objects",
               "-c", "core.autocrlf=false", "-c", "core.eol=lf"]
        _run([*git, "read-tree", *([f"--prefix={prefix}/"] if prefix else []), treeish], env=env)
        _run([*git, "checkout-index", "-f", *(["--", *paths] if paths is not None else ["-a"])], env=env)
