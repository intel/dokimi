# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo reach: the ``held`` class of an external @import awaiting approval, and ``--reps`` with a majority vote.

The fake harness loads CLAUDE.md from the cwd up to the git root and follows its ``@`` imports; an import of a file
outside the cwd loads only when the per-run config dir approves external imports for the git root, as Claude Code
keeps that approval. With FAKE_SCRIPT it answers rep by rep from a scripted list instead.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from dokimi.artifacts import validate_artifact
from dokimi.cli import build_parser
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.reach import format_matrix, run_reach
from dokimi.repos.reach_held import ApprovalError, check_approval, import_edges, mark_held
from dokimi.repos.reach_reps import merged_row, vote, voted
from dokimi.repos.receipt import _STATE

FAKE = r'''
import json, os, re, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("1.2.3"); sys.exit(0)
prompt = args[args.index("-p") + 1]
cfg = Path(os.environ["FAKE_CONFIG_DIR"])
cwd = Path.cwd().resolve()
root = next(p for p in [cwd, *cwd.parents] if (p / ".git").exists())
script = os.environ.get("FAKE_SCRIPT")
if script:  # one scripted answer per call, in order; "error" exits non-zero
    counter = Path(script + ".n")
    n = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(n + 1))
    answer = json.loads(Path(script).read_text())[n]
    if answer == "error":
        sys.exit(5)
else:
    approval = cfg / ".claude.json"
    projects = json.loads(approval.read_text())["projects"] if approval.exists() else {}
    approved = projects.get(root.as_posix(), {}).get("hasClaudeMdExternalIncludesApproved") is True
    loaded, queue = [], []
    d = cwd
    while True:
        queue.append(d / "CLAUDE.md")
        if d == root: break
        d = d.parent
    while queue:
        f = queue.pop(0)
        if not f.is_file() or f in loaded: continue
        loaded.append(f)
        for target in re.findall(r"(?<!\S)@(\S+\.md)", f.read_text()):
            path = (f.parent / target).resolve()
            if cwd in path.parents or approved:
                queue.append(path)
    answer = "\n".join(re.findall(r"RC[0-9A-F]{6}", "".join(p.read_text() for p in loaded))) or "NONE"
init = {} if os.environ.get("FAKE_NO_VERSION") else {"claude_code_version": "1.2.3"}
events = [{"type": "system", "subtype": "init", **init},
          {"type": "result", "subtype": "success", "is_error": False, "result": answer,
           "total_cost_usd": 0.001, "num_turns": 1, "usage": {"input_tokens": 1, "output_tokens": 1}}]
for e in events:
    print(json.dumps(e))
'''

GATE = {"file": ".claude.json", "flags": ["hasClaudeMdExternalIncludesApproved", "hasClaudeMdExternalIncludesWarningShown"]}


def _profile(tmp_path: Path, gate: bool = True) -> Path:
    script = tmp_path / "fake_harness.py"
    script.write_text(FAKE, encoding="utf-8")
    raw = {
        "schema": "harness_profile.v1", "name": "fake", "bin": sys.executable,
        "version_cmd": ["{bin}", str(script), "--version"],
        "invoke": ["{bin}", str(script), "-p", "{prompt}", "--model", "{model}", "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]},
        "config_dir_env": "FAKE_CONFIG_DIR", "env_allow": ["PATH", "FAKE_SCRIPT", "FAKE_NO_VERSION", "LD_LIBRARY_PATH"],
        "trace": "claude-stream-json", "guidance": {"names": ["CLAUDE.md", "AGENTS.md"], "imports": "@path"},
        **({"external_import_approval": GATE} if gate else {}),
    }
    path = tmp_path / "fake.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def _repo(tmp_path: Path) -> Path:
    """A root CLAUDE.md importing the root AGENTS.md, and a subfolder whose own CLAUDE.md makes it a cwd scenario."""
    root = tmp_path / "repo"
    for rel, text in {"CLAUDE.md": "# root\n@AGENTS.md\n", "AGENTS.md": "# agents\n",
                      ".github/CLAUDE.md": "# github\n", "evals/tasks/.keep": "", "evals/Dockerfile": "FROM scratch\n",
                      "evals/repo-eval.yaml": yaml.safe_dump({
                          "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals",
                          "guidance": {"globs": ["**/AGENTS.md", "**/CLAUDE.md"]},
                          "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}, "tasks": "evals/tasks"})}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _reach(tmp_path: Path, monkeypatch, gate: bool = True, **kwargs):
    root = _repo(tmp_path)
    tree = WorkTree(root)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"),
                     profile=load_profile(_profile(tmp_path, gate)), model="m", out_dir=tmp_path / "out",
                     work_dir=work, salt="s", kinds=("root", "cwd"), **kwargs)


def _cell(payload, file: str, scenario: str) -> dict:
    return next(r for r in payload["records"] if r["file"] == file and r["scenario"] == scenario)


def test_an_external_import_is_held_without_the_approval_and_loaded_with_it(tmp_path, monkeypatch):
    held = _reach(tmp_path / "a", monkeypatch)
    assert _cell(held, "AGENTS.md", "cwd=.github")["class"] == "held"
    assert _cell(held, "AGENTS.md", "cwd=.")["class"] == "loaded"  # inside the cwd: no approval needed
    assert _cell(held, "CLAUDE.md", "cwd=.github")["class"] == "loaded"
    assert held["external_imports_approved"] is False and held["summary"]["by_class"]["held"] == 1
    assert list(held["summary"]["by_class"]) == ["loaded", "truncated", "fetched", "held", "not_loaded", "error"]
    assert "reps" not in held and "confirm_surprises" not in held
    assert "H held" in format_matrix(held)
    validate_artifact("guidance_reach", {"schema_version": "guidance_reach.v1", **held})

    approved = _reach(tmp_path / "b", monkeypatch, approve_external_imports=True)
    assert _cell(approved, "AGENTS.md", "cwd=.github")["class"] == "loaded"  # the fake read the written approval
    assert approved["external_imports_approved"] is True
    assert "pre-approved" in format_matrix(approved)


def test_a_profile_without_the_gate_keeps_not_loaded_and_refuses_the_flag(tmp_path, monkeypatch):
    payload = _reach(tmp_path, monkeypatch, gate=False)
    assert _cell(payload, "AGENTS.md", "cwd=.github")["class"] == "not_loaded"
    assert "external_imports_approved" not in payload
    with pytest.raises(ApprovalError, match="external_import_approval"):
        check_approval(load_profile(_profile(tmp_path, gate=False)), True)
    check_approval(load_profile(_profile(tmp_path, gate=False)), False)
    check_approval(load_profile(_profile(tmp_path)), True)  # a gated profile takes the flag


def test_the_approval_is_written_for_the_workspace_and_the_cwd_even_in_a_nested_file(tmp_path):
    from dataclasses import replace

    from dokimi.repos.reach_held import write_approval
    profile = replace(load_profile(_profile(tmp_path)), external_import_approval={**GATE, "file": "sub/approval.json"})
    write_approval(profile, tmp_path / "cfg", tmp_path / "ws", ".github")
    written = json.loads((tmp_path / "cfg" / "sub" / "approval.json").read_text())
    flags = dict.fromkeys(GATE["flags"], True)
    assert written == {"projects": {(tmp_path / "ws").as_posix(): flags, (tmp_path / "ws" / ".github").as_posix(): flags}}


def test_mark_held_relabels_only_not_loaded_cells_reached_from_a_seen_importer():
    def rec(f, s, c):
        return {"file": f, "scenario": s, "class": c}
    # the held file's import comes first, so it is held only on a second pass
    edges = {"AGENTS.md": {"sub/x.md"}, "CLAUDE.md": {"AGENTS.md"}, "lost.md": {"y.md"}}
    records = [rec("CLAUDE.md", "cwd=sub", "loaded"), rec("AGENTS.md", "cwd=sub", "not_loaded"),
               rec("sub/x.md", "cwd=sub", "not_loaded"),  # inside the cwd, but imported by a held file
               rec("lost.md", "cwd=sub", "not_loaded"), rec("y.md", "cwd=sub", "not_loaded"),  # importer unseen
               rec("CLAUDE.md", "cwd=other", "error"), rec("AGENTS.md", "cwd=other", "not_loaded"),
               rec("CLAUDE.md", "cwd=.", "loaded"), rec("AGENTS.md", "cwd=.", "not_loaded"),  # root cwd: never outside
               rec("CLAUDE.md", "cwd=t", "truncated"), rec("AGENTS.md", "cwd=t", "not_loaded"),  # a truncated importer
               rec("in.md", "cwd=sub2", "loaded"), rec("sub2/y.md", "cwd=sub2", "not_loaded")]  # inside the cwd
    edges["in.md"] = {"sub2/y.md"}
    mark_held(records, {"cwd=sub": "sub", "cwd=other": "other", "cwd=.": "", "cwd=t": "t", "cwd=sub2": "sub2"}, edges)
    assert [r["class"] for r in records] == ["loaded", "held", "held", "not_loaded", "not_loaded", "error",
                                             "not_loaded", "loaded", "not_loaded", "truncated", "held",
                                             "loaded", "not_loaded"]


def test_import_edges_skip_code_and_name_an_alias_target(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    (root / "CLAUDE.md").write_text("@AGENTS.md\n`@skip.md`\n```\n@fenced.md\n```\n@LINK.md\n", encoding="utf-8")
    for name in ("AGENTS.md", "skip.md", "fenced.md", "real.md"):
        (root / name).write_text("x\n", encoding="utf-8")
    edges = import_edges(WorkTree(root), {"CLAUDE.md": [], "AGENTS.md": [], "skip.md": [], "fenced.md": [],
                                          "real.md": ["LINK.md"]})
    assert edges == {"CLAUDE.md": {"AGENTS.md", "real.md"}}


def test_import_edges_resolve_from_the_importer_folder_and_skip_a_self_import(tmp_path):
    root = tmp_path / "r"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "CLAUDE.md").write_text("@x.md\n@SELF.md\n@../top.md\n", encoding="utf-8")
    for name in ("sub/x.md", "x.md", "top.md"):
        (root / name).write_text("x\n", encoding="utf-8")
    edges = import_edges(WorkTree(root), {"sub/CLAUDE.md": ["sub/SELF.md"], "sub/x.md": [], "x.md": [], "top.md": []})
    assert edges == {"sub/CLAUDE.md": {"sub/x.md", "top.md"}}


def test_a_version_missing_from_the_trace_keeps_the_version_command_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_NO_VERSION", "1")
    payload = _reach(tmp_path, monkeypatch)
    assert payload["harness"]["version"] == "1.2.3"
    assert {r["harness_version"] for r in payload["records"]} == {"1.2.3"}


def test_a_held_cell_reads_unknown_in_the_receipt():
    assert _STATE.get("held", "unknown") == "unknown"


@pytest.mark.parametrize(("classes", "expected"), [
    (["loaded", "not_loaded", "loaded"], ("loaded", 0.6667)),
    (["not_loaded", "loaded"], ("not_loaded", 0.5)),  # a tie: the class seen first
    (["error", "loaded", "error"], ("loaded", 1.0)),  # an errored rep does not vote
    (["error", "error"], ("error", 0.0)),
])
def test_vote_is_the_majority_of_usable_reps(classes, expected):
    assert vote(classes) == expected


def test_voted_takes_the_tokens_of_a_rep_of_the_winning_class():
    reps = [{"head": True, "tail": False, "read_by_tool": False, "class": "truncated"},
            {"head": True, "tail": True, "read_by_tool": False, "class": "loaded"},
            {"head": True, "tail": True, "read_by_tool": False, "class": "loaded"}]
    assert voted(reps) == {**reps[1], "reps": ["truncated", "loaded", "loaded"], "agreement": 0.6667}
    assert voted(reps[:1]) == reps[0]  # one rep: the record is unchanged


def test_merged_row_errors_only_when_every_rep_errored():
    ok = {"id": "cwd=.", "error": None, "cost_usd": 0.01, "reported": ["RCAAAAAA"], "unknown": [], "prose": 0}
    bad = {"id": "cwd=.", "error": "exit 5", "cost_usd": None, "reported": [], "unknown": [], "prose": None}
    row = merged_row([bad, ok, {**ok, "prose": 12, "unknown": ["RC000000"]}])
    assert row["error"] is None and row["cost_usd"] == 0.02 and row["prose"] == 12 and row["unknown"] == ["RC000000"]
    assert len(row["reps"]) == 3
    assert merged_row([bad, bad])["error"] == "exit 5"


def test_reps_run_each_scenario_n_times_and_vote_per_cell(tmp_path, monkeypatch):
    # what each call answers, in run order: cwd=. three times, then cwd=.github three times
    from dokimi.repos.reach import token
    agents = [token("s", "AGENTS.md", p) for p in ("head", "tail")]
    full = "\n".join(agents)
    script = tmp_path / "script.json"
    script.write_text(json.dumps([full, "NONE", full, "error", "NONE", "NONE"]), encoding="utf-8")
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    payload = _reach(tmp_path, monkeypatch, gate=False, reps=3)
    root_cell = _cell(payload, "AGENTS.md", "cwd=.")
    assert root_cell["class"] == "loaded" and root_cell["reps"] == ["loaded", "not_loaded", "loaded"]
    assert root_cell["agreement"] == 0.6667
    gh = _cell(payload, "AGENTS.md", "cwd=.github")
    assert gh["class"] == "not_loaded" and gh["reps"] == ["error", "not_loaded", "not_loaded"] and gh["agreement"] == 1.0
    assert payload["reps"] == 3 and [len(s["reps"]) for s in payload["scenarios"]] == [3, 3]
    assert all(not s["error"] for s in payload["scenarios"])
    traces = sorted(p.name for p in (tmp_path / "out" / "traces").iterdir() if p.suffix == ".stdout")
    assert traces == [f"{n:02d}-{sid}-r{k}.stdout" for n, sid in enumerate(("cwd_.", "cwd_.github")) for k in (1, 2, 3)]
    text = format_matrix(payload)
    assert "majority of 3 reps" in text and "split: AGENTS.md in cwd=.: loaded by 67%" in text
    validate_artifact("guidance_reach", {"schema_version": "guidance_reach.v1", **payload})
    assert int(Path(str(script) + ".n").read_text()) == 6


def test_the_cli_takes_reps_and_the_approval_and_from_refuses_them():
    args = build_parser().parse_args(["repo", "reach", ".", "--reps", "2", "--approve-external-imports",
                                      "--confirm-surprises", "--model", "m"])
    assert args.reps == 2 and args.approve_external_imports is True
    from dokimi.commands.repo_reach import _probe_flags_given
    assert set(_probe_flags_given(args)) >= {"--reps", "--approve-external-imports", "--confirm-surprises"}


def test_surprises_name_only_cells_that_contradict_an_ancestors_of_cwd_profile():
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises

    plan = [S(id="cwd=.", cwd="", read=None), S(id="read=sub", cwd="", read="sub/REACH_PROBE.txt"),
            S(id="cwd=sub", cwd="sub", read=None)]

    def rec(f, s, c):
        return {"file": f, "scenario": s, "class": c}
    records = [rec("CLAUDE.md", "cwd=.", "loaded"), rec("sub/CLAUDE.md", "cwd=.", "loaded"),  # nested at start
               rec("sub/CLAUDE.md", "read=sub", "loaded"),  # lazy on the read path: expected
               rec("sub/CLAUDE.md", "cwd=sub", "loaded"), rec("CLAUDE.md", "cwd=sub", "truncated"),
               rec("docs/CLAUDE.md", "cwd=sub", "loaded"),  # imported by a file seen there
               rec(".claude/CLAUDE.md", "cwd=.", "loaded"),  # project memory at the root
               rec("other/notes.md", "cwd=.", "loaded")]  # not named like the harness's guidance
    edges = {"sub/CLAUDE.md": {"docs/CLAUDE.md"}}
    assert surprises(records, plan, ("CLAUDE.md",), edges) == {("sub/CLAUDE.md", "cwd=."), ("CLAUDE.md", "cwd=sub")}


def test_confirm_surprises_reruns_only_the_scenario_with_a_surprise_and_revotes_its_cell(tmp_path, monkeypatch):
    from dokimi.repos.reach import token
    root = "\n".join(token("s", "CLAUDE.md", p) for p in ("head", "tail"))
    gh = "\n".join(token("s", ".github/CLAUDE.md", p) for p in ("head", "tail"))
    script = tmp_path / "script.json"
    # cwd=. claims .github/CLAUDE.md (a surprise), cwd=.github is as expected, then cwd=. twice more without it
    script.write_text(json.dumps([root + "\n" + gh, root + "\n" + gh, root, root]), encoding="utf-8")
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    payload = _reach(tmp_path, monkeypatch, gate=False, confirm_surprises=True)
    odd = _cell(payload, ".github/CLAUDE.md", "cwd=.")
    assert odd["class"] == "not_loaded" and odd["confirmed"] is True
    assert odd["reps"] == ["loaded", "not_loaded", "not_loaded"]
    plain = _cell(payload, "CLAUDE.md", "cwd=.")
    assert plain["class"] == "loaded" and "reps" not in plain and "confirmed" not in plain  # voted on its first run
    assert "reps" not in _cell(payload, ".github/CLAUDE.md", "cwd=.github")
    assert int(Path(str(script) + ".n").read_text()) == 4  # cwd=.github was not run again
    assert payload["confirm_surprises"] == 2 and len(payload["scenarios"][0]["reps"]) == 3
    assert "confirmed: .github/CLAUDE.md in cwd=. is not_loaded over 3 runs" in format_matrix(payload)
    validate_artifact("guidance_reach", {"schema_version": "guidance_reach.v1", **payload})


def _cli(tmp_path, *extra):
    root = _repo(tmp_path)
    return build_parser().parse_args(["repo", "reach", str(root), "--harness", str(_profile(tmp_path)), "--model", "m",
                                      "--scenarios", "root,cwd", "--out-dir", str(tmp_path / "out"), *extra])


def test_the_cli_runs_once_by_default_and_names_the_reps_it_was_given(tmp_path, capsys):
    args = _cli(tmp_path / "a")
    args.func(args)
    assert (args.max_turns, args.budget, args.timeout, args.reps) == (4, 0.10, 300, 1)  # the probe's defaults
    once = json.loads((tmp_path / "a" / "out" / "reach.json").read_text())
    assert "reps" not in once and "reps" not in once["records"][0]
    assert "scenarios, at most" in capsys.readouterr().err

    args = _cli(tmp_path / "b", "--reps", "2")
    args.func(args)
    assert json.loads((tmp_path / "b" / "out" / "reach.json").read_text())["reps"] == 2
    assert "2 scenarios x 2 reps, at most" in capsys.readouterr().err


def test_the_cli_refuses_the_approval_for_a_profile_without_the_gate(tmp_path):
    args = build_parser().parse_args(["repo", "reach", str(tmp_path), "--harness", "copilot", "--model", "m",
                                      "--approve-external-imports"])
    with pytest.raises(Exception, match="external_import_approval"):
        args.func(args)


def test_the_cli_accepts_confirm_surprises_for_an_ancestors_of_cwd_profile(tmp_path):
    args = build_parser().parse_args(["repo", "reach", str(tmp_path / "missing"), "--harness", "claude-code",
                                      "--model", "m", "--confirm-surprises"])
    with pytest.raises(Exception) as caught:
        args.func(args)
    assert "--confirm-surprises" not in str(caught.value)


def test_confirm_surprises_is_refused_for_a_profile_it_cannot_judge(tmp_path):
    from dokimi.repos.reach_reps import checks_surprises
    assert checks_surprises(load_profile("claude-code").guidance) and checks_surprises(load_profile("codex").guidance)
    assert not checks_surprises(load_profile("copilot").guidance)
    args = build_parser().parse_args(["repo", "reach", str(tmp_path), "--harness", "copilot", "--model", "m",
                                      "--confirm-surprises"])
    with pytest.raises(Exception, match="--confirm-surprises judges"):
        args.func(args)


def test_a_saved_matrix_cell_that_is_not_a_string_is_named_not_raised():
    from dokimi.repos.reach_report import saved_matrix_problem
    problem = saved_matrix_problem({"summary": {"matrix": {"CLAUDE.md": {"cwd=.": ["held"]}}}})
    assert problem == "summary.matrix['CLAUDE.md']['cwd=.'] is ['held'], not a reach class"
    assert saved_matrix_problem({"summary": {"matrix": {"CLAUDE.md": {"cwd=.": "held"}}}}) is None
