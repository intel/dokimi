# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Real-harness trigger probe: staging, argv/env hygiene, transcript parsing, scoring."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from dokimi import process
from dokimi.cli import build_parser
from dokimi.commands.catalog_probe import _listing_and_turns
from dokimi.eval.arm_summary import summarize_skill_selection
from dokimi.external.trigger_set import TriggerQuery
from dokimi.harnesses import trigger_probe as tp
from dokimi.harnesses.agent_sandbox import solver_cli_flags
from dokimi.harnesses.payload_audit import audit_payload, markers_for
from tests.loader_path import LOADER_VARS, needs_the_loader_path, posix_stand_in


def _catalog(tmp_path: Path) -> Path:
    for name in ("sum-fast", "io-read"):
        d = tmp_path / "cat" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Use for {name}.\n---\nbody\n",
                                    encoding="utf-8")
    return tmp_path / "cat"


def _stream(*skills_per_turn, other: str = "", version: str = "2.1.304") -> str:
    lines = [{"type": "system", "subtype": "init", "skills": ["sum-fast", "io-read", "dataviz"],
              "claude_code_version": version}]
    if other:
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": other, "input": {}}]}})
    for t, turn in enumerate(skills_per_turn):
        uses = [{"type": "tool_use", "id": f"t{t}-{i}", "name": "Skill", "input": {"skill": s}}
                for i, s in enumerate(turn)]
        lines.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}] + uses}})
        if uses:  # each call got its result back, not an error
            lines.append({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": u["id"], "is_error": False, "content": "x"} for u in uses]}})
    lines.append({"type": "result", "subtype": "success", "is_error": False,
                  "total_cost_usd": 0.01, "num_turns": 2})
    return "\n".join(json.dumps(x) for x in lines) + "\n"


def test_parse_stream_takes_the_first_skill_turn_as_the_choice():
    s = tp.parse_stream(_stream(["plug:sum-fast", "io-read"], ["io-read"], other="Bash"))
    assert s["first_turn_loaded"] == ["sum-fast", "io-read"]
    assert s["selected"] == "sum-fast"
    assert s["loaded"] == ["sum-fast", "io-read", "io-read"]
    assert s["tools_before_choice"] == ["Bash"]
    assert s["listed"] == ["sum-fast", "io-read", "dataviz"] and s["claude_code_version"] == "2.1.304"
    assert tp.parse_stream(_stream())["selected"] is None


def test_tools_after_the_choice_are_not_counted_before_it():
    events = [{"type": "assistant", "message": {"id": "m1", "content": [
                  {"type": "tool_use", "name": "Skill", "input": {"skill": "sum-fast"}}]}},
              {"type": "assistant", "message": {"id": "m2", "content": [
                  {"type": "tool_use", "name": "Bash", "input": {}}]}}]
    s = tp.parse_stream("\n".join(json.dumps(e) for e in events))
    assert s["first_turn_loaded"] == ["sum-fast"] and s["tools_before_choice"] == []


def test_parse_stream_groups_per_block_events_by_message_id():
    # Claude Code streams each content block as its own event; one turn shares message.id.
    def block(mid, block, parent=None):
        return {"type": "assistant", "parent_tool_use_id": parent, "message": {"id": mid, "content": [block]}}

    def skill(s):
        return {"type": "tool_use", "name": "Skill", "input": {"skill": s}}

    events = [block("m1", {"type": "thinking", "thinking": "..."}), block("m1", skill("sum-fast")),
              block("m1", skill("io-read")), {"type": "user", "message": {"content": []}},
              block("m2", skill("dataviz"), parent="toolu_1"), block("m3", skill("sum-fast")),
              {"type": "result", "subtype": "success", "is_error": False}]
    s = tp.parse_stream("\n".join(json.dumps(e) for e in events))
    assert s["first_turn_loaded"] == ["sum-fast", "io-read"]
    assert s["loaded"] == ["sum-fast", "io-read", "sum-fast"]
    rec = {"question_id": "a", "expected_skill": "sum-fast",
           "arms": {"cc": {"answer": None, "error": None, "tool_usage": {"skill": s}}}}
    summary = summarize_skill_selection([rec])["cc"]
    assert summary["recall"] == 0.0 and summary["multi_load_rate"] == 1.0


def test_argv_is_the_query_verbatim_and_pins_only_what_is_asked():
    cfg = tp.ProbeConfig(model="haiku", max_turns=2)
    argv = tp.probe_argv("How do I sum?", cfg)
    assert argv[argv.index("-p") + 1] == "How do I sum?"
    assert "--settings" not in argv and "--tools" not in argv and "--plugin-dir" not in argv
    pinned = tp.probe_argv("q", tp.ProbeConfig(listing_budget_fraction=0.03))
    assert json.loads(pinned[pinned.index("--settings") + 1]) == {"skillListingBudgetFraction": 0.03}


def test_sealed_argv_switches_off_the_builtin_plugins_as_the_arms_do():
    seal = json.loads(solver_cli_flags()[solver_cli_flags().index("--settings") + 1])
    for frac, extra in ((None, {}), (0.05, {"skillListingBudgetFraction": 0.05})):
        argv = tp.probe_argv("q", tp.ProbeConfig(stock=False, listing_budget_fraction=frac))
        assert argv.count("--settings") == 1
        assert json.loads(argv[argv.index("--settings") + 1]) == {**seal, **extra}


def test_env_keeps_operator_config_out_and_bundled_skills_on_in_stock_mode(tmp_path):
    ws = tp.new_workspace()
    try:
        source = {"PATH": "/bin", "AWS_REGION": "us-east-2", "CLAUDECODE": "1",
                  "CLAUDE_CONFIG_DIR": "/home/op/.claude", "GITHUB_TOKEN": "x"}
        stock = tp.probe_env(ws, tp.ProbeConfig(), source)
        sealed = tp.probe_env(ws, tp.ProbeConfig(stock=False), source)
        assert stock["CLAUDE_CONFIG_DIR"] == str(ws.root / "config") and stock["HOME"] == str(ws.root / "home")
        assert "GITHUB_TOKEN" not in stock and "CLAUDECODE" not in stock
        assert "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS" not in stock
        assert sealed["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] == "1"
    finally:
        ws.cleanup()


def test_run_query_stages_a_clean_repo_whose_path_names_no_experiment(tmp_path):
    seen = {}

    def handler(call: process.Call):
        if call.argv[0] == "git":
            return None if call.argv[1] != "status" else process.reply("")
        seen["cwd"] = call.cwd
        seen["skills"] = sorted(p.name for p in (call.cwd / ".claude" / "skills").iterdir())
        seen["env"] = call.env
        return process.reply(_stream(["io-read"]))

    fake = process.FakeRunner(handler)
    # Real git for staging (it is the clean-repo claim under test), fake claude.
    def runner(argv, **kw):
        return process.run(argv, **kw) if argv[0] == "git" else fake(argv, **kw)

    r = tp.run_query("read a csv", _catalog(tmp_path), tp.ProbeConfig(), runner=runner,
                     source_env={"PATH": "/usr/bin:/bin"})
    assert r["skill"]["first_turn_loaded"] == ["io-read"] and r["error"] is None and r["cost_usd"] == 0.01
    assert seen["skills"] == ["io-read", "sum-fast"]
    assert audit_payload(str(seen["cwd"]), markers_for()) == []
    assert not seen["cwd"].exists()  # cleaned up


@posix_stand_in
def test_the_agent_keeps_the_loader_path_for_the_python_it_starts(tmp_path):
    # a setup-python interpreter on the agent's PATH finds libpython through it (#1616): here the agent is one
    lib, stream = str(tmp_path / "lib"), tmp_path / "stream.jsonl"
    stream.write_text(_stream(["io-read"]), encoding="utf-8")
    claude = needs_the_loader_path(tmp_path / "claude", lib, f'cat "{stream}"')
    r = tp.run_query("read a csv", _catalog(tmp_path), tp.ProbeConfig(claude=str(claude)),
                     source_env={"PATH": "/usr/bin:/bin", **dict.fromkeys(LOADER_VARS, lib)})
    assert r["error"] is None and r["skill"]["first_turn_loaded"] == ["io-read"]


def test_out_of_turns_without_a_skill_is_no_trigger_not_a_failure(tmp_path):
    stream = _stream().replace('"subtype": "success", "is_error": false',
                               '"subtype": "error_max_turns", "is_error": true')

    def runner(argv, **kw):
        return process.run(argv, **kw) if argv[0] == "git" else process.reply(stream)

    r = tp.run_query("q", _catalog(tmp_path), tp.ProbeConfig(), runner=runner, source_env={"PATH": "/usr/bin:/bin"})
    assert r["error"] is None and r["skill"]["first_turn_loaded"] == []
    broken = tp.run_query("q", _catalog(tmp_path / "b"), tp.ProbeConfig(),
                          runner=lambda a, **kw: process.run(a, **kw) if a[0] == "git" else process.reply("", returncode=1),
                          source_env={"PATH": "/usr/bin:/bin"})
    assert broken["error"] == "no result event (exit 1)"


def test_a_hang_after_the_choice_is_scored_not_dropped(tmp_path):
    # A stock-tool Bash call can outlive the turn; the CLI is then killed at --timeout.
    with_result = _stream(["sum-fast"])
    no_result = with_result.rsplit('{"type": "result"', 1)[0]
    cases = {"after-result": (with_result, None, ["sum-fast"]), "no-result": (no_result, None, ["sum-fast"]),
             "no-skill-after-result": (_stream(), None, []), "nothing": ("", "timeout", [])}
    for name, (stream, error, loaded) in cases.items():
        def runner(argv, stream=stream, **kw):
            return process.run(argv, **kw) if argv[0] == "git" else process.reply(stream, timed_out=True)

        r = tp.run_query("q", _catalog(tmp_path / name), tp.ProbeConfig(), runner=runner,
                         source_env={"PATH": "/usr/bin:/bin"})
        assert r["error"] == error, name
        assert r["skill"]["first_turn_loaded"] == loaded, name


def test_records_score_with_the_same_summary_as_the_emulated_arm(tmp_path):
    answers = {"sum it": ["sum-fast"], "read it": ["sum-fast"], "hello": []}

    def runner(argv, **kw):
        if argv[0] == "git":
            return process.run(argv, **kw)
        q = argv[list(argv).index("-p") + 1]
        return process.reply(_stream(answers[q]) if answers[q] else _stream())

    queries = [TriggerQuery("a", "sum it", "sum-fast"), TriggerQuery("b", "read it", "io-read"),
               TriggerQuery("c", "hello", None), TriggerQuery("d", "unlabelled", None, labelled=False)]
    recs = tp.probe_trigger_set(queries, _catalog(tmp_path), tp.ProbeConfig(), trials=2, runner=runner)
    assert [r["question_id"] for r in recs] == ["a", "b", "c"]
    s = summarize_skill_selection(recs)
    assert set(s) == {"claude_code#1", "claude_code#2"}
    assert s["claude_code#1"]["recall"] == 0.5 and s["claude_code#1"]["misroute_rate"] == 0.5
    assert s["claude_code#1"]["false_trigger_rate"] == 0.0


def test_one_failed_run_is_that_trials_error_not_the_lost_set(tmp_path):
    def runner(argv, **kw):
        if argv[0] == "git":
            return process.run(argv, **kw)
        if argv[list(argv).index("-p") + 1] == "read it":
            raise FileNotFoundError(2, "No such file or directory", argv[0])
        return process.reply(_stream(["sum-fast"]))

    queries = [TriggerQuery("a", "sum it", "sum-fast"), TriggerQuery("b", "read it", "io-read")]
    recs = tp.probe_trigger_set(queries, _catalog(tmp_path), tp.ProbeConfig(), runner=runner)
    assert [r["question_id"] for r in recs] == ["a", "b"]
    assert recs[1]["arms"]["claude_code#1"]["error"].startswith("FileNotFoundError")
    s = summarize_skill_selection(recs)["claude_code#1"]
    assert s["recall"] == 1.0 and s["n_failed"] == 1


@pytest.mark.skipif(os.name == "nt", reason="a shell-script stand-in for claude")
def test_cli_runs_a_relative_claude_from_the_scratch_cwd(tmp_path, monkeypatch, capsys):
    (tmp_path / "stream.jsonl").write_text(_stream(["sum-fast"]), encoding="utf-8")
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexec cat \"$STREAM\"\n".replace("$STREAM", str(tmp_path / "stream.jsonl")),
                    encoding="utf-8")
    fake.chmod(0o755)
    (tmp_path / "ts.json").write_text(json.dumps({"questions": [
        {"id": "a", "question": "sum it", "expected_skill": "sum-fast"}]}), encoding="utf-8")
    _catalog(tmp_path)
    monkeypatch.chdir(tmp_path)
    args = build_parser().parse_args(["catalog", "trigger-probe", "--catalog", "cat", "--trigger-set",
                                      "ts.json", "--claude", "bin/claude", "--target", "sum-fast",
                                      "--out", "probe.json"])
    args.func(args)
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "ok" and out["known_positive"]["passed"] is True
    arm = out["answers"][0]["arms"]["claude_code#1"]
    assert arm["error"] is None and arm["tool_usage"]["skill"]["first_turn_loaded"] == ["sum-fast"]


def test_run_query_passes_argv_env_timeout_and_empty_stdin(tmp_path):
    seen = {}

    def runner(argv, **kw):
        if argv[0] == "git":
            return process.run(argv, **kw)
        seen.update(kw, argv=list(argv))
        return process.reply(_stream(["sum-fast"]))

    cfg = tp.ProbeConfig(model="haiku", max_turns=7, timeout_sec=12.5, stock=False,
                         listing_budget_fraction=0.02, claude="/opt/claude")
    tp.run_query("sum it", _catalog(tmp_path), cfg, runner=runner, source_env={"PATH": "/bin"})
    argv = seen["argv"]
    assert argv[:3] == ["/opt/claude", "-p", "sum it"]
    for flag, value in (("--output-format", "stream-json"), ("--max-turns", "7"), ("--model", "haiku")):
        assert argv[argv.index(flag) + 1] == value
    assert "--verbose" in argv and "--no-session-persistence" in argv
    assert json.loads(argv[argv.index("--settings") + 1])["skillListingBudgetFraction"] == 0.02
    env = seen["env"].resolve()
    root = Path(env["HOME"]).parent
    assert env["TMPDIR"] == env["HOME"] == str(root / "home") and env["CLAUDE_CONFIG_DIR"] == str(root / "config")
    assert env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] == "1"
    assert seen["timeout"] == 12.5 and seen["input"] == "" and seen["cwd"] == root / "work"


def test_staging_copies_symlinked_skills_as_files(tmp_path):
    cat = _catalog(tmp_path)
    (tmp_path / "ext").mkdir()
    (tmp_path / "ext" / "ref.md").write_text("ref", encoding="utf-8")
    (cat / "io-read" / "ref.md").symlink_to(tmp_path / "ext" / "ref.md")
    ws = tp.new_workspace()
    try:
        copied = tp.stage_workspace(cat, ws) / ".claude" / "skills" / "io-read" / "ref.md"
        assert not copied.is_symlink() and copied.read_text(encoding="utf-8") == "ref"
    finally:
        ws.cleanup()


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="reads /proc")
def test_kill_strays_ends_a_backgrounded_process_left_in_the_workspace(tmp_path):
    import subprocess

    (tmp_path / "work").mkdir()
    # Its own session, as the Bash tool's background job is: a group kill does not reach it.
    proc = subprocess.Popen(["sleep", "60"], cwd=tmp_path / "work", start_new_session=True)
    try:
        assert tp.kill_strays(tmp_path) == [proc.pid]
        assert proc.wait(timeout=5) == -9
    finally:
        proc.kill()


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="reads /proc")
def test_kill_strays_spares_the_process_that_calls_it(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    assert tp.kill_strays(tmp_path) == []


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="reads /proc")
def test_run_query_kills_what_the_run_left_in_its_workspace_only(tmp_path):
    import shutil
    import subprocess

    procs = {}

    def runner(argv, **kw):
        if argv[0] == "git":
            return process.run(argv, **kw)
        sibling = Path(str(kw["cwd"].parent) + "d")  # a concurrent run's root, same prefix
        sibling.mkdir()
        procs["sibling_dir"] = sibling
        # Own sessions, as the Bash tool's background jobs: the timeout's group kill misses them.
        for name, cwd in (("left", kw["cwd"]), ("sibling", sibling)):
            procs[name] = subprocess.Popen(["sleep", "60"], cwd=cwd, start_new_session=True)
        return process.reply(_stream(["sum-fast"]))

    try:
        r = tp.run_query("q", _catalog(tmp_path), tp.ProbeConfig(), runner=runner,
                         source_env={"PATH": "/usr/bin:/bin"})
        assert r["error"] is None
        assert procs["left"].wait(timeout=5) == -9
        assert procs["sibling"].poll() is None
    finally:
        for name in ("left", "sibling"):
            if name in procs:
                procs[name].kill()
                procs[name].wait()
        if "sibling_dir" in procs:
            shutil.rmtree(procs["sibling_dir"], ignore_errors=True)


def _cli(tmp_path, monkeypatch, *extra, init_skills=("sum-fast", "io-read"), expected="sum-fast", known_passed=True,
         known_error=None, outcomes=None, loads=("sum-fast",)):
    from dokimi.commands import catalog_probe

    seen = {}

    def fake_known(skill, catalog, cfg, **kw):
        # the guard runs before any labelled query: a refusal must not cost the labelled runs
        if seen.get("queries"):
            seen.setdefault("order_violation", []).append(skill)
        seen.setdefault("known", []).append(skill)
        seen["known_folder"] = kw.get("folder")
        return {"skill": skill, "query": f"Use the {skill} skill.", "passed": known_passed,
                "loaded": [skill] if known_passed else [], "listed": list(init_skills), "cost_usd": 0.01,
                "claude_code_version": "2.1.3xx", "error": known_error}

    def fake_probe(queries, catalog, cfg, *, trials=1, **kw):
        seen.update(cfg=cfg, trials=trials, catalog=catalog)
        seen.setdefault("queries", []).extend(q.id for q in queries)
        skill = tp.parse_stream(_stream(list(loads)).replace(
            '["sum-fast", "io-read", "dataviz"]', json.dumps(list(init_skills))))
        recs = []
        for q in queries:
            subtype, loaded = (outcomes or {}).get(q.id, ("error_max_turns", True))
            run_skill = skill if loaded else {**skill, "selected": None, "first_turn_loaded": [], "loaded": [],
                                              "loaded_ok": []}
            recs.append({"question_id": q.id, "question_text": q.text, "expected_skill": q.expected_skill,
                         "arms": {"claude_code#1": {"answer": None, "error": None, "tool_usage": {"skill": run_skill},
                                                    "metrics": {"cost_usd": 0.01, "num_turns": 3,
                                                                "result_subtype": subtype}}}})
        return recs

    class Pool(catalog_probe.ThreadPoolExecutor):
        def __init__(self, n):
            seen["concurrency"] = n
            super().__init__(n)

    monkeypatch.setattr(tp, "probe_trigger_set", fake_probe)
    monkeypatch.setattr(tp, "known_positive", fake_known)
    monkeypatch.setattr(catalog_probe, "ThreadPoolExecutor", Pool)
    (tmp_path / "ts.json").write_text(json.dumps({"questions": [
        {"id": q, "question": f"q {q}", "expected_skill": expected} for q in ("a", "b", "c")]}),
        encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    if not (tmp_path / "cat").exists():
        _catalog(tmp_path)
    args = build_parser().parse_args(["catalog", "trigger-probe", "--catalog", "cat", "--trigger-set",
                                      "ts.json", "--claude", "sh", *extra])
    try:
        args.func(args)
    finally:
        # checked here, after the CLI returns or exits, so no handler in the CLI can swallow it
        assert not seen.get("order_violation"), (
            f"labelled queries ran before the known-positive guard: {seen.get('order_violation')}")
    return seen


def test_cli_passes_every_flag_to_the_probe(tmp_path, monkeypatch):
    seen = _cli(tmp_path, monkeypatch, "--model", "haiku", "--limit", "2", "--reps", "3",
                "--max-turns", "6", "--timeout", "9", "--listing-budget-fraction", "0.04",
                "--concurrency", "5", "--sealed", "--out", "probe.json")
    cfg = seen["cfg"]
    assert (cfg.model, cfg.max_turns, cfg.timeout_sec, cfg.stock, cfg.listing_budget_fraction) == (
        "haiku", 6, 9.0, False, 0.04)
    assert os.path.isabs(cfg.claude) and seen["trials"] == 3 and seen["concurrency"] == 5
    assert sorted(seen["queries"]) == ["a", "b"]
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert not (tmp_path / "probe.json.partial").exists()
    assert out["mode"] == "sealed" and out["max_turns_hit"] == 2 and out["not_listed"] == []
    assert out["max_turns_no_load"] == 0  # both capped runs had called a Skill


def test_max_turns_no_load_counts_only_capped_runs_without_a_skill_call(tmp_path, monkeypatch, capsys):
    _cli(tmp_path, monkeypatch, "--out", "probe.json", outcomes={
        "a": ("error_max_turns", True), "b": ("error_max_turns", False), "c": ("success", False)})
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["max_turns_hit"] == 2 and out["max_turns_no_load"] == 1
    # b and c are the runs the summary scores as no load; only b hit the cap
    assert out["skill_selection_summary"]["claude_code#1"]["confusion"] == {"sum-fast": {"sum-fast": 1, "(none)": 2}}
    printed = json.loads(capsys.readouterr().out.rsplit("\nwrote", 1)[0])
    assert printed["max_turns_hit"] == 2 and printed["max_turns_no_load"] == 1


def test_cli_refuses_a_bad_out_or_target_before_any_run(tmp_path, monkeypatch):
    from dokimi.files import InputError

    with pytest.raises(InputError, match="not a writable file path"):
        _cli(tmp_path, monkeypatch, "--out", "nodir/probe.json")
    with pytest.raises(InputError, match="not a skill in --catalog"):
        _cli(tmp_path, monkeypatch, "--target", "sum-fsat", "--out", "probe.json")


def test_cli_refuses_a_label_that_names_no_catalog_skill(tmp_path, monkeypatch):
    from dokimi.files import InputError

    with pytest.raises(InputError, match="names no skill in --catalog: sum-fsat"):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", expected="sum-fsat")
    assert not (tmp_path / "probe.json.partial").exists()
    _cli(tmp_path, monkeypatch, "--out", "probe.json", expected=["sum-fast", "io-read"])


@pytest.mark.parametrize("trigger_set, extra", [
    ({"questions": [{"id": "a", "question": "q a"}]}, ()),
    ({"questions": [{"id": "a", "question": "q a"}]}, ("--target", "sum-fast")),
    ({"queries": []}, ()),
], ids=["unlabelled", "unlabelled-with-target", "empty-reach-set"])
def test_cli_exits_2_on_a_set_with_no_labelled_query_before_any_run(tmp_path, monkeypatch, capsys,
                                                                    trigger_set, extra):
    from dokimi import cli

    runs: list = []
    monkeypatch.setattr(tp, "probe_trigger_set", lambda queries, *a, **kw: runs.append(queries) or [])
    _catalog(tmp_path)
    (tmp_path / "ts.json").write_text(json.dumps(trigger_set), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["dokimi", "catalog", "trigger-probe", "--catalog", "cat", "--trigger-set",
                                     "ts.json", "--claude", "sh", "--out", "probe.json", *extra])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: --trigger-set has no labelled queries: ts.json")
    assert ("--target 'sum-fast'" in err) == bool(extra)
    assert runs == [] and not (tmp_path / "probe.json").exists()
    assert not (tmp_path / "probe.json.partial").exists()


def test_cli_warns_when_no_run_listed_any_skill(tmp_path, monkeypatch, capsys):
    warning = "warning: Claude Code listed no skills in any run; not_listed was not checked"
    _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=())
    assert warning in capsys.readouterr().err
    assert json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))["not_listed"] == []
    _cli(tmp_path, monkeypatch, "--out", "probe.json")
    assert "warning" not in capsys.readouterr().err


def test_cli_fails_when_claude_code_did_not_list_a_catalog_skill(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="did not list: io-read"):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast", "dataviz"))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["not_listed"] == ["io-read"] and out["status"] == "invalid: skill not listed"


def test_cli_reports_a_guard_run_that_errored_apart_from_a_skill_not_shown(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit, match="error: known-positive run failed"):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", known_passed=False, known_error="error_during_execution")
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "error: known-positive run failed" and out["answers"] == []
    assert '"status": "error: known-positive run failed"' in capsys.readouterr().out


def test_the_invalid_output_has_the_header_fields_and_the_guard_cost(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", known_passed=False)
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["cost_usd"] == 0.01 and out["claude_code_version"] == "2.1.3xx"
    assert out["trials"] == 1 and out["max_turns"] and "listing_budget_fraction" in out


@pytest.mark.parametrize("stream, passed", [(_stream(["sum-fast"]), True), (_stream(), False)],
                         ids=["loads-the-skill", "never-loads-it"])
def test_known_positive_passes_only_when_the_explicit_request_loads_the_skill(tmp_path, stream, passed):
    def runner(argv, **kw):
        if argv[0] == "git":
            return process.run(argv, **kw)
        assert argv[list(argv).index("-p") + 1] == "Use the sum-fast skill."
        return process.reply(stream)

    r = tp.known_positive("sum-fast", _catalog(tmp_path), tp.ProbeConfig(), runner=runner,
                          source_env={"PATH": "/usr/bin:/bin"})
    assert r["passed"] is passed and r["error"] is None


def _skill_stream(name, *, is_error=False, result=True, answered=True, final=None):
    events = [{"type": "system", "subtype": "init", "skills": ["sum-fast"], "claude_code_version": "2.1.304"},
              {"type": "assistant", "message": {"id": "m1", "content": [
                  {"type": "tool_use", "id": "tu1", "name": "Skill", "input": {"skill": name}}]}}]
    if answered:
        events.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu1", "is_error": is_error, "content": "x"}]}})
    if final is not None:
        events.append(final)
    elif result:
        events.append({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.01, "num_turns": 2})
    return "\n".join(json.dumps(e) for e in events) + "\n"


def _known(tmp_path, stream, timed_out=False):
    def runner(argv, **kw):
        return process.run(argv, **kw) if argv[0] == "git" else process.reply(stream, timed_out=timed_out)

    return tp.known_positive("sum-fast", _catalog(tmp_path), tp.ProbeConfig(), runner=runner,
                             source_env={"PATH": "/usr/bin:/bin"})


@pytest.mark.parametrize("name, is_error, passed", [
    ("sum-fast", False, True), ("sum-fast", True, False), ("plug:sum-fast", False, False)],
    ids=["loaded", "result-is-error", "other-namespace"])
def test_known_positive_needs_the_exact_skill_loaded_without_error(tmp_path, name, is_error, passed):
    r = _known(tmp_path, _skill_stream(name, is_error=is_error))
    assert r["passed"] is passed
    # Labelled scoring still sees the namespace-stripped name.
    assert r["loaded"] == ["sum-fast"]


def test_known_positive_keeps_the_timeout_when_another_skill_was_called_first(tmp_path):
    r = _known(tmp_path, _skill_stream("io-read", result=False), timed_out=True)
    assert r["passed"] is False and r["error"] == "timeout"


def test_known_positive_fails_when_the_target_call_timed_out_before_its_result(tmp_path):
    # The target was called, but its result never arrived: nothing shows it loaded.
    r = _known(tmp_path, _skill_stream("sum-fast", answered=False, result=False), timed_out=True)
    assert r["passed"] is False and r["error"] == "timeout" and r["loaded"] == ["sum-fast"]


def test_known_positive_fails_when_the_run_timed_out_after_the_target_loaded(tmp_path):
    # The target's result arrived (it loaded), then the run hung until --timeout with no result event.
    stream = _skill_stream("sum-fast", result=False)
    assert tp.parse_stream(stream)["loaded_ok"] == ["sum-fast"]
    r = _known(tmp_path, stream, timed_out=True)
    assert r["passed"] is False and r["error"] == "timeout"


def test_known_positive_keeps_a_terminal_error_after_the_target_loaded(tmp_path):
    final = {"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 2}
    r = _known(tmp_path, _skill_stream("sum-fast", final=final))
    assert r["passed"] is False and r["error"] == "error_during_execution"


def test_known_positive_that_cannot_run_fails_without_raising(tmp_path):
    def runner(argv, **kw):
        if argv[0] == "git":
            return process.run(argv, **kw)
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    r = tp.known_positive("sum-fast", _catalog(tmp_path), tp.ProbeConfig(), runner=runner,
                          source_env={"PATH": "/usr/bin:/bin"})
    assert r["passed"] is False and r["error"].startswith("FileNotFoundError")


def test_cli_probes_the_target_or_the_first_skill_before_the_set(tmp_path, monkeypatch):
    assert _cli(tmp_path, monkeypatch, "--out", "probe.json")["known"] == ["io-read"]
    assert _cli(tmp_path, monkeypatch, "--target", "sum-fast", "--out", "probe.json")["known"] == ["sum-fast"]
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "ok" and out["known_positive"]["passed"] is True
    assert out["cost_usd"] == 0.04  # 3 labelled runs at 0.01 each, plus the guard's 0.01


def test_cli_stops_before_the_labelled_runs_when_the_skill_is_not_visible(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit, match="invalid: skill not visible"):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", known_passed=False, init_skills=("sum-fast",))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "invalid: skill not visible" and out["answers"] == []
    assert out["known_positive"]["passed"] is False
    assert not (tmp_path / "probe.json.partial").exists()
    assert '"status": "invalid: skill not visible"' in capsys.readouterr().out


def test_cli_says_not_loaded_when_the_harness_listed_the_skill(tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit, match="invalid: skill not loaded"):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", known_passed=False)
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "invalid: skill not loaded"
    assert '"status": "invalid: skill not loaded"' in capsys.readouterr().out


def test_the_refusal_output_has_the_probe_keys_of_an_unrun_probe(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", known_passed=False, init_skills=("sum-fast",))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["max_turns_hit"] == 0 and out["max_turns_no_load"] == 0 and out["not_listed"] == [] and out["skill_selection_summary"] == {}


def test_a_refusal_removes_the_stale_partial_of_an_earlier_run(tmp_path, monkeypatch):
    (tmp_path / "probe.json.partial").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", known_passed=False)
    assert not (tmp_path / "probe.json.partial").exists()


def test_no_known_positive_skips_the_guard(tmp_path, monkeypatch):
    seen = _cli(tmp_path, monkeypatch, "--no-known-positive", "--out", "probe.json", known_passed=False)
    assert "known" not in seen and sorted(seen["queries"]) == ["a", "b", "c"]
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "unchecked" and out["known_positive"] is None


def test_cli_refuses_an_empty_catalog_before_the_guard_picks_a_skill(tmp_path, monkeypatch):
    # A negative-only set has no label naming a skill, so only the guard's default target could
    # name one; with no skill in the catalog that was an IndexError, not an input error.
    from dokimi.files import InputError

    (tmp_path / "cat").mkdir()
    with pytest.raises(InputError, match="--catalog holds no skills"):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", expected=None)
    assert not (tmp_path / "probe.json.partial").exists() and not (tmp_path / "probe.json").exists()


def test_no_known_positive_still_runs_a_negative_only_set_on_an_empty_catalog(tmp_path, monkeypatch):
    # The guard is what needs a skill; with it skipped the run is what it was before the refusal.
    (tmp_path / "cat").mkdir()
    seen = _cli(tmp_path, monkeypatch, "--no-known-positive", "--out", "probe.json", expected=None)
    assert "known" not in seen and sorted(seen["queries"]) == ["a", "b", "c"]


def test_negative_only_set_on_a_catalog_with_skills_still_runs_the_guard(tmp_path, monkeypatch):
    # names come from the catalog's skills, not the labels: a negative-only set on a non-empty
    # catalog is not refused, and the guard probes the first catalog skill as before.
    assert _cli(tmp_path, monkeypatch, "--out", "probe.json", expected=None)["known"] == ["io-read"]


def test_a_skill_listed_under_its_directory_name_is_listed_with_a_warning(tmp_path, monkeypatch, capsys):
    # Claude Code lists a project skill by its directory's name and loads it by its frontmatter name
    _catalog(tmp_path)
    (tmp_path / "cat" / "io-read").rename(tmp_path / "cat" / "skill")
    _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast", "skill"))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["not_listed"] == [] and out["listed_as_folder"] == {"io-read": "skill"}
    assert out["status"] == "ok"
    assert "io-read is listed by Claude Code as 'skill'" in capsys.readouterr().err


def test_a_run_whose_turn_limit_hid_the_loads_is_suspect(tmp_path, monkeypatch, capsys):
    _cli(tmp_path, monkeypatch, "--out", "probe.json", outcomes={
        "a": ("error_max_turns", False), "b": ("success", True), "c": ("success", True)})
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["status"] == "suspect: turn limit" and out["max_turns_no_load"] == 1
    assert "raise --max-turns" in capsys.readouterr().err


def test_the_default_turn_limit_leaves_room_to_load_a_skill(tmp_path, monkeypatch):
    seen = _cli(tmp_path, monkeypatch, "--out", "probe.json")
    assert seen["cfg"].max_turns == 8


def _run(listed=(), subtype="success", loaded=True) -> dict:
    return {"tool_usage": {"skill": {"listed": list(listed), "first_turn_loaded": loaded}},
            "metrics": {"result_subtype": subtype}}


def test_listing_with_no_runs_checks_nothing_and_warns_nothing(capsys):
    assert _listing_and_turns([], {"io-read"}, {"io-read": "skill"}, 8) == ([], {}, 0, False)
    assert capsys.readouterr().err == ""


def test_a_skill_listed_under_neither_name_is_not_listed_not_listed_as_folder(capsys):
    runs = [_run(["plugin:sum-fast", "skill"]), _run(["sum-fast"], "error_max_turns", False)]
    names = {"sum-fast", "io-read", "gone"}
    got = _listing_and_turns(runs, names, {"io-read": "skill", "gone": "gone-dir"}, 8)
    assert got == (["gone"], {"io-read": "skill"}, 1, True)


def test_a_probe_with_nothing_listed_by_folder_writes_no_listed_as_folder(tmp_path, monkeypatch):
    _cli(tmp_path, monkeypatch, "--out", "probe.json")
    assert "listed_as_folder" not in json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))


def test_a_load_under_the_directory_name_is_scored_as_the_skill_it_names(tmp_path, monkeypatch):
    _catalog(tmp_path)
    (tmp_path / "cat" / "io-read").rename(tmp_path / "cat" / "skill")
    _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast", "skill"), expected="io-read",
         loads=("skill",))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    run = out["answers"][0]["arms"]["claude_code#1"]["tool_usage"]["skill"]
    assert run["first_turn_loaded"] == ["io-read"] and run["loaded"] == ["io-read"] and run["selected"] == "io-read"
    assert next(iter(out["skill_selection_summary"].values()))["recall"] == 1.0


def test_a_nested_skill_is_not_credited_by_another_skills_directory_name(tmp_path, monkeypatch):
    # sum-fast/SKILL.md is named sum-fast; nested/sum-fast/SKILL.md is named io-read. A listing with only
    # `sum-fast` offers the first; the nested skill was not offered and the run is invalid.
    cat = tmp_path / "cat"
    for rel, name in (("sum-fast", "sum-fast"), ("nested/sum-fast", "io-read")):
        d = cat / rel
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Use for {name}.\n---\nbody\n",
                                    encoding="utf-8")
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast",))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["not_listed"] == ["io-read"] and "listed_as_folder" not in out
    assert out["status"] == "invalid: skill not listed"


def _skills(cat: Path, skills: tuple[tuple[str, str], ...]) -> None:
    for rel, name in skills:
        d = cat / rel
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Use for {name}.\n---\nbody\n",
                                    encoding="utf-8")


def test_a_nested_skill_is_not_credited_by_its_own_directory_name(tmp_path, monkeypatch):
    # nested/deep/SKILL.md is named io-read: Claude Code offers no nested skill, so `deep` in the listing is
    # no alias for it, although no other skill is named `deep`.
    _skills(tmp_path / "cat", (("sum-fast", "sum-fast"), ("nested/deep", "io-read")))
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast", "deep"))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["not_listed"] == ["io-read"] and "listed_as_folder" not in out


def test_a_top_level_directory_named_like_another_skill_is_no_alias(tmp_path, monkeypatch):
    # cat/sum-fast/SKILL.md is named io-read and cat/other/SKILL.md is named sum-fast: `sum-fast` in the
    # listing is the skill of that name, not io-read under its directory's name.
    _skills(tmp_path / "cat", (("other", "sum-fast"), ("sum-fast", "io-read")))
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast",))
    out = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert out["not_listed"] == ["io-read"] and "listed_as_folder" not in out


def test_a_share_of_exactly_ten_percent_is_not_suspect():
    runs = [_run(subtype="error_max_turns", loaded=[])] + [_run(["a"]) for _ in range(9)]
    assert _listing_and_turns(runs, {"a"}, {}, 8)[3] is False
    assert _listing_and_turns(runs + [_run(["a"], "error_max_turns", [])], {"a"}, {}, 8)[3] is True


def test_known_positive_passes_on_a_load_under_the_skills_folder_name(tmp_path):
    # skill/SKILL.md is named io-read: Claude Code loads it as Skill(skill), which is the skill's own load
    def runner(argv, **kw):
        return process.run(argv, **kw) if argv[0] == "git" else process.reply(_skill_stream("skill"))

    cat = _catalog(tmp_path)
    args = {"runner": runner, "source_env": {"PATH": "/usr/bin:/bin"}}
    assert tp.known_positive("io-read", cat, tp.ProbeConfig(), folder="skill", **args)["passed"] is True
    assert tp.known_positive("io-read", cat, tp.ProbeConfig(), **args)["passed"] is False


def test_the_guard_gives_the_known_positive_the_skills_folder_name(tmp_path, monkeypatch):
    _catalog(tmp_path)
    (tmp_path / "cat" / "io-read").rename(tmp_path / "cat" / "skill")
    seen = _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast", "skill"))
    assert seen["known"] == ["io-read"] and seen["known_folder"] == "skill"


def test_a_guard_that_saw_the_skill_listed_under_its_folder_says_not_loaded(tmp_path, monkeypatch):
    _catalog(tmp_path)
    (tmp_path / "cat" / "io-read").rename(tmp_path / "cat" / "skill")
    with pytest.raises(SystemExit):
        _cli(tmp_path, monkeypatch, "--out", "probe.json", init_skills=("sum-fast", "skill"), known_passed=False)
    assert json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))["status"] == "invalid: skill not loaded"
