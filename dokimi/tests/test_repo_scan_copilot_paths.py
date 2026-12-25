# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#2073, #2207: a relative path in an instruction file below the root that applies to the whole repository is tried at
the root only: the Copilot files, `.claude/CLAUDE.md`, and the rules of Claude Code, Cursor, Cline, Roo Code and Windsurf.

Contract: repo-evaluation-contract.md, section 8 (the paragraph "A path in a code span is tried at the file's directory",
its "is tried at the root only" sentence), and the ``fail_regressed`` rule of ``--baseline``.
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
REPO_WIDE = (".claude/CLAUDE.md", ".claude/rules/style.md", ".claude/rules/frontend/react.md", ".cursor/rules/style.mdc",
             ".clinerules/style.md", ".clinerules/notes.txt", ".roo/rules/style.md", ".roo/rules/notes.txt",
             ".roo/rules-code/style.md", ".roo/rules-code/notes.txt", ".windsurf/rules/style.md")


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
    return {c["file"]: (c["status"], c["why"]) for c in data["claims"] if c["claim"] == claim and c["file"].startswith(".")}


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


def _beside(file: str, name: str) -> str:
    return f"{file.rsplit('/', 1)[0]}/{name}"


def test_in_each_repository_wide_file_the_root_file_is_meant_and_deleting_it_fails_the_baseline_gate(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": "x\n"}
    for file in REPO_WIDE:
        files |= {file: "1. Read the root `AGENTS.md`. If absent, stop and report.\n", _beside(file, "AGENTS.md"): "n\n"}
    root, base = _write(tmp_path / "r", files), tmp_path / "before.json"
    _, data = _scan(capsys, root, "--out", str(base))
    assert _verdicts(data, "AGENTS.md") == dict.fromkeys(REPO_WIDE, ("ok", "AGENTS.md"))
    (root / "AGENTS.md").unlink()
    code, gated = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    statuses = {f: s for f, (s, _) in _verdicts(gated, "AGENTS.md").items()}
    assert (code, gated["baseline"]["new"], statuses) == (1, len(REPO_WIDE), dict.fromkeys(REPO_WIDE, "fail_regressed"))


def test_a_name_only_the_files_own_directory_holds_is_still_found(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": "x\n"}
    for file in REPO_WIDE:
        files |= {file: "See `extra/guide.md` and `beside.md`.\n", _beside(file, "extra/guide.md"): "n\n",
                  _beside(file, "beside.md"): "n\n"}
    files |= {".claude/CLAUDE.md": "See `extra/guide.md`, `beside.md` and `rules/style.md`.\n"}
    _, data = _scan(capsys, _write(tmp_path / "r", files))
    for claim, expected in (("extra/guide.md", dict.fromkeys(REPO_WIDE, "ok_suffix")),
                            ("beside.md", dict.fromkeys(REPO_WIDE, "ok_basename")),
                            ("rules/style.md", {".claude/CLAUDE.md": "ok_suffix"})):
        assert {f: s for f, (s, _) in _verdicts(data, claim).items()} == expected


def test_what_only_resolved_from_the_files_directory_resolves_when_written_from_the_root(tmp_path, capsys):
    text = ("`docs/guide.md` `.claude/docs/guide.md` `../src/app.py` `src/app.py` `linked/real.md` `.claude/linked/real.md`\n\n"
            "`python -m tool.extra`\n\n```bash\ncd only && python run.py\n```\n\n"
            "```bash\ncd .claude/only && python go.py\n```\n")
    files = {".github/dokimi/repo.yaml": MANIFEST, ".claude/CLAUDE.md": text, "AGENTS.md": "x\n", "src/app.py": "",
             "docs/other.md": "", ".claude/docs/guide.md": "", "shared/real.md": "", "tool/__init__.py": "",
             ".claude/tool/__init__.py": "", ".claude/tool/extra.py": "", ".claude/only/run.py": "", ".claude/only/go.py": ""}
    root = _write(tmp_path / "r", files)
    (root / ".claude/linked").symlink_to("../shared")
    _, data = _scan(capsys, root)
    assert {c["claim"]: c["status"] for c in data["claims"] if c["file"] == ".claude/CLAUDE.md"} == {
        "docs/guide.md": "fail", ".claude/docs/guide.md": "ok", "../src/app.py": "fail", "src/app.py": "ok",
        "linked/real.md": "unresolved", ".claude/linked/real.md": "ok", "tool.extra": "fail", "run.py": "unresolved",
        "go.py": "ok"}


def test_a_report_that_matched_the_file_beside_holds_it_until_recorded_again(tmp_path, capsys):
    files = {".github/dokimi/repo.yaml": MANIFEST, "AGENTS.md": "x\n", ".claude/AGENTS.md": "n\n",
             ".claude/CLAUDE.md": "Read `AGENTS.md`.\n"}
    root, base = _write(tmp_path / "r", files), tmp_path / "before.json"
    _scan(capsys, root, "--out", str(base))
    report = json.loads(base.read_text(encoding="utf-8"))
    claim, = [c for c in report["claims"] if c["file"] == ".claude/CLAUDE.md"]
    claim["match"] = claim["why"] = ".claude/AGENTS.md"  # as a scan before #2207 wrote it
    base.write_text(json.dumps(report), encoding="utf-8")
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert (code, _verdicts(data, "AGENTS.md")) == (0, {".claude/CLAUDE.md": ("ok", "AGENTS.md")})
    (root / "AGENTS.md").unlink()
    code, data = _scan(capsys, root, "--fail-on", "fail", "--baseline", str(base))
    assert (code, _verdicts(data, "AGENTS.md")[".claude/CLAUDE.md"][0]) == (0, "ok_basename")


@pytest.mark.parametrize(("file", "bases"), [
    (COPILOT, [""]),
    (PATH_RULE, [""]),
    (".github/instructions/py/tests.instructions.md", [""]),
    (".github/AGENTS.md", [".github", ""]),
    ("pkg/sub/AGENTS.md", ["pkg/sub", "pkg", ""]),
    (".claude/skills/fft/SKILL.md", [".claude/skills/fft", ".claude/skills", ".claude", ""]),
    (".claude/skills/fft/references/api.md", [".claude/skills/fft/references", ".claude/skills/fft", ".claude/skills", ".claude", ""]),
    (".github/agents/review.agent.md", [".github/agents", ".github", ""]),
    (".claude/CLAUDE.md", [""]),
    (".claude/rules/style.md", [""]),
    (".claude/rules/frontend/react.md", [""]),
    (".cursor/rules/style.mdc", [""]),
    (".clinerules/style.md", [""]),
    (".clinerules/notes.txt", [""]),
    (".roo/rules/style.md", [""]),
    (".roo/rules/notes.txt", [""]),
    (".roo/rules-code/style.md", [""]),
    (".roo/rules-code/notes.txt", [""]),
    (".windsurf/rules/style.md", [""]),
    ("lib/CLAUDE.md", ["lib", ""]),
    ("lib/GEMINI.md", ["lib", ""]),
    ("lib/.claude/rules/lib.md", ["lib/.claude/rules", "lib/.claude", "lib", ""]),
    ("lib/.cursor/rules/style.mdc", ["lib/.cursor/rules", "lib/.cursor", "lib", ""]),
])
def test_which_instruction_files_are_tried_at_the_root_only(file, bases):
    assert ancestors(file) == bases
    assert paths_from_root(file) is (bases == [""])
