# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1738: a snake_case name with a digit or a leading underscore is checked as an identifier claim.

The expected values are the issue's reproduction: `fft_core` is defined in `src/fft.py`, and `fft_gone`, `fft_2d`,
`bench_fft1d` and `_fft_private` are named by the guidance only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repo_eval_fixture import cli_parser

MANIFEST = ".github/dokimi/repo.yaml"
TREE = {
    MANIFEST: "schema: repo_manifest.v1\nid: identifier-shapes-repro\n"
              "source: {url: https://github.com/example/identifier-shapes-repro}\n"
              'guidance:\n  globs: ["**/AGENTS.md"]\n',
    ".dokimi/scan.toml": 'identifiers = "fail"\n',
    "src/fft.py": "def fft_core(x):\n    return x\n\n\ndef fft_2d(x):\n    return x\n\n\ndef _helper(x):\n    return x\n",
}


def _scan(tmp_path: Path, agents: str, capsys) -> dict[str, str]:
    for rel, text in {**TREE, "AGENTS.md": agents}.items():
        path = tmp_path / "repo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    args = cli_parser().parse_args(["repo", "scan", str(tmp_path / "repo"), "--manifest", MANIFEST, "--json"])
    try:
        args.func(args)
    except SystemExit:
        pass
    data = json.loads(capsys.readouterr().out)["data"]
    return {c["claim"]: c["status"] for c in data["claims"] if c["kind"] == "identifier"}


@pytest.mark.parametrize(("agents", "expected"), [
    ("- `fft_core` is the entry point.\n", {"fft_core": "ok"}),
    ("- Removed: `fft_gone`, `fft_2d_gone`, `bench_fft1d`, `l2_norm`, `_fft_private`.\n",
     {"fft_gone": "fail", "fft_2d_gone": "fail", "bench_fft1d": "fail", "l2_norm": "fail", "_fft_private": "fail"}),
    ("- Defined: `fft_2d`, `_helper`.\n", {"fft_2d": "ok", "_helper": "ok"}),
    ("- Not names: `foo`, `_`, `type_`.\n", {}),
], ids=["defined", "absent", "defined with a digit or an underscore", "not identifiers"])
def test_a_snake_case_name_with_a_digit_or_a_leading_underscore_is_a_claim(tmp_path, capsys, agents, expected):
    assert _scan(tmp_path, agents, capsys) == expected
