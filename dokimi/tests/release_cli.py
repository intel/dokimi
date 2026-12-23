# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run ``dokimi release check --out`` on a spec and read the record back, for the release test files."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from dokimi import cli, process
from dokimi.artifacts import load_artifact, save_artifact
from dokimi.scorecard.release import checks


def run_release_check(monkeypatch, folder: Path, spec: dict, runner: process.Runner | None = None) -> tuple[int, dict]:
    """Save ``spec`` in ``folder``, run the command with ``runner`` (the real ``process.run`` when None), return (exit, record)."""
    specfile = folder / "spec.json"
    save_artifact("release_check_spec", spec, specfile)
    if runner is not None:
        monkeypatch.setattr("dokimi.scorecard.release.checks", partial(checks, runner=runner))
    out = folder / "release-check.json"
    monkeypatch.setattr("sys.argv", ["dokimi", "release", "check", str(specfile), "--out", str(out)])
    with pytest.raises(SystemExit) as ended:
        cli.main()  # Every spec here leaves an action with no items, so the command exits 3 or 1.
    return ended.value.code, load_artifact("release_check", out)
