# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Repository sources: a working tree, or a commit in a cached clone.

A source spec is either a local path (``/src/oneDAL``), a local path pinned to
a revision (``/src/oneDAL@a492e703``), or a remote URL pinned to a revision
(``https://github.com/uxlfoundation/oneDAL@a492e703``). Remote sources are
cloned once, bare and blob-less, into a cache directory and reused; the
revision is fetched on demand. Both kinds are read through the same
:class:`RepoTree` interface, so manifest validation never needs a checkout.
"""

from __future__ import annotations

import hashlib
import logging
import errno
import os
import posixpath
import re
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Protocol

from dokimi import process
from dokimi.repos.links import LinkLoop, _is_link, names_dir, require_dir, walk_links
from dokimi.repos.source_errors import (
    GitNotFoundError,
    LinkLoopError,
    LinkToDirectoryError,
    SourceArgumentError,
    SourceError,
    _NoSuchPath,
    no_git_work_tree,
)
from dokimi.digest import key_bytes
from dokimi.repos.worktree_head import HeadState

# A revision is a SHA, tag or branch (a "/" is allowed: origin/main, refs/heads/x), optionally
# with ^ / ~N suffixes. No leading "-" (so a revision can never be read as a git option);
# _is_rev also refuses "..", "//" and a trailing "/". A "user@host" URL is kept whole by
# _has_location_path, which splits at the last "@" only when what is left is still a location;
# in a remote spec a "/" in the revision needs a ref-like start (_remote_split_ok).
_REV_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/^~-]*$")  # "/" for origin/main, refs/heads/x
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_REMOTE_PREFIXES = ("https://", "ssh://", "file://", "git@")
log = logging.getLogger(__name__)

_GIT_TIMEOUT_S = 1800
_FETCH_TRIES = 3  # a fetch that lost a ref to another run's fetch into the cache is run again
_REF_LOST = ("cannot lock ref", "incorrect old value provided", "reference already exists")  # git's texts for it
READ_MANY_LIMIT = 2 * 1024 * 1024  # bytes; larger files are not text guidance or code to search


@dataclass(frozen=True)
class RepoSource:
    """A parsed source spec. ``rev`` is ``None`` for an unpinned working tree."""

    location: str
    rev: str | None
    remote: bool

    @classmethod
    def parse(cls, spec: str) -> RepoSource:
        spec = spec.strip()
        if not spec or spec.startswith("-"):
            raise SourceError(f"invalid repository source: {spec!r}")
        location, rev = spec, None
        head, sep, tail = spec.rpartition("@")
        # An existing directory is read whole: jenkins ws/job@2/repo, /home/a@corp.com/proj.
        if (sep and head and _is_rev(tail) and _has_location_path(head)
                and (_remote_split_ok(spec, head, tail) if spec.startswith(_REMOTE_PREFIXES)
                     else not Path(spec).is_dir())):
            location, rev = head, tail
        remote = location.startswith(_REMOTE_PREFIXES)
        if location.startswith("http://"):
            raise SourceError("plain http:// sources are refused; use https://")
        if remote and rev is None:
            raise SourceError(f"a remote source must be pinned to a revision: {spec}@<sha>")
        if not remote and not Path(location).is_dir():
            raise SourceError(f"local source is not a directory: {location}")
        return cls(location=location, rev=rev, remote=remote)

    def __str__(self) -> str:
        return self.location if self.rev is None else f"{self.location}@{self.rev}"


class RepoTree(Protocol):
    """Read-only view of one repository snapshot. Paths are POSIX, root-relative."""

    label: str

    def files(self) -> list[str]: ...

    def is_file(self, path: str) -> bool: ...

    def is_dir(self, path: str) -> bool: ...

    def read_text(self, path: str) -> str: ...

    def read_bytes(self, path: str) -> bytes:
        """The file's bytes as stored: no decoding, no newline translation."""
        ...

    def resolve(self, path: str, dirs: bool = False) -> str:
        """The file ``path`` names once symlinks are followed, as in a checkout; ``path`` itself
        if it is not a link. :class:`SourceError` if it escapes the tree, dangles, loops or
        names a directory (with ``dirs``, a link to a directory gives the directory)."""
        ...

    def read_many(self, paths: list[str], max_bytes: int = ...,
                  skipped: dict[str, str] | None = None) -> dict[str, str]:
        """Text of each path, links followed. A path left out (binary, over ``max_bytes``, a link
        that dangles or escapes) is added to ``skipped`` with the reason."""
        ...


class NotRegularFileError(SourceArgumentError):
    """A path that exists but is a FIFO, socket or device, which is never opened (#1272)."""


class WorkTree(HeadState):
    """A directory on disk, read as it is (uncommitted changes included); ``files``, when given, is its listing."""

    def __init__(self, root: str | Path, files: list[str] | None = None):
        self.root = Path(root).resolve()
        self.label = str(self.root)
        self._files: list[str] | None = sorted(files) if files is not None else None
        self.skipped: list[str] = []  # warnings for listed paths left out of ``files()`` because they could not be looked at
        self.skipped_paths: list[str] = []  # those paths, parallel to ``skipped`` (a path may hold ``": "``)
        self.not_regular: list[str] = []  # the paths the plain-directory listing left out: not a file or a link (#1273)
        self.skipped_dirs: set[str] = set()  # the skipped paths that are directories whose content could not be listed

    def _resolve(self, path: str) -> Path:
        """The file ``path`` names, walked as :meth:`GitTree._follow` walks it (#1084): a link whose ``..``
        goes above the root escapes even if it comes back in by the root's own name; an absolute one is
        followed where it lands inside the root."""
        try:
            return walk_links(self.root, path)
        except LinkLoop:
            (self.root / path).resolve()  # Python before 3.13 raises RuntimeError on a loop, as callers expect
            raise

    def _walk_failed(self, exc: OSError) -> None:
        """``os.walk`` could not list a directory: name it in ``skipped``, as for a listed path."""
        rel = os.path.relpath(exc.filename, self.root) if exc.filename else "."
        self._skip(rel.replace(os.sep, "/"), exc)
        self.skipped_dirs.add(self.skipped_paths[-1])

    def _skip(self, path: str, exc: OSError) -> None:
        # not ``exc.strerror``, which follows the locale; "are not counted" is what repo scan reads as incomplete
        why = "Permission denied" if exc.errno in (errno.EACCES, errno.EPERM) else f"{type(exc).__name__}"
        self.skipped.append(f"{path}: {why}; the file and anything it leads to are not counted")
        self.skipped_paths.append(path)

    def check_listable(self) -> None:
        """:class:`SourceArgumentError` if the root cannot be read and searched."""
        if not os.access(self.root, os.R_OK | os.X_OK):
            # #1271: an unsearchable root lists as an empty tree, so its files would read as missing
            raise SourceArgumentError(f"{self.root} cannot be listed: Permission denied")

    def _is_entry(self, path: str) -> bool:
        """Whether a listed path is a file or a link; one that cannot be looked at (a directory above it that
        cannot be searched) is left out and named in ``skipped``."""
        target = self.root / path
        try:  # os.lstat raises on every Python; Path.is_file and Path.is_symlink stop raising on 3.14
            mode = os.lstat(target).st_mode
            return stat.S_ISLNK(mode) or stat.S_ISREG(mode)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError as exc:
            self._skip(path, exc)
            return False

    def _listed(self, path: str) -> bool:
        """:meth:`_is_entry`; a path that is there but is no file or link (a pipe, socket or device) is named in
        ``not_regular`` and ``skipped`` too, so scan, budget and inspect report it (#1272, #1271)."""
        seen = len(self.skipped)
        if self._is_entry(path):
            return True
        if len(self.skipped) == seen and os.path.lexists(self.root / path) and not (self.root / path).is_dir():
            # one that could not be looked at is in ``skipped``; a directory (a submodule) is no pipe
            self.not_regular.append(path)
            self.skipped.append(f"{path}: not a regular file; the file and anything it leads to are not counted")
            self.skipped_paths.append(path)
        return False

    def _inside_git_work_tree(self) -> bool:
        try:
            return _git(self.root, "rev-parse", "--is-inside-work-tree", check=False).strip() == "true"
        except GitNotFoundError:  # no git on PATH: a root with no .git above it is no working tree, any other is refused
            return no_git_work_tree(self.root)

    def files(self) -> list[str]:
        """Every file, or inside a git working tree the files git would show: tracked or not ignored.
        A listed path that cannot be looked at (an unsearchable directory above it) is left out and named in ``skipped``.

        The root may be a subdirectory of the working tree; ``ls-files -C`` lists paths relative to it.
        """
        if self._files is None:
            self.check_listable()
        if self._files is None and self._inside_git_work_tree():
            listed = _git_entries(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                                  check=False, warn=True)
            if listed:  # a link is an entry even when it dangles or names a directory, as in git
                self._files = sorted({p for p in dict.fromkeys(listed) if self._listed(p)})
        if self._files is None:
            out: list[str] = []
            for dirpath, dirnames, filenames in os.walk(self.root, onerror=self._walk_failed):
                dirnames[:] = [d for d in dirnames if d != ".git"]
                rel = Path(dirpath).relative_to(self.root)
                # A link to a directory is an entry, as in git, though walk lists it as a directory.
                links = [d for d in dirnames if (Path(dirpath) / d).is_symlink()]
                # A FIFO, socket or device is no file to read (a read of a FIFO with no writer blocks), as in git (#1273).
                paths = [(rel / name).as_posix().removeprefix("./") for name in filenames]
                out.extend(p for p in paths if self._listed(p))
                out.extend((rel / name).as_posix() for name in links)
            self._files = sorted(p.removeprefix("./") for p in out)
        return self._files

    def is_file(self, path: str) -> bool:
        try:
            return self._resolve(path).is_file()
        except (LinkLoop, _NoSuchPath, RuntimeError):  # RuntimeError: a loop, before Python 3.13 (see ``_resolve``)
            return False

    def is_dir(self, path: str) -> bool:
        try:
            return self._resolve(path).is_dir()
        except (LinkLoop, _NoSuchPath):
            return False

    def _loop_checked(self, path: str) -> Path:
        """:meth:`_resolve`, with a link loop (RuntimeError before Python 3.13, ELOOP after) as :class:`LinkLoopError`,
        so `repo budget` names it (#1331); any other OSError is a :class:`SourceArgumentError` with its own cause."""
        try:
            return self._resolve(path)
        except RuntimeError as exc:
            raise LinkLoopError(f"too many levels of symbolic links: {path}") from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise LinkLoopError(f"too many levels of symbolic links: {path}") from exc
            raise SourceArgumentError(f"{path}: {exc.strerror or exc}") from exc

    def _readable(self, path: str) -> Path:
        """The file ``path`` names; :class:`NotRegularFileError` if it is a FIFO, socket or device, as opening a
        FIFO waits for a writer (#1272). A directory is a :class:`SourceArgumentError` (#1271), and a link to one is
        :class:`LinkToDirectoryError` (#1331)."""
        target = self._loop_checked(path)
        try:
            mode = os.stat(target).st_mode
        except OSError:
            return target  # the open reports it
        if not stat.S_ISREG(mode) and not stat.S_ISDIR(mode):
            raise NotRegularFileError(f"{path} is not a regular file (#1272: opening a FIFO waits for a writer)")
        if stat.S_ISDIR(mode) and _is_link(self.root / path):  # a symlink or a junction, as GitTree.resolve names it (#1331)
            raise LinkToDirectoryError(f"{path} links to a directory: {target.relative_to(self.root).as_posix()}")
        if stat.S_ISDIR(mode):
            raise SourceArgumentError(f"{path} is a directory")  # #1271: not an IsADirectoryError traceback
        return target

    def read_text(self, path: str) -> str:
        return self._readable(path).read_text(encoding="utf-8")

    def read_bytes(self, path: str) -> bytes:
        return self._readable(path).read_bytes()

    def resolve(self, path: str, dirs: bool = False) -> str:
        target = self._loop_checked(path)
        try:  # os.stat raises on every Python, where Path.is_dir stops raising on 3.14 (#1271)
            mode: int | None = os.stat(target).st_mode
        except (FileNotFoundError, NotADirectoryError):
            mode = None
        except OSError as exc:  # a directory above the target that cannot be searched
            raise SourceArgumentError(f"{path} cannot be read: {exc.strerror or type(exc).__name__}") from exc
        rel = target.relative_to(self.root).as_posix()
        if mode is not None and stat.S_ISDIR(mode):
            if dirs:
                return rel
            if _is_link(self.root / path) or rel != path:
                raise LinkToDirectoryError(f"{path} links to a directory: {rel}")
            raise SourceArgumentError(f"{path} is a directory")  # #1271: no link involved
        if mode is None:
            raise SourceArgumentError(f"{path} links to nothing: {rel}")
        if not stat.S_ISREG(mode):  # a FIFO, socket or device: present, but not a file to read (#1272)
            raise NotRegularFileError(f"{path} is not a regular file" + (f": {rel}" if rel != path else ""))
        return rel

    def read_many(self, paths: list[str], max_bytes: int = READ_MANY_LIMIT,
                  skipped: dict[str, str] | None = None) -> dict[str, str]:
        out = {}
        skipped = {} if skipped is None else skipped
        for path in paths:
            try:
                target = self.root / self.resolve(path)
                size = target.stat().st_size
                if size > max_bytes:
                    skipped[path] = _too_big(size, max_bytes)
                elif (text := _text(target.read_bytes())) is None:
                    skipped[path] = "binary (a NUL byte)"
                else:
                    out[path] = text
            except (OSError, SourceError) as exc:
                skipped[path] = str(exc)
        return out


class GitTree:
    """One commit of a git repository, read with ``git ls-tree`` / ``git show``."""

    head: str | None = None  # ``sha`` names the commit, and a commit is never dirty
    dirty: bool | None = None

    def __init__(self, git_dir: str | Path, sha: str, label: str | None = None):
        self.git_dir = Path(git_dir)
        self.sha = sha
        self.label = label or f"{self.git_dir}@{sha[:12]}"
        self._files: list[str] = []
        self._listed = False
        self._dirs: set[str] | None = None
        self._symlinks: set[str] = set()
        self._gitlinks: set[str] = set()

    def files(self) -> list[str]:
        self._list()
        return self._files

    def _list(self) -> None:
        """One ``ls-tree -r -z`` gives the files, the symlinks and the gitlinks."""
        if self._listed:
            return
        files, links, gitlinks = [], set(), set()
        for entry in _git_entries(self.git_dir, "ls-tree", "-r", "-z", self.sha, warn=True):
            meta, _, path = entry.partition("\t")
            if meta.startswith("160000 "):
                gitlinks.add(path)  # a checkout holds a directory there, not a file
                continue
            files.append(path)
            if meta.startswith("120000 "):
                links.add(path)
        self._files, self._symlinks, self._gitlinks = sorted(files), links, gitlinks
        self._listed = True

    def gitlinks(self) -> set[str]:
        """The paths the snapshot holds as submodules (mode 160000): directories in a checkout."""
        self._list()
        return set(self._gitlinks)

    def _dir_set(self) -> set[str]:
        if self._dirs is None:
            dirs: set[str] = set()
            self._list()
            for path in [*self._files, *self._gitlinks]:
                dirs.update(str(parent) for parent in PurePosixPath(path).parents)
            self._dirs = dirs | self._gitlinks  # a submodule is an empty directory in a checkout
        return self._dirs

    def is_file(self, path: str) -> bool:
        try:
            return self._follow(path) in set(self.files())  # a link counts by where it ends (#1300)
        except _NoSuchPath:
            return False

    def is_dir(self, path: str) -> bool:
        try:
            return self._follow(path, follow_last=False) in self._dir_set()
        except _NoSuchPath:
            return False

    def _links(self) -> set[str]:
        self._list()
        return self._symlinks

    def read_text(self, path: str) -> str:
        """The file's text; a symlink is followed, as it is in a checkout."""
        return _git(self.git_dir, "show", f"{self.sha}:{self.resolve(path)}")

    def read_bytes(self, path: str) -> bytes:
        """The file's bytes as stored; a symlink is followed."""
        return _run_git(self.git_dir, ["show", f"{self.sha}:{self.resolve(path)}"], None, True).stdout_bytes

    def _link_text(self, here: str) -> str:
        try:
            return _git(self.git_dir, "show", f"{self.sha}:{here}")
        except UnicodeDecodeError as exc:  # a link whose text is not UTF-8 cannot be followed or named (#1272)
            raise SourceArgumentError(f"link text is not UTF-8: {here}") from exc

    def _follow(self, path: str, follow_last: bool = True) -> str:
        """The tree path ``path`` names, walked one component at a time: a ``..`` after a link goes up from the
        link's target, as in a checkout. :class:`SourceArgumentError` if it leaves the tree or loops; a ``..``
        after a directory the tree does not have is not a path (ENOENT in a checkout)."""
        if posixpath.isabs(path):
            raise SourceArgumentError(f"path escapes the repository: {path}")
        links = self._links()
        pending: list[tuple[str, str | None]] = [(part, None) for part in path.split("/")]  # (component, the link it came from)
        walked: list[str] = []
        hops = 0
        need_dir = False  # a link text ending in "/" names a directory: a file there is ENOTDIR in a checkout (#1272)
        while pending:
            part, via = pending.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                if not walked:
                    raise SourceArgumentError(f"path escapes the repository: {via or path}")
                if "/".join(walked) not in self._dir_set():
                    raise _NoSuchPath(f"no such path in {self.sha[:12]}: {path}")
                walked.pop()
                continue
            walked.append(part)
            here = "/".join(walked)
            if here not in links or (not pending and not follow_last):
                continue
            text = self._link_text(here)
            need_dir = names_dir(need_dir, text, [piece for piece, _ in pending])
            if posixpath.isabs(text):
                raise SourceArgumentError(f"path escapes the repository: {here} -> {text}")
            hops += 1
            if hops > 40:  # ELOOP as in a checkout; typed so `repo budget` names it (#1331)
                raise LinkLoopError(f"too many levels of symbolic links: {path}")
            walked.pop()
            pending = [(piece, f"{here} -> {text}") for piece in text.split("/")] + pending
        require_dir(need_dir, lambda: "/".join(walked) in self._dir_set(), path, walked)
        return "/".join(walked) or "."

    def resolve(self, path: str, dirs: bool = False) -> str:
        start = posixpath.normpath(path)  # only to tell a plain path from one that went through a link
        real = self._follow(path)
        if real in self._dir_set() and dirs:
            return real
        if real in self._dir_set():
            if real != start:  # typed so `repo budget` says "links to a directory" (#1331)
                raise LinkToDirectoryError(f"{start} links to a directory: {real}")
            raise SourceArgumentError(f"{real} is a directory")  # unchanged message of the old conditional (#1331)
        if real != start and real not in self.files():
            raise SourceArgumentError(f"{start} links to nothing: {real}")
        return real

    def read_many(self, paths: list[str], max_bytes: int = READ_MANY_LIMIT,
                  skipped: dict[str, str] | None = None) -> dict[str, str]:
        """Read in one ``git cat-file --batch``; in a blob-less clone the missing blobs are
        fetched first in one request, not one by one."""
        skipped = {} if skipped is None else skipped
        # No `-l`: listing sizes makes git fetch every missing blob of a partial clone, one by one.
        oid_of: dict[str, str] = {}
        for entry in _git_entries(self.git_dir, "ls-tree", "-r", "-z", self.sha):
            meta, _, path = entry.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == "blob":
                oid_of[path] = parts[2]
        by_oid: dict[str, list[str]] = {}  # oid -> requested paths (identical files and links share one blob)
        for requested in dict.fromkeys(paths):
            try:
                real = self.resolve(requested)
            except SourceError as exc:
                skipped[requested] = str(exc)
                continue
            if real not in oid_of:
                skipped[requested] = f"not a file in {self.sha[:12]}: {real}"
                continue
            by_oid.setdefault(oid_of[real], []).append(requested)
        if not by_oid:
            return {}
        _prefetch(self.git_dir, self.sha, set(by_oid))
        sizes = _git_bytes(self.git_dir, ["cat-file", "--batch-check"], "".join(f"{o}\n" for o in by_oid).encode(errors="replace"))
        blobs = {}
        for line in sizes.decode().splitlines():
            oid, _, rest = line.partition(" ")
            kind, _, size = rest.partition(" ")
            if kind == "blob" and size.isdigit() and int(size) <= max_bytes:
                blobs[oid] = by_oid[oid]
            elif oid in by_oid:
                reason = _too_big(int(size), max_bytes) if size.isdigit() else f"blob {oid} {rest or 'missing'}"
                skipped.update(dict.fromkeys(by_oid[oid], reason))
        if not blobs:
            return {}
        data = _git_bytes(self.git_dir, ["cat-file", "--batch"], "".join(f"{o}\n" for o in blobs).encode(errors="replace"))
        out, pos = {}, 0
        while pos < len(data):
            end = data.index(b"\n", pos)
            header = data[pos:end].decode().split()
            if len(header) != 3:  # "<oid> missing"
                skipped.update(dict.fromkeys(blobs.get(header[0], []), f"blob {header[0]} missing"))
                pos = end + 1
                continue
            oid, kind, size = header
            body = data[end + 1:end + 1 + int(size)]
            pos = end + 1 + int(size) + 1
            text = _text(body) if kind == "blob" else None
            if text is not None:
                out.update(dict.fromkeys(blobs[oid], text))
            else:
                skipped.update(dict.fromkeys(blobs[oid], "binary (a NUL byte)"))
        return out


def _too_big(size: int, limit: int) -> str:
    return f"{size} bytes, over the {limit // (1024 * 1024)} MB read limit"


def _text(data: bytes) -> str | None:
    """``data`` as UTF-8 text, or ``None`` for a binary file (a NUL byte, as git decides)."""
    if b"\0" in data[:8000]:
        return None
    return data.decode("utf-8", "replace")


def _prefetch(git_dir: Path, sha: str, oids: set[str]) -> None:
    """Fetch the missing ``oids`` of a partial clone in one request, as git's own lazy fetch does.

    ``rev-list --missing=print`` lists what is absent without fetching it; ``cat-file``
    would fetch each absent object on its own.
    """
    if not _git(git_dir, "config", "--get", "remote.origin.promisor", check=False).strip():
        return
    # Only the "?<oid>" lines are used; a path printed beside an object may not be UTF-8.
    listed = _run_git(git_dir, ["rev-list", "--objects", "--no-walk", "--missing=print", sha], None,
                      True).stdout_bytes.decode("utf-8", "replace")
    absent = [line[1:] for line in listed.splitlines() if line.startswith("?") and line[1:] in oids]
    if absent:
        _git_bytes(git_dir, ["-c", "fetch.negotiationAlgorithm=noop", "fetch", "origin", "--no-tags",
                             "--no-write-fetch-head", "--recurse-submodules=no", "--filter=blob:none",
                             "--stdin"], "".join(f"{o}\n" for o in absent).encode(errors="replace"))


def default_cache_dir() -> Path:
    """Where remote sources are cloned: ``$DOKIMI_REPO_CACHE`` or ~/.cache."""
    env = os.environ.get("DOKIMI_REPO_CACHE")
    return Path(env) if env else Path.home() / ".cache" / "dokimi" / "repos"


def cache_path(url: str, cache_dir: Path) -> Path:
    """Stable per-URL clone directory: readable slug plus a hash of the full URL."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", url.rstrip("/").rsplit("/", 1)[-1]) or "repo"
    digest = hashlib.sha256(key_bytes(url)).hexdigest()[:12]
    return cache_dir / f"{slug.removesuffix('.git')}-{digest}.git"


def check_pinned_root(source: RepoSource) -> None:
    """Refuse a pinned local path that is a subdirectory of a repository (SourceArgumentError); no-op otherwise.

    Cheap, so a command can call it before it reads its input files; ``open_source`` calls it too.
    """
    if not source.remote and source.rev is not None:
        # ls-tree lists paths relative to -C, git show reads them from the root.
        prefix = _git(Path(source.location), "rev-parse", "--show-prefix").strip()
        if prefix:
            raise SourceArgumentError(f"{source.location} is {prefix!r} inside a repository; give its root")


def open_source(source: RepoSource, cache_dir: Path | None = None, refresh: bool = False) -> RepoTree:
    """Return a readable tree for ``source``, cloning or fetching as needed; ``refresh`` re-fetches its refs."""
    if not source.remote:
        if source.rev is None:
            root = Path(source.location)
            # A directory that cannot be searched (mode 444) fails every lookup below it with PermissionError (#1293).
            if os.name != "nt" and root.is_dir() and not os.access(root, os.X_OK):
                raise SourceArgumentError(f"{source.location!r} is a directory that cannot be searched (no execute permission)")
            return WorkTree(source.location)
        check_pinned_root(source)
        sha = resolve_rev(Path(source.location), source.rev)
        return GitTree(Path(source.location), sha, label=f"{source.location}@{sha[:12]}")
    git_dir = ensure_clone(source.location, cache_dir or default_cache_dir())
    assert source.rev is not None  # parse() refuses unpinned remotes
    sha = ensure_rev(git_dir, source.rev, refresh)
    return GitTree(git_dir, sha, label=f"{source.location}@{sha[:12]}")


def base_opener(source: RepoSource, tree: RepoTree) -> Callable[[str], RepoTree] | None:
    """Open other commits of the repository behind ``tree``, such as task bases.

    ``None`` when ``tree`` has no git history to read them from. A remote
    clone fetches a missing commit; a local repository is only read.
    """
    if isinstance(tree, GitTree):
        git_dir = tree.git_dir
    elif isinstance(tree, WorkTree) and (tree.root / ".git").exists():
        git_dir = tree.root
    else:
        return None
    shallow = is_shallow(git_dir)

    def open_base(rev: str) -> RepoTree:
        try:
            sha = ensure_rev(git_dir, rev) if source.remote else resolve_rev(git_dir, rev)
        except SourceError as exc:
            if not shallow:
                raise
            raise SourceError(f"{exc}; the clone is shallow, so the base may only be missing: "
                              "fetch the full history (actions/checkout: fetch-depth: 0)") from exc
        return GitTree(git_dir, sha, label=f"{source.location}@{sha[:12]}")

    return open_base


def is_shallow(git_dir: Path, env: process.Env | None = None) -> bool:
    """Whether ``git_dir`` is a shallow clone, ignoring inherited repository overrides by default."""
    return _git(git_dir, "rev-parse", "--is-shallow-repository", env=env).strip() == "true"


def isolated_git_env() -> dict[str, str]:
    """git with no user or system configuration (hooks, signing, templates, credential helpers) and no
    prompt: of the caller's environment only ``PATH``, ``LANG``, ``TMPDIR`` and ``SYSTEMROOT``."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TMPDIR", "SYSTEMROOT")}
    return {**keep, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
            "HOME": os.devnull}


def ensure_clone(url: str, cache_dir: Path) -> Path:
    """Clone ``url`` bare and blob-less into the cache once; return the git dir."""
    git_dir = cache_path(url, cache_dir)
    return clone_once(git_dir, lambda tmp: _git(None, "clone", "--bare", "--filter=blob:none", "--", url, str(tmp)),
                      _GIT_TIMEOUT_S)


def clone_once(git_dir: Path, clone: Callable[[Path], object], timeout_s: float) -> Path:
    """``git_dir``, made by ``clone(<tmp>)`` and a rename unless it has a ``HEAD``. Another process may clone the
    same URL meanwhile: each clones into its own directory, and the one whose rename fails uses the other's.
    ``timeout_s``: the clone's timeout; a partial directory older than that is no live clone's."""
    git_dir.parent.mkdir(parents=True, exist_ok=True)
    _sweep_stale_partials(git_dir, timeout_s)
    if (git_dir / "HEAD").is_file():
        return git_dir
    tmp = git_dir.with_name(f"{git_dir.name}.{os.getpid()}-{os.urandom(3).hex()}.partial")
    try:
        clone(tmp)
        try:
            tmp.rename(git_dir)
        except OSError:
            if not (git_dir / "HEAD").is_file():
                raise
    finally:
        try:
            _remove_tree(tmp)  # gone when the rename won; after a failed clone or a lost rename, it is ours to remove
        except OSError as exc:  # not raised over the clone's error or the winner's clone; swept once stale
            log.warning("cannot remove the partial clone %s: %s", tmp, exc)
    return git_dir


def _sweep_stale_partials(git_dir: Path, timeout_s: float) -> None:
    """Remove the partial clones of ``git_dir`` older than ``timeout_s``: no live clone's; best effort."""
    for old in git_dir.parent.glob(f"{git_dir.name}.*partial"):
        try:
            if time.time() - old.stat().st_mtime > timeout_s:
                _remove_tree(old)
        except FileNotFoundError:  # another process removed it first
            pass
        except OSError as exc:  # locked or not ours: it is no reason to stop this clone
            log.warning("cannot remove the stale partial clone %s: %s", old, exc)


def _remove_tree(path: Path) -> None:
    """Delete ``path``, also when it holds read-only entries (Git's object files on Windows); raise when it is
    still there, so the caller can say which partial clone is left in the cache."""
    if path.is_symlink():  # a link left at the name: its target is not ours to change
        path.unlink()
        return
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
    except OSError:
        for root, dirs, files in os.walk(path):
            for name in [root, *(os.path.join(root, n) for n in (*dirs, *files))]:
                if os.path.islink(name):  # chmod would follow it out of the cache; its parent's mode is what matters
                    continue
                try:
                    os.chmod(name, 0o700)
                except OSError:
                    pass
        shutil.rmtree(path)


def ensure_rev(git_dir: Path, rev: str, refresh: bool = False) -> str:
    """Resolve ``rev`` in the cached clone; a branch or tag is re-fetched on every call. ``refresh`` also
    re-fetches a hash-shaped name, which may be a branch that moved (a floating suite pin)."""
    base = re.split(r"[\^~]", rev, maxsplit=1)[0]
    if _SHA_RE.match(base) and not refresh:
        try:
            return resolve_rev(git_dir, rev)
        except SourceError:
            pass
        try:
            _git(git_dir, "fetch", "--filter=blob:none", "origin", "--", base)
            return resolve_rev(git_dir, rev)
        except SourceError:
            pass
    _fetch_refs(git_dir)
    try:
        return resolve_rev(git_dir, rev)
    except SourceError as exc:
        if refresh and len(base) in (40, 64) and re.fullmatch(r"[0-9a-f]+", base):  # a full commit on no branch
            try:
                _git(git_dir, "fetch", "--filter=blob:none", "origin", "--", base)
                return resolve_rev(git_dir, rev)
            except SourceError:
                pass
        short = _SHA_RE.match(base) and len(base) < 40
        hint = "; a short SHA on no branch or tag cannot be fetched, give the full SHA" if short else ""
        raise SourceError(f"revision not found in origin: {rev}{hint}") from exc


def _fetch_refs(git_dir: Path) -> None:
    """Fetch every branch and tag. Another run fetching into the same cache at once can take a ref's lock or move
    it first; the fetch is run again then, and finds the refs current."""
    env = process.git_env_unpinned(extra={"LC_ALL": "C"})  # retry matches Git's untranslated error
    for attempt in range(_FETCH_TRIES):
        try:
            _git(git_dir, "fetch", "--filter=blob:none", "origin",
                 "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*", env=env)
            return
        except SourceError as exc:
            if not any(text in str(exc) for text in _REF_LOST) or attempt == _FETCH_TRIES - 1:
                raise
        time.sleep(0.5)


def _has_location_path(head: str) -> bool:
    """False for the head of an unpinned remote URL cut at its ``user@``: ``ssh://git`` in
    ``ssh://git@github.com/o/r.git`` has no path, so the tail is a host and not a revision."""
    for prefix in ("https://", "ssh://", "file://"):
        if head.startswith(prefix):
            return "/" in head[len(prefix):]
    return True


_REMOTE_REV_ROOTS = ("origin", "upstream", "refs", "remotes", "heads", "tags")


def _remote_split_ok(spec: str, head: str, tail: str) -> bool:
    """Whether an ``@`` in a remote spec starts the revision. A remote path may hold an ``@``
    (``file:///tmp/a@b/c``, ``git@host/o/r``), so a ``/`` in the tail makes it a revision only
    when it starts like a ref (``origin/main``, ``refs/heads/x``); ``git@host`` needs an ``@``
    left in the head."""
    if spec.startswith("git@") and "@" not in head:
        return False
    return "/" not in tail or tail.split("/", 1)[0] in _REMOTE_REV_ROOTS


def _is_rev(rev: str) -> bool:
    """A revision as a source spec or ``resolve_rev`` takes it: a SHA, tag, branch (``origin/main``,
    ``refs/heads/x``) or ``HEAD~1``. No ``..`` (a range), ``//`` or trailing ``/``."""
    return bool(_REV_RE.match(rev)) and ".." not in rev and "//" not in rev and not rev.endswith("/")


def resolve_rev(git_dir: Path, rev: str, env: process.Env | None = None) -> str:
    """Full commit SHA for ``rev`` in ``git_dir``; raises :class:`SourceError` if unknown.
    The default environment leaves out inherited repository overrides."""
    if not _is_rev(rev):
        raise SourceError(f"invalid revision: {rev!r}")
    return _git(git_dir, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", env=env).strip()


def tree_path(path: str) -> str:
    """The tree-relative form of ``path``; :class:`SourceArgumentError` if it leaves the tree, as in ``WorkTree``."""
    inside = posixpath.normpath(path)
    if posixpath.isabs(inside) or inside == ".." or inside.startswith("../"):
        raise SourceArgumentError(f"path escapes the repository: {path}")
    return PurePosixPath(inside).as_posix().removeprefix("./").rstrip("/") or "."


def _git(git_dir: Path | None, *args: str, check: bool = True, env: process.Env | None = None) -> str:
    raw = _run_git(git_dir, list(args), None, check, env).stdout_bytes
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")  # strict, as a blob read always was


def _git_entries(git_dir: Path, *args: str, check: bool = True, warn: bool = False) -> list[str]:
    """The entries of a ``-z`` listing. A file name that is not UTF-8 cannot be named in a
    report, so its entry is left out, with a warning on stderr when ``warn`` is set."""
    out = []
    for entry in _run_git(git_dir, list(args), None, check).stdout_bytes.split(b"\0"):
        try:
            out.append(entry.decode("utf-8"))
        except UnicodeDecodeError:
            if warn:
                name = entry.partition(b"\t")[2] if args[0] == "ls-tree" and "--name-only" not in args else entry
                print(f"warning: skipped a file name that is not UTF-8: {name!r}", file=sys.stderr)
    return [e for e in out if e]


def _git_bytes(git_dir: Path, args: list[str], stdin: bytes) -> bytes:
    """``git -C git_dir *args`` with binary stdin and stdout."""
    return _run_git(git_dir, args, stdin, True).stdout_bytes


def _run_git(git_dir: Path | None, args: list[str], stdin: bytes | None, check: bool,
             env: process.Env | None = None) -> process.Completed:
    # core.fsmonitor=false: a repository's own config must not run a command when it is read.
    where = ["-c", "core.fsmonitor=false"] + (["-C", str(git_dir)] if git_dir is not None else [])
    policy = env if env is not None else process.git_env_unpinned()
    try:
        proc = process.git(*where, *args, input=stdin, timeout=_GIT_TIMEOUT_S, env=policy)
    except OSError as exc:
        raise (GitNotFoundError if isinstance(exc, FileNotFoundError) else SourceError)(f"git {args[0]} failed: {exc}") from exc
    if proc.timed_out:
        raise SourceError(f"git {args[0]} failed: timed out after {_GIT_TIMEOUT_S} seconds")
    if proc.returncode != 0 and check:
        raise SourceError(f"git {args[0]} failed: {process.git_failure(proc)}")
    return proc
