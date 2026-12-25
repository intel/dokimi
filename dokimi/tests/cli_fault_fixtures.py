# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Good values, fillers and missing arguments for the CLI bad-path contract.

``tests/cli_faults.py`` applies them to its tables with :func:`extend` after building the base tables.
"""

from __future__ import annotations

from pathlib import Path

# `eval tasks generate` reads --threads only with `--from replay` and --prs only with `--from prs`, and refuses any
# other flag of a source it does not read.
_FROM_REPLAY: dict[str, list[str] | None] = {"--from": ["replay"], "--threads": None}
_SOURCE_HERE: dict[str, list[str] | None] = {"source": ["."]}


def extend(good_content: dict, good_tree: dict, when_testing: dict, in_tree: set, fillers: dict) -> None:
    """Add the entries to the tables of ``tests/cli_faults.py``."""
    study = (Path(__file__).parent / "fixtures/artifacts/tool_study.v1.json").read_text(encoding="utf-8")
    candidate = study.replace('"stock"', '"candidate"')
    good_content.update({
        ("tools inspect", "--mcp"): '{"tools":[]}',
        ("tools optimize", "--baseline"): study,
        ("tools optimize", "--candidate"): candidate,
        ("tools compare", "--baseline"): study,
        ("tools compare", "--candidate"): candidate,
        ("eval tasks generate", "--threads"): '[{"number": 1, "reviewThreads": []}]',
        ("eval tasks generate", "--prs"): '[{"number": 1, "mergeCommit": null}]',
        ("scorecard import-sandbox", "scan"):
            '{"scanner_version":"0.4.1","product":"Fixture","date":"2026-12-14",'
            '"profiles":["wheel"],"profile_meta":{},"checks":[]}',
        ("scorecard import-sandbox", "manifest"): '{"product":"Fixture","profiles":[{"id":"wheel"}]}',
    })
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
