# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Good values, fillers and missing arguments for the CLI bad-path contract.

``tests/cli_faults.py`` applies them to its tables with :func:`extend` after building the base tables.
"""

from __future__ import annotations

import json
from pathlib import Path

# `eval tasks generate` reads --threads only with `--from replay` and --prs only with `--from prs`, and refuses any
# other flag of a source it does not read.
_FROM_REPLAY: dict[str, list[str] | None] = {"--from": ["replay"], "--threads": None}
_SOURCE_HERE: dict[str, list[str] | None] = {"source": ["."]}
PATH_PREFIXES = {("tools optimize-batch", "--candidate-arm"): ("candidate",)}


def _tool_batch() -> dict[str, str]:
    files = {}
    for arm in ("baseline", "candidate"):
        for family in ("training", "holdout"):
            cell = f"{arm}-{family}"
            files[f"{cell}/result.json"] = json.dumps({
                "arm": arm, "harness": "codex", "task": family, "family": family, "rep": 1, "model": "m",
                "score_task": False, "grade": {"success": True, "status": "graded", "score": None},
                "agent": {"timed_out": False, "over_budget": False, "is_error": False, "cost_usd": 0, "num_turns": 1},
            })
            files[f"{cell}/events.jsonl"] = '{"kind":"command","text":"catalog compact","rc":0}\n'
    return files


def extend(good_content: dict, good_tree: dict, when_testing: dict, in_tree: set, fillers: dict) -> None:
    """Add the entries to the tables of ``tests/cli_faults.py``."""
    artifacts = Path(__file__).parent / "fixtures/artifacts"
    study = (artifacts / "tool_study.v1.json").read_text(encoding="utf-8")
    graph = (artifacts / "tool_interface.v1.json").read_text(encoding="utf-8")
    candidate = study.replace('"stock"', '"candidate"')
    good_content.update({
        ("tools inspect", "--mcp"): '{"tools":[]}',
        ("tools optimize", "--baseline"): study,
        ("tools optimize", "--candidate"): candidate,
        ("tools compare", "--baseline"): study,
        ("tools compare", "--candidate"): candidate,
        ("tools collect", "--graph"): graph,
        ("tools variants", "--suite"): study,
        ("tools variants", "--graph"): graph,
        ("tools optimize-batch", "--graph"): graph,
        ("tools optimize-batch", "--candidate-arm"): graph,
        ("eval tasks generate", "--threads"): '[{"number": 1, "reviewThreads": []}]',
        ("eval tasks generate", "--prs"): '[{"number": 1, "mergeCommit": null}]',
        ("scorecard import-sandbox", "scan"):
            '{"scanner_version":"0.4.1","product":"Fixture","date":"2026-12-14",'
            '"profiles":["wheel"],"profile_meta":{},"checks":[]}',
        ("scorecard import-sandbox", "manifest"): '{"product":"Fixture","profiles":[{"id":"wheel"}]}',
    })
    batch = _tool_batch()
    for command in ("tools collect", "tools optimize-batch"):
        good_tree[(command, "directory")] = batch
        fillers[(command, "--arm")] = ["baseline"]
    for command in ("tools collect", "tools variants", "tools optimize-batch"):
        fillers[(command, "--operation")] = ["compact"]
    fillers[("tools optimize-batch", "--holdout-family")] = ["holdout"]
    fillers[("scorecard import-sandbox", "--profile")] = ["wheel"]
    good_content[("trace consistency", "--outcomes")] = '{"traces": true}'
    when_testing.update({
        ("eval tasks generate", "--threads"): {"--from": ["replay"]},
        ("eval tasks generate", "--prs"): {"--from": ["prs"]},
        ("eval tasks generate", "--manifest"): {**_SOURCE_HERE, **_FROM_REPLAY},
        **{("eval tasks generate", name): _FROM_REPLAY
           for name in ("--manifest-file", "--prompt-file", "--cache-dir", "source")},
    })
    in_tree.add(("eval tasks generate", "--manifest"))
