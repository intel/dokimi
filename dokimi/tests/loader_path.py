# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A stand-in for a relocatable (setup-python) interpreter, which finds libpython through the loader path (#1616)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

LOADER_VARS = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")

posix_stand_in = pytest.mark.skipif(
    sys.platform in ("win32", "darwin"),
    reason="the stand-in interpreter is a POSIX shell script, and macOS strips DYLD_* from /bin/sh")


def needs_the_loader_path(script: Path, lib: str, then: str) -> Path:
    """Write an executable *script* that does not start, as such an interpreter would not, unless both
    :data:`LOADER_VARS` name *lib*; when they do, it runs the shell line *then*."""
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f'#!/bin/sh\ncase ":$LD_LIBRARY_PATH:|:$DYLD_LIBRARY_PATH:" in *":{lib}:"*"|"*":{lib}:"*) ;; *)\n'
                      '  echo "libpython3.14.so.1.0: cannot open shared object file" >&2; exit 127;;\nesac\n'
                      f'{then}\n', encoding="utf-8")
    script.chmod(0o755)
    return script


def add_to_the_loader_path(monkeypatch: pytest.MonkeyPatch, lib: str) -> None:
    """Append *lib* to both :data:`LOADER_VARS` of this process, as setup-python sets them on a runner."""
    for name in LOADER_VARS:
        monkeypatch.setenv(name, os.pathsep.join(filter(None, [os.environ.get(name), lib])))
