# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The golden path fields of the AI-Ready scanner's product manifest that ``eval install`` reads beyond ``install``,
``run`` and ``success``: their validation and the golden paths it does not run.

The scanner's validator lists ``install, run, success, timeout, install_timeout, expect_warning, env, kind, ...``,
defaults ``kind`` to ``python`` and reports ``<where>.golden_path.<field>: bad regex: <error>`` for ``success`` and
``expect_warning``.
"""

from __future__ import annotations

import math
from typing import Any

import regex

#: Seconds the ``success`` match may run in the parent (``re`` has no timeout; a nested quantifier can backtrack for ever).
MATCH_TIMEOUT = 5.0


def matches(pattern: str, text: str) -> bool | None:
    """Whether ``pattern`` is found in ``text``; ``None`` when the match runs past :data:`MATCH_TIMEOUT`."""
    try:
        return regex.search(pattern, text, timeout=MATCH_TIMEOUT) is not None
    except TimeoutError:
        return None


def slow_reason(pattern: str) -> str:
    """The reason of a ``success`` match that did not finish: the product's output was not judged."""
    return f"success pattern {pattern!r} did not finish matching in {MATCH_TIMEOUT:g} s"


def field_errors(golden: dict[str, Any], path: str) -> list[str]:
    """Errors of ``success`` and ``expect_warning`` (regex), ``env`` (names to strings), ``timeout``, ``install_timeout``."""
    return [*_pattern_errors(golden, path), *_env_errors(golden.get("env"), f"{path}.env"), *_timeout_errors(golden, path)]


def unsupported(golden: dict[str, Any]) -> str | None:
    """Why a golden path this command does not implement is not run: ``kind`` is python, ``expect_warning`` is unchecked."""
    kind = golden.get("kind")
    if kind is not None and kind != "python":
        return f"golden_path.kind {kind!r} is not run by eval install"
    if golden.get("expect_warning"):
        return "golden_path.expect_warning is not checked by eval install"
    return None


def _pattern_errors(golden: dict[str, Any], path: str) -> list[str]:
    """The scanner's validator runs ``re.compile`` on ``success`` and ``expect_warning`` ("bad regex").

    Compiled with ``regex``, the module that matches ``success``, so a pattern that passes is one the match accepts.
    ``regex`` takes patterns ``re`` refuses (``(?<=a+)b``), so this check is looser than the scanner's.
    """
    errors = []
    for field in ("success", "expect_warning"):
        value = golden.get(field)
        if isinstance(value, str):
            try:
                regex.compile(value)
            except (regex.error, RecursionError, OverflowError) as exc:
                errors.append(f"{path}.{field}: bad regex: {exc}")
    return errors


def _env_errors(env: Any, path: str) -> list[str]:
    """``env`` is passed to the golden run: names and values the process table can hold."""
    if env is None:
        return []
    if not isinstance(env, dict) or not all(_env_name(k) and isinstance(v, str) and "\0" not in v
                                            for k, v in env.items()):
        return [f"{path} must be a map of variable names to string values (quote a number: OMP_NUM_THREADS: '4')"]
    return []


def _env_name(name: Any) -> bool:
    return isinstance(name, str) and bool(name) and "=" not in name and "\0" not in name


def _seconds(value: Any) -> bool:
    try:
        seconds = float(value) if type(value) in (int, float) else math.nan
    except OverflowError:
        seconds = math.nan
    return math.isfinite(seconds) and seconds > 0


def _timeout_errors(golden: dict[str, Any], path: str) -> list[str]:
    """``timeout`` limits the golden run, ``install_timeout`` the install: seconds, finite, above 0."""
    return [f"{path}.{field} must be a finite number of seconds greater than 0"
            for field in ("timeout", "install_timeout") if golden.get(field) is not None and not _seconds(golden[field])]
