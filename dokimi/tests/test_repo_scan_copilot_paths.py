# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2073: a relative path in a Copilot instructions file is read from the root only, as Copilot reads it.

Contract: repo-evaluation-contract.md, section 8 ("A path in `.github/copilot-instructions.md` or a
`.github/instructions/**/*.instructions.md` is tried at the root only"), and the ``fail_regressed`` rule of ``--baseline``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dokimi.cli import build_parser
from dokimi.repos.instruction_rules import paths_from_root
from dokimi.repos.l0.core import ancestors

MANIFEST = "schema: repo_manifest.v1\nid: toy\nsource: {url: https://example.invalid/toy}\nguidance:\n  instructions: all\n"
COPILOT, PATH_RULE = ".github/copilot-instructions.md", ".github/instructions/src.instructions.md"
TOY = {
    ".github/dokimi/repo.yaml": MANIFEST,
    "src/app.py": "print(1)\n",
    "AGENTS.md": "# AGENTS.md\n\nThe code is in `src/`.\n",
    ".github/AGENTS.md": "# AGENTS.md - .github/\n\nNotes on the CI workflows.\n",
    COPILOT: "# Copilot instructions\n\n1. Read the root `AGENTS.md`. If absent, stop and report.\n",
    PATH_RULE: '---\napplyTo: "src/**"\n---\n\nFollow the root `AGENTS.md`.\n',
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _scan(capsys, root: Path, *argv: str) -> tuple[int, dict]:
    args = build_parser().parse_args(["repo", "scan", str(root), "--manifest", ".github/dokimi/repo.yaml", *argv, "--json"])
    code = 0
    try:
        args.func(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, json.loads(capsys.readouterr().out)["data"]


def _verdicts(data: dict, claim: str) -> dict[str, tuple[str, str]]:
    return {c["file"]: (c["status"], c["why"]) for c in data["claims"] if c["claim"] == claim and c["file"].startswith(".github/")}


def test_a_name_the_root_and_github_both_hold_is_the_root_file(tmp_path, capsys):
    _, data = _scan(capsys, _write(tmp_path / "r", TOY))
    assert _verdicts(data, "AGENTS.md") == {COPILOT: ("ok", "AGENTS.md"), PATH_RULE: ("ok", "AGENTS.md")}


def test_deleting_the_root_file_fails_the_baseline_gate_though_github_has_the_name(tmp_path, capsys):
    """The bare name falls back to the ``.github/`` file; the baseline's ``match`` is the root file, which is gone (#1914)."""
    root, base = _write(tmp_path / "r", TOY), tmp_path / "before.json"
    _scan(capsys, root, "--out", str(base))
    (root / "AGENTS.md").unlink()
    code, gated = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert code == 1 and gated["baseline"]["new"] == 2
    why = ("resolved at the baseline to AGENTS.md, which the tree no longer holds; resolves now to .github/AGENTS.md; "
           "bare name; 1 match(es), e.g. .github/AGENTS.md")
    assert _verdicts(gated, "AGENTS.md") == {COPILOT: ("fail_regressed", why), PATH_RULE: ("fail_regressed", why)}


def test_a_name_only_github_holds_is_found_by_suffix_by_name_or_in_the_workflows(tmp_path, capsys):
    text = "# C\n\n- `workflows/ci.yml` runs the tests.\n- `dependabot.yml` updates the pins.\n- `lint.yml` lints.\n"
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": "x\n", COPILOT: text, ".github/dependabot.yml": "version: 2\n",
             ".github/workflows/ci.yml": "on: push\n", ".github/workflows/lint.yml": "on: push\n"}
    _, data = _scan(capsys, _write(tmp_path / "r", files))
    assert _verdicts(data, "workflows/ci.yml")[COPILOT] == (
        "ok_suffix", "below a directory the text does not name; 1 match(es), e.g. .github/workflows/ci.yml")
    assert _verdicts(data, "dependabot.yml")[COPILOT] == ("ok_basename", "bare name; 1 match(es), e.g. .github/dependabot.yml")
    assert _verdicts(data, "lint.yml")[COPILOT] == ("ok", ".github/workflows/lint.yml")


def test_a_cd_in_a_copilot_file_is_read_from_the_root(tmp_path, capsys):
    text = "# C\n\n```bash\ncd src && python app.py\n```\n"
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": "x\n", COPILOT: text, "src/app.py": "", ".github/src/app.py": ""}
    _, data = _scan(capsys, _write(tmp_path / "r", files))
    assert _verdicts(data, "app.py") == {COPILOT: ("ok", "src/app.py")}


@pytest.mark.parametrize(("file", "bases"), [
    (COPILOT, [""]),
    (PATH_RULE, [""]),
    (".github/instructions/py/tests.instructions.md", [""]),
    (".github/AGENTS.md", [".github", ""]),
    ("pkg/sub/AGENTS.md", ["pkg/sub", "pkg", ""]),
    (".claude/skills/fft/SKILL.md", [".claude/skills/fft", ".claude/skills", ".claude", ""]),
    (".claude/skills/fft/references/api.md", [".claude/skills/fft/references", ".claude/skills/fft", ".claude/skills", ".claude", ""]),
    (".github/agents/review.agent.md", [".github/agents", ".github", ""]),
    (".claude/CLAUDE.md", [".claude", ""]),
])
def test_only_the_copilot_instructions_are_read_from_the_root(file, bases):
    assert ancestors(file) == bases
    assert paths_from_root(file) is (bases == [""])
