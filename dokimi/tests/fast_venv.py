# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A ``process.run`` for tests whose venvs never run pip: ensurepip is 2 s of each ``python -m venv``.

The package keeps pip in its control, session and release venvs (#1596 I); one test per file still
checks it: in a release venv created through ``process.run``, or in the control's ``python -m venv`` argv.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from dokimi import process


def without_pip(argv: Sequence[Any], **kwargs: Any) -> process.Completed:
    """Run ``argv`` with ``--without-pip`` added to a ``python -m venv`` command."""
    argv = list(argv)
    if argv[1:3] == ["-m", "venv"]:
        argv.insert(3, "--without-pip")
    return process.run(argv, **kwargs)
