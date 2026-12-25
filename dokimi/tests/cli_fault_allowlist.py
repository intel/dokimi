# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read the CLI fault contract allowlist and evaluate its interpreter and optional-extra gates."""

import importlib.util
import re
import sys
from pathlib import Path


def _importable(module: str) -> bool:
    """Whether ``module`` can be imported; a dotted name whose parent package is missing cannot."""
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def load_allowlist(path: Path) -> list[tuple[str, str, str, str, str]]:
    """Rows ``(command, parameter, fault, reason, interpreter_gate)``; ``#`` starts a comment line.

    A reason starting ``python <3.14:`` or ``python >=3.14:`` applies on those interpreters only, and one
    starting ``without <module>:`` only while that module cannot be imported (an optional extra): a row
    for the other side is returned with the gate ``off``.
    """
    rows = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        command, name, fault, reason = (part.strip() for part in raw.split("|", 3))
        gate = "on"
        match = re.match(r"python (<|>=)3\.14:", reason)
        if match and (sys.version_info >= (3, 14)) != (match.group(1) == ">="):
            gate = "off"
        extra = re.match(r"without ([A-Za-z_][\w.]*):", reason)
        if extra and _importable(extra.group(1)):
            gate = "off"
        rows.append((command, name, fault, reason, gate))
    return rows
