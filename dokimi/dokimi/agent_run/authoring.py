# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Draft executable Usage tasks from uncovered need graph nodes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dokimi.eval_coverage import LabelledEval, coverage_report
from dokimi.files import InputError

from .scoring import GROUP_WEIGHTS

_STUB = '''# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json

print(json.dumps({"verdict": "INCONCLUSIVE"}))
'''


def propose(graph: dict[str, Any], evals: list[LabelledEval], out: Path, group: str) -> list[dict[str, str]]:
    report = coverage_report(graph, evals, "task catalog")
    if report["problems"]:
        raise ValueError("existing evals have invalid need labels")
    covered = {n for eval_row in evals for n in (eval_row.needs or ())}
    nodes = [n for n in graph["nodes"] if n["id"] not in covered and n["path_class"] != "out_of_scope"]
    for value in (group, *(n["id"] for n in nodes)):
        try:
            value.encode("utf-8", "strict")
        except UnicodeEncodeError:
            raise ValueError(f"{value!r} is not valid UTF-8 text; task.toml cannot hold it") from None
    if group not in GROUP_WEIGHTS:
        raise InputError(f"group {group!r} is not a Usage group; use one of {', '.join(GROUP_WEIGHTS.keys())}")
    out.mkdir(parents=True, exist_ok=False)
    return [_draft(node, out / f"usage-{index:03d}", group) for index, node in enumerate(nodes, 1)]


def _toml_string(value: str) -> str:
    """A TOML basic string: JSON's escapes, plus DEL, which JSON writes raw and TOML refuses."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _draft(node: dict[str, Any], task: Path, group: str) -> dict[str, str]:
    task.mkdir()
    controls = task / "controls"
    for name in ("good", "wrong"):
        folder = controls / name
        folder.mkdir(parents=True)
        (folder / "README.md").write_text(f"Replace with the {name} control workspace.\n", encoding="utf-8", errors="replace")
    (task / "instruction.md").write_text(
        f"Use the product to address this customer need.\n\n{node['text']}\n", encoding="utf-8", errors="replace",
    )
    node_id = _toml_string(node["id"])
    (task / "task.toml").write_text(
        f'[metadata]\nsource = "synthetic"\nusage_group = {_toml_string(group)}\nneeds = [{node_id}]\n'
        '[verifier]\nhost_command = ["{python}", "{checker}"]\n', encoding="utf-8", errors="replace",
    )
    (task / "check.py").write_text(_STUB, encoding="utf-8", errors="replace")
    return {"task": task.name, "need": node["id"], "path": task.as_posix()}
