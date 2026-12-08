# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo reach: the ``held`` class of an external @import awaiting approval, and ``--reps`` with a majority vote.

The fake harness loads CLAUDE.md from the cwd up to the git root and follows its ``@`` imports; an import of a file
outside the cwd loads only when the per-run config dir approves external imports for the git root, as Claude Code
keeps that approval. With FAKE_SCRIPT it answers rep by rep from a scripted list instead.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
import yaml

from dokimi.artifacts import validate_artifact
from dokimi.cli import build_parser
from dokimi.repos import WorkTree, load_manifest
from dokimi.repos.harness_profile import load_profile
from dokimi.repos.reach import format_matrix, run_reach
from dokimi.repos.reach_held import ApprovalError, ImportGraph, check_approval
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
versions = os.environ.get("FAKE_VERSIONS", "1.2.3").split(",")
calls = Path(cfg.parent / "calls")
k = int(calls.read_text()) if calls.exists() else 0
calls.write_text(str(k + 1))
init = {} if os.environ.get("FAKE_NO_VERSION") else {"claude_code_version": versions[min(k, len(versions) - 1)]}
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
        "invoke": ["{bin}", str(script), "-p", "{prompt}", "--model", "{model}", "--budget", "{budget}", "{tools}"],
        "tools": {"none": ["--tools", ""], "read": ["--tools", "Read"]},
        "config_dir_env": "FAKE_CONFIG_DIR", "env_allow": ["PATH", "FAKE_SCRIPT", "FAKE_NO_VERSION", "FAKE_VERSIONS", "LD_LIBRARY_PATH"],
        "trace": "claude-stream-json", "guidance": {"names": ["CLAUDE.md", "AGENTS.md"], "imports": "@path", "resolution": "ancestors-of-cwd"},
        **({"external_import_approval": GATE} if gate else {}),
    }
    path = tmp_path / "fake.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def _repo(tmp_path: Path, claude: str = "# root\n@AGENTS.md\n") -> Path:
    """A root CLAUDE.md importing the root AGENTS.md, and a subfolder whose own CLAUDE.md makes it a cwd scenario."""
    root = tmp_path / "repo"
    for rel, text in {"CLAUDE.md": claude, "AGENTS.md": "# agents\n",
                      ".github/CLAUDE.md": "# github\n", "evals/tasks/.keep": "", "evals/Dockerfile": "FROM scratch\n",
                      "evals/repo-eval.yaml": yaml.safe_dump({
                          "schema": "repo_manifest.v1", "id": "toy", "eval_dir": "evals",
                          "guidance": {"globs": ["**/AGENTS.md", "**/CLAUDE.md"]},
                          "entry_points": {"grade": "python3 evals/grade.py {run_dir}"}, "tasks": "evals/tasks"})}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _reach(tmp_path: Path, monkeypatch, gate: bool = True, profile: Path | None = None,
           claude: str = "# root\n@AGENTS.md\n", **kwargs):
    root = _repo(tmp_path, claude)
    tree = WorkTree(root)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return run_reach(tree=tree, manifest=load_manifest(tree, "evals/repo-eval.yaml"),
                     profile=load_profile(profile or _profile(tmp_path, gate)), model="m", out_dir=tmp_path / "out",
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


def _graph(tmp_path: Path, files: dict[str, str], groups: dict[str, list[str]], depth: int | None = None,
           imports: str | None = "@path") -> ImportGraph:
    from types import SimpleNamespace
    root = tmp_path / "r"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    profile = SimpleNamespace(guidance_names=("CLAUDE.md", "AGENTS.md"), import_max_depth=depth,
                              follows_imports=imports is not None)
    return ImportGraph(WorkTree(root), groups, profile)


def _imported(graph: ImportGraph, records: list[dict], plan: list) -> dict[str, set[str]]:
    """ImportGraph.imported for one rep per scenario, the records' classes."""
    from types import SimpleNamespace
    files = list(dict.fromkeys(r["file"] for r in records))
    per_reps = [[[{"class": next((r["class"] for r in records if r["file"] == f and r["scenario"] == s.id),
                                 "not_loaded")} for f in files]] for s in plan]
    return graph.imported(plan, per_reps, [SimpleNamespace(path=f) for f in files])


def _held(graph: ImportGraph, classes: dict[str, str], cwd: str, read: str | None) -> set[str]:
    return graph.walk(classes, cwd, read)[0]


def test_held_relabels_only_not_loaded_cells_reached_from_a_seen_importer(tmp_path):
    graph = _graph(tmp_path, {"CLAUDE.md": "@AGENTS.md\n", "AGENTS.md": "@sub/x.md\n", "sub/x.md": "x\n",
                              "lost.md": "@y.md\n", "y.md": "y\n", "sub2/CLAUDE.md": "@y2.md\n", "sub2/y2.md": "y\n"},
                   {f: [] for f in ("CLAUDE.md", "AGENTS.md", "sub/x.md", "lost.md", "y.md", "sub2/CLAUDE.md",
                                    "sub2/y2.md")})
    base = dict.fromkeys(graph.routes_of, "not_loaded")
    # sub/x.md lies inside the cwd, but a held file imports it; lost.md is no guidance file and was not seen
    assert _held(graph, {**base, "CLAUDE.md": "loaded"}, "sub", None) == {"AGENTS.md", "sub/x.md"}
    assert _held(graph, {**base, "CLAUDE.md": "truncated"}, "sub", None) == {"AGENTS.md", "sub/x.md"}
    assert _held(graph, {**base, "CLAUDE.md": "error"}, "sub", None) == set()
    assert _held(graph, {**base, "CLAUDE.md": "loaded"}, "", None) == set()  # root cwd: nothing is outside
    assert _held(graph, {**base, "sub2/CLAUDE.md": "loaded"}, "sub2", None) == set()  # inside the cwd: not_loaded
    assert _held(graph, {**base, "CLAUDE.md": "loaded", "AGENTS.md": "loaded"}, "sub", None) == set()  # measured wins


def test_imports_skip_code_and_name_an_alias_target(tmp_path):
    graph = _graph(tmp_path, {"CLAUDE.md": "@AGENTS.md\n`@skip.md`\n```\n@fenced.md\n```\n@LINK.md\n",
                              "AGENTS.md": "x\n", "skip.md": "x\n", "fenced.md": "x\n", "real.md": "x\n"},
                   {"CLAUDE.md": [], "AGENTS.md": [], "skip.md": [], "fenced.md": [], "real.md": ["LINK.md"]})
    assert graph.edges == {"CLAUDE.md": ["AGENTS.md", "LINK.md"]}  # the link as named, its target real.md
    assert graph.target_of["LINK.md"] == "real.md"


def test_imports_resolve_from_the_importer_folder_and_skip_a_self_import(tmp_path):
    graph = _graph(tmp_path, {"sub/CLAUDE.md": "@x.md\n@SELF.md\n@../top.md\n", "sub/x.md": "x\n", "x.md": "x\n",
                              "top.md": "x\n"},
                   {"sub/CLAUDE.md": ["sub/SELF.md"], "sub/x.md": [], "x.md": [], "top.md": []})
    # each route of the file has the same folder, so the same imports; @SELF.md names the file itself
    assert graph.edges == {"sub/CLAUDE.md": ["sub/x.md", "top.md"], "sub/SELF.md": ["sub/x.md", "top.md"]}


def test_a_profile_that_follows_no_import_has_no_edges_and_holds_nothing(tmp_path):
    graph = _graph(tmp_path, {"AGENTS.md": "@sub/AGENTS.md\n", "sub/AGENTS.md": "x\n"},
                   {"AGENTS.md": [], "sub/AGENTS.md": []}, imports=None)
    assert graph.edges == {}
    assert _held(graph, {"AGENTS.md": "loaded", "sub/AGENTS.md": "not_loaded"}, "other", None) == set()


def test_held_stops_at_the_profile_import_depth(tmp_path):
    chain = {"CLAUDE.md": "@c1.md\n", **{f"c{i}.md": f"@c{i + 1}.md\n" for i in range(1, 5)}, "c5.md": "end\n"}
    graph = _graph(tmp_path, chain, {f: [] for f in chain}, depth=4)
    classes = {**dict.fromkeys(chain, "not_loaded"), "CLAUDE.md": "loaded"}
    assert _held(graph, classes, "sub", None) == {"c1.md", "c2.md", "c3.md", "c4.md"}  # c5 is a fifth hop
    unlimited = _graph(tmp_path / "u", chain, {f: [] for f in chain})
    assert _held(unlimited, classes, "sub", None) == {f"c{i}.md" for i in range(1, 6)}
    # a measured file in the chain keeps its class and still counts its hop
    assert _held(graph, {**classes, "c2.md": "loaded"}, "sub", None) == {"c1.md", "c3.md", "c4.md"}


def test_held_resolves_an_import_from_the_link_the_harness_read(tmp_path):
    files = {"docs/shared.md": "@AGENTS.md\n", "AGENTS.md": "root\n", "docs/AGENTS.md": "docs\n"}
    graph = _graph(tmp_path, files, {"docs/shared.md": ["CLAUDE.md"], "AGENTS.md": [], "docs/AGENTS.md": []})
    classes = {"docs/shared.md": "loaded", "AGENTS.md": "not_loaded", "docs/AGENTS.md": "not_loaded"}
    # read as the root CLAUDE.md, @AGENTS.md is the root AGENTS.md; docs/AGENTS.md is no import of that route
    assert _held(graph, classes, ".github", None) == {"AGENTS.md"}
    # in docs/ too only the root link is a guidance file that loads by itself: docs/AGENTS.md is never its import
    assert _held(graph, classes, "docs", None) == {"AGENTS.md"}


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
    imported = {"cwd=sub": {"docs/CLAUDE.md"}}
    assert surprises(records, plan, ("CLAUDE.md",), imported) == {("sub/CLAUDE.md", "cwd=."), ("CLAUDE.md", "cwd=sub")}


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


def test_held_is_decided_per_rep_before_the_vote(tmp_path, monkeypatch):
    from dokimi.repos.reach import token
    claude = [token("s", "CLAUDE.md", p) for p in ("head", "tail")]
    script = tmp_path / "script.json"
    # cwd=. three times, then cwd=.github: CLAUDE.md not reported, reported, half reported; AGENTS.md never
    script.write_text(json.dumps(["NONE"] * 3 + ["NONE", "\n".join(claude), claude[0]]), encoding="utf-8")
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    payload = _reach(tmp_path, monkeypatch, reps=3)
    cell = _cell(payload, "AGENTS.md", "cwd=.github")
    assert cell["reps"] == ["not_loaded", "held", "held"]
    assert cell["class"] == "held" and cell["agreement"] == 0.6667
    assert "split: AGENTS.md in cwd=.github: held by 67% of not_loaded, held, held" in format_matrix(payload)
    validate_artifact("guidance_reach", {"schema_version": "guidance_reach.v1", **payload})


def test_surprises_judge_a_link_by_its_own_folder_and_nested_memory_by_its_parent():
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises

    plan = [S(id="cwd=.", cwd="", read=None), S(id="cwd=sub", cwd="sub", read=None)]

    def rec(f, s, c):
        return {"file": f, "scenario": s, "class": c}
    records = [rec(".agents/CLAUDE.md", "cwd=.", "loaded"),  # loaded through its root link .claude/CLAUDE.md
               rec("docs/shared.md", "cwd=.", "loaded"),  # through the root link CLAUDE.md, no guidance name itself
               rec("sub/.claude/CLAUDE.md", "cwd=sub", "loaded"),  # project memory of sub
               rec("other/.claude/CLAUDE.md", "cwd=sub", "loaded"),  # project memory of another folder
               rec("lib/notes.md", "cwd=.", "loaded")]
    aliases = {".agents/CLAUDE.md": (".claude/CLAUDE.md",), "docs/shared.md": ("CLAUDE.md",),
               "lib/notes.md": ("lib/CLAUDE.md",)}  # a nested link: lib is no ancestor of the root
    assert surprises(records, plan, ("CLAUDE.md",), {}, aliases) == {("other/.claude/CLAUDE.md", "cwd=sub"),
                                                                      ("lib/notes.md", "cwd=.")}


def test_a_truncated_cell_of_a_chain_past_the_declared_size_limit_is_no_surprise(tmp_path):
    """Codex cuts the joined chain at project_doc_max_bytes: a cell truncated where the files seen in its scenario
    exceed it together is the declared cut; under it, the truncation is still a surprise."""
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import file_sizes, surprises

    for name, size in (("AGENTS.md", 24_576), ("sub/AGENTS.md", 16_384), ("other/AGENTS.md", 100)):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x" * size, encoding="utf-8")
    sizes = file_sizes(tmp_path, ["AGENTS.md", "sub/AGENTS.md", "other/AGENTS.md"])
    limit = load_profile("codex").guidance_max_bytes
    assert limit == 32768 and load_profile("claude-code").guidance_max_bytes is None
    plan = [S(id="cwd=sub", cwd="sub", read=None), S(id="cwd=other", cwd="other", read=None)]
    records = [{"file": "AGENTS.md", "scenario": "cwd=sub", "class": "loaded"},
               {"file": "sub/AGENTS.md", "scenario": "cwd=sub", "class": "truncated"},  # 40 KiB chain: cut
               {"file": "other/AGENTS.md", "scenario": "cwd=other", "class": "truncated"}]  # 100 bytes: a surprise
    assert surprises(records, plan, ("AGENTS.md",), {}, {}, sizes, limit) == {("other/AGENTS.md", "cwd=other")}
    assert surprises(records, plan, ("AGENTS.md",), {}, {}, sizes, None) == {("sub/AGENTS.md", "cwd=sub"),
                                                                            ("other/AGENTS.md", "cwd=other")}


def test_codex_confirms_a_nested_load_that_only_an_at_reference_names(tmp_path, monkeypatch):
    """Codex declares no import syntax: an @ line in the root AGENTS.md does not explain a nested AGENTS.md."""
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises

    graph = _graph(tmp_path, {"AGENTS.md": "@sub/AGENTS.md\n", "sub/AGENTS.md": "x\n"},
                   {"AGENTS.md": [], "sub/AGENTS.md": []}, imports=None)
    records = [{"file": f, "scenario": "cwd=.", "class": "loaded"} for f in ("AGENTS.md", "sub/AGENTS.md")]
    plan = [S(id="cwd=.", cwd="", read=None)]
    assert surprises(records, plan, ("AGENTS.md",), _imported(graph, records, plan)) == {("sub/AGENTS.md", "cwd=.")}


def test_the_approval_merges_into_a_profile_config_file_of_the_same_name(tmp_path):
    from dataclasses import replace

    from dokimi.repos.reach_held import write_approval
    profile = load_profile(_profile(tmp_path))
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    ws = (tmp_path / "ws").as_posix()
    (cfg / ".claude.json").write_text(json.dumps({"theme": "dark", "projects": {ws: {"keep": 1}}}), encoding="utf-8")
    write_approval(profile, cfg, tmp_path / "ws", "")
    written = json.loads((cfg / ".claude.json").read_text())
    assert written == {"theme": "dark", "projects": {ws: {"keep": 1, **dict.fromkeys(GATE["flags"], True)}}}
    (cfg / ".claude.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(ApprovalError, match="not an object"):
        write_approval(replace(profile), cfg, tmp_path / "ws", "")


@pytest.mark.parametrize("name", ["../ws/CLAUDE.md", "C:\\temp\\approval.json", "/abs.json", "a/./b.json", "sub/"])
def test_an_approval_file_outside_the_config_dir_is_refused(tmp_path, name):
    from dokimi.repos.harness_profile import ProfileError
    raw = yaml.safe_load(_profile(tmp_path).read_text())
    raw["external_import_approval"] = {**GATE, "file": name}
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile(tmp_path / "bad.yaml")


def test_the_run_keeps_a_profile_config_file_that_is_also_the_approval_file(tmp_path, monkeypatch):
    raw = yaml.safe_load(_profile(tmp_path).read_text())
    raw["config_files"] = {".claude.json": json.dumps({"theme": "dark"})}
    (tmp_path / "with-config.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    payload = _reach(tmp_path, monkeypatch, profile=tmp_path / "with-config.yaml", approve_external_imports=True,
                     keep=True)
    written = json.loads((Path(payload["workspace"]).parent / "cfg-1" / ".claude.json").read_text())
    assert written["theme"] == "dark" and written["projects"]
    assert _cell(payload, "AGENTS.md", "cwd=.github")["class"] == "loaded"


def test_the_matrix_names_errored_reps_and_a_split_saved_without_its_reps():
    payload = {"harness": {"name": "h", "version": "1"}, "model": "m", "reps": 2,
               "summary": {"cost_usd": 0, "matrix": {"A.md": {"s": "loaded"}}}, "files": [{"path": "A.md"}],
               "scenarios": [{"id": "s", "error": None, "prose": 9, "reps": [{"error": "exit 5"}, {"error": None}]}],
               "records": [{"file": "A.md", "scenario": "s", "class": "loaded", "agreement": 0.5}]}
    text = format_matrix(payload)
    assert "error in s rep 1/2: exit 5" in text and "rep 2/2" not in text
    assert "split: A.md in s: loaded by 50% of reps not saved" in text
    assert "warning: s answered with 9 words" in text  # one word past PROSE_LIMIT
    payload["scenarios"][0]["prose"] = 8
    assert "warning" not in format_matrix(payload)


def test_a_receipt_names_a_held_file(tmp_path):
    from dokimi.repos.receipt import _run_unknowns
    from types import SimpleNamespace as S
    run = S(records={("AGENTS.md", "s"): {"class": "held"}}, row={"id": "s"})
    lines = _run_unknowns({"id": "s", "error": None}, [{"path": "AGENTS.md"}], run)
    assert lines == ["AGENTS.md: an external import the harness holds until its one-time approval; not measured "
                     "(--approve-external-imports)"]


def test_the_dry_run_counts_the_calls_of_the_reps(tmp_path, monkeypatch):
    plan = _reach(tmp_path, monkeypatch, reps=3, confirm_surprises=True, dry_run=True)
    assert plan["reps"] == 3 and plan["calls"] == 3 * len(plan["runs"]) == 6
    assert plan["confirm_surprises"] == 2 and plan["max_calls"] == 10


def test_a_codex_probe_saved_before_max_bytes_still_makes_its_receipt():
    from dokimi.repos.receipt import ReachError, check_saved_guidance
    codex = load_profile("codex").guidance
    old = {k: v for k, v in codex.items() if k != "max_bytes"}  # harness.declared of a probe saved before the key
    check_saved_guidance({"harness": {"declared": old}}, codex)
    with pytest.raises(ReachError, match="probe again"):  # a key that declares loading still has to match
        check_saved_guidance({"harness": {"declared": {**old, "imports": "@path"}}}, codex)


def test_a_tool_read_of_a_file_is_no_evidence_its_imports_were_followed(tmp_path):
    graph = _graph(tmp_path, {"sub/notes.md": "@../other.md\n", "other.md": "x\n", "CLAUDE.md": "@AGENTS.md\n",
                              "AGENTS.md": "x\n"},
                   {"sub/notes.md": [], "other.md": [], "CLAUDE.md": [], "AGENTS.md": []})
    base = dict.fromkeys(graph.routes_of, "not_loaded")
    assert _held(graph, {**base, "sub/notes.md": "fetched"}, "sub", None) == set()
    assert _held(graph, {**base, "CLAUDE.md": "fetched"}, "sub", None) == set()
    assert _held(graph, {**base, "sub/notes.md": "loaded"}, "sub", None) == {"other.md"}  # loaded by itself: followed


def test_held_follows_the_gate_by_route_not_by_file(tmp_path):
    """shared.md is imported from outside sub/ (held) and through its link inside sub/ (no gate): only the files
    behind the external route are held, so sub/child.md, imported only through the link, is not."""
    files = {"CLAUDE.md": "@shared.md\n@sub/link.md\n", "shared.md": "@child.md\n", "child.md": "x\n",
             "sub/child.md": "x\n"}
    graph = _graph(tmp_path, files, {"CLAUDE.md": [], "shared.md": ["sub/link.md"], "child.md": [],
                                     "sub/child.md": []})
    classes = {**dict.fromkeys(graph.routes_of, "not_loaded"), "CLAUDE.md": "loaded"}
    assert _held(graph, classes, "sub", None) == {"shared.md", "child.md"}


def test_an_import_exempts_a_load_only_through_a_route_active_in_its_scenario(tmp_path):
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises

    files = {"docs/shared.md": "@sub/CLAUDE.md\n", "sub/CLAUDE.md": "x\n", "docs/sub/CLAUDE.md": "x\n"}
    graph = _graph(tmp_path, files, {"docs/shared.md": ["CLAUDE.md"], "sub/CLAUDE.md": [], "docs/sub/CLAUDE.md": []})
    plan = [S(id="cwd=.", cwd="", read=None)]
    records = [{"file": f, "scenario": "cwd=.", "class": "loaded"} for f in files]
    # read as the root CLAUDE.md, @sub/CLAUDE.md is the root's sub/CLAUDE.md; docs/sub/CLAUDE.md is no import there
    assert _imported(graph, records, plan) == {"cwd=.": {"sub/CLAUDE.md"}}
    aliases = {"docs/shared.md": ("CLAUDE.md",)}
    assert surprises(records, plan, ("CLAUDE.md",), _imported(graph, records, plan), aliases) == \
        {("docs/sub/CLAUDE.md", "cwd=.")}
    deep = _graph(tmp_path / "d", {"CLAUDE.md": "@a.md\n", "a.md": "@sub/CLAUDE.md\n", "sub/CLAUDE.md": "x\n"},
                  {"CLAUDE.md": [], "a.md": [], "sub/CLAUDE.md": []}, depth=1)
    loaded = [{"file": f, "scenario": "cwd=.", "class": "loaded"} for f in ("CLAUDE.md", "a.md", "sub/CLAUDE.md")]
    assert _imported(deep, loaded, plan) == {"cwd=.": {"a.md"}}  # a second hop is past import_max_depth 1


def test_only_claude_md_in_a_claude_folder_is_project_memory():
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises
    records = [{"file": ".claude/AGENTS.md", "scenario": "cwd=.", "class": "loaded"}]
    assert surprises(records, [S(id="cwd=.", cwd="", read=None)], ("AGENTS.md",), {}) == {(".claude/AGENTS.md", "cwd=.")}


def test_a_saved_scenario_whose_reps_are_not_rows_is_named_not_raised():
    from dokimi.repos.reach_report import saved_matrix_problem
    payload = {"scenarios": [{"id": "s", "reps": [None]}], "summary": {"matrix": {}}}
    assert saved_matrix_problem(payload) == "scenario 's' has reps [None], not a list of rep rows"
    payload["scenarios"][0]["reps"] = [{"error": None}]
    assert saved_matrix_problem(payload) is None
    assert saved_matrix_problem({"scenarios": [{"id": "s"}], "summary": {"matrix": {}}}) is None  # a single run
    payload["scenarios"][0]["reps"] = [{"prose": 0}, {"prose": "chatty"}]  # format_matrix compares it with a number
    assert saved_matrix_problem(payload) == "scenario 's' rep 2 has prose 'chatty', not a word count"
    payload["scenarios"][0]["reps"] = [{"prose": 0}, {"prose": None}]
    assert saved_matrix_problem(payload) is None


def test_a_gated_profile_needs_a_config_dir_and_an_approval_path_clear_of_config_files(tmp_path):
    from dokimi.repos.harness_profile import ProfileError
    raw = yaml.safe_load(_profile(tmp_path).read_text())
    for change, message in (({"config_dir_env": None}, "needs config_dir_env"),
                            ({"external_import_approval": {**GATE, "file": "sub/approval.json"},
                              "config_files": {"sub": "x"}}, "lies under 'sub'")):
        (tmp_path / "bad.yaml").write_text(yaml.safe_dump({**raw, **change}), encoding="utf-8")
        with pytest.raises(ProfileError, match=message):
            load_profile(tmp_path / "bad.yaml")


def test_the_approval_is_refused_when_it_is_the_carried_login_file(tmp_path):
    from dataclasses import replace
    profile = replace(load_profile(_profile(tmp_path)), config_dir_env="CODEX_HOME", carry_login=True,
                      external_import_approval={**GATE, "file": "auth.json"})
    with pytest.raises(ApprovalError, match="carried login file"):
        check_approval(profile, True)
    check_approval(replace(profile, carry_login=False), True)


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"reps": 0}, "--reps must be at least 1"),
    ({"gate": False, "approve_external_imports": True}, "needs external_import_approval"),
])
def test_run_reach_checks_its_options_before_any_harness_call(tmp_path, monkeypatch, kwargs, message):
    from dokimi.repos.reach import ReachError
    with pytest.raises(ReachError, match=message):
        _reach(tmp_path, monkeypatch, **kwargs)
    assert not (tmp_path / "out").exists()  # no version check, no traces


def test_confirmation_runs_change_neither_prose_nor_shadow_of_the_scenario():
    def row(prose, cls):
        return {"id": "s", "error": None, "cost_usd": 0.01, "reported": [], "unknown": [], "prose": prose,
                "shadow": {"path": "x", "tokens": ["a", "b"], "head": True, "tail": True, "read_by_tool": False,
                           "class": cls}}
    merged = merged_row([row(0, "loaded"), row(20, "not_loaded"), row(20, "not_loaded")], 1)
    assert merged["prose"] == 0 and merged["shadow"]["class"] == "loaded" and merged["cost_usd"] == 0.03
    assert merged_row([row(0, "loaded"), row(20, "not_loaded"), row(20, "not_loaded")])["prose"] == 20


def test_an_approved_run_keeps_an_unloaded_external_import_not_loaded(tmp_path, monkeypatch):
    from dokimi.repos.reach import token
    script = tmp_path / "script.json"
    script.write_text(json.dumps(["\n".join(token("s", "CLAUDE.md", p) for p in ("head", "tail"))] * 2),
                      encoding="utf-8")
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    payload = _reach(tmp_path, monkeypatch, approve_external_imports=True)
    assert _cell(payload, "AGENTS.md", "cwd=.github")["class"] == "not_loaded"  # approved: measured, never held


def test_the_dry_run_names_max_calls_only_with_confirm_surprises(tmp_path, monkeypatch):
    plan = _reach(tmp_path, monkeypatch, reps=2, dry_run=True)
    assert plan["calls"] == 4 and "max_calls" not in plan and "confirm_surprises" not in plan


def test_the_banner_counts_the_confirmation_calls_and_caps_each_call(tmp_path, capsys):
    args = _cli(tmp_path, "--confirm-surprises")
    args.func(args)
    assert "2 scenarios, up to 6 calls with --confirm-surprises, at most $0.1 each call" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["auth.json", "AUTH.JSON", "Auth.Json"])
def test_the_carried_login_file_is_refused_in_any_letter_case(tmp_path, name):
    from dataclasses import replace
    profile = replace(load_profile(_profile(tmp_path)), config_dir_env="CODEX_HOME", carry_login=True,
                      external_import_approval={**GATE, "file": name})
    with pytest.raises(ApprovalError, match="carried login file"):
        check_approval(profile, True)


def test_a_tool_read_counts_nothing_against_the_size_limit():
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises
    records = [{"file": "AGENTS.md", "scenario": "cwd=.", "class": "truncated"},
               {"file": "docs/AGENTS.md", "scenario": "cwd=.", "class": "fetched"}]
    sizes = {"AGENTS.md": 1024, "docs/AGENTS.md": 40_960}
    assert surprises(records, [S(id="cwd=.", cwd="", read=None)], ("AGENTS.md",), {}, {}, sizes, 32768) == \
        {("AGENTS.md", "cwd=.")}


def _cells(classes: list[str]) -> list[dict]:
    return [{"class": c} for c in classes]


def test_an_import_exempts_a_load_only_in_a_rep_that_saw_both(tmp_path):
    from types import SimpleNamespace as S
    graph = _graph(tmp_path, {"CLAUDE.md": "@sub/CLAUDE.md\n", "sub/CLAUDE.md": "x\n"},
                   {"CLAUDE.md": [], "sub/CLAUDE.md": []})
    seeded = [S(path="CLAUDE.md"), S(path="sub/CLAUDE.md")]
    plan = [S(id="cwd=.", cwd="", read=None)]
    # the nested file loaded only in reps where the root importer did not: no rep shows the import
    reps = [_cells(c) for c in (["not_loaded", "loaded"], ["not_loaded", "loaded"], ["loaded", "not_loaded"],
                                ["loaded", "not_loaded"], ["loaded", "truncated"])]
    assert graph.imported(plan, [reps], seeded) == {"cwd=.": set()}
    assert graph.imported(plan, [reps + [_cells(["loaded", "loaded"])]], seeded) == {"cwd=.": {"sub/CLAUDE.md"}}


def test_a_load_behind_a_held_importer_is_no_import(tmp_path):
    files = {"CLAUDE.md": "@docs/a.md\n", "docs/a.md": "@b/CLAUDE.md\n", "docs/b/CLAUDE.md": "x\n"}
    graph = _graph(tmp_path, files, {f: [] for f in files})
    classes = {"CLAUDE.md": "loaded", "docs/a.md": "not_loaded", "docs/b/CLAUDE.md": "loaded"}
    # docs/a.md did not load, so docs/b/CLAUDE.md loaded some other way: --confirm-surprises still judges it
    assert graph.walk(classes, "sub", None) == ({"docs/a.md"}, set())


def test_a_load_two_hops_behind_a_held_importer_is_no_import_either(tmp_path):
    files = {"CLAUDE.md": "@docs/a.md\n", "docs/a.md": "@b/CLAUDE.md\n", "docs/b/CLAUDE.md": "@../c/CLAUDE.md\n",
             "docs/c/CLAUDE.md": "x\n"}
    graph = _graph(tmp_path, files, {f: [] for f in files})
    classes = {**dict.fromkeys(files, "loaded"), "docs/a.md": "not_loaded"}
    # docs/b loaded some other way, so its own import of docs/c is no route from a start the harness followed
    assert graph.walk(classes, "sub", None) == ({"docs/a.md"}, set())
    assert graph.walk({**classes, "docs/a.md": "loaded"}, "sub", None)[1] == {"docs/a.md", "docs/b/CLAUDE.md",
                                                                              "docs/c/CLAUDE.md"}


@pytest.mark.parametrize("change", [{"config_files": {"SUB": "x"}},
                                    {"external_import_approval": {**GATE, "file": ".CLAUDE.JSON"},
                                     "config_files": {".claude.json": "[]"}}])
def test_a_config_file_that_differs_from_the_approval_path_only_in_case_is_the_same_file(tmp_path, change):
    from dokimi.repos.harness_profile import ProfileError
    raw = yaml.safe_load(_profile(tmp_path).read_text())
    raw["external_import_approval"] = {**GATE, "file": "sub/approval.json"}
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump({**raw, **change}), encoding="utf-8")
    with pytest.raises(ProfileError, match="lies under 'sub'|must be a JSON object"):
        load_profile(tmp_path / "bad.yaml")


def test_files_that_import_each_other_do_not_exempt_each_other(tmp_path):
    from types import SimpleNamespace as S

    from dokimi.repos.reach_reps import surprises
    graph = _graph(tmp_path, {"a/CLAUDE.md": "@../b/CLAUDE.md\n", "b/CLAUDE.md": "@../a/CLAUDE.md\n"},
                   {"a/CLAUDE.md": [], "b/CLAUDE.md": []})
    seeded = [S(path="a/CLAUDE.md"), S(path="b/CLAUDE.md")]
    plan = [S(id="cwd=.", cwd="", read=None)]
    imported = graph.imported(plan, [[_cells(["loaded", "loaded"])]], seeded)
    assert imported == {"cwd=.": set()}
    records = [{"file": f, "scenario": "cwd=.", "class": "loaded"} for f in ("a/CLAUDE.md", "b/CLAUDE.md")]
    assert surprises(records, plan, ("CLAUDE.md",), imported) == {("a/CLAUDE.md", "cwd=."), ("b/CLAUDE.md", "cwd=.")}


@pytest.mark.parametrize("content", ["[]", "[1]", "not json"])
def test_a_config_file_shared_with_the_approval_must_be_a_json_object(tmp_path, content):
    from dokimi.repos.harness_profile import ProfileError
    raw = yaml.safe_load(_profile(tmp_path).read_text())
    raw["config_files"] = {".claude.json": content}
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ProfileError, match="must be a JSON object"):
        load_profile(tmp_path / "bad.yaml")  # at load: the dry run refuses it as the live run would
    raw["config_files"] = {".claude.json": '{"dir": "{config_dir}"}'}
    (tmp_path / "ok.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    load_profile(tmp_path / "ok.yaml")


@pytest.mark.parametrize("target", ["/etc/hostname.md", "~/notes.md", "../outside.md", "~/.aws/credentials",
                                    "/etc/hostname", "../outside.json"])
def test_the_approval_is_refused_when_guidance_imports_a_host_file(tmp_path, monkeypatch, target):
    from dokimi.repos.reach import ReachError
    with pytest.raises(ReachError, match=f"imports @{re.escape(target)}, a path outside the repository"):
        _reach(tmp_path, monkeypatch, claude=f"# root\n@{target}\n", approve_external_imports=True, dry_run=True)
    _reach(tmp_path / "plain", monkeypatch, claude=f"# root\n@{target}\n", dry_run=True)  # nothing approved: no read


def test_each_cell_keeps_the_harness_version_of_its_own_rep(tmp_path, monkeypatch):
    from dokimi.repos.reach import token
    claude = "\n".join(token("s", "CLAUDE.md", p) for p in ("head", "tail"))
    script = tmp_path / "script.json"
    script.write_text(json.dumps([claude, claude]), encoding="utf-8")
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    monkeypatch.setenv("FAKE_VERSIONS", "1.2.3,1.2.4")  # cwd=. then cwd=.github
    payload = _reach(tmp_path, monkeypatch, gate=False)
    assert _cell(payload, "CLAUDE.md", "cwd=.")["harness_version"] == "1.2.3"
    assert _cell(payload, "CLAUDE.md", "cwd=.github")["harness_version"] == "1.2.4"


def test_a_chatty_confirmation_run_keeps_its_confirmed_omission_out_of_the_findings():
    from dokimi.repos.reach_findings import _confirmed_prose
    payload = {"reps": None, "scenarios": [{"id": "cwd=.", "error": None, "prose": 0,
                                            "reps": [{"prose": 0}, {"prose": 30}, {"prose": 0}]}],
               "records": [{"file": "CLAUDE.md", "scenario": "cwd=.", "class": "not_loaded", "confirmed": True},
                           {"file": "AGENTS.md", "scenario": "cwd=.", "class": "not_loaded"}]}
    assert _confirmed_prose(payload) == {("CLAUDE.md", "cwd=.")}  # the unconfirmed cell keeps its first-run vote
    payload["scenarios"][0]["reps"][1]["prose"] = 8
    assert _confirmed_prose(payload) == set()


def test_the_matrix_warns_of_a_chatty_confirmation_run():
    payload = {"harness": {"name": "h", "version": "1"}, "model": "m",
               "summary": {"cost_usd": 0, "matrix": {"A.md": {"s": "not_loaded"}}}, "files": [{"path": "A.md"}],
               "scenarios": [{"id": "s", "error": None, "prose": 0,
                              "reps": [{"error": None, "prose": 0}, {"error": None, "prose": 30}]}],
               "records": [{"file": "A.md", "scenario": "s", "class": "not_loaded", "confirmed": True}]}
    assert "warning: a confirmation run of s answered with 30 words" in format_matrix(payload)
    payload["scenarios"][0]["reps"][1]["prose"] = 8
    assert "confirmation run" not in format_matrix(payload)


def test_the_banner_says_when_the_profile_takes_no_spend_cap(tmp_path, capsys):
    raw = yaml.safe_load(_profile(tmp_path).read_text())
    raw["invoke"] = [a for a in raw["invoke"] if a not in ("--budget", "{budget}")]
    (tmp_path / "nocap.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    root = _repo(tmp_path)
    args = build_parser().parse_args(["repo", "reach", str(root), "--harness", str(tmp_path / "nocap.yaml"),
                                      "--model", "m", "--scenarios", "root,cwd", "--out-dir", str(tmp_path / "out")])
    args.func(args)
    assert "2 scenarios, no spend cap (fake takes none)" in capsys.readouterr().err
