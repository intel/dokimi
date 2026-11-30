# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The harness of the CLI fault contract (tests/cli_faults.py and its helpers) checked on its own."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from dokimi.repos.manifest import parse_manifest
from tests import cli_faults
from tests import test_cli_fault_contract as contract

CASES = {case.id: case for case in contract.CASES}


def _symlink(link: Path, target: str) -> None:
    """A symlink, or a skipped test where the platform does not allow one."""
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"no symlink here: {exc}")


def _case(case_id: str) -> cli_faults.Case:
    return CASES[case_id]


def test_a_malformed_allowlist_row_is_named_with_its_line(tmp_path):
    path = tmp_path / "rows.txt"
    path.write_text("# a comment\nrepo scan | source | missing | exit | fails\nrepo scan | source | empty\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"rows\.txt:3: expected `command \| parameter \| fault \| kinds \| reason`"):
        contract.load_allowlist(path)


def test_an_unknown_kind_is_named_with_its_line(tmp_path):
    path = tmp_path / "rows.txt"
    path.write_text("repo scan | source | missing | exit,oops | fails\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"rows\.txt:1: unknown kinds \['oops'\]"):
        contract.load_allowlist(path)


def test_the_kinds_of_a_row_are_read_apart_from_its_reason(tmp_path):
    path = tmp_path / "rows.txt"
    path.write_text("repo scan | source | missing | exit,traceback | exit 5 | with a bar\nrepo scan | * | good | - | x\n", encoding="utf-8")
    assert contract.load_kinds(path) == {"repo scan | source | missing": frozenset({"exit", "traceback"}),
                                         "repo scan | * | good": frozenset()}
    assert contract.load_allowlist(path)["repo scan | source | missing"] == "exit 5 | with a bar"


def test_a_failure_of_another_kind_than_the_row_expects_is_told_apart():
    case = _case("repo hits judge | --labels | missing")
    result = contract.Result(0, "Traceback\nValueError: x", ["_eval/lock"], 0)
    kinds = {kind for kind, _ in contract.problem_kinds(case, result)}
    assert kinds == {"exit", "traceback", "left"}
    assert contract.problems(case, result) == [what for _, what in contract.problem_kinds(case, result)]


def test_an_indented_comment_and_a_blank_line_are_not_rows(tmp_path):
    path = tmp_path / "rows.txt"
    path.write_text("   # indented comment\n\n\t\nrepo scan | source | missing | exit | fails\n", encoding="utf-8")
    assert contract.load_allowlist(path) == {"repo scan | source | missing": "fails"}


def test_the_allowlist_file_is_parsed_once(tmp_path):
    path = tmp_path / "rows.txt"
    path.write_text("repo scan | source | missing | exit | fails\n", encoding="utf-8")
    first = contract.load_allowlist(path)
    path.write_text("", encoding="utf-8")  # a second read would see no rows
    assert contract.load_allowlist(path) == first


def test_git_is_on_the_path_on_windows_too(tmp_path, monkeypatch):
    monkeypatch.setattr(contract.shutil, "which", lambda name: "C:/Git/cmd/git.exe")
    assert contract._git_only_path(tmp_path / "bin", windows=True) == str(Path("C:/Git/cmd"))
    assert not (tmp_path / "bin").exists()


def test_git_is_the_only_thing_on_the_path_elsewhere(tmp_path, monkeypatch):
    monkeypatch.setattr(contract.shutil, "which", lambda name: "/opt/tools/git")
    try:
        path = contract._git_only_path(tmp_path / "bin", windows=False)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"no symlink here: {exc}")
    assert path == str(tmp_path / "bin")
    assert os.readlink(tmp_path / "bin" / "git") == "/opt/tools/git"


@pytest.mark.skipif(os.name == "nt", reason="modes are not enforced on Windows")
def test_unlock_gives_files_and_directories_their_usual_modes(tmp_path):
    (tmp_path / "locked.json").write_text("{}", encoding="utf-8")
    (tmp_path / "readonly").mkdir()
    (tmp_path / "locked.json").chmod(0)
    (tmp_path / "readonly").chmod(0o555)
    cli_faults.unlock(tmp_path)
    assert stat.S_IMODE((tmp_path / "locked.json").stat().st_mode) == 0o644
    assert stat.S_IMODE((tmp_path / "readonly").stat().st_mode) == 0o755


def test_a_converter_that_makes_a_path_of_its_text_is_still_a_path_parameter():
    keys = {(c.param.command, c.param.key) for c in contract.CASES}
    assert ("skill routing", "artifact") in keys
    assert ("skill routing", "--competitors") in keys
    assert ("skill routing", "--reps") not in keys  # a scalar converter is not


def test_an_overwrite_a_removal_and_a_new_file_all_count_as_changes(tmp_path):
    (tmp_path / "kept.json").write_text("one", encoding="utf-8")
    (tmp_path / "gone.json").write_text("two", encoding="utf-8")
    _symlink(tmp_path / "link", "kept.json")
    before = cli_faults.tree(tmp_path)
    (tmp_path / "kept.json").write_text("one", encoding="utf-8")  # the same bytes, written again
    os.utime(tmp_path / "kept.json", ns=(1, 1))
    (tmp_path / "gone.json").unlink()
    (tmp_path / "link").unlink()
    _symlink(tmp_path / "link", "elsewhere")
    (tmp_path / "new.json").write_text("{}", encoding="utf-8")
    assert cli_faults.changes(before, cli_faults.tree(tmp_path)) == [
        "new.json", "removed gone.json", "changed kept.json", "changed link"]
    assert cli_faults.changes(before, before) == []


def test_a_string_exit_is_printed_as_the_interpreter_would(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("catalog check | --tasks-subdir | missing")
    messages = iter(["first refusal", "second refusal"])

    def main():
        raise SystemExit(next(messages))

    monkeypatch.setattr(contract.cli, "main", main)
    first = contract.run_case(case, tmp_path / "a", monkeypatch, capsys, fake_llm)
    second = contract.run_case(case, tmp_path / "b", monkeypatch, capsys, fake_llm)
    assert (first.code, first.err.strip()) == (1, "first refusal")
    assert contract._answer(first, tmp_path / "a") != contract._answer(second, tmp_path / "b")


def test_cut_short_json_that_reaches_a_model_call_is_a_problem():
    case = _case("repo hits judge | --labels | truncated-json")
    found = contract.problems(case, contract.Result(2, "", [], 1))
    assert found and "cut short" in found[0]
    assert contract.problems(case, contract.Result(2, "", [], 0)) == []
    shape = _case("repo hits judge | --labels | json-list")
    assert contract.problems(shape, contract.Result(0, "", [], 1)) == []


def test_a_root_relative_path_is_built_under_the_root_the_command_gets(tmp_path):
    param = _case("catalog check | --tasks-subdir | missing").param
    assert param.under == cli_faults.ROOT_DIR
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    operand = {}
    for fault in ("not-a-directory", "dangling-link", "link-out-of-root", "dotdot", "unreadable"):
        case = _case(f"catalog check | --tasks-subdir | {fault}")
        try:
            operand[fault] = root / cli_faults.ROOT_DIR / cli_faults.build(case, root, outside)
        except cli_faults.Unbuildable:
            continue
    assert operand["not-a-directory"].is_file()
    if "dangling-link" in operand:
        assert operand["dangling-link"].is_symlink() and not operand["dangling-link"].exists()
    if "link-out-of-root" in operand:
        assert operand["link-out-of-root"].resolve() == (outside / "dir").resolve()
    assert operand["dotdot"].resolve() == (outside / "dir").resolve()
    if "unreadable" in operand:
        assert stat.S_IMODE(operand["unreadable"].stat().st_mode) == 0
        cli_faults.unlock(root)


def test_an_escape_is_valid_input_where_a_root_confines_it_and_malformed_elsewhere(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    confined = cli_faults.build(_case("repo scan | --manifest | absolute"), root, outside)
    parse_manifest(json.loads(Path(confined).read_text(encoding="utf-8")))  # the reader accepts it: only the root can refuse
    other = cli_faults.build(_case("baseline save | --from-eval | absolute"), root, outside)
    with pytest.raises(ValueError):
        json.loads(Path(other).read_text(encoding="utf-8"))
    directory = cli_faults.build(_case("catalog check | --tasks-subdir | absolute"), root, outside)
    assert (Path(directory) / "demo-skill" / "SKILL.md").is_file()


def test_a_skill_file_fault_is_a_file_called_skill_md(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    for fault in ("invalid-utf8", "empty", "json-list", "truncated-json", "dangling-link"):
        try:
            value = cli_faults.build(_case(f"skill novelty analyze | --artifact | {fault}"), root, outside)
        except cli_faults.Unbuildable:
            continue
        assert Path(value).name == "SKILL.md", fault
    bad = root / cli_faults.build(_case("skill novelty analyze | --artifact | invalid-utf8"), root, outside)
    with pytest.raises(UnicodeDecodeError):
        bad.read_text(encoding="utf-8")
    good = cli_faults.build(cli_faults.Case(_case("skill novelty analyze | --artifact | empty").param, cli_faults.GOOD),
                            root, outside)
    assert (root / good / "SKILL.md").is_file()


def test_a_run_that_changed_files_is_reached_even_if_answered_like_the_control(tmp_path):
    case = _case("baseline save | --from-eval | missing")
    changed = contract.Result(2, "invalid filler", ["changed fixture.json"], 0)
    assert contract.reached(case, changed, tmp_path, (2, "invalid filler"))
    assert not contract.reached(case, contract.Result(2, "invalid filler", [], 0), tmp_path, (2, "invalid filler"))


def test_cut_short_json_that_gets_a_model_call_is_reached_even_if_answered_like_the_control(tmp_path):
    case = _case("answers generate | --questions | truncated-json")
    same = contract.Result(0, "", [], 1)
    assert contract.reached(case, same, tmp_path, (0, ""))
    assert not contract.reached(_case("answers generate | --questions | json-list"), same, tmp_path, (0, ""))


@pytest.mark.parametrize("command", ["repo run", "eval check"])
def test_a_named_cache_is_an_output_directory_with_an_unwritable_parent_case(command):
    param = _case(f"{command} | --cache | unwritable-parent").param
    assert (param.role, param.prefix) == ("output-dir", "c=")
    assert cli_faults.Case(param, cli_faults.GOOD).param.role == "output-dir"


def _run_with(monkeypatch, case, crash: str, tmp_path, capsys, fake_llm):
    """The contract test for ``case``, its control answered cleanly and the case itself ending in ``crash``."""
    results = iter([contract.Result(0, "", [], 0), contract.Result(5, crash, [], 1)])
    monkeypatch.setattr(contract, "run_case", lambda *a, **k: next(results))
    monkeypatch.setattr(contract, "_CONTROLS", {})  # a fresh cache, put back at teardown: the fabricated control must not outlive this run
    contract.test_a_hostile_path_is_refused_cleanly(case, tmp_path, monkeypatch, capsys, fake_llm)


def test_a_shape_that_crashes_after_a_model_call_is_not_skipped(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("repo hits judge | --labels | json-list")
    with pytest.raises(AssertionError, match="traceback"):
        _run_with(monkeypatch, case, "Traceback (most recent call last):\nValueError: boom\n", tmp_path, capsys, fake_llm)


def test_a_crash_on_a_non_shape_fault_after_a_model_call_is_not_skipped(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("skill novelty analyze | --artifact | empty")
    with pytest.raises(AssertionError, match="traceback"):
        _run_with(monkeypatch, case, "Traceback (most recent call last):\nValueError: boom\n", tmp_path, capsys, fake_llm)


def test_a_file_changed_after_a_model_call_on_a_non_shape_fault_is_not_skipped():
    case = _case("skill novelty analyze | --artifact | empty")
    result = contract.Result(2, "", ["changed fixture.json"], 1)
    assert not contract._accepted_as_input(case, result)
    assert contract._accepted_as_input(case, contract.Result(0, "", [], 1))


@pytest.mark.skipif(os.name == "nt", reason="chmod on Windows only toggles the read-only flag")
def test_a_chmod_of_an_existing_file_or_directory_counts_as_a_change(tmp_path):
    old_umask = os.umask(0o077)  # the modes below must not depend on the umask of whoever runs this
    try:
        (tmp_path / "a.json").write_text("{}", encoding="utf-8")
        (tmp_path / "d").mkdir()
    finally:
        os.umask(old_umask)
    (tmp_path / "a.json").chmod(0o644)
    (tmp_path / "d").chmod(0o755)
    before = cli_faults.tree(tmp_path)
    (tmp_path / "a.json").chmod(0o600)
    (tmp_path / "d").chmod(0o700)
    assert cli_faults.changes(before, cli_faults.tree(tmp_path)) == ["changed a.json", "changed d"]


def test_a_mode_the_command_sets_is_reported_before_the_modes_are_given_back(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("repo hits judge | --labels | empty")

    def main():
        (tmp_path / "root" / "empty.json").chmod(0o000)
        raise SystemExit(2)

    monkeypatch.setattr(contract.cli, "main", main)
    result = contract.run_case(case, tmp_path, monkeypatch, capsys, fake_llm)
    assert result.left == ["changed empty.json"], result.left


def test_a_shape_that_only_hits_the_unscripted_fake_is_skipped(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("repo hits judge | --labels | json-list")
    with pytest.raises(pytest.skip.Exception):
        _run_with(monkeypatch, case, f"Traceback\nAssertionError: {contract.UNSCRIPTED} to x\n", tmp_path, capsys, fake_llm)


def test_a_write_under_the_redirected_home_is_reported_as_left_behind(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("repo hits judge | --labels | missing")

    def main():
        (Path(os.environ["HOME"]) / "left.json").write_text("{}", encoding="utf-8")
        raise SystemExit(2)

    monkeypatch.setattr(contract.cli, "main", main)
    result = contract.run_case(case, tmp_path / "a", monkeypatch, capsys, fake_llm)
    assert any("left.json" in path for path in result.left)
    assert any("left behind" in line for line in contract.problems(case, result))


@pytest.mark.parametrize("code", [0, 2])
@pytest.mark.parametrize("fault", ["absolute", "dotdot", "link-out-of-root"])
def test_a_confined_escape_that_gets_a_model_call_breaks_the_contract(fault, code, tmp_path, monkeypatch, capsys, fake_llm):
    case = _case(f"repo scan | --manifest | {fault}")
    assert case.param.confined
    result = contract.Result(code, "", [], 1)
    assert any("model call" in line for line in contract.problems(case, result))
    assert contract.reached(case, result, tmp_path, (0, ""))
    results = iter([contract.Result(0, "", [], 0), result])
    monkeypatch.setattr(contract, "run_case", lambda *a, **k: next(results))
    monkeypatch.setattr(contract, "_CONTROLS", {})
    with pytest.raises(AssertionError, match="model call"):
        contract.test_a_hostile_path_is_refused_cleanly(case, tmp_path, monkeypatch, capsys, fake_llm)


def test_a_shape_self_test_leaves_the_control_cache_as_it_found_it(tmp_path, monkeypatch, capsys, fake_llm):
    case = _case("repo hits judge | --labels | json-list")
    before = dict(contract._CONTROLS)
    with pytest.raises(pytest.skip.Exception):
        with monkeypatch.context() as patch:
            _run_with(patch, case, f"Traceback\nAssertionError: {contract.UNSCRIPTED} to x\n", tmp_path, capsys, fake_llm)
    assert contract._CONTROLS == before
