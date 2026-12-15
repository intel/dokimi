# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The reward a task's verifier leaves in ``/logs/verifier``: ``reward.json`` or ``reward.txt``.

Harbor's rules, as of Harbor 0.24.0 (``harbor/verifier/verifier.py``, ``Verifier.verify``):
``reward.json`` is read when it exists, else ``reward.txt``. ``reward.json`` is a JSON object
whose values are finite numbers or auxiliary boolean flags; the trial's numeric reward is
its ``reward`` key, or its only key (``harbor/cli/jobs.py`` ``_primary_reward``,
``harbor/metrics/base.py`` ``aggregate_reward_dicts``). A reward outside [0, 1] is no reward
here, as in a Harbor trial file (:func:`dokimi.harnesses.command._harbor_reward`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from dokimi import process
from dokimi.docker_cmd import Docker
from dokimi.files import retry_writable
from dokimi.measure import is_finite

#: Harbor's order: ``reward.json`` first, ``reward.txt`` only when there is none.
REWARD_FILES = ("reward.json", "reward.txt")

_REWARD_RE = re.compile(r"(?:reward|score|pass[_ -]?rate)\D+([01](?:\.\d+)?)", re.IGNORECASE)
# In a reward file: the token after a label, up to a separator (`reward=0.5;n=3`); `1.e3`, `1_000` stay whole.
# Its sign or point may start it only after a gap (`v.5`, `..5` are none); an ellipsis is a gap (`reward...0.5`).
_FILE_REWARD_RE = re.compile(
    r"(?:reward|score|pass[_ -]?rate)"  # after its `:`/`=`, or at the end of its line: no word before the number
    r"(?:[^\d\n:=]*?(?:[:=]\W*?)?|[^\w\n:=]*\n\W*?)"
    r"((?:(?<![\w.+-])[-+]?\.?|(?<=\.\.\.))\d[\w.+-]*)", re.IGNORECASE)
# What may follow it on its line and make it no reward: a thousands comma, a percent, a fraction, a count.
_NOT_A_REWARD_RE = re.compile(r",\d|[ \t]*[%/]|[ \t]+(?:out[ \t]+)?of[ \t]+\d", re.IGNORECASE)
_NUMBER_RE = re.compile(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[-+]?\d+)?", re.IGNORECASE)


def reward_in_file(name: str, data: bytes, *, scores: dict[str, float] | None = None) -> float:
    """The reward in the verifier's reward file *name*; :class:`ValueError` says why there is none."""
    try:  # strict, as Harbor's read_text(): a replaced byte must not repair a verdict
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"is not UTF-8 ({exc.reason} at byte {exc.start})") from None
    if name == "reward.json":
        return _json_reward(text, scores)
    reward = _parse_reward_text(text, reward_file=True)
    if reward is None:
        raise ValueError("has no reward between 0 and 1 in it")
    return reward


def primary_reward(rewards: Mapping[str, Any]) -> Any:
    """The value Harbor takes as a trial's reward: its ``reward`` key, else its only key, else None."""
    if "reward" in rewards:
        return rewards["reward"]
    return next(iter(rewards.values())) if len(rewards) == 1 else None


def _json_reward(text: str, scores: dict[str, float] | None) -> float:
    try:
        rewards = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"is not JSON ({exc})") from None
    if not isinstance(rewards, dict):
        raise ValueError("is not a JSON object of rewards")
    # Harbor refuses the whole file over one bad value, so a cell here is errored for it too.
    value = primary_reward(rewards)
    if isinstance(value, bool):
        raise ValueError(f"has a reward that is not between 0 and 1: {value!r}")
    for key, number in rewards.items():
        if not isinstance(number, bool) and not is_finite(number):
            raise ValueError(f"has a reward {key!r} that is not a finite number: {number!r}")
    if value is None:
        raise ValueError(f"has no 'reward' key among {len(rewards)} rewards")
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"has a reward that is not between 0 and 1: {value!r}")
    if scores is not None and len(rewards) > 1:
        scores.update((key, number) for key, number in rewards.items() if key != "reward" and not isinstance(number, bool))
    return float(value)


def pull_reward(docker: Docker, container: str, output_dir: Path, log: Any,
                verifier: dict[str, Any] | None = None) -> tuple[Optional[float], Optional[str]]:
    """The reward in the first reward file the verifier wrote, in Harbor's order, copied into *output_dir*.

    ``(None, None)`` when it wrote none; ``(None, why)`` when a copy failed, which stops the search:
    a later file may not stand in for one that could not be read. Raises :class:`RuntimeError` when
    the first file there is a directory or holds no reward.
    """
    clear_reward_files(output_dir)
    for name in REWARD_FILES:
        dest = output_dir / name
        # -L: a link is followed in the container; a dangling one is "could not find the file", none there.
        pulled = docker(["cp", "-L", f"{container}:/logs/verifier/{name}", str(dest)], log, check=False)
        if pulled.returncode == 0 and dest.is_file():
            scores: dict[str, float] = {}
            reward = reward_file_verdict(name, dest.read_bytes(), scores=scores)
            if verifier is not None and scores:
                verifier["verifier_scores"] = scores
            return reward, None
        if pulled.returncode == 0 and dest.exists():  # Harbor takes a directory there, then cannot read it
            clear_reward_files(output_dir)
            raise RuntimeError(f"/logs/verifier/{name} is not a file but a directory; see run.log")
        failed = _copy_error(pulled, name)
        if failed:
            return None, failed
    return None, None


def clear_reward_files(output_dir: Path) -> None:
    """Remove the cell's copies of the reward files: one left by an earlier run is not this verdict."""
    for name in REWARD_FILES:
        path = output_dir / name
        if path.is_dir() and not path.is_symlink():
            _remove_tree(path)
        else:
            path.unlink(missing_ok=True)


def _remove_tree(path: Path) -> None:
    """``shutil.rmtree`` after making each directory writable: docker cp keeps a verifier's ``chmod 555``."""
    path.chmod(0o700)
    for root, dirs, _files in os.walk(path):  # top-down: a directory is writable before it is entered
        for name in dirs:
            if not os.path.islink(os.path.join(root, name)):
                os.chmod(os.path.join(root, name), 0o700)
    shutil.rmtree(path, onerror=retry_writable)  # a read-only file on Windows
    if path.exists():  # retry_writable ignores a retry that fails, and a stale tree would take the next copy
        raise RuntimeError(f"could not remove {path}, left by an earlier run; see run.log")


def exit_code_verdict(returncode: int) -> float:
    """The verdict of a reward-file verifier that wrote no reward file.

    Exit 0 is not a verdict: a verifier that wrote no reward file passed nothing,
    so the cell is errored, as a verifier that did not run is. Non-zero stays 0.0.
    """
    if returncode == 0:
        raise RuntimeError(
            "verifier exited 0 but wrote no /logs/verifier/reward.txt or reward.json; see run.log")
    return 0.0


def reward_file_verdict(name: str, data: bytes, *, scores: dict[str, float] | None = None) -> float:
    """The reward in the verifier's reward file *name*; one with no reward in it is no verdict.

    As in :func:`dokimi.harnesses.command._exit_code_reward`, whatever the exit code: the cell is errored, not failed.
    """
    try:
        return reward_in_file(name, data, scores=scores)
    except ValueError as exc:
        raise RuntimeError(f"/logs/verifier/{name} {exc}; see run.log") from None


# What docker says when the file is not there (v20+, older CLIs, podman); a daemon error says none.
_CP_NO_FILE_RE = re.compile(
    r"could not find the file|no such container:path|could not be found on container", re.I)


def _copy_error(pulled: process.Completed, name: str) -> Optional[str]:
    """Why ``docker cp`` of reward file *name* failed; None when it worked or found no file there.

    A copy that failed or hung says nothing about the verifier, so it is not "no reward file".
    """
    if pulled.timed_out:
        return f"docker cp of /logs/verifier/{name} timed out; see run.log"
    if pulled.returncode != 0 and not _CP_NO_FILE_RE.search(pulled.stderr or ""):
        return f"docker cp of /logs/verifier/{name} failed (exit {pulled.returncode}); see run.log"
    return None


def _parse_reward_text(text: str, *, reward_file: bool = False) -> float | None:
    """A reward from a ``reward.txt`` (``reward_file``) or from command output.

    In a reward file a bare number is the whole reward, so partial credit in
    [0, 1] is accepted (SkillsBench's dialogue-parser writes the passing-test
    fraction). On stdout/stderr only an exact 0/1 or a labelled
    ``reward: x`` counts: a command that prints ``0.5`` for some other reason
    keeps falling back to its exit code, as it always has.
    """
    stripped = text.strip()
    if stripped in {"0", "0.0", "1", "1.0"}:
        return float(stripped)
    if reward_file:
        try:
            value = float(stripped)
        except ValueError:
            value = None
        if value is not None and 0.0 <= value <= 1.0:
            return value
    if reward_file:  # the first labelled number in [0, 1], as the old pattern skipped `score: 75`
        return next((v for v in _labelled_numbers(text) if 0.0 <= v <= 1.0), None)
    match = _REWARD_RE.search(text)
    return float(match.group(1)) if match else None


def _labelled_numbers(text: str) -> Iterator[float]:
    """Each label's token that is a number in full (a sentence's closing period cut) and not a count."""
    for match in _FILE_REWARD_RE.finditer(text):
        token = match.group(1).rstrip(".")
        if _NUMBER_RE.fullmatch(token) and not _NOT_A_REWARD_RE.match(text, match.end()):
            yield float(token)


def prepare_solver_output(output_dir: Path | None, *, stages: bool, dry_run: bool) -> None:
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        if stages and not dry_run:
            (output_dir / "visibility-stage.txt").unlink(missing_ok=True)


def pull_visibility_stage(docker: Docker, container: str, output: Path, log: Any, *, enabled: bool) -> None:
    if enabled:
        docker(["cp", f"{container}:/logs/verifier/visibility-stage.txt",
                str(output / "visibility-stage.txt")], log, check=False)
