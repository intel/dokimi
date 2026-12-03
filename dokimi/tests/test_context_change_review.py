# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Trace consistency write labels and contracts when a trace cannot identify a write."""

import json
import sys

import pytest
from test_context_consistency import _run, _trace

from dokimi.cli import build_parser, main
from dokimi.context.consistency import check_contract, parse_contract, parse_run, profile, run_from_events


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
    assert result["unlabelled_writes"] == ({"r": {"new_test": 2}} if "test" not in rule.values() else {})
    assert result["inconclusive_runs"] == inconclusive
    assert result["per_run"] == {"r": violations}
    assert result["conformance_rate"] == (None if inconclusive else float(not violations))


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("steps", [
    [("Bash", {"command": "cd elsewhere"}), ("Bash", {"command": "echo > tests/new.py"})],
    [("Bash", {"command": 'name=test_new; echo > "tests/$name.py"'})],
])
def test_cli_reports_a_contract_it_could_not_check(tmp_path, capsys, monkeypatch, as_json, steps):
    trace = tmp_path / "run.jsonl"
    trace.write_text(_trace_in_workspace(*steps))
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


NEW_TEST = ("Write", {"file_path": "/w/tests/test_new.py", "content": "x"})
OLD_TEST = ("Edit", {"file_path": "/w/tests/test_old.py", "old_string": "a", "new_string": "b"})


def _changes(*steps):
    """The ``change`` label of each write, in order (reads and other steps have none)."""
    return [e.change for e in parse_run(_trace_in_workspace(*steps)).events if e.change]


def test_a_write_to_an_unseen_file_is_an_add_and_to_a_seen_one_a_modify():
    assert _changes(NEW_TEST) == ["add"]
    assert _changes(NEW_TEST, NEW_TEST) == ["add", "modify"]
    assert _changes(("Read", {"file_path": "/w/a.py"}), ("Write", {"file_path": "/w/a.py", "content": "x"})) == ["modify"]
    assert _changes(OLD_TEST) == ["modify"]
    assert _changes(("NotebookEdit", {"notebook_path": "/w/n.ipynb"})) == ["modify"]


def test_a_read_that_failed_leaves_the_file_unseen():
    gone = ("Read", {"file_path": "/w/tests/test_new.py"}, True)
    assert _changes(gone, NEW_TEST) == ["add"]


def test_the_same_file_under_two_spellings_is_one_file():
    assert _changes(("Read", {"file_path": "./tests/a.py"}), ("Write", {"file_path": "tests/a.py", "content": "x"})) == ["modify"]


@pytest.mark.parametrize("cmd, want", [
    ("echo x > tests/test_new.py", ["add"]),
    ("cat > tests/test_new.py <<'EOF'\nx\nEOF", ["add"]),
    ("printf x | tee tests/test_new.py", ["add"]),
    ("echo x >> tests/test_old.py", ["modify"]),
    ("printf x | tee -a tests/test_old.py", ["modify"]),
    ("sed -i s/a/b/ tests/test_old.py", ["modify"]),
])
def test_a_shell_write_is_an_add_or_a_modify(cmd, want):
    assert _changes(("Bash", {"command": cmd})) == want


@pytest.mark.parametrize("separate_calls", [False, True])
def test_shell_write_identity_uses_the_directory_without_changing_matcher_input(separate_calls):
    commands = ["cd /w/one && echo x > tests/a.py", "cd /w/two && echo y > tests/a.py"]
    if not separate_calls:
        commands = ["; ".join(commands)]
    run = _run("r", *(("Bash", {"command": command}) for command in commands))
    assert [(event.change, event.input["file_path"]) for event in run.events] == [
        ("add", "tests/a.py"), ("add", "tests/a.py"),
    ]
    contract = parse_contract({"actions": {"edit_test": {"change": "modify", "file_path": r"^tests/"}},
                               "rules": [{"forbids": "edit_test"}]})
    assert check_contract(run, contract) == []


def test_relative_shell_write_can_match_an_earlier_absolute_path_in_a_known_directory():
    read = ("Read", {"file_path": "/w/one/tests/a.py"})
    write = ("Bash", {"command": "cd /w && cd one && echo x > tests/./a.py"})
    assert _changes(read, write) == ["modify"]


def test_unknown_shell_directory_leaves_relative_replacement_unlabelled():
    write = ("Bash", {"command": 'cd "$D" && echo x > tests/a.py'})
    assert _changes(write) == []


def test_the_trace_start_directory_resolves_relative_shell_changes():
    trace = _trace(
        ("Read", {"file_path": "/w/sub/tests/a.py"}),
        ("Bash", {"command": "cd sub && echo x > tests/a.py"}),
    )
    init, calls = trace.split("\n", 1)
    raw = json.dumps({**json.loads(init), "cwd": "/w"}) + "\n" + calls
    assert [event.change for event in parse_run(raw).events] == ["", "modify"]


@pytest.mark.parametrize("cd", [
    "cd /w 2>&1", "cd /w &>/dev/null", 'X="$VALUE" cd /w',
])
def test_cd_variants_do_not_leave_the_original_write_directory_known(cd):
    run = _run("r", ("Read", {"file_path": "a.py"}),
               ("Bash", {"command": f"{cd} && echo x > a.py"}),
               ("Bash", {"command": "echo y > a.py"}))
    assert [(event.change, event.input.get("file_path")) for event in run.events if event.write] == [
        ("", "a.py"), ("", "a.py"),
    ]


@pytest.mark.parametrize("cd", ["builtin cd", "command cd", "X=1 cd", "X+=1 cd", "time cd",
                                 "time -p X=1 command cd", "X='two words' cd",
                                 'X="two words" Y=a" b" cd', "time -- X='' cd",
                                 'X="a' + "\\\n" + 'b" cd', "X=a" + "\\\n" + "b cd"])
def test_simple_cd_prefixes_resolve_relative_writes_in_their_target_directory(cd):
    read = ("Read", {"file_path": "/w/one/tests/a.py"})
    write = ("Bash", {"command": f"{cd} /w/one && echo x > tests/a.py"})
    assert _changes(read, write) == ["modify"]


@pytest.mark.parametrize("command", ["env X=1 cd /w", "command -v cd", "/usr/bin/time cd /w"])
def test_an_external_command_or_lookup_does_not_move_the_shell(command):
    write = ("Bash", {"command": f"{command}; echo x > a.py"})
    read = ("Read", {"file_path": "a.py"})
    assert _changes(read, write) == ["modify"]


@pytest.mark.parametrize("prefix", [
    "'X=1'", "'X'=1", r"X\=1", r"\X=1", "Y=2 'X=1'", "time 'X=1'", "$'X'=1", "$'X=1'",
])
def test_quoted_or_escaped_assignment_spelling_does_not_hide_a_modification(prefix):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "tests/a.py"}),
                                       ("Bash", {"command": f"{prefix} cd /w/two; echo x > tests/a.py"})))
    contract = parse_contract({"actions": {"edit": {"change": "modify", "file_path": r"^tests/"}},
                               "rules": [{"forbids": "edit"}]})
    assert check_contract(run, contract) == ["forbids: edit"]


@pytest.mark.parametrize("assignment", [
    r"X=$'it\'s'", r"X=pre$'it\'s'post", r"X=1 Y=$'it\'s'", r"time -p X=$'it\'s'",
    'X=$(printf "a b")', 'X=$(printf "a b"; printf "c")',
    'X=${UNSET:-a b}', 'X="$(printf "a b")"',
])
def test_shell_assignment_expansions_do_not_keep_the_old_directory(assignment):
    read = ("Read", {"file_path": "/w/one/tests/a.py"})
    write = ("Bash", {"command": f"cd /w/one && {assignment} cd /w/two && echo x > tests/a.py"})
    assert _changes(read, write) == []


@pytest.mark.parametrize("assignment, target, label", [
    ("CDPATH=/w/two", "sub", ""),
    ('CDPATH="/w/two"', "sub", ""),
    ("X=1 CDPATH=/w/two:", "sub", ""),
    ("time -p CDPATH+=/w/two", "sub", ""),
    ("CDPATH+=", "sub", ""),
    ("CDPATH=", "sub", "modify"),
    ('CDPATH=":"', "sub", "modify"),
    ("CDPATH=/w/two", "./sub", "modify"),
    ("CDPATH=/w/two", "../one/sub", "modify"),
    ("CDPATH=/w/two", "/w/one/sub", "modify"),
    ("CDPATH=/w/two CDPATH=", "sub", "modify"),
    ("CDPATH= CDPATH=/w/two", "sub", ""),
])
def test_explicit_cdpath_only_affects_eligible_relative_targets(assignment, target, label):
    read = ("Read", {"file_path": "/w/one/sub/tests/a.py"})
    command = f"cd /w/one && {assignment} cd {target} && echo x > tests/a.py"
    write = _run("r", read, ("Bash", {"command": command})).events[-1]
    assert (write.change, write.input["file_path"]) == (label, "tests/a.py")


def test_negated_cd_does_not_set_the_directory_of_a_following_write():
    read = ("Read", {"file_path": "/w/tests/a.py"})
    write = ("Bash", {"command": "! cd /w && echo x > tests/a.py"})
    assert _changes(read, write) == []


def test_a_later_bash_call_does_not_assume_the_original_directory_after_cd():
    run = _run("r", ("Read", {"file_path": "tests/a.py"}),
               ("Bash", {"command": "cd /w/one && true"}),
               ("Bash", {"command": "echo x > tests/a.py"}),
               ("Bash", {"command": "cd /w/two && echo y > tests/a.py"}))
    assert [event.change for event in run.events] == ["", "", "", "add"]


def test_shell_write_identity_restores_the_parent_after_a_subshell():
    command = "cd /w && (cd /w/one && echo x > tests/a.py) && echo y > tests/a.py"
    assert _changes(("Bash", {"command": command})) == ["add", "add"]


def test_a_shell_redirect_to_a_file_the_trace_saw_is_a_modify():
    seen = ("Read", {"file_path": "tests/test_new.py"})
    assert _changes(seen, ("Bash", {"command": "echo x > tests/test_new.py"})) == ["modify"]


def test_a_contract_can_forbid_new_tests_and_allow_editing_old_ones():
    add = parse_contract({"actions": {"new_test": {"change": "add", "file_path": r"tests/"}},
                          "rules": [{"forbids": "new_test"}]})
    assert check_contract(_run("n", NEW_TEST, ("Bash", {"command": "pytest -q"})), add) == ["forbids: new_test"]
    assert check_contract(_run("o", ("Read", {"file_path": "/w/tests/test_old.py"}), OLD_TEST), add) == []
    modify = parse_contract({"actions": {"edit_test": {"change": "modify", "file_path": r"tests/"}},
                             "rules": [{"forbids": "edit_test"}]})
    assert check_contract(_run("o", ("Read", {"file_path": "/w/tests/test_old.py"}), OLD_TEST), modify) == ["forbids: edit_test"]
    assert check_contract(_run("n", NEW_TEST), modify) == []


def test_cli_refuses_change_contract_at_call_grain(tmp_path, capsys, monkeypatch):
    trace = tmp_path / "run.jsonl"
    trace.write_text(_trace_in_workspace(("Bash", {"command": "echo x > tests/a.py"})), encoding="utf-8")
    contract = tmp_path / "contract.yaml"
    argv = ["trace", "consistency", str(trace), "--contract", str(contract), "--json"]
    contract.write_text("actions: {test: {change: add, file_path: 'tests/'}}\nrules: [{forbids: test}]\n",
                        encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["dokimi", *argv, "--shell", "call"])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 2
    refused = capsys.readouterr()
    assert "requires --shell split" in refused.out or "requires --shell split" in refused.err

    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    assert json.loads(capsys.readouterr().out)["data"]["runs"]["contract"]["violations"] == {"forbids: test": 1}

    contract.write_text("actions: {test: {tool: 'Bash:echo'}}\nrules: [{requires: test}]\n", encoding="utf-8")
    args = parser.parse_args([*argv, "--shell", "call"])
    args.func(args)
    assert json.loads(capsys.readouterr().out)["data"]["runs"]["contract"]["conformance_rate"] == 1.0


def test_a_change_action_with_a_tool_matches_a_shell_edit_of_an_existing_file():
    c = parse_contract({"actions": {"edit": {"tool": "Edit", "change": "modify"}},
                        "rules": [{"requires": "edit"}]})
    assert check_contract(_run("r", ("Bash", {"command": "sed -i s/a/b/ tests/test_old.py"})), c) == []
    assert check_contract(_run("r", NEW_TEST), c) == ["requires: edit"]


@pytest.mark.parametrize("value", ["", "create", "Add", ["add"], 1, None])
def test_contract_change_is_add_or_modify(value):
    with pytest.raises(ValueError):
        parse_contract({"actions": {"a": {"change": value}}, "rules": []})


@pytest.mark.parametrize("kind", ["read", "edit"])
@pytest.mark.parametrize("failure", [{"denied": True}, {"rc": 1}])
# Test-narrowed: normalized events no longer infer changes because edit combines Write and Edit.
def test_a_failed_normalized_access_is_marked_failed(kind, failure):
    run = run_from_events([
        {"kind": kind, "path": "tests/a.py", **failure},
        {"kind": "command", "text": "echo x > tests/a.py", "rc": 0},
    ])
    failed, write = run.events
    assert failed.failed and not failed.change
    assert not write.failed and not write.change


def test_a_refused_write_creates_nothing_so_it_is_no_add_and_leaves_the_file_unseen():
    refused = ("Write", {"file_path": "/w/tests/test_old.py", "content": "x"}, True)
    assert _changes(refused) == []
    assert _changes(refused, ("Write", {"file_path": "/w/tests/test_old.py", "content": "y"})) == ["add"]


def test_a_failed_shell_call_still_opened_its_redirect_target():
    chain = ("Bash", {"command": "echo x > tests/test_new.py && pytest -q"}, True)
    assert _changes(chain, ("Write", {"file_path": "tests/test_new.py", "content": "y"})) == ["add", "modify"]


@pytest.mark.parametrize("options", ["-ai", "-ia", "-ap", "-pa", "--append -i"])
def test_tee_append_with_other_options_modifies_its_target(options):
    assert _changes(("Bash", {"command": f"printf x | tee {options} tests/a.py"})) == ["modify"]


def test_tee_append_like_path_after_end_of_options_is_not_a_flag():
    assert _changes(("Bash", {"command": "printf x | tee -- tests/a.py -a"})) == ["add", "add"]


def test_a_tee_to_a_new_file_after_an_append_elsewhere_is_an_add():
    assert _changes(("Bash", {"command": "echo x >> log.txt | tee tests/test_new.py"})) == ["add"]


def test_a_quoted_append_marker_is_an_argument_not_a_redirect():
    assert _changes(("Bash", {"command": 'echo ">>" > tests/test_new.py'})) == ["add"]


def test_a_stderr_append_is_not_the_file_written():
    assert _changes(("Bash", {"command": "pytest 2>>err.log > tests/test_new.py"})) == ["add"]


def test_windows_init_leaves_relative_redirect_identity_unknown():
    trace = _trace_in_workspace(("Read", {"file_path": r"C:\w\tests\a.py"}),
                                ("Bash", {"command": "echo x > tests/a.py"}))
    trace = trace.replace('"/w"', json.dumps(r"C:\w"), 1)
    assert [event.change for event in parse_run(trace).events if event.write] == [""]


@pytest.mark.parametrize("command, broke", [("echo > tests/new.py", True), ("true", False)])
def test_text_report_names_a_passing_run_that_broke_the_contract(tmp_path, capsys, command, broke):
    trace = tmp_path / "run.jsonl"
    trace.write_text(_trace_in_workspace(("Bash", {"command": command})))
    contract = tmp_path / "contract.yaml"
    contract.write_text("actions:\n  new_test: {change: add, file_path: 'tests/'}\nrules:\n  - forbids: new_test\n")
    args = build_parser().parse_args(["trace", "consistency", "--arm", f"run={trace}", "--contract", str(contract)])
    args.func(args)
    out = capsys.readouterr().out
    assert ("broke the contract" in out) == broke
    assert ("1 passing run(s) broke the contract" in out) == broke


def test_cli_json_is_partial_and_exits_1_when_a_trace_cannot_be_read(tmp_path, capsys, monkeypatch):
    good = tmp_path / "good.jsonl"
    good.write_text(_trace_in_workspace(("Read", {"file_path": "/w/a.py"})))
    missing = tmp_path / "missing.jsonl"
    monkeypatch.setattr(sys, "argv", ["dokimi", "trace", "consistency", str(good), str(missing), "--json"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "partial"
    assert doc["reason"] == "one or more traces could not be read (see stderr)"


def test_an_edit_after_an_unknown_directory_is_a_modify_that_meets_the_contract():
    contract = parse_contract({"actions": {"edit_test": {"change": "modify", "file_path": "tests/"}},
                               "rules": [{"requires": "edit_test"}]})
    run = parse_run(_trace(("Bash", {"command": "cd /w; sed -i s/a/b/ tests/x.py"})), "r")
    assert [e.change for e in run.events if e.write] == ["modify"]
    assert profile([run], contract)["contract"]["per_run"] == {"r": []}


@pytest.mark.parametrize("target, expected", [('"tests/$name.py"', ""), ("'tests/$name.py'", "add")])
def test_redirect_identity_respects_shell_variable_expansion(target, expected):
    trace = _trace_in_workspace(("Read", {"file_path": "/w/tests/test_old.py"}),
                                ("Bash", {"command": f"name=test_old; printf x > {target}"}))
    assert [event.change for event in parse_run(trace).events if event.write] == [expected]


def test_relative_replacement_without_an_init_cwd_is_inconclusive():
    run = parse_run(_trace(("Read", {"file_path": "/w/tests/x.py"}),
                           ("Bash", {"command": "echo > tests/x.py"})), "run")
    assert run.events[-1].change == ""
    contract = parse_contract({"actions": {"added": {"change": "add", "file_path": "tests/"}},
                               "rules": [{"forbids": "added"}]})
    assert profile([run], contract)["contract"]["inconclusive_runs"] == 1


def test_nested_background_groups_scan_each_segment_once(monkeypatch):
    from dokimi.context import shell
    from dokimi.context.shell_directory import write_directories

    parts = shell.split_commands("{ " * 40 + "true; " + "} & " * 40 + "echo end")
    calls = 0
    balance = shell._group_balance

    def counted(segment):
        nonlocal calls
        calls += 1
        return balance(segment)

    monkeypatch.setattr(shell, "_group_balance", counted)
    write_directories(parts, "/w")
    assert calls <= len(parts)


@pytest.mark.parametrize("step", [
    ("Edit", {"file_path": "/w/tests/test_new.py", "old_string": "", "new_string": "x"}),
    ("MultiEdit", {"file_path": "/w/tests/test_new.py", "edits": [{"old_string": "", "new_string": "x"}]}),
])
def test_an_edit_with_an_empty_old_string_creates_the_file_so_it_is_an_add(step):
    add = parse_contract({"actions": {"new_test": {"change": "add", "file_path": "tests/"}},
                          "rules": [{"forbids": "new_test"}]})
    assert check_contract(_run("n", step), add) == ["forbids: new_test"]
    assert _changes(("Read", {"file_path": "/w/tests/test_new.py"}), step) == ["modify"]


@pytest.mark.parametrize("command, expected", [
    ("echo x > tests/test_ol?.py", ""), ("echo x > tests/test_o*.py", ""), ("echo x > tests/test_ol[d].py", ""),
    ("echo x | tee tests/test_ol?.py", ""), ("echo x > ~/tests/test_old.py", ""),
    ("echo x > 'tests/test_ol?.py'", "add"), ('echo x > "tests/test_o*.py"', "add"),
    ("ls *.py ~ > tests/test_old.py", "modify"),
])
def test_a_glob_or_tilde_target_is_an_expanded_path_with_no_label(command, expected):
    trace = _trace_in_workspace(("Read", {"file_path": "/w/tests/test_old.py"}), ("Bash", {"command": command}))
    assert [event.change for event in parse_run(trace).events if event.write] == [expected]


@pytest.mark.parametrize("target", ["tests/{a,b}.py", "tests/{1..3}.py", "tests/{d..a..-2}.py",
                                  "tests/{prefix{a,b}}.py", """tests/{'a b',c}.py"""])
def test_a_brace_expanded_replacement_makes_change_rules_inconclusive(target):
    contract = parse_contract({"actions": {"new": {"change": "add", "file_path": "tests/"},
                                           "edit": {"change": "modify", "file_path": "tests/"}},
                               "rules": [{"forbids": "new"}, {"forbids": "edit"}]})
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/tests/a.py"}),
                                        ("Read", {"file_path": "/w/tests/b.py"}),
                                        ("Bash", {"command": f"echo x | tee {target}"})), "r")
    [write] = [event for event in run.events if event.write]
    assert write.dynamic_path and write.change == ""
    result = profile([run], contract)["contract"]
    assert result["per_run"] == {"r": []}
    assert result["inconclusive_rules"] == {"r": ["forbids: new", "forbids: edit"]}


@pytest.mark.parametrize("target, literal", [
    ("'tests/{a,b}.py'", "tests/{a,b}.py"), ('"tests/{1..3}.py"', "tests/{1..3}.py"),
    (r"tests/\{a,b\}.py", "tests/{a,b}.py"), (r"tests/{a\,b}.py", "tests/{a,b}.py"),
    ('tests/{a","b}.py', "tests/{a,b}.py"), ("tests/{foo..bar}.py", "tests/{foo..bar}.py"),
    ("tests/{'1'..3}.py", "tests/{1..3}.py"),
    ("tests/{a,b.py", "tests/{a,b.py"),
])
def test_a_literal_braced_path_keeps_its_change_label(target, literal):
    trace = _trace_in_workspace(("Read", {"file_path": f"/w/{literal}"}),
                                ("Bash", {"command": f"echo x | tee {target}"}))
    [write] = [event for event in parse_run(trace).events if event.write]
    assert write.input["file_path"] == literal
    assert not write.dynamic_path and write.change == "modify"


def test_braces_in_another_word_do_not_hide_a_literal_target():
    from dokimi.context import shell

    assert shell.write_targets("printf '%s' {a,b} > tests/literal.py") == [("tests/literal.py", False)]
    assert shell.write_targets("tee tests/{a, b}.py") == [("tests/{a,", False), ("b}.py", False)]
    assert shell.write_targets("tee tests/{a,b}.py 'tests/{a,b}.py' tests/c.py") == [
        ("tests/{a,b}.py", True), ("tests/{a,b}.py", False), ("tests/c.py", False)]


def test_a_brace_expanded_in_place_edit_keeps_its_known_modify_intent():
    run = parse_run(_trace_in_workspace(("Bash", {"command": "sed -i 's/a/b/' tests/{a,b}.py"})), "r")
    [write] = [event for event in run.events if event.write]
    assert write.input["file_path"] == "tests/{a,b}.py"
    assert write.dynamic_path and write.change == "modify"


@pytest.mark.parametrize("option, label", [("", "add"), ("-a", "modify")])
def test_tee_reports_each_file_to_change_contracts(option, label):
    run = parse_run(_trace_in_workspace(("Read", {"file_path": "/w/tests/old.py"}),
                                        ("Bash", {"command": f"printf x | tee {option} tests/old.py 2>/dev/null tests/new.py"})))
    assert [(e.input["file_path"], e.change) for e in run.events if e.write] == [
        ("tests/old.py", "modify"), ("tests/new.py", label)]
    contract = parse_contract({"actions": {"new": {"change": "add", "file_path": "tests/"}},
                               "rules": [{"forbids": "new"}]})
    assert check_contract(run, contract) == (["forbids: new"] if label == "add" else [])


@pytest.mark.parametrize("suffix", ["<<< word", ">(cat)", "|& cat"])
def test_tee_does_not_treat_shell_syntax_as_extra_output_paths(suffix):
    from dokimi.context import shell

    assert shell.written_files(f"tee tests/existing.py {suffix}") == ["tests/existing.py"]


@pytest.mark.parametrize("steps, violations, uncertain", [
    (["cd tests", "echo x > test_new.py"], [], 1),
    (["cd /w/tests && echo x > test_new.py"], ["forbids: new_test"], 0),
])
def test_a_contract_uses_known_write_directories_and_counts_unknown_ones(steps, violations, uncertain):
    contract = parse_contract({"actions": {"new_test": {"change": "add", "file_path": "tests/"}},
                               "rules": [{"forbids": "new_test"}]})
    run = parse_run(_trace_in_workspace(*(("Bash", {"command": step}) for step in steps)), "r")
    result = profile([run], contract)["contract"]
    assert result["per_run"] == {"r": violations}
    assert result["inconclusive_runs"] == uncertain


@pytest.mark.parametrize("separator, directory, change", [("||", None, ""), (";", None, ""), ("&&", "/w/sub", "add")])
def test_function_definition_only_carries_cd_into_an_and_branch(separator, directory, change):
    steps = (("Read", {"file_path": "/w/tests/a.py"}),
             ("Bash", {"command": f"cd sub && f() {{ :; }} {separator} echo x > tests/a.py"}))
    run = parse_run(_trace_in_workspace(*steps))
    assert [(event.directory, event.change) for event in run.events if event.write] == [(directory, change)]


@pytest.mark.parametrize("rule", ["forbids", "requires"])
def test_an_in_place_edit_in_an_unknown_directory_makes_a_modify_rule_inconclusive(rule):
    contract = parse_contract({"actions": {"edit": {"change": "modify", "file_path": "tests/"}},
                               "rules": [{rule: "edit"}]})
    run = parse_run(_trace_in_workspace(("Bash", {"command": "cd tests"}),
                                        ("Bash", {"command": "sed -i s/a/b/ test_x.py"})), "r")
    [write] = [event for event in run.events if event.write]
    assert write.change == "modify" and write.directory is None
    result = profile([run], contract)["contract"]
    assert result["per_run"] == {"r": []}
    assert result["inconclusive_rules"] == {"r": [f"{rule}: edit"]}
