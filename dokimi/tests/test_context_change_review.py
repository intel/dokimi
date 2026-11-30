# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Trace consistency's write labels when Bash can choose more than one directory."""

import json
import sys

import pytest
from test_context_consistency import _trace

from dokimi.cli import main
from dokimi.context.consistency import parse_contract, parse_run, profile, run_from_events


def _trace_in_workspace(*steps):
    init, calls = _trace(*steps).split("\n", 1)
    return json.dumps({**json.loads(init), "cwd": "/w"}) + "\n" + calls


@pytest.mark.parametrize("command", [
    "cd a || cd /b && echo x > f.py",
    "test -d build || cd sub && echo x > f.py",
    "cd a && true || echo x > f.py",
])
def test_cd_in_an_or_list_does_not_assume_which_path_ran(command):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/a/f.py"}),
                                        ("Bash", {"command": command})))
    assert [(ev.change, ev.input["file_path"]) for ev in run.events if ev.write] == [("", "f.py")]


@pytest.mark.parametrize("rule, labelled, inconclusive, violations", [
    ({"forbids": "new_test"}, False, 1, []),
    ({"requires": "new_test"}, False, 1, []),
    ({"forbids": "new_test"}, True, 0, ["forbids: new_test"]),
    ({"requires": "new_test"}, True, 0, []),
    ({"requires": "test"}, False, 0, ["requires: test"]),
])
def test_contract_distinguishes_unlabelled_writes_from_verdicts(rule, labelled, inconclusive, violations):
    contract = parse_contract({"actions": {
        "new_test": {"change": "add", "file_path": "tests/"},
        "test": {"tool": "Bash:pytest"},
        "doc": {"change": "add", "file_path": "docs/"},
    }, "rules": [rule]})
    steps = [("Bash", {"command": 'cd "$DIR" && echo > tests/a.py; echo > docs/a.md'}),
             ("Write", {"file_path": "/w/tests/refused.py"}, True),
             ("Read", {"file_path": "/w/tests/seen.py"})]
    if labelled:
        steps.append(("Bash", {"command": "echo > /w/tests/b.py"}))
    run = parse_run(_trace_in_workspace(*steps), "r")
    result = profile([run], contract)["contract"]
    assert result["unlabelled_writes"] == ({"r": {"new_test": 1}} if "test" not in rule.values() else {})
    assert result["inconclusive_runs"] == inconclusive
    assert result["per_run"] == {"r": violations}
    assert result["conformance_rate"] == (None if inconclusive else float(not violations))


@pytest.mark.parametrize("as_json", [False, True])
def test_cli_reports_a_contract_it_could_not_check(tmp_path, capsys, monkeypatch, as_json):
    trace = tmp_path / "run.jsonl"
    trace.write_text(_trace_in_workspace(("Bash", {"command": "cd elsewhere"}),
                                         ("Bash", {"command": "echo > tests/new.py"})))
    contract = tmp_path / "contract.yaml"
    contract.write_text("actions:\n  new_test: {change: add, file_path: 'tests/'}\nrules:\n  - forbids: new_test\n")
    monkeypatch.setattr(sys, "argv", ["dokimi", "trace", "consistency", str(trace), "--contract", str(contract),
                                     *(["--json"] if as_json else [])])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 3
    out = capsys.readouterr().out
    if as_json:
        doc = json.loads(out)
        assert doc["status"] == "partial"
        assert doc["data"]["runs"]["contract"]["inconclusive_rules"] == {str(trace): ["forbids: new_test"]}
    else:
        assert "contract inconclusive" in out and "new_test: 1 unlabelled write" in out


@pytest.mark.parametrize("rule, command, failed, expected", [
    ({"before": ["write", "test"]}, 'cd "$DIR" && echo > tests/a.py && pytest', False,
     {"r": ["before: write -> test"]}),
    ({"after_last": ["write", "test"]}, 'pytest && cd "$DIR" && echo > tests/a.py', False,
     {"r": ["after_last: write -> test"]}),
    ({"last_ok": "write"}, 'cd "$DIR" && echo > tests/a.py', True, {"r": ["last_ok: write"]}),
    ({"last_ok": "write"}, 'cd "$DIR" && echo > tests/a.py', False, {}),
    ({"before": ["write", "write"]}, 'cd "$DIR" && echo > tests/a.py', False, {}),
    ({"after_last": ["write", "write"]}, 'cd "$DIR" && echo > tests/a.py', False, {}),
])
def test_contract_order_and_status_with_an_unlabelled_write(rule, command, failed, expected):
    contract = parse_contract({"actions": {"write": {"change": "add"}, "test": {"tool": "Bash:pytest"}},
                               "rules": [rule]})
    steps = [("Bash", {"command": command}, failed)]
    if rule in ({"before": ["write", "write"]}, {"after_last": ["write", "write"]}):
        steps.append(("Bash", {"command": "echo > /w/tests/b.py"}))
    result = profile([parse_run(_trace_in_workspace(*steps), "r")], contract)["contract"]
    assert result["inconclusive_rules"] == expected
    if isinstance(args := next(iter(rule.values())), list) and args[0] == args[1]:
        assert result["per_run"]["r"] == [f"{next(iter(rule))}: write -> write"]


@pytest.mark.parametrize("source, label", [
    ("source .venv/bin/activate", "modify"),
    (". '/opt/my env/bin/activate' >/dev/null", "modify"),
    ("source ./environment.sh", ""),
    ('source "$ENV/bin/activate"', ""),
])
def test_literal_virtualenv_activation_does_not_lose_the_directory(source, label):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/tests/a.py"}),
                                        ("Bash", {"command": source}),
                                        ("Bash", {"command": "echo > tests/a.py"})))
    assert run.events[-1].change == label


@pytest.mark.parametrize("command, label", [("cd tests", ""), ("pytest", "modify"), ("(cd tests)", "modify")])
def test_a_subagent_that_may_move_the_shell_changes_parent_cwd_confidence(command, label):
    lines = [json.loads(line) for line in _trace_in_workspace(("Read", {"file_path": "/w/a.py"}),
                                                             ("Bash", {"command": "echo > a.py"})).splitlines()]
    subagent = {"type": "assistant", "parent_tool_use_id": "task", "message": {"content": [
        {"type": "tool_use", "id": "sub", "name": "Bash", "input": {"command": command}},
    ]}}
    lines.insert(3, subagent)
    run = parse_run("\n".join(json.dumps(line) for line in lines))
    assert run.kinds() == ["Read", "Bash:echo"]
    assert run.events[-1].change == label


def test_normalized_edit_cannot_distinguish_a_write_from_an_edit():
    run = run_from_events([{"kind": "edit", "path": "tests/new.py"}])
    assert run.actions() == ["Edit(new.py)"] and run.events[0].change == ""


@pytest.mark.parametrize("setting, target, label", [
    ("CDPATH=/elsewhere;", "tests", ""),
    ("export CDPATH=/elsewhere &&", "tests", ""),
    ("export 'CDPATH=/elsewhere' &&", "tests", ""),
    ("CDPATH=/elsewhere >/dev/null;", "tests", ""),
    ("CDPATH=/elsewhere; CDPATH= >/dev/null;", "tests", "modify"),
    ("CDPATH=/elsewhere; if true; then CDPATH=; fi;", "tests", ""),
    ("CDPATH=/elsewhere; CDPATH=;", "tests", "modify"),
    ("CDPATH=/elsewhere; unset CDPATH;", "tests", "modify"),
    ("CDPATH=/elsewhere;", "./tests", "modify"),
    ("CDPATH=/elsewhere;", "/w/tests", "modify"),
    ("CDPATH=:;", "tests", "modify"),
    ("CDPATH=/elsewhere env true;", "tests", "modify"),
    ("(CDPATH=/elsewhere);", "tests", "modify"),
    ("CDPATH=/elsewhere; false && CDPATH=;", "tests", ""),
    ("CDPATH=/elsewhere; false && unset CDPATH;", "tests", ""),
])
def test_an_explicit_shell_cdpath_can_affect_later_cd_in_that_call(setting, target, label):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/tests/a.py"}),
                                        ("Bash", {"command": f"{setting} cd {target} && echo > a.py"})))
    assert run.events[-1].change == label


@pytest.mark.parametrize("command, label", [
    ("f() { cd sub; }; f; echo > a.py", ""),
    ("f() { cd sub; }; echo > a.py", "modify"),
    ("f()\n{ cd sub; }\nf && echo > a.py", ""),
    ("f() ( cd sub ); f; echo > a.py", "modify"),
    ("f() ( :; cd sub; ); f; echo > a.py", "modify"),
    ("for i in 1 2; do cd sub && echo > a.py; done", ""),
    ("if true; then cd sub && echo > a.py; fi", ""),
    ("while cd sub && echo > a.py; do :; done", ""),
    ("cd sub && echo > a.py & echo > a.py", "modify"),
])
def test_shell_control_flow_does_not_prove_a_move_from_literal_cd(command, label):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/a.py"}),
                                        ("Bash", {"command": command})))
    assert run.events[-1].change == label
