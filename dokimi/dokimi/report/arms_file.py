# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Read a judged arms file for ``report model-compare``, refusing any other kind of run file."""

from __future__ import annotations

from typing import Any

from dokimi.files import InputError, read_json_input
from dokimi.records import read


def read_arms_file(path: str) -> dict[str, Any]:
    """The parsed arms JSON at *path*; an :class:`~dokimi.files.InputError` naming it when it is not one.

    An arms file is a JSON object with readable ``answers``/``evaluations`` sections and a
    ``baseline_arm`` to pair each question's arms against. An eval file from ``evaluate`` has
    ``with_docs``/``without_docs`` records and no ``baseline_arm``: it is read by ``report eval``.
    """
    data = read_json_input(path)
    if not isinstance(data, dict):
        raise InputError(f"{path} is not a judged arms file: expected a JSON object, got {type(data).__name__}")
    for section in ("answers", "evaluations"):
        read(data, source=path, section=section, required=False)
    baseline = data.get("baseline_arm")
    if not isinstance(baseline, str) or not baseline:
        raise InputError(
            f"{path} is not a judged arms file: it has no baseline_arm "
            "(an eval file from `evaluate` goes to `report eval` or `report generate`)"
        )
    return data
