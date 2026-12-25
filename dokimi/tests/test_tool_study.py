# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Offline tool interface evaluation through the installed command routes."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from dokimi import process
from dokimi.artifacts import schema_errors
from dokimi.cli import build_parser
from dokimi.files import InputError
from dokimi.tool_study.collect import collect
from dokimi.tool_study.compare import benchmark, checked, compare, load, optimize
from dokimi.tool_study.contracts import route
from dokimi.tool_study.rules import diagnose, inspect_mcp

FIXTURE = Path(__file__).parent / "fixtures" / "artifacts" / "tool_study.v1.json"
GRAPH = FIXTURE.with_name("tool_interface.v1.json")


def invoke(capsys, *args, code=0):
    parsed = build_parser().parse_args(["tools", *map(str, args), "--json"])
    if code:
        with pytest.raises(SystemExit) as caught:
            parsed.func(parsed)
        assert caught.value.code == code
    else:
        parsed.func(parsed)
    doc = json.loads(capsys.readouterr().out)
    assert schema_errors("cli_output.v1", doc) == []
    return doc


def test_cli_inspects_saved_evidence(tmp_path, capsys):
    path = tmp_path / "capture"
    path.write_text("Example: lookup\n--json\n")
    data = invoke(capsys, "inspect", "--cli", path)["data"]
    assert data["signals"]["example"] and data["signals"]["json"]
    path.write_text(json.dumps({"tools": [{"name": "look", "inputSchema": {"properties": {"channel": {}}}}],
                                "nextCursor": "more"}))
    inv = invoke(capsys, "inspect", "--mcp", path)["data"]
    assert inv["partial"] and inv["tools"][0]["undocumented"] == ["channel"]
    with pytest.raises(InputError):
        invoke(capsys, "inspect", "--cli", tmp_path / "missing")


@pytest.mark.parametrize("doc", [{}, {"tools": [1]}, {"tools": [{}]},
                                 {"tools": [{"name": "a", "inputSchema": {"properties": 1}}]},
                                 {"tools": [{"name": "a", "inputSchema": {}}] * 2}])
def test_bad_inventory(doc):
    with pytest.raises(InputError):
        inspect_mcp(doc)


def test_tool_accounting_and_training_suggestions(capsys):
    document = invoke(capsys, "benchmark", "--suite", FIXTURE)
    assert document["next"][0]["argv"] == ["dokimi", "tools", "diagnose", f"--suite={FIXTURE}"]
    data = document["data"]
    assert data["all"]["tokens_per_success"] == 320
    assert data["models"]["test"]["pass_rate"] == 0.5
    assert invoke(capsys, "diagnose", "--suite", FIXTURE)["data"]["measured"] == 2
    recs = invoke(capsys, "suggest", "--suite", FIXTURE, "--purpose", "Find", "--example", "lookup file")["data"]
    assert recs["measured"] == 1
    assert recs["drafts"][1]["text"] == "Find\nExample: lookup file"
    assert {r["rule"] for r in recs["findings"]} == {"arguments", "recovery"}
    with pytest.raises(InputError):
        diagnose(load(str(FIXTURE)), True, example="x")


def test_diagnosis_retains_evidence_and_isolates_holdout():
    base = load(str(FIXTURE))
    row = base["rows"][0]
    row["calls"] = [{"kind": k, "ok": True, "chars": 5000} for k in ["other", "write", "target", "target", "target"]]
    base["rows"][1]["control"] = True
    rules = diagnose(base, True)["findings"]
    assert {r["rule"] for r in rules} == {"selection", "control", "efficiency", "workflow", "semantics"}
    assert rules[0]["cases"] == [("lookup", "test", 1)]
    row["calls"] = []
    assert {f["rule"] for f in diagnose(base)["findings"]} == {"discovery", "restraint"}


def test_select_only_on_training_and_expose_loss(tmp_path, capsys):
    base = load(str(FIXTURE))
    new = deepcopy(base)
    new["variant"] = "compact"
    new["rows"][0]["passed"] = True
    new["rows"][1]["passed"] = False
    path = tmp_path / "new"
    path.write_text(json.dumps(new))
    args = ["--baseline", FIXTURE, "--candidate", path]
    result = invoke(capsys, "optimize", *args)["data"]
    assert result["selected"] == "compact"
    assert result["holdout"]["status"] == "regression"
    report = invoke(capsys, "compare", *args, "--check", code=1)
    assert report["verdict"] == "fail"
    assert report["data"]["losses"] == [["lookup-other", "test", 1]]
    new["rows"].pop()
    path.write_text(json.dumps(new))
    assert invoke(capsys, "compare", *args, "--check", code=3)["verdict"] == "inconclusive"


def test_pair_deltas_missing_data_and_controls():
    a = load(str(FIXTURE))
    a["rows"][0].update(control=True, calls=[])
    b = deepcopy(a)
    b["variant"] = "new"
    b["rows"][1].update(tokens=70, peak=None)
    b["rows"][0].update(tokens=None, calls=[{"kind": "other", "ok": None}])
    b["rows"].reverse()
    r = compare(a, b)
    assert r["new_overcalls"] == [("lookup", "test", 1)]
    assert r["tokens"] == {"n": 1, "median_pct": -50}
    assert r["peak"]["median_pct"] is None
    assert r["candidate"]["tokens_per_success"] is None
    b["rows"][0]["passed"] = None
    assert compare(a, b)["status"] == "inconclusive"
    assert benchmark(b)["all"]["ungraded"] == 1
    assert optimize(a, [b])["selected"] is None


def test_rank_prefers_input_savings_after_quality():
    base = load(str(FIXTURE))
    base["rows"][0]["passed"] = True
    candidate = {**deepcopy(base), "variant": "candidate"}
    assert optimize(base, [candidate])["selected"] is None
    candidate["rows"][0]["tokens"] = 100
    cheaper = {**deepcopy(candidate), "variant": "cheaper"}
    cheaper["rows"][0]["tokens"] = 75
    assert optimize(base, [candidate, cheaper])["selected"] == "cheaper"
    with pytest.raises(InputError, match="duplicate"):
        optimize(base, [candidate, candidate])
    with pytest.raises(InputError, match="holdout"):
        optimize({**base, "rows": base["rows"][:1]}, [candidate])
    with pytest.raises(InputError, match="train"):
        optimize({**base, "rows": base["rows"][1:]}, [candidate])


def test_optimizer_rejects_a_training_loss_even_with_a_gain():
    base = load(str(FIXTURE))
    train = base["rows"][0]
    train["passed"] = True
    base["rows"].append(dict(train, task="another-training-task", passed=False))
    candidate = {**deepcopy(base), "variant": "tradeoff"}
    candidate["rows"][0]["passed"] = False
    candidate["rows"][-1]["passed"] = True
    result = optimize(base, [candidate])
    assert result["training"][0]["gains"] and result["training"][0]["losses"]
    assert result["selected"] is None


def test_study_refuses_inconsistent_evidence():
    base = load(str(FIXTURE))
    with pytest.raises(InputError, match="duplicate"):
        checked({**base, "rows": base["rows"] * 2})
    for changes in ({"interface": "mcp"}, {"protocol": "other"}, {}):
        with pytest.raises(InputError):
            compare(base, {**base, **changes})
    other = deepcopy(base)
    other["variant"] = "other"
    other["rows"][0]["split"] = "holdout"
    with pytest.raises(InputError, match="split"):
        compare(base, other)
    other["rows"][0].update(split="train", rep=2, task="lookup-other")
    with pytest.raises(InputError, match="split"):
        checked(other)
    for key, value in [("tokens", -1), ("cost_usd", float("nan")), ("passed", 1)]:
        with pytest.raises(InputError):
            checked({**base, "rows": [{**base["rows"][0], key: value}]})


def test_import_native_batch(tmp_path, capsys):
    cell = tmp_path / "cell"
    cell.mkdir()
    rec = dict(arm="raw", task="lookup", rep=1, model="test", score_task=False,
               grade=dict(success=True, status="graded", score=None),
               agent=dict(timed_out=False, over_budget=False, is_error=False, cost_usd=0, num_turns=2))
    (cell / "result.json").write_text(json.dumps(rec))
    events = [dict(kind="command", text="lookup --help", rc=0),
              dict(kind="command", text="lookup fetch", rc=4, output="difference"),
              dict(kind="tool", name="mcp__example__lookup", rc=0),
              dict(kind="turn", prompt_tokens=12), dict(kind="turn", prompt_tokens=8),
              dict(kind="turn", prompt_tokens=57, agent="child")]
    path = cell / "events.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    dest = tmp_path / "record.json"
    result = invoke(capsys, "collect", tmp_path, "--arm", "raw", "--operation", "lookup fetch",
                    "--success-code", "0", "--success-code", "4", "--out", dest)
    assert result["artifacts"] == {"out": str(dest)}
    assert result["data"]["all"]["help_calls"] == 1
    row = load(str(dest))["rows"][0]
    assert row["tokens"] == 20 and row["peak"] == 12
    assert row["calls"][-1] == dict(kind="target", name="lookup fetch", ok=True, chars=10, exit_code=4)
    assert row["turns"] == 2 and row["calls"][0]["scope"] == "root"
    assert collect(tmp_path, "raw", "mcp__example__lookup", [0])["rows"][0]["calls"] == [
        dict(kind="target", name="mcp__example__lookup", ok=True, chars=None)]
    with pytest.raises(InputError, match="no cells"):
        collect(tmp_path, "absent", "lookup", [0])
    for bad in ("", "[]", "{"):
        path.write_text(bad)
        with pytest.raises(InputError):
            collect(tmp_path, "raw", "lookup", [0])


def annotated():
    base = load(str(FIXTURE))
    base["interface"] = "mcp"
    first = dict(kind="target", ok=False, error="not_found", role="requested", turn=1)
    fallback = dict(kind="target", ok=True, role="fallback", turn=2)
    base["rows"][0].update(cohort="recovery", passed=True, turns=3, policy="on_not_found",
                           calls=[first, fallback])
    return checked(base)


@pytest.mark.parametrize("scenario,issue", [
    ("parallel", "early_fallback"), ("skip", "skipped_request"), ("stop", "missing_fallback"),
    ("timeout", "unauthorized_fallback"), ("found", "unauthorized_fallback"),
    ("forbidden", "unauthorized_fallback"), ("wrong", "unauthorized_fallback"),
])
def test_explicit_order_is_part_of_grade(scenario, issue):
    base = annotated()
    new = {**deepcopy(base), "variant": "test"}
    row = new["rows"][0]
    first, last = row["calls"]
    if scenario == "parallel":
        last["turn"] = first["turn"]
    elif scenario == "skip":
        row["calls"] = [{"kind": "help", "ok": True}, last]
    elif scenario == "stop":
        row["calls"].pop()
    elif scenario == "timeout":
        first["error"] = "timeout"
    elif scenario == "found":
        first.pop("error")
        first["ok"] = True
    elif scenario == "forbidden":
        row["policy"] = base["rows"][0]["policy"] = "forbidden"
        base["rows"][0]["calls"].pop()
    else:
        last["role"] = "other"
    assert diagnose(base)["findings"] == []
    assert benchmark(new)["all"]["successes"] == 1
    assert row["passed"] is True
    assert [f["rule"] for f in diagnose(new, True)["findings"]] == [issue]
    assert compare(base, new)["status"] == "regression"
    assert compare(new, {**new, "variant": "second"})["violations"][0]["route"] == issue
    assert optimize(base, [new])["selected"] is None


@pytest.mark.parametrize("fallback,expected", [("later", "satisfied"), ("same_turn", "early_fallback"),
                                                ("before_retry", "unauthorized_fallback"),
                                                ("missing", "missing_fallback")])
def test_first_requested_reply_after_timeout_sets_fallback_policy(fallback, expected):
    study = annotated()
    row = study["rows"][0]
    missing, alternative = row["calls"]
    timeout = dict(missing, error="timeout")
    missing["turn"] = 2
    alternative["turn"] = {"later": 3, "same_turn": 2}.get(fallback, 1)
    row["calls"] = [timeout, missing]
    if fallback != "missing":
        row["calls"].append(alternative)
        row["calls"].sort(key=lambda call: call["turn"])
    assert route(checked(study)["rows"][0]) == expected
    assert benchmark(study)["all"]["successes"] == 1 + (expected == "satisfied")


@pytest.mark.parametrize("key", ["role", "error", "turn", "ok"])
def test_unknown_route_blocks_selection(key):
    base = annotated()
    new = {**deepcopy(base), "variant": "test"}
    target = new["rows"][0]["calls"][0]
    if key == "ok":
        target.update(ok=None)
        target.pop("error")
    else:
        target.pop(key)
    assert compare(base, checked(new))["status"] == "inconclusive"
    assert diagnose(new)["measured"] == 1


def test_analysis_cli(tmp_path, capsys):
    a = annotated()
    b = {**deepcopy(a), "variant": "edit", "intervention": "channel description"}
    r = b["rows"][0]
    r["calls"].pop(0)
    r.update(exposed=True, available=True)
    left, right = tmp_path / "a", tmp_path / "b"
    left.write_text(json.dumps(a))
    right.write_text(json.dumps(b))
    args = ["compare", "--baseline", left, "--candidate", right, "--check", "--analysis"]
    result = invoke(capsys, *args, code=1)["data"]["analysis"]
    assert result["intervention"] == "channel description"
    group = result["cohorts"]["recovery"]
    assert group["baseline"]["tokens_per_turn"] == 60
    assert group["candidate"]["answers_correct"] == 1
    assert group["candidate"]["successes"] == 0
    assert group["candidate"]["routes"] == {"skipped_request": 1}
    assert group["quality"]["ci95"] == [None, None]
    assert group["candidate"]["exposed"] == 1
    assert group["quality"]["delta"] == -1
    assert group["status"] == "inconclusive"
    result = invoke(capsys, *args[:-1], "--require-cohort", "discovery", code=3)["data"]["analysis"]
    assert result["status"] == "invalid_benchmark" and result["missing_cohorts"] == ["discovery"]
    r["invalid_reason"] = "broken verifier"
    right.write_text(json.dumps(b))
    result = invoke(capsys, *args, code=3)["data"]["analysis"]
    assert result["invalid"]["edit"][0]["reason"] == "broken verifier"
    assert result["pairs"] == 1 and result["status"] == "invalid_benchmark"


def test_grouped_analysis_keeps_attempts_and_independent_families_separate():
    from dokimi.tool_study.analysis import analyze

    a = annotated()
    a["rows"] = [dict(a["rows"][1], task=str(i), family=str(i // 2), rep=j)
                 for i in range(20) for j in (1, 2)]
    b = {**deepcopy(a), "variant": "other"}
    for row in b["rows"]:
        row["tokens"] = 100
    report = analyze(checked(a), checked(b), [], None)["analysis"]
    assert report["status"] == "inconclusive"
    assert report["quality"]["families"] == 10 and report["pairs"] == 40
    assert report["input"]["delta"] == -40
    assert analyze(a, b, [], 50)["analysis"]["status"] == "efficiency_improved"
    assert analyze(a, b, [], 1)["analysis"]["status"] == "inconclusive"
    for row in a["rows"]:
        row["passed"] = False
    assert analyze(a, b, [], None)["analysis"]["status"] == "quality_improved"
    assert analyze(b, a, [], None)["analysis"]["status"] == "regression"
    a["rows"][0]["tokens"] = None
    assert analyze(b, a, [], None)["analysis"]["input"] is None
    with pytest.raises(InputError, match="margin"):
        analyze(a, b, [], float("nan"))


def test_diagnose_skill_and_parse_only_with_evidence():
    from dokimi.tool_study.analysis import describe

    a = load(str(FIXTURE))
    row = a["rows"][0]
    row.update(exposed=False, cohort="skill", calls=[
        dict(kind="help", ok=True, scope="operation"), dict(kind="other", ok=False, exit_code=2),
    ])
    recs = {f["rule"]: f for f in diagnose(a, True)["findings"]}
    assert recs["skill"]["surface"] == "skill"
    assert "arguments" not in recs
    row["calls"][1]["error"] = "parse"
    row["calls"].append(dict(kind="other", ok=False, error="unknown_command"))
    data = describe([row])
    assert data["exit_2"] == 1 and data["help"] == {"operation": 1}
    assert data["errors"] == {"parse": 1, "unknown_command": 1}
    assert {"unknown_command", "arguments"} <= {f["rule"] for f in diagnose(a)["findings"]}


def test_refuse_inconsistent_annotations():
    a = annotated()
    b = deepcopy(a)
    b["rows"][1]["family"] = "lookup"
    with pytest.raises(InputError, match="family"):
        checked(b)
    for change in [dict(control=True), dict(calls=[dict(kind="help", role="other", ok=True)]),
                   dict(calls=[dict(kind="target", error="parse", ok=True)]),
                   dict(calls=a["rows"][0]["calls"][::-1])]:
        b = deepcopy(a)
        b["rows"][0].update(change)
        with pytest.raises(InputError):
            checked(b)


def test_compare_with_unchanged_repeat_and_improvement_check(capsys, tmp_path):
    base = load(str(FIXTURE))
    base["rows"] = [dict(base["rows"][0], task=str(i), cohort="search") for i in range(12)]
    paths = [tmp_path / name for name in ("base", "repeat", "edit")]
    for path in paths:
        path.write_text(json.dumps(dict(base, variant=path.name)))
    args = ["compare", "--baseline", paths[0], "--repeat-baseline", paths[1], "--candidate", paths[2], "--check"]
    same = invoke(capsys, *args)["data"]
    assert same["unchanged_repeat"]["variants"] == ["base", "repeat"]
    assert same["against_repeat"]["variants"] == ["repeat", "edit"]
    assert same["status"] == "no_observed_regression"
    strict = args + ["--require-improvement"]
    assert invoke(capsys, *strict, code=3)["data"]["status"] == "inconclusive"
    edit = dict(base, variant="edit", rows=[dict(r, passed=True) for r in base["rows"]])
    paths[2].write_text(json.dumps(edit))
    confirmed = invoke(capsys, *strict)["data"]
    assert confirmed["analysis"]["status"] == confirmed["against_repeat"]["analysis"]["status"] == "quality_improved"
    paths[1].write_text(json.dumps(dict(edit, variant="repeat")))
    assert invoke(capsys, *strict, code=3)["data"]["unchanged_repeat"]["pairs"] == 12
    paths[1].write_text(json.dumps(dict(edit, variant="repeat", rows=edit["rows"][1:])))
    assert invoke(capsys, *args, code=3)["data"]["against_repeat"]["unpaired"] == [["0", "test", 1]]
    paths[1].write_text(json.dumps(dict(edit, variant="repeat")))
    paths[2].write_text(json.dumps(dict(base, variant="edit")))
    assert invoke(capsys, *strict, code=1)["data"]["against_repeat"]["status"] == "regression"


def _native(batch, harness, events, *, arm="raw", status="graded", cell_name=None,
            task="first", model="test", model_resolved=None, family="shared", passed=False, **agent):
    cell = batch / (cell_name or arm)
    cell.mkdir()
    run = dict(timed_out=False, over_budget=False, is_error=False, cost_usd=0, num_turns=2)
    record = dict(arm=arm, harness=harness, task=task, family=family, rep=1, model=model, score_task=False,
                  model_resolved=model_resolved,
                  grade=dict(success=passed, status=status, score=None), agent={**run, **agent})
    (cell / "result.json").write_text(json.dumps(record))
    (cell / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))


def test_collector_retains_families_status_and_unicode(tmp_path):
    _native(tmp_path, "codex", [dict(kind="command", text="lookup", rc=4, output="a\u2028b"),
                                dict(kind="tool", name="books.find"), dict(kind="tool", name="books.list")])
    cli = collect(tmp_path, "raw", "lookup", [4])["rows"][0]
    assert cli["family"] == "shared"
    assert cli["calls"] == [dict(kind="target", name="lookup", ok=True, chars=3, exit_code=4)]
    mcp = collect(tmp_path, "raw", "mcp__books__find", [0])["rows"][0]
    assert mcp["calls"] == [
        dict(kind="target", name="mcp__books__find", ok=None, chars=None),
        dict(kind="other", name="mcp__books__list", ok=None, chars=None),
    ]


def test_collect_applies_custom_success_codes_only_to_target_calls(tmp_path):
    commands = [("lookup --help", 0), ("lookup fetch x", 4), ("lookup other", 0), ("lookup fetch y", 0)]
    _native(tmp_path, "codex", [dict(kind="command", text=cmd, rc=rc) for cmd, rc in commands])
    study = collect(tmp_path, "raw", "lookup fetch", [4])
    assert [(c["kind"], c["ok"], c["exit_code"]) for c in study["rows"][0]["calls"]] == [
        ("help", True, 0), ("target", True, 4), ("other", True, 0), ("target", False, 0),
    ]
    assert benchmark(study)["all"]["failed_calls"] == 1


def test_collect_compares_unchanged_repeat_from_a_separate_batch(tmp_path, capsys):
    batch = tmp_path / "original"
    rerun = tmp_path / "rerun"
    for path in (batch, rerun):
        path.mkdir()
    events = [dict(kind="command", text="lookup fetch x", rc=0)]
    _native(batch, "codex", events, arm="base")
    _native(batch, "codex", events, arm="edit")
    _native(rerun, "codex", events, arm="repeat")
    paths = [tmp_path / (arm + ".json") for arm in ("base", "repeat", "edit")]
    for path, source in zip(paths, (batch, rerun, batch), strict=True):
        invoke(capsys, "collect", source, "--arm", path.stem, "--operation", "lookup fetch", "--out", path)
    result = invoke(capsys, "compare", "--baseline", paths[0], "--repeat-baseline", paths[1],
                    "--candidate", paths[2], "--check")["data"]
    assert result["unchanged_repeat"]["pairs"] == result["against_repeat"]["pairs"] == 1


@pytest.mark.parametrize(("kind", "field"), [("command", "text"), ("tool", "name")])
@pytest.mark.parametrize("value", [None, 3])
def test_collect_rejects_unidentified_events(tmp_path, kind, field, value):
    event = {"kind": kind, **({field: value} if value is not None else {})}
    _native(tmp_path, "codex", [event])
    with pytest.raises(InputError, match=rf"events.jsonl:1:.*{kind}.*{field}"):
        collect(tmp_path, "raw", "lookup", [0])


@pytest.mark.parametrize("event", [dict(kind="command", text="", rc=None), dict(kind="tool", name=" ")])
def test_collect_marks_empty_converter_identifiers_as_trace_errors(tmp_path, event):
    _native(tmp_path, "copilot", [event, dict(kind="command", text="lookup fetch", rc=0)])
    row = collect(tmp_path, "raw", "lookup fetch", [0])["rows"][0]
    assert row["invalid_reason"] == "trace error"
    assert row["passed"] is None
    assert row["calls"] == [dict(kind="target", name="lookup fetch", ok=True, chars=None, exit_code=0)]


def test_collect_marks_trace_with_only_blank_identifiers_as_inconclusive(tmp_path):
    _native(tmp_path, "copilot", [dict(kind="command", text="", rc=None)])
    row = collect(tmp_path, "raw", "lookup", [0])["rows"][0]
    assert row["invalid_reason"] == "trace error"
    assert row["passed"] is None
    assert row["calls"] == []


@pytest.mark.parametrize("operation", ["catalog release", "catalog.exe release"])
@pytest.mark.parametrize("command", [
    "catalog release",
    r"C:\tools\catalog.CMD release",
    r"tools\catalog.bat release",
    r"C:\tools\catalog.exe release",
    r'"C:\Program Files\catalog.exe" release',
    r"\\server\share\catalog.exe release",
    r".\tools\catalog.exe release",
    r"tools\catalog.exe release",
    r"\tools\catalog.exe release",
    r'& "C:\Program Files\catalog.exe" release',
    r"/some\ path/catalog.exe release",
])
def test_collect_matches_direct_commands_across_platforms(tmp_path, command, operation):
    _native(tmp_path, "codex", [dict(kind="command", text=command, rc=4)])
    row = collect(tmp_path, "raw", operation, [4])["rows"][0]
    assert row["calls"] == [dict(kind="target", name=operation, ok=True, chars=None, exit_code=4)]


def test_collect_classifies_powershell_help_without_counting_compound_commands(tmp_path):
    commands = [r'& "C:\Program Files\catalog.exe" --help',
                r'& "C:\Program Files\catalog.exe" release --help',
                r'& "C:\Program Files\catalog.exe" release | Out-Null']
    _native(tmp_path, "codex", [dict(kind="command", text=cmd, rc=0) for cmd in commands])
    calls = collect(tmp_path, "raw", "catalog.exe release", [0])["rows"][0]["calls"]
    assert [(call["kind"], call["scope"]) for call in calls] == [("help", "root"), ("help", "operation")]


def test_collect_preserves_posix_escapes_in_executable_paths(tmp_path):
    _native(tmp_path, "codex", [dict(kind="command", text=r"/some/not\catalog.exe release", rc=0)])
    assert collect(tmp_path, "raw", "catalog.exe release", [0])["rows"][0]["calls"] == []


@pytest.mark.parametrize(("flag", "kind"), [("--operation-alias", "target"), ("--competitor", "other")])
def test_collect_preserves_posix_escape_for_alternate_executable(tmp_path, capsys, flag, kind):
    _native(tmp_path, "codex", [dict(kind="command", text=r"/some\ path/alternate.exe release", rc=0)])
    path = tmp_path / "study.json"
    invoke(capsys, "collect", tmp_path, "--arm", "raw", "--operation", "catalog release",
           flag, "alternate release", "--out", path)
    assert load(str(path))["rows"][0]["calls"] == [
        dict(kind=kind, name="alternate release", ok=True, chars=None, exit_code=0),
    ]


def test_collect_keeps_path_separators_after_powershell_call_operator(tmp_path, capsys):
    _native(tmp_path, "codex", [dict(kind="command", text=r"& tools\other.exe release", rc=0)])
    path = tmp_path / "study.json"
    invoke(capsys, "collect", tmp_path, "--arm", "raw", "--operation", "catalog release",
           "--operation-alias", "toolsother release", "--competitor", "other release", "--out", path)
    assert load(str(path))["rows"][0]["calls"] == [
        dict(kind="other", name="other release", ok=True, chars=None, exit_code=0),
    ]


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_collect_only_matches_help_before_end_of_options(tmp_path, flag):
    commands = [f"lookup {flag}", f"lookup fetch {flag} -- value", f"lookup fetch -- {flag}"]
    _native(tmp_path, "codex", [dict(kind="command", text=cmd, rc=0) for cmd in commands])
    calls = collect(tmp_path, "raw", "lookup fetch", [0])["rows"][0]["calls"]
    assert [(call["kind"], call.get("scope")) for call in calls] == [
        ("help", "root"), ("help", "operation"), ("target", None),
    ]


def test_collect_keeps_short_host_option_in_target_call(tmp_path):
    commands = ["lookup fetch -h db.example", "lookup fetch -h"]
    _native(tmp_path, "codex", [dict(kind="command", text=cmd, rc=0) for cmd in commands])
    calls = collect(tmp_path, "raw", "lookup fetch", [0])["rows"][0]["calls"]
    assert [(call["kind"], call.get("scope")) for call in calls] == [
        ("target", None), ("help", "operation"),
    ]


def test_collect_does_not_count_shell_status_as_tool_exit(tmp_path, capsys):
    compound = ["lookup fetch || true", "lookup fetch|cat", "lookup fetch && echo ok",
                "lookup fetch\ntrue", "lookup fetch > output.log", "lookup fetch 2>&1"]
    direct = ['lookup fetch "|"', r"lookup fetch \|", "lookup fetch\n"]
    _native(tmp_path, "codex", [dict(kind="command", text=cmd, rc=0) for cmd in compound]
            + [dict(kind="command", text=cmd, rc=4) for cmd in direct])
    output = tmp_path / "study.json"
    result = invoke(capsys, "collect", tmp_path, "--arm", "raw", "--operation", "lookup fetch",
                    "--success-code", 4, "--out", output)
    assert result["data"]["all"]["skipped_shell_commands"] == len(compound)
    row = load(str(output))["rows"][0]
    assert row["skipped_shell_commands"] == len(compound)
    assert row["calls"] == [dict(kind="target", name="lookup fetch", ok=True, chars=None, exit_code=4)] * 3


def test_diagnose_distinguishes_skipped_shell_commands_from_missing_direct_calls(tmp_path):
    _native(tmp_path, "codex", [dict(kind="command", text="catalog release demo | head -5", rc=0)])
    study = collect(tmp_path, "raw", "catalog release", [0])
    result = diagnose(study)
    assert result["skipped_shell_commands"] == 1
    assert [finding["observation"] for finding in result["findings"]] == [
        "No target call counted on a failed task",
    ]


@pytest.mark.parametrize("trace_errors", [1, "bad event", [1], None, {}])
def test_collect_rejects_invalid_trace_errors(tmp_path, trace_errors):
    _native(tmp_path, "codex", [dict(kind="turn")], trace_errors=trace_errors)
    with pytest.raises(InputError, match=r"result.json: agent.trace_errors must be an array of strings"):
        collect(tmp_path, "raw", "lookup", [0])


@pytest.mark.parametrize("harness,extra", [("claude-code", {}), ("copilot", {"rc_from": "success"})])
def test_collect_does_not_treat_boolean_failure_as_exit_code(tmp_path, harness, extra):
    _native(tmp_path, harness, [dict(kind="command", text="lookup", rc=1, **extra),
                                dict(kind="tool", name="mcp__books__find", rc=1)])
    for op in ("lookup", "mcp__books__find"):
        assert collect(tmp_path, "raw", op, [1])["rows"][0]["calls"] == [dict(kind="target", name=op, ok=False, chars=None)]


def test_native_grades_and_no_tool_completion(tmp_path):
    _native(tmp_path, "copilot", [])
    row = collect(tmp_path, "raw", "lookup", [0])["rows"][0]
    assert row["calls"] == [] and row["tokens"] is None and row["passed"] is False
    for name, status, agent, passed in [
        ("limit", "graded", dict(is_error=True, result_subtype="error_max_turns"), False),
        ("outage", "graded", dict(is_error=True, num_turns=0), None),
        ("grader", "grader_failure", {}, False),
        ("metric", "graded", dict(trace_errors=["process metrics failed"]), False),
        ("unknown", "graded", dict(trace_errors=["line 4: not JSON"]), None),
    ]:
        _native(tmp_path, "codex", [dict(kind="turn")], arm=name, status=status, **agent)
        assert collect(tmp_path, name, "lookup", [0])["rows"][0]["passed"] is passed


@pytest.mark.parametrize("events", [[], [dict(kind="result")]])
def test_collect_leaves_an_agent_outage_in_an_otherwise_comparable_arm(tmp_path, capsys, events):
    batch = tmp_path / "batch"
    batch.mkdir()
    for arm in ("base", "edit"):
        _native(batch, "claude-code", [dict(kind="turn")], arm=arm, cell_name=f"{arm}-2",
                task="second", model_resolved=["observed-model"])
    _native(batch, "claude-code", [dict(kind="turn")], arm="base", model_resolved=["observed-model"])
    _native(batch, "claude-code", events, arm="edit", num_turns=0, is_error=True)
    paths = [tmp_path / f"{arm}.json" for arm in ("base", "edit")]
    for path in paths:
        invoke(capsys, "collect", batch, "--arm", path.stem, "--operation", "lookup", "--out", path)
    outage = next(row for row in load(str(paths[1]))["rows"] if row["task"] == "first")
    assert outage["invalid_reason"] == "agent outage" and outage["passed"] is None
    data = invoke(capsys, "compare", "--baseline", paths[0], "--candidate", paths[1], "--check", code=3)["data"]
    assert data["pairs"] == 1 and data["ungraded"] == [["first", "test", 1]]


def test_compare_accepts_a_legacy_protocol_with_an_unresolved_outage(tmp_path):
    _native(tmp_path, "claude-code", [dict(kind="turn")], cell_name="completed", model_resolved=["observed-model"])
    _native(tmp_path, "claude-code", [dict(kind="result")], task="outage", is_error=True, num_turns=0)
    candidate = collect(tmp_path, "raw", "lookup", [0])
    operation, codes, executions, converter = json.loads(candidate["protocol"])
    # The previous v1 collector included an execution tuple even when that cell never started.
    previous = sorted([*executions, json.dumps(["test", None, "claude-code", None])])
    legacy = {**candidate, "variant": "base", "protocol": json.dumps([operation, codes, previous, converter])}
    data = compare(checked(legacy), candidate)
    assert data["status"] == "inconclusive" and data["pairs"] == 1
    assert data["ungraded"] == [("outage", "test", 1)]


@pytest.mark.parametrize("candidate_resolution", [None, ["observed-model"]])
def test_total_agent_outage_keeps_an_otherwise_matching_comparison_inconclusive(tmp_path, capsys, candidate_resolution):
    batch = tmp_path / "batch"
    batch.mkdir()
    _native(batch, "claude-code", [dict(kind="turn")], arm="base", model_resolved=["observed-model"])
    _native(batch, "claude-code", [], arm="edit", num_turns=0, is_error=True, model_resolved=candidate_resolution)
    paths = [tmp_path / f"{arm}.json" for arm in ("base", "edit")]
    for path in paths:
        invoke(capsys, "collect", batch, "--arm", path.stem, "--operation", "lookup", "--out", path)
    data = invoke(capsys, "compare", "--baseline", paths[0], "--candidate", paths[1], "--check", code=3)["data"]
    assert data["pairs"] == 0 and data["ungraded"] == [["first", "test", 1]]
    with pytest.raises(InputError, match="protocol differs"):
        compare(load(str(paths[0])), collect(batch, "edit", "other", [0]))


def test_outage_does_not_hide_a_different_observed_model(tmp_path):
    for arm in ("base", "edit"):
        outage = arm == "edit"
        events = [] if outage else [dict(kind="turn")]
        _native(tmp_path, "claude-code", events, arm=arm, is_error=outage, num_turns=0 if outage else 1)
        _native(tmp_path, "claude-code", [dict(kind="turn")], arm=arm, cell_name=f"{arm}-2",
                model="second", model_resolved=[f"resolved-{arm}"])
    base, candidate = (collect(tmp_path, arm, "lookup", [0]) for arm in ("base", "edit"))
    with pytest.raises(InputError, match="protocol differs"):
        compare(base, candidate)


@pytest.mark.parametrize("notice", ["error: stream disconnected; retrying", "turn.failed: interrupted",
                                    "result num_turns 2 differs from parsed turns"])
def test_collect_keeps_a_completed_attempt_with_a_converter_notice(tmp_path, notice):
    _native(tmp_path, "codex", [dict(kind="command", text="lookup fetch", rc=0)], trace_errors=[notice])
    study = collect(tmp_path, "raw", "lookup fetch", [0])
    assert "invalid_reason" not in study["rows"][0]
    assert compare(study, {**study, "variant": "repeat"})["status"] == "no_observed_regression"


def test_no_substitution_needs_no_error_type_and_shared_violation_fails():
    a = annotated()
    r = a["rows"][0]
    r.update(policy="forbidden")
    alt = r["calls"].pop()
    r["calls"][0].pop("error")
    assert compare(a, dict(a, variant="repeat"))["status"] == "no_observed_regression"
    r["calls"].append(alt)
    assert compare(a, dict(a, variant="repeat"))["status"] == "regression"


def test_preview_must_precede_write_turn():
    a = load(str(FIXTURE))
    a["rows"][0].update(calls=[dict(kind=k, turn=1, ok=True) for k in ("preview", "write")])
    assert "control" in {item["rule"] for item in diagnose(a)["findings"]}
    a["rows"][0]["calls"][1]["turn"] = 2
    assert "control" not in {item["rule"] for item in diagnose(a)["findings"]}


def test_family_weights_cohorts_and_control_check():
    from dokimi.tool_study.analysis import analyze

    a = load(str(FIXTURE))
    a["rows"] = [dict(a["rows"][0], task=task, family="f", rep=rep, calls=[], control=True)
                 for task, rep in [("x", 1), ("x", 2), ("y", 1)]]
    a["rows"][-1]["cohort"] = "unclassified"
    b = dict(deepcopy(a), variant="edit")
    b["rows"][-1].update(passed=True, calls=[dict(kind="target", ok=True)])
    result = analyze(a, b, [], None)
    assert result["analysis"]["quality"]["delta"] == 0.5
    assert result["analysis"]["cohorts"]["unclassified"]["pairs"] == 1
    assert result["status"] == "regression"


def test_detection_requires_a_later_turn_for_recovery():
    study = load(str(FIXTURE))
    row = study["rows"][0]
    row.update(passed=True, calls=[dict(kind="target", turn=2, ok=ok, chars=4096) for ok in (False, True)])
    assert [f["rule"] for f in diagnose(study)["findings"]] == ["recovery"]
    row["calls"][-1]["turn"] = 3
    assert diagnose(study)["findings"] == []


def test_collect_refuses_harness_drift_and_keeps_nonfatal_notes(tmp_path):
    for name, harness in [("a", "codex"), ("b", "claude-code")]:
        _native(tmp_path, harness, [dict(kind="turn")], arm=name, trace_errors=["run_context.json not written"])
    a, b = (collect(tmp_path, name, "lookup", [0]) for name in ("a", "b"))
    assert a["rows"][0]["passed"] is False
    with pytest.raises(InputError, match="protocol"):
        compare(a, b)


def test_collector_handles_review_profiles_and_one_turn_limit(tmp_path):
    _native(tmp_path, "codex-review", [dict(kind="tool", name="books.find")],
            num_turns=1, is_error=True, result_subtype="error_max_turns")
    row = collect(tmp_path, "raw", "mcp__books__find", [0])["rows"][0]
    assert row["passed"] is False and row["calls"] == [dict(kind="target", name="mcp__books__find", ok=None, chars=None)]


def test_result_only_completion_must_agree_with_recorded_call_counts(tmp_path):
    _native(tmp_path, "copilot", [], num_turns=None)
    result = tmp_path / "raw" / "result.json"
    record = json.loads(result.read_text())
    result.write_text(json.dumps(dict(record, process={"tool_calls": 0})))
    assert collect(tmp_path, "raw", "lookup", [0])["rows"][0]["calls"] == []
    record["agent"]["num_turns"] = 2
    result.write_text(json.dumps(dict(record, process={"tool_calls": 1})))
    with pytest.raises(InputError, match="no events"):
        collect(tmp_path, "raw", "lookup", [0])


def test_custom_profile_needs_its_converter(tmp_path, capsys):
    _native(tmp_path, "renamed", [dict(kind="tool", name="books.find")])
    with pytest.raises(InputError, match="--trace-converter"):
        collect(tmp_path, "raw", "mcp__books__find", [0])
    output = tmp_path / "study.json"
    invoke(capsys, "collect", tmp_path, "--arm", "raw", "--operation", "mcp__books__find",
           "--trace-converter", "codex-json", "--out", output)
    assert load(str(output))["rows"][0]["calls"] == [dict(kind="target", name="mcp__books__find", ok=None, chars=None)]


@pytest.mark.parametrize(("surface", "location"), [
    ("library", "API reference"), ("skill", "skill description"),
    ("cli", "operation help"), ("mcp", "tool description"),
])
def test_first_competitor_after_help_and_training_scope(surface, location):
    study = load(str(FIXTURE))
    study["interface"] = surface
    train, holdout = study["rows"]
    train.update(turns=3, calls=[{"kind": "help", "ok": True},
                                 {"kind": "other", "ok": True, "name": "compact"},
                                 {"kind": "target", "ok": True, "name": "collapse_runs", "chars": 4097}])
    holdout.update(turns=2, calls=[{"kind": "other", "ok": True, "name": "private"}])
    metrics = benchmark(checked(study))["all"]
    assert (metrics["first_other"], metrics["first_target"], metrics["turns_per_success"]) == (2, 0, 5)
    assert metrics["successful_target_runs"] == 1 and metrics["successes"] == 1
    suggestion = diagnose(study, True, "Keep transitions", "collapse_runs(rows)")
    assert suggestion["first_competitors"] == [{"name": "compact", "count": 1}]
    assert suggestion["drafts"][0]["location"] == location
    assert [r["rule"] for r in suggestion["findings"]][:2] == ["selection", "efficiency"]
    holdout["control"] = True
    train["calls"].reverse()
    assert diagnose(study)["first_competitors"] == []
    metrics = benchmark(study)["all"]
    assert (metrics["first_target"], metrics["first_other"]) == (1, 0)
    train["calls"][0]["name"] = " "
    with pytest.raises(InputError):
        checked(study)


@pytest.mark.parametrize("resource", ["turns", "seconds", "output", "cost_usd"])
def test_choose_resource_without_reselecting_on_holdout(resource):
    base = load(str(FIXTURE))
    for row in base["rows"]:
        row.update(passed=True, **{resource: 3})
    compact = {**deepcopy(base), "variant": "compact"}
    quick = {**deepcopy(base), "variant": "quick"}
    for row in compact["rows"]:
        row.update(tokens=50, **{resource: 2})
    quick["rows"][0][resource] = 1
    quick["rows"][1]["passed"] = False
    assert optimize(base, [quick, compact])["selected"] == "compact"
    result = optimize(base, [quick, compact], resource)
    assert result["selected"] == "quick"
    assert result["status"] == "regression"
    quick["rows"][0][resource] = None
    assert optimize(base, [quick], resource)["status"] == "inconclusive"
    assert optimize(base, [quick, compact], resource)["selected"] == "compact"
    with pytest.raises(InputError, match="tie breaker"):
        optimize(base, [quick], "unknown")


def test_checked_optimization_requires_holdout_improvement(tmp_path, capsys):
    base = load(str(FIXTURE))
    base["interface"] = "skill"
    for row in base["rows"]:
        row.update(passed=True, turns=4)
    candidate = {**deepcopy(base), "variant": "name + note"}
    a, b = tmp_path / "base", tmp_path / "candidate"
    a.write_text(json.dumps(base))
    args = ("optimize", "--baseline", a, "--candidate", b, "--tie-breaker", "turns", "--check")

    def check(code):
        b.write_text(json.dumps(candidate))
        return invoke(capsys, *args, code=code)

    assert check(3)["data"]["selected"] is None
    candidate["rows"][0]["turns"] = 2
    assert check(3)["verdict"] == "inconclusive"
    candidate["rows"][1]["turns"] = 2
    assert check(0)["verdict"] == "pass"
    candidate["rows"][1]["passed"] = False
    assert check(1)["verdict"] == "fail"
    candidate["rows"].pop()
    assert check(3)["data"]["holdout"]["unpaired"]


@pytest.mark.parametrize("incomplete", ["unpaired", "ungraded"])
@pytest.mark.parametrize(("before", "after", "reason"), [
    ({"passed": True}, {"passed": False}, "losses"),
    ({"control": True, "calls": []}, {"calls": [dict(kind="other", ok=True)]}, "new_overcalls"),
    ({"passed": False, "policy": "forbidden", "calls": [dict(kind="target", role="requested", ok=True)]},
     {"calls": []}, "violations"),
])
def test_checked_optimization_reports_regression_with_incomplete_holdout(tmp_path, capsys,
                                                                        before, after, reason, incomplete):
    base = load(str(FIXTURE))
    base["rows"].append(dict(base["rows"][1], task="incomplete-pair"))
    base["rows"][1].update(before)
    candidate = {**deepcopy(base), "variant": "candidate"}
    candidate["rows"][0]["passed"] = True
    candidate["rows"][1].update(after)
    if incomplete == "unpaired":
        candidate["rows"].pop()
    else:
        candidate["rows"][-1]["passed"] = None
    a, b = tmp_path / "base", tmp_path / "candidate"
    a.write_text(json.dumps(base))
    b.write_text(json.dumps(candidate))
    report = invoke(capsys, "optimize", "--baseline", a, "--candidate", b, "--check", code=1)
    assert report["verdict"] == "fail"
    holdout = report["data"]["holdout"]
    assert holdout[reason] and holdout[incomplete]
    assert holdout["status"] == "inconclusive"


@pytest.mark.parametrize(("surface", "target", "other", "events"), [
    ("skill", "compact", "unique", [
        dict(kind="read", path=r".agents\skills\unique\SKILL.md", rc=0),
        dict(kind="tool", name="Skill", skill="plugin:compact", rc=0),
    ]),
    ("library", "feed.compact", "feed.unique", [
        dict(kind="choice", candidate="ignored", act="install"),
        dict(kind="choice", candidate="feed.unique", act="use"),
        dict(kind="probe", pattern="py:feed.compact", rc=0),
    ]),
    ("cli", "catalog compact", "catalog unique", [
        dict(kind="command", text="catalog unique secret-argument", rc=0),
        dict(kind="command", text="catalog compact secret-argument", rc=0),
    ]),
    ("mcp", "mcp__feed__compact", "mcp__feed__unique", [
        dict(kind="tool", name="feed.unique", denied=True),
        dict(kind="tool", name="mcp__feed__compact", rc=0),
    ]),
])
def test_native_collection_names_competitors_and_measures_output(tmp_path, capsys, surface, target, other, events):
    # docs/tool-study.md, "Collect and label native traces"
    counters = [dict(kind="turn", prompt_tokens=20, output=0), dict(kind="turn", prompt_tokens=30, output=2),
                dict(kind="turn", prompt_tokens=5, output=3, agent="worker")]
    _native(tmp_path, "codex", events + counters, passed=True)
    dest = tmp_path / "study.json"
    invoke(capsys, "collect", tmp_path, "--arm", "raw", "--interface", surface, "--operation", target,
           "--competitor", other, "--out", dest)
    study = load(str(dest))
    row = study["rows"][0]
    assert (row["tokens"], row["output"], row["turns"]) == (50, 2, 2)
    assert [(c["kind"], c["name"], c["ok"]) for c in row["calls"]] == [
        ("other", other, None if surface == "library" else surface != "mcp"),
        ("target", target, True),
    ]
    assert diagnose(study)["first_competitors"] == [{"name": other, "count": 1}]
    assert "secret-argument" not in dest.read_text()


def test_collect_skill_shell_patterns_preserve_order_and_match_declared_names(tmp_path, capsys):
    _native(tmp_path, "codex", [
        dict(kind="command", text="cat skill files", globbed=[".agents/skills/{unique,compact,unlisted}/SKILL.md"], rc=1),
        dict(kind="command", text="cat refused", globbed=[".claude/skills/*/SKILL.md"], denied=True),
    ], passed=True)
    output = tmp_path / "study.json"
    invoke(capsys, "collect", tmp_path, "--arm", "raw", "--interface", "skill", "--operation", "compact",
           "--competitor", "unique", "--out", output)
    calls = load(str(output))["rows"][0]["calls"]
    assert calls == [dict(kind="other", name="unique", ok=None, chars=None),
                     dict(kind="target", name="compact", ok=None, chars=None)]


@pytest.mark.parametrize(("surface", "old", "new"), [
    ("mcp", "mcp__feed__compact", "mcp__feed__collapse_consecutive_changes"),
    ("library", "feed.compact", "feed.collapse_consecutive_changes"),
    ("skill", "compact", "collapse-consecutive-changes"),
])
def test_generated_names_use_the_interface_namespace(tmp_path, capsys, surface, old, new):
    graph = dict(schema_version="tool_interface.v1", interface=surface, operations=[
        dict(id="compact", name=old, purpose="Collapse consecutive changes"),
    ])
    manifest = tmp_path / "interface.json"
    manifest.write_text(json.dumps(graph))
    baseline = load(str(FIXTURE))
    baseline.update(interface=surface)
    study = tmp_path / "study.json"
    study.write_text(json.dumps(baseline))
    result = invoke(capsys, "variants", "--graph", manifest, "--suite", study,
                    "--operation", "compact", "--out-dir", tmp_path / "variants")["data"]["variants"]
    renamed = json.loads(Path(result["rename"]["graph"]).read_text())["operations"][0]
    assert (renamed["name"], renamed["aliases"]) == (new, [old])
    assert "patch" not in result["rename"]
    assert "graph" not in result


def test_interface_variants_apply_and_optimize_a_batch(tmp_path, capsys):
    # docs/tool-study.md, "Generate and measure interface variants"
    batch = tmp_path / "batch"
    batch.mkdir()
    interface = tmp_path / "interface graph.json"
    original = GRAPH.read_bytes().rstrip(b"\n")
    interface.write_bytes(original)
    baseline = tmp_path / "baseline.json"
    tasks = [("train", "feed-train", "catalog unique"), ("control", "feed-train", None),
             ("holdout", "feed-holdout", "catalog feeds")]
    for task, family, call in tasks:
        events = [dict(kind="turn", output=5)]
        if call:
            events.append(dict(kind="command", text=call, rc=0))
        _native(batch, "codex", events, arm="baseline", cell_name=f"base-{task}",
                task=task, family=family, passed=task != "train")
    flags = ("--operation", "compact", "--graph", interface)
    labels = ("--holdout-family", "feed-holdout", "--control-task", "control")
    invoke(capsys, "collect", batch, "--arm", "baseline", *flags, *labels, "--out", baseline)
    args = ("variants", *flags, "--suite", baseline, "--out-dir", tmp_path / "variants",
            "--patch-path", interface.name)
    generated = invoke(capsys, *args)["data"]["variants"]
    assert invoke(capsys, *args)["data"]["variants"] == generated
    assert set(generated) == {"rename", "describe", "graph", "combined"}
    candidate = generated["combined"]
    assert process.git("init", cwd=tmp_path).ok
    applied = process.git("apply", "--whitespace=error", candidate["patch"], cwd=tmp_path)
    assert applied.ok, applied.stderr
    changed = json.loads(interface.read_text())
    assert interface.read_bytes() == Path(candidate["graph"]).read_bytes()
    assert process.git("apply", "-R", candidate["patch"], cwd=tmp_path).ok
    assert interface.read_bytes() == original
    _, compact, unique = changed["operations"]
    assert compact["name"] == "catalog collapse-consecutive-changes"
    assert compact["aliases"] == ["catalog compact"]
    assert "parent" not in compact and unique["alternatives"] == ["compact"]
    assert "catalog unique" in compact["description"] and "catalog feeds" not in compact["description"]
    for task, family, call in tasks:
        events = [dict(kind="turn", output=2)]
        if call:
            events.append(dict(kind="command", text=compact["name"] if task == "train" else compact["aliases"][0], rc=0))
        _native(batch, "codex", events, arm=candidate["recorded_arm"], cell_name=f"variant-{task}",
                task=task, family=family, passed=True)
    check = ("optimize-batch", batch, "--arm", "baseline", *flags, *labels, "--candidate-arm",
             candidate["recorded_arm"], candidate["graph"], "--tie-breaker", "output", "--check")
    result = invoke(capsys, *check)["data"]
    assert result["selected"] == candidate["recorded_arm"]
    assert result["holdout"]["pairs"] == 1 and result["holdout"]["candidate"]["output_per_success"] == 2
    assert result["holdout"]["candidate"]["first_target"] == 1
    record = batch / "variant-holdout" / "result.json"
    saved = json.loads(record.read_text())
    saved["grade"]["success"] = False
    record.write_text(json.dumps(saved))
    assert invoke(capsys, *check, code=1)["data"]["status"] == "regression"
    events_file = batch / "variant-holdout" / "events.jsonl"
    events_file.write_text(json.dumps(dict(kind="turn")) + "\n")
    saved["grade"]["success"] = True
    record.write_text(json.dumps(saved))
    assert invoke(capsys, *check, code=3)["data"]["status"] == "inconclusive"
    with pytest.raises(InputError, match="repository-relative"):
        invoke(capsys, *args[:-1], "../interface.json")


@pytest.mark.parametrize(("operations", "message"), [
    (None, "JSON object"),
    ([], "artifact validation failed"),
    ([{"id": "compact"}, {"id": "compact", "name": "catalog alias"}], "duplicate operation IDs"),
    ([{"id": "compact"}, {"id": "unique"}], "duplicate public names"),
    ([{"id": "compact", "name": "catalog ;"}], "invalid cli name"),
    ([{"id": "compact", "parent": "unknown"}], "invalid link"),
    ([{"id": "compact", "alternatives": ["compact"]}], "invalid link"),
    ([{"id": "compact", "parent": "unique"}, {"id": "unique", "parent": "compact",
      "name": "catalog unique"}], "parent cycle"),
])
def test_variants_reject_malformed_public_graphs(tmp_path, capsys, operations, message):
    manifest = tmp_path / "interface.json"
    graph = dict(schema_version="tool_interface.v1", interface="cli", operations=[
        {"name": "catalog compact", "purpose": "Collapse consecutive changes", **op} for op in operations or []
    ])
    manifest.write_text(json.dumps(graph if operations is not None else []))
    with pytest.raises(InputError, match=message):
        invoke(capsys, "variants", "--graph", manifest, "--suite", FIXTURE,
               "--operation", "compact", "--out-dir", tmp_path / "variants")
    assert not (tmp_path / "variants").exists()


def test_native_collection_rejects_unfrozen_labels_and_duplicate_names(tmp_path, capsys):
    _native(tmp_path, "codex", [dict(kind="turn")])
    args = ("collect", tmp_path, "--arm", "raw", "--operation", "catalog compact", "--out", tmp_path / "base.json")
    with pytest.raises(InputError, match="families.*missing"):
        invoke(capsys, *args, "--holdout-family", "missing")
    with pytest.raises(InputError, match="control tasks.*missing"):
        invoke(capsys, *args, "--control-task", "missing")
    with pytest.raises(InputError, match="must be distinct"):
        invoke(capsys, *args, "--operation-alias", "catalog compact")
    with pytest.raises(InputError, match="full mcp__server__tool"):
        invoke(capsys, *args, "--interface", "mcp")
    with pytest.raises(InputError, match="graph already declares"):
        invoke(capsys, *args, "--graph", GRAPH, "--competitor", "catalog unique")
    with pytest.raises(InputError, match="no operation ID"):
        invoke(capsys, *args, "--graph", GRAPH)
