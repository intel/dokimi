# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The trace graph: labels from normalized events, paths and shapes, and the paired gate on them."""

from __future__ import annotations

import json

import pytest

from dokimi.gate.trace_gate import bootstrap_ci, gate, required
from dokimi.repos.trace_path import command_labels, phase_of, sed_writes, shape, trace_path


@pytest.mark.parametrize(
    "text, labels",
    [
        ("pytest -q", ["test"]),
        ("python3 -m pytest tests", ["test"]),
        ("poetry run pytest -q", ["test"]),
        ("poetry run python -m pytest", ["test"]),
        ("npx jest", ["test"]),
        ("npx --yes vitest run", ["test"]),
        ("poetry run echo pytest", []),
        ("npx --package jest unrelated", ["other"]),
        ("make test", ["test"]),
        ("make -j8", ["build"]),
        ("cmake --build build && ctest --test-dir build", ["build", "test"]),
        ("git clone https://example.org/x.git && cd x && ./configure && make -j8", ["checkout", "build", "build"]),
        ("pip install -e .", ["install"]),
        ("uv pip install pytest", ["install"]),
        ("python3 solve.py", ["run"]),
        ("bash script.sh", ["run"]),
        ("ls -la", ["inspect"]),
        ("git status --short", ["inspect"]),
        ("g++ --version", ["inspect"]),
        ("cat README.md", []),
        ("sed -n '1,20p' a.c", []),
        ("echo done; cd /tmp; export A=1", []),
        ("printf 'x' && g++ --version", ["inspect"]),
        ("python3 gen.py > out.txt", ["run"]),
        ("cp a b", ["author"]),
        ("sed -i s/a/b/ f", ["author"]),
        # a subshell's parens are not words: its read stays a read, its test stays a test
        ('(cat solution.py 2>/dev/null || echo "(no solution.py)")', []),
        ("(cd tests && pytest -q)", ["test"]),
        ("cat spec.md && echo '-----' && (cat solution.py 2>/dev/null || echo x) && ls -la", ["inspect"]),
    ],
)
def test_command_labels(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("command", "label"), [
    ("git -C /w checkout fix", "checkout"),
    ("git -C /w clone u", "checkout"),
    ("git -C /w status", "inspect"),
    ("git -C /w diff", "inspect"),
    ("git --no-pager log", "inspect"),
    ('git -c color.ui=never --git-dir "my repo/.git" --work-tree=/w fetch', "checkout"),
    ("git -C checkout status", "inspect"),
    ("git -C checkout", "other"),
    ("git --unknown checkout", "other"),
    ("git -C /w apply change.patch", "author"),
])
def test_git_global_options_preserve_the_subcommand_phase(command, label):
    assert command_labels(command) == [label]


@pytest.mark.parametrize(("command", "label"), [
    ("mvn -q test", "test"),
    ("mvn -B -V test", "test"),
    ("mvn --show-version test", "test"),
    ("mvn -v", "inspect"),
    ("mvn -D -V test", "test"),
    ("mvn -B -f 'my pom.xml' clean test", "test"),
    ("mvn -f test package", "build"),
    ("mvn -pl test package", "build"),
    ("mvn -Dname=test package", "build"),
    ("mvn test-compile", "build"),
    ("npm run test:unit", "test"),
    ("npm run test:frontend:unit", "test"),
    ("npm test:unit", "other"),
    ("npm run testing", "other"),
    ("npm run docs test:unit", "other"),
    ("yarn jest", "test"),
    ("yarn run vitest", "test"),
    ("pnpm run test:unit", "test"),
    ("bundle exec rspec", "test"),
    ("bundle exec echo rspec", "other"),
    ("coverage run -m pytest", "test"),
    ("coverage run --source=pkg -m pytest", "test"),
    ('coverage run --branch --source "my pkg" --module unittest', "test"),
    ("python -m coverage run -m pytest", "test"),
    ("python -m coverage run --branch -m pytest", "test"),
    ("coverage run other.py -m pytest", "other"),
    ("coverage run --source -m pytest", "other"),
    ("coverage run -m pytest --help", "inspect"),
    ("coverage report -m pytest", "other"),
    ("python -m tox", "test"),
])
def test_named_test_runners_are_classified_by_the_command_they_run(command, label):
    assert command_labels(command) == [label]


@pytest.mark.parametrize(("command", "labels"), [
    ("[[ $v > 3.8 ]] && pytest", ["test"]),
    ("if (( n > 5 )); then pytest; fi", ["test"]),
    ("for (( i=0; i>n; i++ )); do pytest; done", ["test"]),
    ("[[ x > a && y > b ]] && pytest", ["test"]),
    ("if (( (x | 2) > 1 && y )); then pytest; fi", ["test"]),
    ("if (( $(printf ')') > 1 && y )); then pytest; fi", ["test"]),
    ("# don't rerun\nif (( n > 5 && m )); then pytest; fi\necho 'done'", ["test"]),
    ('[[ "$(pytest -q)" > "a ]]" ]]', ["test"]),
    ("echo `[[ -n x ]]`; pytest", ["test"]),
    ("[[ x > a ]] > output; pytest", ["author", "test"]),
    ("(( x > y )) > output; pytest", ["author", "test"]),
    ("cat input | [[ x > a ]] | pytest", ["test"]),
    ("echo '[[ a > b ]]' > output", ["author"]),
    ("[ x > output ]", ["author"]),
])
def test_comparisons_do_not_invent_redirects_or_pipeline_stages(command, labels):
    assert command_labels(command) == labels


@pytest.mark.parametrize(("command", "labels"), [
    ("((cd sub && pytest) | tee log)", ["test"]),
    ("((cd w; pytest); make)", ["test", "build"]),
    ("((pytest) 2>&1)", ["test"]),
    ("((make test) 2>&1)", ["test"]),
])
def test_nested_subshells_keep_their_commands(command, labels):
    assert command_labels(command) == labels


def test_heredoc_body_is_not_a_command():
    assert command_labels("cat > /app/answer.md <<'EOF'\nmake test\npytest\nEOF") == ["author"]


def test_heredoc_redirect_after_the_operator_still_counts():
    assert command_labels("cat <<'X' > f.txt\nmake test\nX\npytest") == ["author", "test"]


def test_quoted_separator_and_quoted_keywords_do_not_split_or_match():
    assert command_labels('python3 -c "import sys; print(1) && pytest"') == ["run"]


def test_wrapped_shell_counts_as_the_command_it_runs():
    assert command_labels("bash -lc 'pytest'") == ["test"]
    assert command_labels('sh -c "make test"') == ["test"]


def test_a_dev_null_redirect_is_not_an_author_step():
    assert phase_of("pytest 2>&1 >/dev/null") == "test"


def _events(*events):
    return list(events)


def test_path_collapses_repeats_and_skips_noise_probes_and_subagents():
    events = _events(
        {"kind": "command", "text": "ls"},
        {"kind": "command", "text": "ls -la"},
        {"kind": "read", "path": "a.py"},
        {"kind": "read", "path": "b.py"},
        {"kind": "probe", "target": "cpu", "text": "nproc"},
        {"kind": "command", "text": "cmake --build build", "agent": "x"},
        {"kind": "command", "text": "pytest"},
        {"kind": "tool", "name": "Skill", "skill": "lint"},
        {"kind": "edit", "path": "a.py"},
        {"kind": "tool", "name": "WebFetch", "denied": True},
        {"kind": "tool", "name": "Edit"},
    )
    assert trace_path(events) == ["inspect", "read", "test", "load_skill", "author"]


def test_shape_counts_hops_loops_and_steps():
    events = _events(
        {"kind": "command", "text": "pytest"},
        {"kind": "command", "text": "make -j8"},
        {"kind": "command", "text": "pytest"},
        {"kind": "command", "text": "pytest"},
    )
    s = shape(events)
    assert s["path"] == ["test", "build", "test"]
    assert s["hops"] == 3
    assert s["loops"] == 1
    assert s["steps"] == 4


def _run(task, arm, reward, path):
    return {"task": task, "arm": arm, "reward": reward, "path": path}


def test_required_steps_need_all_passing_baseline_runs_and_a_fatal_absence():
    trials = [
        _run("t1", "v0", 1.0, ["inspect", "build", "test"]),
        _run("t1", "v0", 1.0, ["build", "test"]),
        _run("t1", "v1", 0.0, ["build"]),  # no test, fails: test is fatal
        _run("t1", "v1", 1.0, ["build", "test"]),
        _run("t2", "v0", 1.0, ["build", "read", "test"]),
        _run("t2", "v0", 1.0, ["build", "test"]),
        _run("t2", "v1", 1.0, ["build"]),  # no test, passes: test is not fatal for t2 when 1 of 1 pass
        _run("t2", "v1", 1.0, ["build"]),
    ]
    req = required(trials, "v0")
    # build is never absent on a failing run here, so its absence is not evidence that it is fatal
    assert req.steps_of("t1") == {"test"}
    # test passes without it, so it is not required; no run lacks build, so its absence is no evidence
    assert req.steps_of("t2") == frozenset()


def test_control_arm_does_not_count_as_absence_evidence():
    trials = [
        _run("t", "v0", 1.0, ["test"]),
        _run("t", "none", 1.0, ["build"]),
        _run("t", "none", 1.0, ["build"]),
        _run("t", "v1", 0.0, ["build"]),
    ]
    assert required(trials, "v0", control="none").steps_of("t") == {"test"}
    # Counting both passing runs makes the absence non-fatal (two of three pass).
    assert required(trials, "v0", control="x").steps_of("t") == frozenset()


def test_required_order_only_when_every_passing_baseline_run_agrees():
    trials = [
        _run("t", "v0", 1.0, ["build", "test"]),
        _run("t", "v0", 1.0, ["build", "test"]),
        _run("t", "v1", 0.0, ["test"]),  # test without build fails: build is fatal
        _run("t", "v1", 0.0, ["build"]),  # build without test fails: test is fatal
    ]
    req = required(trials, "v0")
    assert req.steps_of("t") == {"build", "test"}
    assert ("build", "test") in req.orders_of("t")
    assert ("test", "build") not in req.orders_of("t")


def test_a_retry_cycle_the_baseline_disagrees_on_is_not_required():
    trials = [
        _run("t", "v0", 1.0, ["test", "build", "test"]),
        _run("t", "v0", 1.0, ["build", "test"]),
        _run("t", "v1", 0.0, ["build"]),
        _run("t", "v1", 0.0, ["test"]),
    ]
    req = required(trials, "v0")
    assert req.steps_of("t") == {"build", "test"}
    assert req.orders_of("t") == []


def _paired(n_tasks, *, cand_path, base_path, cand_reward=1.0):
    rows = []
    for i in range(n_tasks):
        rows.append(_run(f"t{i}", "v0", 1.0, list(base_path)))
        rows.append(_run(f"t{i}", "v0", 1.0, list(base_path)))
        rows.append(_run(f"t{i}", "v1", cand_reward, list(cand_path)))
        rows.append(_run(f"t{i}", "v1", cand_reward, list(cand_path)))
        rows.append(_run(f"t{i}", "v2", 0.0, ["author"]))  # lacks test and build, fails: fatal evidence
        rows.append(_run(f"t{i}", "none", 0.0, ["read"]))  # control: excluded from absence evidence
    return rows


def test_shorter_path_that_keeps_required_steps_is_accepted():
    base = ["inspect", "read", "load_skill", "author", "test"]
    cand = ["read", "author", "test"]
    rows = _paired(6, cand_path=cand, base_path=base)
    # another arm dropped inspect and still passed: inspect is not fatal (the failing v2 arm lacks test, not inspect)
    rows += [_run(f"t{i}", "v3", 1.0, ["read", "author", "test"]) for i in range(6) for _ in range(2)]
    res = gate(rows, "v0", "v1", n_resamples=2000)
    assert res["accept"], res["checks"]
    assert res["checks"]["excess_shorter"]["delta"] < 0
    assert res["checks"]["required_steps"]["ok"]


@pytest.mark.parametrize(("margin", "must_margin"), [(0.0, 0.05), (0.10, 0.0), (0.0, 0.0)])
def test_zero_margins_allow_unchanged_reward_and_required_steps(margin, must_margin):
    rows = [
        _run(task, arm, 1.0, path)
        for task in ("a", "b")
        for arm, path in (("v0", ["inspect", "test"]), ("v1", ["test"]))
    ]
    result = gate(rows, "v0", "v1", margin=margin, must_margin=must_margin,
                  always=frozenset({"test"}), n_resamples=200)
    assert result["accept"]


@pytest.mark.parametrize(("retained", "accepted"), [(19, True), (18, False)])
def test_required_step_margin_uses_the_configured_boundary(retained, accepted):
    rows = []
    for task in ("a", "b"):
        rows.extend(_run(task, "v0", 1.0, ["inspect", "test"]) for _ in range(20))
        rows.extend(_run(task, "v1", 1.0, ["test"] if i < retained else []) for i in range(20))
    result = gate(rows, "v0", "v1", always=frozenset({"test"}), n_resamples=200)
    assert result["checks"]["required_steps"]["ok"] is accepted
    assert result["accept"] is accepted


def test_candidate_that_drops_the_test_step_and_fails_is_rejected():
    base = ["author", "test"]
    cand = ["author"]
    res = gate(_paired(6, cand_path=cand, base_path=base, cand_reward=0.0), "v0", "v1", n_resamples=2000)
    assert not res["accept"]
    assert not res["checks"]["required_steps"]["ok"]


def test_dropping_a_step_the_other_arms_need_is_rejected_even_when_the_candidate_still_passes():
    # the candidate's own passing run is no evidence that test is unneeded: the other arm without test fails
    base = ["author", "test"]
    cand = ["author"]
    res = gate(_paired(6, cand_path=cand, base_path=base), "v0", "v1", n_resamples=2000)
    assert not res["checks"]["required_steps"]["ok"]


def test_candidate_that_reverses_a_required_order_is_rejected():
    base = ["build", "test"]
    cand = ["test", "build"]
    res = gate(_paired(6, cand_path=cand, base_path=base), "v0", "v1", n_resamples=2000)
    assert not res["checks"]["required_order"]["ok"]
    assert not res["accept"]


def test_candidate_with_lower_reward_is_rejected_by_the_reward_floor():
    base = ["build", "test"]
    res = gate(_paired(6, cand_path=["build"], base_path=base, cand_reward=0.0), "v0", "v1", n_resamples=2000)
    assert not res["checks"]["reward"]["ok"]


def test_reward_interval_can_reject_a_candidate_whose_mean_clears_the_floor():
    rows = []
    for task, reward in enumerate((0.8, 1.0, 1.0, 1.0)):
        rows.append(_run(str(task), "v0", 1.0, ["read", "test"]))
        rows.append(_run(str(task), "v1", reward, ["test"]))
    res = gate(rows, "v0", "v1", always=frozenset({"test"}), n_resamples=500)
    checks = res["checks"]
    reward = checks["reward"]
    assert reward["delta"] == pytest.approx(-0.05)
    assert reward["ci"][0] < reward["floor"] < reward["delta"]
    assert not reward["ok"]
    assert all(check["ok"] for name, check in checks.items() if name != "reward")
    assert not res["accept"]


def test_gate_needs_a_task_with_both_arms():
    with pytest.raises(ValueError):
        gate([_run("a", "v0", 1.0, ["test"])], "v0", "v1")


def test_bootstrap_is_seeded_and_brackets_the_mean():
    values = [0.0, 1.0, 1.0, 0.5, -0.25]
    first = bootstrap_ci(values, n_resamples=500, seed=0)
    assert first == bootstrap_ci(values, n_resamples=500, seed=0)
    mean, lo, hi = first
    assert lo < mean < hi
    assert bootstrap_ci([0.3]) == (0.3, 0.3, 0.3)


def test_cli_manifest_round_trip(tmp_path):
    from dokimi.commands.trace_graph import load_manifest

    def write(name, events):
        (tmp_path / name).mkdir()
        (tmp_path / name / "events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        return f"{name}/events.jsonl"

    rows = [
        {"task": "t", "arm": "v0", "reward": 1, "events": write("a", [{"kind": "command", "text": "pytest"}])},
        {"task": "t", "arm": "v1", "reward": 0, "events": write("b", [{"kind": "command", "text": "ls"}])},
    ]
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    loaded = load_manifest(manifest)
    assert [r["path"] for r in loaded] == [["test"], ["inspect"]]
    assert loaded[1]["reward"] == 0.0


def test_a_manifest_run_with_a_line_that_is_not_json_is_refused_with_its_line(tmp_path):
    from dokimi.commands.trace_graph import load_manifest
    from dokimi.files import InputError

    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "events.jsonl").write_text('{"kind": "command", "text": "ls"}\nnot json\n', encoding="utf-8")
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps([{"task": "t", "arm": "v0", "reward": 1, "events": "a/events.jsonl"}]),
                        encoding="utf-8")
    with pytest.raises(InputError, match="line 2 is not JSON"):
        load_manifest(manifest)


def test_policy_step_is_required_even_when_the_reward_does_not_show_it():
    base = ["author", "test"]
    cand = ["author"]
    rows = _paired(6, cand_path=cand, base_path=base)  # the candidate passes without testing
    assert "test" not in required(rows, "v0").steps_of("t0")
    assert "test" in required(rows, "v0", always=frozenset({"test"})).steps_of("t0")
    res = gate(rows, "v0", "v1", always=frozenset({"test"}), n_resamples=2000)
    assert not res["checks"]["required_steps"]["ok"]
    assert not res["accept"]


@pytest.mark.parametrize("optional_args", [[], ["--optional", "read"], ["--optional", "inspect, read"]])
@pytest.mark.parametrize("require", ["read,test", "test, read"])
def test_trace_graph_cli_require_overrides_optional(tmp_path, capsys, optional_args, require):
    from dokimi.cli import parse_args

    paths = {
        "v0": [
            {"kind": "read", "path": "spec.md"},
            {"kind": "command", "text": "ls"},
            {"kind": "command", "text": "pytest"},
        ],
        "v1": [{"kind": "command", "text": "pytest"}],
    }
    for arm, events in paths.items():
        (tmp_path / f"{arm}.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
        )
    rows = [
        {"task": task, "arm": arm, "reward": 1, "events": f"{arm}.jsonl"}
        for task in ("a", "b")
        for arm in paths
    ]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    args = parse_args([
        "trace", "graph", "gate", str(manifest), "--baseline", "v0",
        "--require", require, "--boot", "100", *optional_args,
    ])
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    assert "FAIL required_steps" in capsys.readouterr().out


def test_policy_step_absent_from_the_baseline_is_not_invented():
    rows = _paired(3, cand_path=["author"], base_path=["author"])
    assert "test" not in required(rows, "v0", always=frozenset({"test"})).steps_of("t0")


@pytest.mark.parametrize(("baseline_test", "require", "expected_status", "unapplied"), [
    ("poetry run pytest -q", None, 1, []),
    ("pytest -q", None, 1, []),
    ("", None, 0, ["test"]),
    ("", "", 0, []),
    ("pytest -q", "test,typo", 1, ["typo"]),
])
@pytest.mark.parametrize("as_json", [False, True])
def test_trace_graph_cli_reports_unapplied_policy_steps(tmp_path, capsys, baseline_test, require, expected_status,
                                                       unapplied, as_json):
    from dokimi.cli import parse_args

    commands = {"v0": ["git status", "make", baseline_test, "git diff"], "v1": ["make"]}
    for arm, steps in commands.items():
        (tmp_path / f"{arm}.jsonl").write_text(
            "".join(json.dumps({"kind": "command", "text": step}) + "\n" for step in steps if step),
            encoding="utf-8",
        )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([
        {"task": task, "arm": arm, "reward": 1, "events": f"{arm}.jsonl"}
        for task in ("a", "b", "c") for arm in commands
    ]), encoding="utf-8")
    argv = ["trace", "graph", "gate", str(manifest), "--baseline", "v0", "--boot", "100"]
    if require is not None:
        argv.extend(["--require", require])
    if as_json:
        argv.append("--json")
    args = parse_args(argv)
    status = 0
    try:
        args.func(args)
    except SystemExit as exc:
        status = exc.code
    assert status == expected_status
    out = capsys.readouterr().out
    if as_json:
        assert json.loads(out)["data"][0]["unapplied_policy_steps"] == unapplied
    else:
        assert ("matched no paired task" in out) == bool(unapplied)
        for label in unapplied:
            assert f"--require labels matched no paired task: {label}" in out


def _write_trace_manifest(tmp_path, runs):
    manifest = tmp_path / "manifest.json"
    rows = []
    for index, (task, arm, reward, command) in enumerate(runs):
        events = tmp_path / f"run-{index}.jsonl"
        events.write_text(json.dumps({"kind": "command", "text": command}) + "\n", encoding="utf-8")
        rows.append({"task": task, "arm": arm, "reward": reward, "events": events.name})
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    return manifest


def test_trace_graph_cli_names_paired_tasks_missing_a_policy_step(tmp_path, capsys):
    from dokimi.cli import parse_args

    manifest = _write_trace_manifest(tmp_path, [
        ("a", "base", 1, "ls; pytest"), ("a", "cand", 1, "pytest"),
        ("b", "base", 1, "ls; make"), ("b", "cand", 1, "make"),
        ("c", "base", 1, "ls; cat file"), ("c", "cand", 1, "cat file"),
        ("unpaired", "base", 1, "ls"),
    ])
    argv = ["trace", "graph", "gate", str(manifest), "--baseline", "base", "--boot", "100"]
    args = parse_args(argv)
    args.func(args)
    assert "warning: --require test does not apply to: b, c" in capsys.readouterr().out
    args = parse_args([*argv, "--json"])
    args.func(args)
    result = json.loads(capsys.readouterr().out)["data"][0]
    assert result["accept"]
    assert result["unapplied_policy_steps"] == []
    assert result["policy_step_missing_tasks"] == {"test": ["b", "c"]}


def test_trace_graph_rejects_when_candidate_drops_maven_and_npm_tests(tmp_path, capsys):
    from dokimi.cli import parse_args

    manifest = _write_trace_manifest(tmp_path, [
        ("a", "base", 1, "ls; pytest -q"), ("a", "cand", 1, "pytest -q"),
        ("b", "base", 1, "ls; make && mvn -q test"), ("b", "cand", 1, "make"),
        ("c", "base", 1, "ls; npm run test:unit"), ("c", "cand", 1, "echo done"),
    ])
    args = parse_args(["trace", "graph", "gate", str(manifest), "--baseline", "base", "--boot", "100", "--json"])
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    result = json.loads(capsys.readouterr().out)["data"][0]
    assert not result["checks"]["required_steps"]["ok"]
    assert result["policy_step_missing_tasks"] == {}
    assert result["per_task"]["b"]["required"] == result["per_task"]["c"]["required"] == ["test"]


def test_trace_gate_rejects_mean_excess_drop_when_interval_crosses_zero():
    rows = [
        _run("a", "base", 1, ["inspect", "run", "test"]), _run("a", "cand", 1, ["test"]),
        _run("b", "base", 1, ["test"]), _run("b", "cand", 1, ["test", "build"]),
    ]
    result = gate(rows, "base", "cand", always=frozenset({"test"}), n_resamples=200)
    assert result["checks"]["excess_shorter"] == {"ok": False, "delta": -0.5, "ci": [-2.0, 1.0]}
    assert not result["accept"]


def test_trace_graph_cli_forwards_the_required_step_margin(tmp_path, capsys):
    from dokimi.cli import parse_args

    manifest = _write_trace_manifest(tmp_path, [
        (task, arm, 1, command)
        for task in ("a", "b")
        for arm, command in (("base", "ls; pytest"), ("cand", "echo done"))
    ])
    argv = ["trace", "graph", "gate", str(manifest), "--baseline", "base", "--boot", "100"]
    args = parse_args(argv)
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    assert "FAIL required_steps" in capsys.readouterr().out
    args = parse_args([*argv, "--must-margin", "1"])
    args.func(args)
    assert "ACCEPT" in capsys.readouterr().out


def test_trace_graph_cli_forwards_the_passing_reward(tmp_path, capsys):
    from dokimi.cli import parse_args
    from dokimi.files import InputError

    manifest = _write_trace_manifest(tmp_path, [
        (task, arm, 0.5, command)
        for task in ("a", "b")
        for arm, command in (("base", "ls; pytest"), ("cand", "pytest"))
    ])
    argv = ["trace", "graph", "gate", str(manifest), "--baseline", "base", "--boot", "100"]
    args = parse_args(argv)
    with pytest.raises(InputError, match="no run of baseline 'base' reaches reward 1"):
        args.func(args)
    args = parse_args([*argv, "--pass-at", "0.5"])
    args.func(args)
    assert "ACCEPT" in capsys.readouterr().out


@pytest.mark.parametrize(("baseline", "candidate", "refused"), [("none", "live", "baseline"), ("live", "none", "candidate")])
def test_trace_graph_cli_refuses_the_control_arm(tmp_path, baseline, candidate, refused):
    from dokimi.cli import parse_args
    from dokimi.files import InputError

    manifest = _write_trace_manifest(tmp_path, [
        (task, arm, 1, "ls; pytest") for task in ("a", "b") for arm in ("live", "none")
    ])
    args = parse_args(["trace", "graph", "gate", str(manifest), "--baseline", baseline, "--candidate", candidate])
    with pytest.raises(InputError, match=f"'none' is the control arm and cannot be (?:the|a) {refused}"):
        args.func(args)


def test_trace_graph_json_rejects_when_any_candidate_is_rejected(tmp_path, capsys):
    from dokimi.cli import parse_args

    commands = {"base": "ls; pytest", "good": "pytest", "bad": "echo done"}
    manifest = _write_trace_manifest(tmp_path, [
        (task, arm, 1, command) for task in ("a", "b") for arm, command in commands.items()
    ])
    args = parse_args(["trace", "graph", "gate", str(manifest), "--baseline", "base", "--boot", "100", "--json"])
    with pytest.raises(SystemExit) as exc:
        args.func(args)
    assert exc.value.code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "reject"
    assert {row["candidate"]: row["accept"] for row in result["data"]} == {"bad": False, "good": True}


@pytest.mark.parametrize(("field", "value"), [
    ("task", 1),
    ("arm", 1),
    ("task", None),
    ("arm", False),
])
def test_trace_graph_cli_refuses_nonstring_identifiers(tmp_path, capsys, field, value):
    from dokimi.cli import parse_args
    from dokimi.files import InputError

    (tmp_path / "baseline.jsonl").write_text(
        '{"kind":"command","text":"ls; pytest"}\n', encoding="utf-8"
    )
    (tmp_path / "candidate.jsonl").write_text(
        '{"kind":"command","text":"pytest"}\n', encoding="utf-8"
    )
    rows = [
        {"task": task, "arm": arm, "reward": 1, "events": events}
        for task in ("1", "2")
        for arm, events in (("1", "baseline.jsonl"), ("v1", "candidate.jsonl"))
    ]
    rows[0][field] = value
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    args = parse_args(["trace", "graph", "gate", str(manifest), "--baseline", "1", "--boot", "100", "--json"])
    with pytest.raises(InputError, match=f"{field} must be a string"):
        args.func(args)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("option", ["--margin", "--must-margin"])
@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_trace_graph_cli_refuses_nonfinite_margins(tmp_path, capsys, option, value):
    from dokimi.cli import parse_args
    from dokimi.files import InputError

    (tmp_path / "events.jsonl").write_text('{"kind":"command","text":"pytest"}\n', encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([
        {"task": task, "arm": arm, "reward": 1, "events": "events.jsonl"}
        for task in ("a", "b")
        for arm in ("v0", "v1")
    ]), encoding="utf-8")
    args = parse_args([
        "trace", "graph", "gate", str(manifest), "--baseline", "v0",
        f"{option}={value}", "--boot", "100", "--json",
    ])
    with pytest.raises(InputError, match=f"{option} must be finite"):
        args.func(args)
    assert not capsys.readouterr().out


def test_a_refused_command_adds_no_step():
    # a PreToolUse hook refused this pytest: it ran nothing, so it is not a test step
    ev = {"kind": "command", "text": "pytest -q", "denied": True}
    assert trace_path([ev]) == []
    assert shape([ev])["steps"] == 0


def test_a_pure_read_of_a_named_file_adds_no_step():
    # the file name must not decide the label: pytest.ini is read, not a test run; ./src/x.py is not a run
    assert command_labels("cat pytest.ini") == []
    assert command_labels("cat ./src/solve.py") == []


def test_a_read_that_writes_a_file_is_still_an_author_step():
    assert command_labels("cat spec.md > out.md") == ["author"]


def test_one_shared_task_is_refused_not_accepted_on_its_point_estimate():
    base = ["inspect", "author", "test"]
    with pytest.raises(ValueError, match="at least 2"):
        gate(_paired(1, cand_path=["author", "test"], base_path=base), "v0", "v1", n_resamples=200)


def test_a_read_piped_into_a_test_keeps_the_test_step():
    assert command_labels("cat log.txt | pytest -q") == ["test"]


def test_a_read_piped_into_a_writer_is_an_author_step():
    assert command_labels("head -n 5 x | tee y") == ["author"]


def test_sed_that_writes_in_place_or_with_w_is_an_author_step():
    assert command_labels("sed -n -i 's/x/y/' f") == ["author"]
    assert command_labels("sed -n 'w out.txt' in") == ["author"]


def test_a_manifest_reward_that_is_not_finite_or_is_a_bool_is_refused(tmp_path):
    from dokimi.commands.trace_graph import load_manifest
    from dokimi.files import InputError

    ev = tmp_path / "e.jsonl"
    ev.write_text('{"kind":"command","text":"pytest -q","rc":0}\n', encoding="utf-8")
    for bad in ("NaN", True, "high"):
        m = tmp_path / "m.json"
        m.write_text(json.dumps([{"task": "t", "arm": "v0", "reward": bad, "events": "e.jsonl"}]), encoding="utf-8")
        with pytest.raises(InputError, match="reward"):
            load_manifest(m)


def test_a_candidates_own_runs_do_not_excuse_a_step_it_skips():
    # the baseline needs build (every passing run has it, its absence fails); a candidate that skips build and
    # passes must not make build non-fatal by its own runs
    base = ["inspect", "build", "test"]
    cand = ["inspect", "test"]
    rows = _paired(6, cand_path=cand, base_path=base)
    # three passing candidate runs per task: with two, the old rule also rejects and the test cannot tell them
    # apart; with three, the old rule would accept (3 of 5 lacking runs pass) and this rule rejects
    rows += [_run(f"t{i}", "v1", 1.0, list(cand)) for i in range(6)]
    rows += [_run(f"t{i}", "fail-arm", 0.0, ["inspect"]) for i in range(6)]  # other arms do count as evidence
    res = gate(rows, "v0", "v1", n_resamples=2000)
    assert not res["accept"]
    assert not res["checks"]["required_steps"]["ok"]


@pytest.mark.parametrize("text, labels", [
    ("cat f | sort | uniq -c", []),  # a read through filters is no step
    ("pytest -q | grep FAILED", ["test"]),  # a filter after a labelled stage adds nothing
    ("pytest -q 2>&1 | tee /tmp/out.log", ["test"]),  # a tee after a labelled stage adds nothing, as a redirect
    ("head x | tee y", ["author"]),  # nothing labelled before the tee: it writes
    ("x=$(cat log | pytest)", ["test"]),  # a pipe inside a substitution is not split
    ("`cat log | pytest`", ["test"]),
    ("grep foo\\|bar file", ["inspect"]),  # an escaped bar is not a pipe
    ("sed -n '/x/w out.txt' in", ["author"]),  # sed's w after an address writes
    ("sed -n 's/a/b/w out.txt' in", ["author"]),  # and in an s flag
    ("sed -n '/=>/p' src.js", []),  # a quoted > is not a redirect
    ("less -i file", []),  # -i is not in-place for less
    ("nl -ba -i 2 file", []),  # nor for nl
    ("head -n 5 'my w file'", []),  # a quoted w is not a write
    ("cat x > out", ["author"]),
])
def test_pipeline_and_read_write_labels(text, labels):
    assert command_labels(text) == labels


def test_a_reward_too_large_for_a_float_is_refused(tmp_path):
    from dokimi.commands.trace_graph import load_manifest
    from dokimi.files import InputError

    ev = tmp_path / "e.jsonl"
    ev.write_text('{"kind":"command","text":"pytest -q","rc":0}\n', encoding="utf-8")
    m = tmp_path / "m.json"
    m.write_text(json.dumps([{"task": "t", "arm": "v0", "reward": 10 ** 400, "events": "e.jsonl"}]), encoding="utf-8")
    with pytest.raises(InputError, match="reward"):
        load_manifest(m)


@pytest.mark.parametrize("text, labels", [
    ("grep -rl foo src | xargs sed -i 's/a/b/'", ["inspect", "author"]),  # a writer after a search is still an author step
    ("find . -name '*.pyc' | xargs rm -f", ["inspect", "author"]),  # the writer after the search is kept
    ("git diff | patch -p1", ["inspect", "author"]),
    ("cat f | jq .x | tee out.json", ["author"]),  # tee after a filter, with nothing that did work, writes
    ("pytest -q | tee log", ["test"]),  # a tee after real work logs it
    ("sed 's/a/b/w out.txt' in", ["author"]),  # sed without -n, w in an s flag
    ("sed -n 's/a/b/gw out.txt' in", ["author"]),
    ("sed -n 's/a/b/pw out.txt' in", ["author"]),
    ("sed -E -i 's/a/b/' f", ["author"]),
    ("sed -n 's/x/y/p' 'my -i file'", []),  # a quoted -i in a file name is not in-place
    ("sed -n '/a w b/p' notes.md", []),  # a w in an address is not a command
    ("echo \"$(\" | pytest", ["test"]),  # a quoted $( opens no substitution
    ("grep -rn '$(' src | tee report.txt", ["inspect", "author"]),
    ("cat x\\\\|pytest", ["test"]),  # an escaped backslash does not escape the pipe
])
def test_pipeline_and_sed_write_labels(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize("text, labels", [
    ("pytest |& tee log", ["test"]),  # ``|&`` leaves ``&`` at the start of the tee stage
    ("echo a\\|pytest", []),  # an escaped bar is not a pipe: one echo, which is noise
    ("grep -rl foo . | xargs sed -E -i 's/x/y/'", ["inspect", "author"]),  # sed behind a wrapper
    ("grep -rl foo . | xargs sed -n 'w out'", ["inspect", "author"]),
    ("/usr/bin/sed -E -i 's/a/b/' f", ["author"]),
    ("sed -n '/x/!w out' in", ["author"]),  # ``!`` before w
    ("sed -n 's/a/b/iw out' in", ["author"]),  # an s flag before w
    ("sed -E -n '1,20p' f", []),  # a pure read with a short option before -n
])
def test_wrapped_sed_and_pipe_edge_labels(text, labels):
    assert command_labels(text) == labels


@pytest.mark.parametrize(("command", "writes"), [
    ("sed -i 's/a/b/' f", True),
    ("sed -ie 's/a/b/' f", True),        # in-place inside a cluster that also takes a script
    ("sed -n -e 's/a/b/w out' f", True),  # a w command in a script given with -e
    ("sed -ni 's/a/b/' f", True),
    ("sed --in-place=.bak 's/a/b/' f", True),
    ("sed -n 's/a/b/p' f", False),
    ("sed -e 's/a/b/' f", False),
    ("sed 's/a/b/' f", False),
    ("sed -f script.sed f", False),      # the script file's text is not read
])
def test_sed_writes_reads_option_clusters(command, writes):
    assert sed_writes(command) is writes


@pytest.mark.parametrize(("part", "label"), [
    ("grep -rn pytest setup.cfg", "inspect"),   # a lookup names the runner; it does not run it
    ("which pytest", "inspect"),
    ("grep -n 'make test' Makefile", "inspect"),
    ("if pytest -q", "test"),                    # a condition is a command
    ("while pytest -q", "test"),
    ("elif pytest -q", "test"),
    ("until make check", "test"),
    ("make -C build test", "test"),              # options that take a value
    ("make -f Makefile.ci test", "test"),
    ("make -j8 test", "test"),
    ("make -C build", "build"),
])
def test_phase_of_runs_only_the_command_word(part, label):
    assert phase_of(part) == label


def test_a_task_with_no_passing_baseline_run_is_refused():
    rows = [
        {"task": "t1", "arm": "v0", "reward": 0.0, "path": ["inspect", "test"]},
        {"task": "t1", "arm": "v1", "reward": 0.0, "path": ["inspect"]},
    ]
    with pytest.raises(ValueError, match="no run of baseline 'v0' reaches reward 1"):
        required(rows, "v0", always=frozenset({"test"}))


@pytest.mark.parametrize(("part", "label"), [
    ("if [ -f x ]", None),                       # guards and loop plumbing carry no step
    ("[[ -n $X ]]", None),
    ("while read line", None),
    ("then", None),
    ("do", None),
])
def test_phase_of_drops_guards_and_loop_plumbing(part, label):
    assert phase_of(part) == label


@pytest.mark.parametrize(("text", "labels"), [
    ("ls `pytest -q`", ["test", "inspect"]),           # a command run inside another is still a step
    ("diff <(pytest a) <(pytest b)", ["test", "test", "inspect"]),
    ("[ $(pytest -q) ]", ["test"]),                    # a guard around a run keeps the run
    ("test $(pytest -q)", ["test"]),
    ("read x < <(pytest)", ["test"]),
    ('ls "$(pytest -q)"', ["test", "inspect"]),        # a double-quoted substitution runs too
    ("grep -rn pytest $(git ls-files)", ["inspect", "inspect"]),  # the grep names pytest, it does not run it
    ("ls $(which pytest)", ["inspect", "inspect"]),
    ("echo '$(pytest -q)'", []),                       # a single-quoted span runs nothing; echo is no step
])
def test_substitutions_are_labelled_as_commands_of_their_own(text, labels):
    assert command_labels(text) == labels


def test_a_task_the_baseline_never_ran_is_skipped_not_refused():
    rows = [
        {"task": "t1", "arm": "v0", "reward": 1.0, "path": ["inspect", "test"]},
        {"task": "t1", "arm": "v1", "reward": 1.0, "path": ["inspect", "test"]},
        {"task": "t2", "arm": "v1", "reward": 1.0, "path": ["inspect"]},  # no v0 run on t2
    ]
    req = required(rows, "v0", always=frozenset({"test"}))
    assert set(req.steps) == {"t1"}


def test_a_candidate_run_on_a_task_the_baseline_always_fails_is_refused():
    rows = [
        {"task": "t1", "arm": "v0", "reward": 1.0, "path": ["inspect", "test"]},
        {"task": "t2", "arm": "v0", "reward": 0.0, "path": ["inspect"]},
        {"task": "t2", "arm": "v1", "reward": 1.0, "path": ["inspect", "test"]},  # the candidate ran t2
    ]
    with pytest.raises(ValueError, match="no run of baseline 'v0' reaches reward 1"):
        gate(rows, "v0", "v1", n_resamples=200)


def test_a_task_the_candidate_never_ran_does_not_refuse_the_gate():
    rows = [
        {"task": "t1", "arm": "v0", "reward": 1.0, "path": ["inspect", "test"]},
        {"task": "t1", "arm": "v1", "reward": 1.0, "path": ["inspect", "test"]},
        {"task": "t2", "arm": "v0", "reward": 0.0, "path": ["inspect"]},  # the baseline fails t2; the candidate did not run it
        {"task": "t3", "arm": "v0", "reward": 1.0, "path": ["inspect", "test"]},
        {"task": "t3", "arm": "v1", "reward": 1.0, "path": ["inspect", "test"]},
    ]
    res = gate(rows, "v0", "v1", n_resamples=200)
    assert set(res["per_task"]) == {"t1", "t3"}


@pytest.mark.parametrize(("text", "labels"), [
    ('echo $(echo ")"; pytest -q)', ["test"]),                 # a quoted ")" does not close the substitution
    ('x=$(python -c "print(\')\')")', ["run"]),                 # nor does one inside a nested quote
    ("[ $((n % 2)) -eq 0 ] && pytest -q", ["test"]),           # arithmetic runs nothing and names no step
    ('echo "$(" | pytest', ["test"]),                           # an unclosed substitution stays literal
    ('COMMIT_MSG="fix pytest" git commit -m x', ["other"]),    # a quoted value with a space is one prefix word
    ('GREP_OPTS="-r pytest" grep x f', ["inspect"]),
    ("x=1 pytest -q", ["test"]),
    ("echo $(( $(pytest -q) + 1 ))", ["test"]),                # a substitution inside arithmetic still runs
    ("echo $(( <(pytest -q) ))", []),                          # bash rejects <( inside arithmetic: nothing runs
])
def test_quotes_and_arithmetic_do_not_hide_or_invent_steps(text, labels):
    assert command_labels(text) == labels
