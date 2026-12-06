# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reading the run record a built-in grader depends on: the JSON object the framework wrote into the run dir.

Standard library only: the grader modules that use it run inside the grading container (see ``__init__``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def read_run_record(run_dir: Path, name: str, what: str) -> dict[str, Any]:
    """The object the framework wrote as ``name`` in ``run_dir``. ``what`` says why it is missing, for the error
    ``no <name>: <what>``. A ``problem`` key is the framework's reason the run could not start: it is raised."""
    path = run_dir / name
    if not path.is_file():
        raise ValueError(f"no {name}: {what}")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{name} is not an object")
    if doc.get("problem"):
        raise ValueError(str(doc["problem"]))
    return doc
