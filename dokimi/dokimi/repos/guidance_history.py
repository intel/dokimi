# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The guidance history of a ``guidance:rev:<rev>`` arm, for its ``meta.json`` ``arm_rev`` (contract §3).

A replay task's answer is public from its ``public_at`` (§4.6); a guidance commit made after it may
encode that review. :func:`arm_rev_history` records what a reader needs to check that: the commit
that last touched each guidance file at the revision, and the newest commits that touch a guidance
path, each with its author and committer date. The flag reads the committer date: ``git commit
--amend`` and a rebase keep the author date (https://github.com/intel/dokimi/issues/290). A path
under the manifest's ``eval_dir`` is not guidance, as the arm installs none of them.
:func:`record_imports` records which files' ``@`` import chains reach a guidance file the arm wrote,
read in the workspace the agent gets (the review patch applied, ignored files listed), so ``repo compare`` applies a nested file where its importers apply (§9).

The history is one ``git log -z --raw`` over the revision, filtered with :func:`~.guidance_globs.matches_guidance`.
``-z`` ends every field with a NUL, and each file the commit touched is a ``:``-led status record
followed by its one path, so a subject or a path, whatever it holds, cannot pass for the other.
Git cuts a subject at a NUL (``git commit`` refuses one), so a subject is one field. The output is
split on NUL as bytes and each field then decoded on its own, so a ``\\r`` in a subject or a path stays one:
a subject as UTF-8 (``--encoding=UTF-8``; a byte that is not UTF-8 becomes U+FFFD), a path as
:func:`dokimi.process_io.path_text` does, which keeps a non-UTF-8 byte on POSIX, so it matches the file the arm installs.
A date is git's ``%aI`` / ``%cI`` with a UTC offset written ``Z``, which git 2.51 prints and older git
(2.43) prints as ``+00:00``. The history is read once per git dir, revision, globs, ``eval_dir`` and
links in a process, also when cells of the arm prepare at once: every cell asks the same. The read
covers every commit reachable from the revision and every path each one touched, so its cost grows
with the history: for 42,000 commits, about a second of ``git log`` (some 20-30 MB) and a fraction of
one to parse it, the globs matched once per distinct path; the other cells of the arm wait. A key of the
repository's own config that changes what the log prints (as checked with git 2.51) is overridden by
a flag (:data:`_PINNED`). A shallow git dir is refused: its history stops at the boundary commit, so
it would name a later commit as the last to touch a file.

The arm installs a guidance link (``AGENTS.md -> docs/current -> GUIDE.md``) as the bytes of the file
it resolves to, so a commit that touches any path of its chain, an intermediate link or that file,
counts for the link's path, whether or not a glob matches that path.

A merge counts when its own result changes a guidance path against every parent
(``--diff-merges=dense-combined``): a conflict resolution, an edit made in the merge, or a clean
merge that joins its parents' edits to different parts of one file. A merge that takes a file as
one parent has it does not: the commits it merged count.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

from dokimi import process
from dokimi.process_io import path_text

from .budget import imported_by
from .errors import PrepError
from .harness_profile import PROFILE_DIR, HarnessProfile, load_profile
from .guidance_globs import GuidanceGlobs, matches_guidance
from .manifest import is_within
from .source import SourceError, WorkTree, is_shallow, isolated_git_env

#: At most this many commits in ``guidance_commits``; ``guidance_latest`` is not capped
GUIDANCE_COMMITS_CAP = 200
_GIT_TIMEOUT_S = 1800.0
_FORMAT = "--format=%H%x00%aI%x00%cI%x00%s"  # with -z, a NUL ends the subject too
_COMMIT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")  # SHA-1 or SHA-256
#: Each overrides a key of the repository's config that changes the output (git 2.51)
_PINNED = (
    "--no-show-signature",  # log.showSignature: verification text outside the fields
    "--root",  # log.showRoot=false: the root commit with no files
    "--encoding=UTF-8",  # i18n.logOutputEncoding: a subject re-encoded, in UTF-16 with NULs
    "--ignore-submodules=none",  # diff.ignoreSubmodules=all: no commit that adds or moves a gitlink
)

_Links = tuple[tuple[str, tuple[str, ...]], ...]  # (link path, the paths it resolves through), sorted


@dataclass(frozen=True)
class _Commit:
    sha: str
    authored: str
    committed: str
    subject: str
    paths: tuple[str, ...]  # the guidance paths it touched

    def dates(self) -> dict[str, str]:
        return {"sha": self.sha, "authored": self.authored, "committed": self.committed}


def arm_rev_history(git_dir: Path, globs: tuple[str, ...], eval_dir: str, sha: str, files: list[str],
                    links: dict[str, list[str]]) -> dict[str, Any]:
    """``guidance_latest`` for each of ``files`` (the guidance at ``sha``; ``links`` maps those that
    are links to every path they resolve through, the file they resolve to last), ``guidance_commits``
    (newest first by committer date, at most :data:`GUIDANCE_COMMITS_CAP`) and
    ``guidance_commits_truncated``. A path under ``eval_dir`` is not guidance: the arm installs none."""
    commits = _guidance_commits(git_dir, sha, globs, eval_dir, tuple(sorted((k, tuple(v)) for k, v in links.items())))
    latest: dict[str, dict[str, str]] = {}
    for c in commits:  # newest first: the first commit naming a file is its latest
        for path in c.paths:
            latest.setdefault(path, c.dates())
    return {"guidance_latest": {p: latest[p] for p in sorted(files) if p in latest},
            "guidance_commits": [{**c.dates(), "subject": c.subject} for c in commits[:GUIDANCE_COMMITS_CAP]],
            "guidance_commits_truncated": len(commits) > GUIDANCE_COMMITS_CAP}


def guidance_imported_by(ws: Path, files: list[str], profile: HarnessProfile | None,
                         listed: list[str] | None = None) -> dict[str, list[str]]:
    """``guidance_imported_by``: each of ``files`` (the guidance the arm wrote into ``ws``) that another guidance
    file of ``ws`` imports, with the files whose ``@`` import chains reach it (:func:`~.budget.imported_by`), read
    by ``profile``'s rules; with no profile, by Claude Code's, which follows imports. ``listed`` is the paths ``ws``
    holds (by default, :meth:`~.source.WorkTree.files`)."""
    p = profile or load_profile(PROFILE_DIR / "claude-code.yaml")
    return imported_by(WorkTree(ws, listed), files, p.guidance_names, p.import_max_depth, p.reads_claude_rules,
                       claude_displaces_agents=p.claude_displaces_agents, follow_imports=p.follows_imports)


def record_imports(arm_meta: dict[str, Any], ws: Path, arm_files: list[str], profile: HarnessProfile | None,
                   listed: Callable[[], list[str]]) -> None:
    """Add ``guidance_imported_by`` to a pinned revision's ``arm_rev``, read in ``ws`` as the agent gets it: after
    the review patch and the skills, among ``listed()``, every path it holds, those a ``.gitignore`` ignores too."""
    if (rev := arm_meta.get("arm_rev")) is not None:
        wrote = sorted(set(arm_files) - set(rev["removed"]))  # arm_files: what the arm wrote and what it removed
        rev["guidance_imported_by"] = guidance_imported_by(ws, wrote, profile, listed())


_key_locks: dict[tuple[Any, ...], threading.Lock] = {}
_key_locks_guard = threading.Lock()


def _guidance_commits(git_dir: Path, sha: str, globs: tuple[str, ...], eval_dir: str,
                      links: _Links) -> tuple[_Commit, ...]:
    """:func:`_read_guidance_commits`, one thread per key at a time: a cell that asks while another
    cell reads the same history waits for that read and takes its answer from the cache."""
    left_out = globs.exclusion_key() if isinstance(globs, GuidanceGlobs) else ()  # equal globs can select differently
    key = (git_dir, sha, tuple(globs), eval_dir, links, left_out)
    with _key_locks_guard:
        lock = _key_locks.setdefault(key, threading.Lock())
    with lock:
        return _read_guidance_commits(*key)


@lru_cache(maxsize=64)
def _read_guidance_commits(git_dir: Path, sha: str, plain: tuple[str, ...], eval_dir: str,
                           links: _Links, left_out: tuple[tuple[str, tuple[str, ...]], ...]) -> tuple[_Commit, ...]:
    """The commits reachable from ``sha`` that touch a path the globs (``plain``, less the names ``left_out``)
    select outside ``eval_dir`` or a path a link of ``links`` resolves through, newest first by committer date."""
    globs = GuidanceGlobs.from_key(plain, left_out)
    linked: dict[str, list[str]] = {}
    for link, chain in links:
        for path in chain:
            linked.setdefault(path, []).append(link)
    _refuse_shallow(git_dir)
    found = []
    # once per distinct path: a path recurs in many commits, and match_glob builds its pattern on every call
    counts_for = cache(lambda p: _counts_for(p, globs, eval_dir, linked))
    for (commit, authored, committed, subject), touched in _parse_log(_git_log(git_dir, sha)):
        paths = tuple(dict.fromkeys(g for p in touched for g in counts_for(p)))
        if paths:
            found.append(_Commit(commit, authored, committed, subject, paths))
    # stable: commits with one committer date keep git's order
    return tuple(sorted(found, key=lambda c: datetime.fromisoformat(c.committed), reverse=True))


def _counts_for(path: str, globs: tuple[str, ...], eval_dir: str, linked: dict[str, list[str]]) -> list[str]:
    """The guidance paths a change to ``path`` counts for: itself when a glob matches it outside ``eval_dir``
    (as :func:`~.workspace._guidance_at` lists them), and each link through it (no chain reaches into
    ``eval_dir``: :func:`~.workspace._link_chain` refuses one)."""
    own = not is_within(path, eval_dir) and matches_guidance(globs, path)
    return ([path] if own else []) + linked.get(path, [])


def _parse_log(out: bytes) -> list[tuple[tuple[str, str, str, str], list[str]]]:
    """Each commit of :func:`_git_log`'s output as ``((sha, authored, committed, subject), paths)``.
    A field that starts with ``:`` (after the newline that ends a header) is a status record, and the
    field after it is its path; a path is never read as a header. Any other non-empty field starts a
    header of four fields; an empty one ends a merge's header, and the output. Each field is decoded
    on its own, after the split: no ``\\r`` is turned into a newline. A path is decoded as
    :func:`dokimi.process_io.path_text` does, so it is the key the arm's file list uses; a header field as text."""
    fields = iter(out.split(b"\0"))
    commits: list[tuple[tuple[str, str, str, str], list[str]]] = []
    for field in fields:
        if field.lstrip(b"\n").startswith(b":") and commits:
            commits[-1][1].append(path_text(next(fields, b"")))
        elif field:
            commits.append((_header(field, fields), []))
    return commits


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _header(sha_raw: bytes, fields: Iterator[bytes]) -> tuple[str, str, str, str]:
    sha = _text(sha_raw)
    authored, committed, subject = (_text(next(fields, b"")) for _ in range(3))
    if not _COMMIT_ID.fullmatch(sha):
        raise PrepError(f"git log: a commit starts with {sha[:60]!r}, not a commit id")
    return sha, _utc_as_z(authored), _utc_as_z(committed), subject


def _utc_as_z(date: str) -> str:
    """A strict ISO 8601 date of git's with a UTC offset as ``Z``, whichever form the git that printed it uses."""
    return date.removesuffix("+00:00") + "Z" if date.endswith("+00:00") else date


def _refuse_shallow(git_dir: Path) -> None:
    try:  # in the log's own environment: a caller's GIT_DIR would answer for another repository
        shallow = is_shallow(git_dir, _env())
    except SourceError as exc:
        raise PrepError(str(exc)) from exc
    if shallow:
        raise PrepError(f"{git_dir} is a shallow clone: the guidance history of a guidance:rev: arm needs its full "
                        "history (git fetch --unshallow)")


def _git_log(git_dir: Path, sha: str) -> bytes:
    """Every commit reachable from ``sha`` with its dates, subject and the paths it touched; a merge
    with the paths its result changes against every parent."""
    return _git(git_dir, f"log {sha[:12]}", "log", "-z", "--raw", "--no-abbrev", "--no-renames",
                "--diff-merges=dense-combined", *_PINNED, _FORMAT, sha, "--")


def _git(git_dir: Path, what: str, *args: str) -> bytes:
    """The stdout of ``git -C git_dir *args`` as bytes, with no system or global config; ``what`` names it in an error."""
    done = process.git("-C", str(git_dir), *args, timeout=_GIT_TIMEOUT_S, env=_env())
    if done.timed_out:
        raise PrepError(f"git {what}: timed out after {_GIT_TIMEOUT_S:.0f} seconds")
    if done.returncode:
        raise PrepError(f"git {what} exited {done.returncode}: {process.git_failure(done)}")
    return done.stdout_bytes


def _env() -> process.Env:
    """git's environment for the history: :func:`~.source.isolated_git_env`, as the arm's own reads have it."""
    return process.Env.only((), isolated_git_env())
