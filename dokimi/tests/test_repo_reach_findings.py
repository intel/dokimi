# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""`repo reach` findings: each cell set against the profile's declared loading rules (no LLM).

The fake harness loads CLAUDE.md and AGENTS.md from the directory chain it works in. With FAKE_MODE=displace it
skips an AGENTS.md whenever a CLAUDE.md is in that chain, as Claude Code is measured to; with FAKE_MODE=both it
loads both, which the claude-code rules do not expect; with FAKE_MODE=claude_only it never loads AGENTS.md.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

from dokimi.artifacts import validate_artifact
from dokimi.cli import build_parser
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.reach import run_reach
from dokimi.repos.reach_findings import format_findings, reach_findings

FAKE = r'''
import json, os, re, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("1.2.3 (Fake)"); sys.exit(0)
mode = os.environ.get("FAKE_MODE", "displace")
prompt = args[args.index("-p") + 1]
tools = args[args.index("--tools") + 1]
cwd = Path.cwd().resolve()
root = next(p for p in [cwd, *cwd.parents] if (p / ".git").exists())
def chain(d):
    out = [d]
    while d != root:
        d = d.parent; out.append(d)
    return out
dirs = chain(cwd)
match = re.search(r"read the file (\S+),", prompt)
if match and tools == "Read":
    dirs += chain((root / match.group(1)).parent)
claude_in_chain = any((d / "CLAUDE.md").is_file() for d in chain(cwd))
files = []
for d in dict.fromkeys(dirs):
    files.append(d / "CLAUDE.md")
    if mode == "both" or (mode == "displace" and not claude_in_chain):
        files.append(d / "AGENTS.md")
text = "".join(p.read_text() for p in files if p.is_file())
answer = "\n".join(dict.fromkeys(re.findall(r"RC[0-9A-F]{6}", text))) or "NONE"
for e in [{"type": "system", "subtype": "init", "claude_code_version": "1.2.3"},
          {"type": "result", "subtype": "success", "is_error": False, "result": answer,
           "total_cost_usd": 0.0, "num_turns": 1, "usage": {}, "permission_denials": []}]:
    print(json.dumps(e))
'''


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _profile(tmp_path: Path) -> Path:
    script = tmp_path / "fake.py"
    script.write_text(FAKE, encoding="utf-8")
    raw = {
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable,
        "version_cmd": ["{bin}", str(script), "--version"],
        "invoke": ["{bin}", str(script), "-p", "{prompt}", "--model", "{model}", "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]},
        "config_dir_env": "FAKE_CONFIG_DIR", "env_allow": ["PATH", "FAKE_MODE"],
        "trace": "claude-stream-json",
        "guidance": {"names": ["CLAUDE.md", "CLAUDE.local.md", "AGENTS.md"], "imports": "@path", "claude_displaces_agents": True},
    }
    path = tmp_path / "fake.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for rel, text in files.items():
        _write(root, rel, text)
    _write(root, "evals/Dockerfile", "FROM scratch\n")
    _write(root, "evals/tasks/.keep", "")
    _write(root, "evals/repo-eval.yaml", yaml.safe_dump({
        "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals",
        "guidance": {"globs": ["**/AGENTS.md", "**/CLAUDE.md"]},
        "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}, "tasks": "evals/tasks",
    }))
    return root


def _findings(tmp_path, monkeypatch, files: dict[str, str], mode: str = "displace"):
    monkeypatch.setenv("FAKE_MODE", mode)
    root = _repo(tmp_path, files)
    tree = WorkTree(root)
    work = tmp_path / "work"
    work.mkdir()
    profile = load_profile(_profile(tmp_path))
    payload = run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"), profile=profile,
                        model="m", out_dir=tmp_path / "out", work_dir=work, salt="s")
    return payload, reach_findings(payload, tree, profile)


def _by(findings, kind):
    return {f["file"]: f for f in findings if f["kind"] == kind}


def test_agents_md_mentioned_but_not_imported_gets_the_import_hint(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {
        "CLAUDE.md": "# claude\nSee AGENTS.md for the build rules.\n", "AGENTS.md": "# agents\n"})
    declared = _by(findings, "as_declared")
    assert declared["CLAUDE.md"]["when"] == "start"
    agents = declared["AGENTS.md"]
    assert agents["when"] == "off" and agents["scenarios"]
    assert agents["hint"] == "CLAUDE.md mentions AGENTS.md but does not import it: add `@AGENTS.md` to CLAUDE.md"
    text = "\n".join(format_findings(findings))
    assert "as declared: AGENTS.md in cwd=." in text
    assert "    fix: CLAUDE.md mentions AGENTS.md but does not import it: add `@AGENTS.md` to CLAUDE.md" in text
    assert not _by(findings, "missing") and not _by(findings, "unexpected")


def test_agents_md_not_mentioned_gets_the_turned_off_hint(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# claude\n", "AGENTS.md": "# agents\n"})
    assert _by(findings, "as_declared")["AGENTS.md"]["hint"] == (
        "CLAUDE.md turns it off: add `@AGENTS.md` to CLAUDE.md to load it")


def test_an_imported_agents_md_that_does_not_load_is_missing_with_no_hint(tmp_path, monkeypatch):
    """Imported, budget expects it at start: the fake follows no import, so it is missing, and no displacement hint."""
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "@AGENTS.md\n", "AGENTS.md": "# agents\n"})
    missing = _by(findings, "missing")["AGENTS.md"]
    assert missing["when"] == "start" and "hint" not in missing
    assert not _by(findings, "unexpected")


def test_findings_are_ordered_by_kind_then_file(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# c\n", "AGENTS.md": "# a\n", "b/CLAUDE.md": "# b\n",
                                                    "b/x.txt": "x\n"}, mode="both")
    order = [(f["kind"], f["file"]) for f in findings]
    assert order == sorted(order, key=lambda o: (("as_declared", "missing", "unexpected").index(o[0]), o[1]))
    assert order[0] == ("as_declared", "CLAUDE.md") and order[-1] == ("unexpected", "AGENTS.md")
    assert ("as_declared", "b/CLAUDE.md") in order


def test_a_nested_agents_md_names_its_own_directorys_claude_file(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# c\n", "sub/AGENTS.md": "# a\n",
                                                    "sub/CLAUDE.local.md": "# local\n", "sub/x.txt": "x\n"})
    assert _by(findings, "as_declared")["sub/AGENTS.md"]["hint"] == (
        "sub/CLAUDE.local.md turns it off: add `@AGENTS.md` to sub/CLAUDE.local.md to load it")


def test_a_nested_agents_md_turned_off_by_the_root_names_the_root_file(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# c\n", "sub/AGENTS.md": "# a\n",
                                                    "sub/x.txt": "x\n"})
    assert _by(findings, "as_declared")["sub/AGENTS.md"]["hint"] == (
        "CLAUDE.md turns it off: add `@sub/AGENTS.md` to CLAUDE.md to load it")


def test_the_hint_names_the_claude_file_that_exists(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.local.md": "# l\n", "AGENTS.md": "# a\n"},
                            mode="claude_only")
    assert _by(findings, "as_declared")["AGENTS.md"]["hint"] == (
        "CLAUDE.local.md turns it off: add `@AGENTS.md` to CLAUDE.local.md to load it")


def test_a_profile_without_the_displacement_rules_has_no_findings(tmp_path, monkeypatch):
    payload, _ = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# c\n", "AGENTS.md": "# a\n"})
    raw = yaml.safe_load((tmp_path / "fake.yaml").read_text())
    raw["guidance"].pop("claude_displaces_agents")
    (tmp_path / "plain.yaml").write_text(yaml.safe_dump(raw))
    payload["harness"]["declared"] = {k: v for k, v in payload["harness"]["declared"].items()
                                      if k != "claude_displaces_agents"}
    assert reach_findings(payload, WorkTree(tmp_path / "repo"), load_profile(tmp_path / "plain.yaml")) == []


def test_a_saved_probe_without_salt_or_generated_at_has_no_findings(tmp_path, monkeypatch):
    from dokimi.commands.repo_reach import _findings as command_findings

    payload, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# c\n", "AGENTS.md": "# a\n"})
    tree, profile = WorkTree(tmp_path / "repo"), load_profile(tmp_path / "fake.yaml")
    assert findings and command_findings(tree, profile, payload) == findings
    for key in ("salt", "generated_at"):
        assert command_findings(tree, profile, {k: v for k, v in payload.items() if k != key}) == []


def test_a_turned_off_agents_md_that_loads_is_unexpected(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# claude\n", "AGENTS.md": "# agents\n"},
                            mode="both")
    agents = _by(findings, "unexpected")["AGENTS.md"]
    assert agents["hint"] == ("fake 1.2.3 loaded it although CLAUDE.md should turn it off: "
                              "the profile's displacement rule may not hold for this version")
    assert "unexpected: AGENTS.md in cwd=." in "\n".join(format_findings(findings))


def test_an_agents_md_alone_that_does_not_load_is_missing(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"AGENTS.md": "# agents\n"}, mode="claude_only")
    missing = _by(findings, "missing")["AGENTS.md"]
    assert missing["when"] == "start" and "hint" not in missing
    assert "expected but missing: AGENTS.md in " in "\n".join(format_findings(findings))


def test_a_nested_claude_md_is_expected_only_in_its_subtree(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# root\n", "sub/CLAUDE.md": "# sub\n",
                                                    "sub/x.txt": "x\n"})
    sub = _by(findings, "as_declared")["sub/CLAUDE.md"]
    assert sub["when"] == "lazy" and all("sub" in s for s in sub["scenarios"])
    assert "sub/CLAUDE.md" not in _by(findings, "missing")


def test_an_unknown_class_is_no_finding(tmp_path, monkeypatch):
    """A class another version of reach adds (held, say) has no declared expectation here: it is skipped."""
    payload, _ = _findings(tmp_path, monkeypatch, {"CLAUDE.md": "# c\n", "AGENTS.md": "# a\n"})
    for record in payload["records"]:
        record["class"] = "held"
    tree = WorkTree(tmp_path / "repo")
    assert reach_findings(payload, tree, load_profile(tmp_path / "fake.yaml")) == []


def test_the_cli_prints_findings_and_writes_them_to_reach_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "displace")
    root = _repo(tmp_path, {"CLAUDE.md": "Read AGENTS.md first.\n", "AGENTS.md": "# a\n"})
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    args = build_parser().parse_args([
        "repo", "reach", str(root), "--manifest", "evals/repo-eval.yaml", "--harness", str(_profile(tmp_path)),
        "--model", "m", "--out-dir", str(out), "--work-dir", str(work), "--salt", "s", "--scenarios", "root"])
    args.func(args)
    printed = capsys.readouterr().out
    assert "Findings (against the harness profile's declared loading rules):" in printed
    assert "add `@AGENTS.md` to CLAUDE.md" in printed
    stored = json.loads((out / "reach.json").read_text())
    validate_artifact("guidance_reach", stored)
    assert {"kind": "as_declared", "file": "AGENTS.md", "scenarios": ["cwd=."], "when": "off",
            "hint": "CLAUDE.md mentions AGENTS.md but does not import it: add `@AGENTS.md` to CLAUDE.md"} \
        in stored["findings"]


def test_a_nested_agents_md_turned_off_by_a_root_local_file_names_that_file(tmp_path, monkeypatch):
    _, findings = _findings(tmp_path, monkeypatch, {"CLAUDE.local.md": "# l\n", "sub/AGENTS.md": "# a\n",
                                                    "sub/x.txt": "x\n"}, mode="claude_only")
    assert _by(findings, "as_declared")["sub/AGENTS.md"]["hint"] == (
        "CLAUDE.local.md turns it off: add `@sub/AGENTS.md` to CLAUDE.local.md to load it")
