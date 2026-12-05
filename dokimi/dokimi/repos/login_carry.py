# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``--carry-login``: let an isolated harness run use the operator's own sign-in, and nothing else of theirs.

A probe gives the harness a fresh config dir (CODEX_HOME, CLAUDE_CONFIG_DIR) so the operator's settings, skills
and memory cannot reach it. A Codex sign-in (``codex login``) lives in that dir as ``auth.json``, so an isolated run
has no bearer and every call fails 401. Carrying the login copies only that file into the run's own config dir; for
Claude Code it forwards ``CLAUDE_CODE_OAUTH_TOKEN`` (``claude setup-token``). The run records which it was.
"""

from __future__ import annotations

import dataclasses
import contextlib
import hashlib
import os
import stat
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

HarnessProfile = Any  # harness_profile.HarnessProfile, which imports this module


class LoginError(ValueError):
    """A login --carry-login cannot carry: none known for the harness, none signed in, or one that cannot be used."""


# config_dir_env -> (the login file in it, the dir the harness uses when the variable is unset, under HOME)
LOGIN_FILES = {"CODEX_HOME": ("auth.json", ".codex")}
# config_dir_env -> the variables that hold a login, forwarded as they are
LOGIN_ENV = {"CLAUDE_CONFIG_DIR": ("CLAUDE_CODE_OAUTH_TOKEN",)}
# config_dir_env -> the variables that win over the carried login when the profile forwards them and they are set
OVERRIDES = {"CODEX_HOME": ("CODEX_API_KEY",),
             "CLAUDE_CONFIG_DIR": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
                                   "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")}
CARRIED = "login carried, settings not"
ISOLATED = "isolated: a fresh config dir; only the profile's env_allow variables are passed"


def login_source(profile: HarnessProfile, environ: Mapping[str, str] | None = None) -> Path | None:
    """The operator's login file for ``profile`` (``$CODEX_HOME/auth.json``, else ``~/.codex/auth.json``), or None
    for a profile whose login is not a file."""
    spec = LOGIN_FILES.get(profile.config_dir_env or "")
    if spec is None:
        return None
    environ = os.environ if environ is None else environ
    own = environ.get(profile.config_dir_env or "")
    home = Path(own) if own else Path(environ.get("HOME") or Path.home()) / spec[1]
    return home / spec[0]


def with_login(profile: HarnessProfile, environ: Mapping[str, str] | None = None) -> HarnessProfile:
    """``profile`` set to carry the login; a LoginError when it has no known login, the login is missing or unreadable,
    or a credential that wins over it is forwarded too."""
    environ = os.environ if environ is None else environ
    names = LOGIN_ENV.get(profile.config_dir_env or "", ())
    source = login_source(profile, environ)
    if source is None and not names:
        raise LoginError(f"--carry-login: {profile.name} has no known login to carry "
                           f"(config dir {profile.config_dir_env or 'none'})")
    if source is not None and not source.is_file():
        raise LoginError(f"--carry-login: no {profile.name} login at {source} (sign in with the harness first)")
    if source is not None:
        try:
            source.open("rb").close()
        except OSError as exc:
            raise LoginError(f"--carry-login: cannot read the {profile.name} login {source}: {exc.strerror}") from exc
    winners = [n for n in OVERRIDES.get(profile.config_dir_env or "", ())
               if (n in profile.env_allow and environ.get(n)) or profile.env_set.get(n)]  # env_set wins over a forward
    if winners:
        raise LoginError(f"--carry-login: {', '.join(winners)} is set (in the environment or the profile's env_set) and wins over the {profile.name} login, so the "
                         f"run would not use it; unset it, or run without --carry-login")
    if names and not any(environ.get(n) for n in names):
        raise LoginError(f"--carry-login: {profile.name} carries {', '.join(names)}, which is not set")
    return dataclasses.replace(profile, carry_login=True)


def login_env_names(profile: HarnessProfile) -> tuple[str, ...]:
    """The variables forwarded on top of ``env_allow`` when the profile carries the login."""
    return LOGIN_ENV.get(profile.config_dir_env or "", ()) if profile.carry_login else ()


_COPIED: dict[Path, tuple[Path, str]] = {}  # copy -> (its source, the source's digest when copied)
_LOCK = threading.Lock()


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _read_regular(path: Path) -> bytes | None:
    """The bytes of a regular file at ``path``, else None for a missing file, a link or anything not a regular file:
    the run's config dir is writable by the container, so a link there must not make the host read another file.
    A file that exists but cannot be read raises OSError, so a lost refresh is reported, not skipped.

    The link is refused by ``lstat`` first (``O_NOFOLLOW`` does not exist on Windows), then the opened file must be
    the one ``lstat`` saw."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        after = os.fstat(handle.fileno())
        if not stat.S_ISREG(after.st_mode) or (before.st_ino and after.st_ino and before.st_ino != after.st_ino):
            return None
        return handle.read()


def _write_private(target: Path, data: bytes) -> None:
    """``data`` at ``target``, born 0600 and put in place atomically; replace never follows a symlink at the target."""
    temp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.unlink(missing_ok=True)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def _source_lock(source: Path) -> Iterator[None]:
    """An exclusive lock across processes on ``source``, held through a sidecar file next to it (the login file itself is
    replaced atomically, so a lock on it would not last). It makes the compare of the source's digest and the
    write-back one step against another ``dokimi`` run refreshing the same login."""
    fd = os.open(source.with_name(f".{source.name}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]  # retries for about 10 s, then raises
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
    finally:
        os.close(fd)


def copy_login(profile: HarnessProfile, config_dir: Path, environ: Mapping[str, str] | None = None) -> list[str]:
    """Copy the login file, and only it, into the run's ``config_dir``, readable by the owner alone; the names copied."""
    source = login_source(profile, environ) if profile.carry_login else None
    if source is None:
        return []
    name = source.name
    source = source.resolve()  # a link to the real file (a dotfiles repo): write back to that file, not over the link
    data = source.read_bytes()
    target = config_dir / name
    _write_private(target, data)
    with _LOCK:
        _COPIED[target] = (source, hashlib.sha256(data).hexdigest())
    return [name]


def drop_login(profile: HarnessProfile, config_dir: Path) -> None:
    """Remove the copied login from a run dir that outlives the run (`repo run` keeps its cells).

    A copy the harness changed (a token refresh rotates the refresh token) is first written back to its source,
    when that is still as it was copied (checked under a lock shared with other dokimi processes), so the operator's own login is not left with a refresh token the server
    has retired."""
    spec = LOGIN_FILES.get(profile.config_dir_env or "") if profile.carry_login else None
    if spec is None:
        return
    target = config_dir / spec[0]
    with _LOCK:
        copied = _COPIED.pop(target, None)
        try:
            if copied is not None:
                source, digest = copied
                changed = _read_regular(target)
                if changed is not None and hashlib.sha256(changed).hexdigest() != digest:
                    with _source_lock(source):  # another dokimi process may be refreshing the same login
                        if _digest(source) == digest:
                            _write_private(source, changed)
        finally:
            target.unlink(missing_ok=True)


def login_files(profile: HarnessProfile) -> list[str]:
    """The login files the profile carries into the run's config dir."""
    spec = LOGIN_FILES.get(profile.config_dir_env or "") if profile.carry_login else None
    return [spec[0]] if spec else []


def isolation(profile: HarnessProfile) -> dict[str, object]:
    """The run's isolation record: whether the operator's login was carried, and that their settings were not."""
    if not profile.carry_login:
        return {"login": "isolated", "note": ISOLATED}
    return {"login": "carried", "note": CARRIED, "files": login_files(profile),
            "env": list(login_env_names(profile))}
