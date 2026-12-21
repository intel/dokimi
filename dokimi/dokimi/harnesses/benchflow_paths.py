# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read BenchFlow mount references used by task scripts."""

from __future__ import annotations

import re
from pathlib import Path

# A path under BenchFlow's /oracle or /verifier mount: not /logs/verifier (the
# shared reward dir), nor a path under a variable, a subshell or ~.
_BENCHFLOW_MOUNT_RE = re.compile(r"(?<![\w.$/})~])/(?:oracle|verifier)(?![\w.-])")


def benchflow_mount_refs(script: Path) -> list[str]:
    """The BenchFlow mounts (``/oracle``, ``/verifier``) *script*'s code uses.

    ``bench tasks export --target harbor`` renames ``oracle/`` and
    ``verifier/`` to ``solution/`` and ``tests/`` but leaves these paths in the
    scripts, so a runner that mounts the Harbor names verifies against files
    that are not there. Comment lines are skipped; a missing script has none.
    """
    if not script.is_file():
        return []
    code = (
        line for line in script.read_text(encoding="utf-8", errors="replace").splitlines()
        if not line.lstrip().startswith("#")
    )
    return sorted({m.group(0) for line in code for m in _BENCHFLOW_MOUNT_RE.finditer(line)})
