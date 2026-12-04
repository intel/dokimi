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
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

HarnessProfile = Any  # harness_profile.HarnessProfile, which imports this module


class LoginError(ValueError):
    """A login --carry-login cannot carry: none known for the harness, or none signed in."""

# config_dir_env -> (the login file in it, the dir the harness uses when the variable is unset, under HOME)
LOGIN_FILES = {"CODEX_HOME": ("auth.json", ".codex")}
# config_dir_env -> the variables that hold a login, forwarded as they are
LOGIN_ENV = {"CLAUDE_CONFIG_DIR": ("CLAUDE_CODE_OAUTH_TOKEN",)}
CARRIED = "login carried, settings not"
ISOLATED = "isolated: no login or settings of the operator"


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
    """``profile`` set to carry the login; a ProfileError when it has no known login or the login is missing."""
    environ = os.environ if environ is None else environ
    names = LOGIN_ENV.get(profile.config_dir_env or "", ())
    source = login_source(profile, environ)
    if source is None and not names:
        raise LoginError(f"--carry-login: {profile.name} has no known login to carry "
                           f"(config dir {profile.config_dir_env or 'none'})")
    if source is not None and not source.is_file():
        raise LoginError(f"--carry-login: no {profile.name} login at {source} (sign in with the harness first)")
    if names and not any(environ.get(n) for n in names):
        raise LoginError(f"--carry-login: {profile.name} carries {', '.join(names)}, which is not set")
    return dataclasses.replace(profile, carry_login=True)


def login_env_names(profile: HarnessProfile) -> tuple[str, ...]:
    """The variables forwarded on top of ``env_allow`` when the profile carries the login."""
    return LOGIN_ENV.get(profile.config_dir_env or "", ()) if profile.carry_login else ()


def copy_login(profile: HarnessProfile, config_dir: Path, environ: Mapping[str, str] | None = None) -> list[str]:
    """Copy the login file, and only it, into the run's ``config_dir``, readable by the owner alone; the names copied."""
    source = login_source(profile, environ) if profile.carry_login else None
    if source is None:
        return []
    target = config_dir / source.name
    temp = config_dir / f".{source.name}.{os.getpid()}.tmp"
    temp.unlink(missing_ok=True)
    try:  # born 0600, so no moment of it is readable by others; replace never follows a symlink at the target
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out, source.open("rb") as src:
            shutil.copyfileobj(src, out)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return [source.name]


def drop_login(profile: HarnessProfile, config_dir: Path) -> None:
    """Remove the copied login from a run dir that outlives the run (`repo run` keeps its cells)."""
    spec = LOGIN_FILES.get(profile.config_dir_env or "") if profile.carry_login else None
    if spec is not None:
        (config_dir / spec[0]).unlink(missing_ok=True)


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
