# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The sign-in preflight: one tiny agent call before the first scenario of a paid run.

A harness that is not signed in inside the isolated run (a scratch HOME and config dir, an allow-listed
environment) answers every scenario with "Not logged in", so a run used to spend its whole plan on
errors and report a matrix of ``E``. :func:`checked_version` runs the profile's version command, then
one zero-tool "reply ok" call under the same child environment the scenarios get; when that call fails
with a sign-in error it raises :class:`NotSignedIn` (a :class:`ProfileError`, so the commands that run
a profile refuse it with exit 2, as a missing credential) before any scenario starts.

Only a failure whose output names a sign-in problem stops the run: a timeout, a usage limit or any
other failed reply lets the run go on and meet it in its scenarios, as before. A signed-in preflight
is one real model call. ``DOKIMI_NO_PREFLIGHT=1`` skips it.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from dokimi import process

from .events import convert
from .harness_profile import HarnessProfile, ProfileError
from .login_carry import drop_login

SKIP_ENV = "DOKIMI_NO_PREFLIGHT"
PROMPT = "Reply with the single word: ok"
TIMEOUT_SEC = 120
BUDGET_USD = 0.05  # the call's own --max-budget: what it is counted as when its price is unknown
# Lowercased text an agent CLI prints when it has no usable credential (Claude Code, Codex, Copilot).
_SIGN_IN_MARKERS = ("not logged in", "please run /login", "authentication_failed", "invalid api key",
                    "invalid auth token", "invalid x-api-key", "unauthorized", "missing bearer",
                    "not authenticated", "authentication required", "no credentials")
# Names in a profile's env_allow that carry a credential, for the message.
_CREDENTIAL_PARTS = ("TOKEN", "API_KEY", "CREDENTIALS", "SECRET", "ACCESS_KEY")


class NotSignedIn(ProfileError):
    """The harness answered the preflight call with a sign-in error."""


def credential_names(profile: HarnessProfile) -> list[str]:
    """The credential variables the isolated run passes through, in the profile's order."""
    return [n for n in profile.env_allow if any(part in n.upper() for part in _CREDENTIAL_PARTS)]


def sign_in_failure(text: str) -> str | None:
    """The sign-in marker found in a failed call's output, or ``None`` when it names no sign-in problem."""
    lowered = text.lower()
    return next((m for m in _SIGN_IN_MARKERS if m in lowered), None)


def check_signed_in(profile: HarnessProfile, env: process.Env, model: str, bin_path: str | None = None, *,
                    runner: process.Runner = process.run, timeout: int = TIMEOUT_SEC,
                    cwd: Path | None = None, on_cost: Callable[[float | None], None] | None = None) -> None:
    """Make one zero-tool call under ``env`` in ``cwd``; raise :class:`NotSignedIn` when it fails for want of a sign-in.

    ``cwd`` is the run's own workspace. ``on_cost`` receives the price of a started call, or ``None``
    when the price is unknown."""
    if skipped():
        return
    tools = "none" if "none" in profile.tools else next(iter(profile.tools))  # the fewest tools the profile has
    argv = profile.argv(prompt=PROMPT, model=model, tools=tools, max_turns=1, budget_usd=BUDGET_USD, bin_path=bin_path)
    try:
        proc = runner(argv, env=env, timeout=timeout, cwd=cwd)
    except OSError:
        return  # a binary that cannot start is the version command's error to report
    if proc.timed_out and on_cost is None:
        return
    transcript = convert(profile.trace, proc.stdout or "")
    if on_cost is not None:
        on_cost(transcript.cost_usd)
    if proc.timed_out:
        return
    if proc.returncode == 0 and not transcript.is_error and transcript.answer:
        return
    marker = sign_in_failure(f"{proc.stdout or ''}\n{proc.stderr or ''}\n{transcript.answer}")
    if marker is None:
        return
    raise _refuse(profile.name, marker, credential_names(profile), "inside the isolated run")


def checked_version(profile: HarnessProfile, env: process.Env, model: str, bin_path: str | None = None,
                    timeout_s: int = TIMEOUT_SEC, *, config_dir: Path, cwd: Path,
                    on_preflight_cost: Callable[[float | None], None] | None = None) -> str:
    """The harness version, then the sign-in preflight under the same environment: what a run checks first.

    The profile's ``config_files`` are written into ``config_dir`` (the one ``env`` points at) and the call
    runs in ``cwd``, the run's workspace, as a scenario does. The preflight waits no longer than one
    scenario may (``timeout_s``)."""
    from .runner import host_config_values

    version = profile.version(env, bin_path)
    try:  # the dir may be kept: a carried login must not stay in it, and a refreshed one is written back
        if not skipped():
            profile.write_config(config_dir, host_config_values(config_dir))
        check_signed_in(profile, env, model, bin_path, timeout=min(TIMEOUT_SEC, timeout_s), cwd=cwd,
                        on_cost=on_preflight_cost)
    finally:
        drop_login(profile, config_dir)
    return version


def skipped() -> bool:
    """``DOKIMI_NO_PREFLIGHT`` is set (to anything but ``0``), or ``--no-preflight`` set it."""
    return os.environ.get(SKIP_ENV, "").strip() not in ("", "0")


def _refuse(profile_name: str, marker: str, names: list[str], where: str) -> NotSignedIn:
    fix = (f"set {' or '.join(names)} in the environment" if names
           else "give the profile's env_allow the variable that carries the credential")
    return NotSignedIn(f"{profile_name} is not signed in {where} (its reply: {marker!r}); no scenario was run. "
                       f"The run uses a scratch HOME and config dir, so a login kept there is not seen: {fix}. "
                       f"--no-preflight or {SKIP_ENV}=1 skips this check")


def check_container_signed_in(ctx, opts, task, work) -> float:
    """``repo run``: the preflight call in the agent's own container, with the cells' mounts, env and network.

    Raises :class:`NotSignedIn` on a sign-in failure; any other outcome lets the batch start. Returns what the
    call charged, for the batch to count against its cap: 0 when it did not run, its budget when it timed out with
    no price or reported none, as a cell is counted."""
    from dokimi.repos.container import HARNESS_DIR, ContainerSpec
    from dokimi.repos.agent_env import add_harness_env
    from dokimi.repos.egress import open_for_cell
    from dokimi.repos.runner import (CONFIG_DIR, SUPPORT_DIR, SUPPORT_HOST, WORKSPACE, Mount,
                                     agent_layout, agent_network, container_name, harness_mounts)

    if skipped() or task is None:  # no task runs: no agent call to check
        return 0.0
    run_dir = work / "sign-in"
    (run_dir / "workspace").mkdir(parents=True, exist_ok=True)
    mounts, env = agent_layout(ctx, run_dir, task)
    mounts += [*harness_mounts(opts), Mount(SUPPORT_HOST, SUPPORT_DIR, read_only=True)]
    passed = add_harness_env(opts.profile, env, CONFIG_DIR)
    tools = "none" if "none" in opts.profile.tools else next(iter(opts.profile.tools))
    argv = opts.profile.argv(prompt=PROMPT, model=opts.model, tools=tools, max_turns=1, budget_usd=BUDGET_USD,
                             bin_path=f"{HARNESS_DIR}/{opts.harness_bin.name}")
    spec = ContainerSpec(image=ctx.image, argv=argv, workdir=WORKSPACE, mounts=mounts, env=env, pass_env=passed,
                         network=agent_network(opts, ctx, task), name=container_name("sign-in", "agent"))
    out, err = run_dir / "agent.stdout", run_dir / "agent.stderr"
    timeout = min(TIMEOUT_SEC, opts.timeout_s)
    try:  # `_eval` stays in the batch: the carried login must not
        opts.profile.write_config(run_dir / "config", {"config_dir": CONFIG_DIR, "support_dir": SUPPORT_DIR})
        with open_for_cell(opts.egress_proxy, ctx.runner, run_dir, opts.profile, task, timeout) as sidecar:
            result = ctx.runner.run(sidecar.configure(spec), stdout=out, stderr=err, timeout_s=timeout)
    finally:  # a failed write-back must not cost the finished call its charge: it is reported, not raised
        try:
            drop_login(opts.profile, run_dir / "config")
        except OSError as exc:
            print(f"warning: the carried login could not be written back or removed: {exc}", file=sys.stderr)
    stdout = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
    stderr = err.read_text(encoding="utf-8", errors="replace") if err.exists() else ""
    transcript = convert(opts.profile.trace, stdout)
    charged = transcript.cost_usd if transcript.cost_usd is not None else BUDGET_USD
    if result.timed_out or (result.returncode == 0 and not transcript.is_error and transcript.answer):
        return charged
    marker = sign_in_failure(f"{stdout}\n{stderr}\n{transcript.answer}")
    if marker is not None:
        raise _refuse(opts.profile.name, marker, credential_names(opts.profile), "inside the agent's container")
    return charged


def add_flag(parser) -> None:
    """``--no-preflight`` on a command that runs the check."""
    parser.add_argument("--no-preflight", action="store_true", dest="no_preflight",
                        help="Skip the sign-in check before the first paid call (one small model call, or "
                             f"`auth status` for a CLI provider); same as {SKIP_ENV}=1")


def apply_flag(args) -> None:
    """Turn the check off for this process when ``--no-preflight`` was given."""
    if getattr(args, "no_preflight", False):
        os.environ[SKIP_ENV] = "1"
