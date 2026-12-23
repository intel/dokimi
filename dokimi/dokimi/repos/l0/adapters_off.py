# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One note per build-system adapter that is off while the guidance names its commands (#1750).

With the ``pytest``, ``make``, ``cmake``, ``bazel`` or ``pre-commit`` adapter off, a command of it (``pytest tests/test_x.py``,
``make lint``, ``pre-commit run <hook>``), a Bazel label or a fence of BUILD code gives no claim, so the path or target in it goes unchecked. The report's
``adapters_off`` says so once per adapter, with the places and why the adapter is off; no count, status or exit code
reads it.
"""

from __future__ import annotations

from typing import Any

from .adapters import ADAPTERS, OFF_KEY
from .core import Scan

# why an adapter is off when the adapters are detected: none of the files ``detect`` looks for is in the tree
NOT_DETECTED = {
    "bazel": "no MODULE.bazel, WORKSPACE, WORKSPACE.bazel or .bazelrc at the root",
    "make": "no GNUmakefile, makefile or Makefile at the root",
    "cmake": "no CMakeLists.txt at the root",
    "pytest": "no pytest.ini, tox.ini, conftest.py, test file, [tool.pytest] or [tool:pytest]",
    "pre-commit": "no .pre-commit-config.yaml at the root",
}
SHOWN_PLACES = 2  # the places a note names; the rest are counted


def adapters_off(scan: Scan, detected: bool) -> list[dict[str, Any]]:
    """For each adapter that is off and whose commands the scanned files name: ``adapter``, the ``places`` (sorted
    ``<file>:<line>``), their ``count`` and the ``reason`` it is off; detected (``detected``) or left out of the
    manifest's ``build_systems``."""
    places = scan.cached(OFF_KEY, dict)
    out = []
    for adapter in ADAPTERS:
        if adapter in places:
            listed = [f"{f}:{n}" for f, n in sorted(places[adapter])]
            reason = NOT_DETECTED[adapter] if detected else "the manifest's build_systems does not list it"
            out.append({"adapter": adapter, "places": listed, "count": len(listed), "reason": reason})
    return out


def adapters_off_notes(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """The text of each ``adapters_off`` entry of a report and its first place: ``pytest commands at AGENTS.md:36 and
    CONTRIBUTING.md:39 are not checked: the pytest adapter is off (<reason>); list it in build_systems``, the first two
    places and ``and N more``. A report without the field, or with an entry of another shape, gives none for it."""
    notes = []
    for item in payload.get("adapters_off") or []:
        if not isinstance(item, dict) or not isinstance(item.get("places"), list) or not item["places"]:
            continue
        adapter, places = item.get("adapter"), [str(p) for p in item["places"]]
        what = "bazel commands and labels" if adapter == "bazel" else f"{adapter} commands"
        shown = places[:SHOWN_PLACES]
        more = len(places) - len(shown)
        where = f"{', '.join(shown)} and {more} more" if more else " and ".join(shown)
        notes.append((f"{what} at {where} are not checked: the {adapter} adapter is off ({item.get('reason')}); "
                      "list it in build_systems", places[0]))
    return notes
