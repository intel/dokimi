# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run ``dokimi <argv>`` through ``cli.main`` in the test's own process, as a subprocess would see it.

A fresh interpreter costs ~0.4 s of start-up and imports per call (#1596 F). Keep a subprocess where
the start of an interpreter or the package's entry point is what a test checks.
"""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from dokimi import cli


def run_main(argv: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """``argv`` through ``cli.main``: its exit code (SystemExit mapped as the interpreter maps it), stdout, stderr.

    Logged warnings reach stderr as they do in a process with no handler. The working directory, the
    environment and the root logger's handlers are as they were when it returns.
    """
    out, err = io.StringIO(), io.StringIO()
    env = dict(os.environ)
    handler = logging.StreamHandler(err)
    handler.setLevel(logging.WARNING)
    code: int = 0
    with pytest.MonkeyPatch.context() as patch, redirect_stdout(out), redirect_stderr(err):
        patch.setattr(sys, "argv", ["dokimi", *argv])
        if cwd is not None:
            patch.chdir(cwd)
        logging.getLogger().addHandler(handler)
        try:
            cli.main()
        except SystemExit as exc:
            if exc.code is None or isinstance(exc.code, int):
                code = exc.code or 0
            else:
                print(exc.code, file=sys.stderr)
                code = 1
        finally:
            logging.getLogger().removeHandler(handler)
            os.environ.clear()
            os.environ.update(env)
    return subprocess.CompletedProcess(["dokimi", *argv], code, out.getvalue(), err.getvalue())
