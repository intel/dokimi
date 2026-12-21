# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""#1294: every CLI path parameter holds to ``docs/quickstart.md`` ("Exit codes") on a bad path.

A missing, unreadable or malformed input file, or an output file that cannot be written, is a bad
invocation (exit 2); a crash is exit 5. The cases come from ``cli.build_parser()`` (see
``tests/cli_faults.py``), so a new command or option is covered with no new test. Each case runs
in-process as ``cli.main`` runs it, offline: provider keys unset, every model call to a recording
fake, ``PATH`` holding only ``git``. A command must exit with the code the quickstart gives, print
no traceback, leave nothing behind, and make no model call before it refuses a path it cannot read.

The failures known today are rows of ``tests/data/cli_fault_allowlist.txt``; a row is added only for a case that
a better good value made the contract reach (#1976), and is deleted when the command is fixed.
A case the command answers in the same words as a good value, the path it was given aside, is skipped as not
reached, never passed (#1961): a command that refuses the good value by its name never read the bad file.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

import pytest

from tests import cli_faults as faults
from tests.cli_faults import Case, Param, Result


def _importable(module: str) -> bool:
    """Whether ``module`` can be imported; a dotted name whose parent package is missing cannot."""
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def _load_allowlist(path: Path) -> list[tuple[str, str, str, str, str]]:
    """Rows ``(command, parameter, fault, reason, interpreter_gate)``; ``#`` starts a comment line.

    A reason starting ``python <3.14:`` or ``python >=3.14:`` applies on those interpreters only, and one
    starting ``without <module>:`` only while that module cannot be imported (an optional extra): a row
    for the other side is returned with the gate ``off``.
    """
    rows = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        command, name, fault, reason = (part.strip() for part in raw.split("|", 3))
        gate = "on"
        match = re.match(r"python (<|>=)3\.14:", reason)
        if match and (sys.version_info >= (3, 14)) != (match.group(1) == ">="):
            gate = "off"
        extra = re.match(r"without ([A-Za-z_][\w.]*):", reason)
        if extra and _importable(extra.group(1)):
            gate = "off"
        rows.append((command, name, fault, reason, gate))
    return rows


def _load_unreached(path: Path) -> dict[str, str]:
    """``command | parameter`` -> what refuses first, from the rows ``command | parameter | reason`` of ``path``.

    A row without the three parts, or a parameter given twice, raises ``ValueError`` naming the line (#1976).
    """
    rows: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        parts = [part.strip() for part in raw.split("|", 2)]
        if len(parts) != 3 or not all(parts):
            raise ValueError(f"{path.name}:{number}: expected `command | parameter | reason`, got {raw!r}")
        key = f"{parts[0]} | {parts[1]}"
        if key in rows:
            raise ValueError(f"{path.name}:{number}: `{key}` is listed twice")
        rows[key] = parts[2]
    return rows


ALLOWLIST = Path(__file__).parent / "data" / "cli_fault_allowlist.txt"
PARAMS = faults.path_params()
ROWS = _load_allowlist(ALLOWLIST)


def _possible_cases(param: Param) -> set[str]:
    """The case ids of ``param`` on any platform: a row for a case this platform drops is not stale."""
    saved = faults.MODES_ENFORCED, faults.SYMLINKS_WORK
    faults.MODES_ENFORCED = faults.SYMLINKS_WORK = True
    try:
        return {c.id for c in faults.cases(param)}
    finally:
        faults.MODES_ENFORCED, faults.SYMLINKS_WORK = saved


@cache
def _possible() -> set[str]:
    return {i for ps in PARAMS.values() for p in ps for i in _possible_cases(p)}


def _check_param(command: str, param: Param, rows: dict) -> tuple[list[str], bool]:
    """The problems of one parameter, and whether any of its cases was reached."""
    problems: list[str] = []
    reached_any = False
    good = faults.run(command, None, param)
    crashed = "Traceback (most recent call last)" in good.err
    good_row = rows.get((command, param.name, "good"))
    if good_row and good_row[1] != "on":
        good_row = None  # an inactive row is no exemption
    if crashed and not good_row:
        problems.append(f"{command} | {param.name} | good | a good value crashes: "
                        f"{faults.fault_of(Case(param, 'good', True), good)}")
    elif good_row and not crashed:
        problems.append(f"{command} | {param.name} | good: a good value no longer crashes, delete its row")
    for case in faults.cases(param):
        row = rows.get((command, param.name, case.fault))
        known = row if row and row[1] == "on" else None
        result = faults.run(command, case)
        if not faults.reached(result, good):
            if known:
                problems.append(f"{case.id}: the row is not reached (same answer as a good value), delete it")
            continue
        reached_any = True
        fault = faults.fault_of(case, result)
        if fault and not known:
            problems.append(f"{case.id}: {fault}")
        elif not fault and known:
            problems.append(f"{case.id}: the case passes now, delete its row in tests/data/cli_fault_allowlist.txt")
    return problems, reached_any


def _problems(command: str) -> list[str]:
    """Every break of the contract by ``command``, as a message that says how to fix it."""
    rows = {(c, n, f): (reason, gate) for c, n, f, reason, gate in ROWS if c == command}
    problems: list[str] = []
    reached_any = False
    for param in PARAMS[command]:
        found, reached = _check_param(command, param, rows)
        problems += found
        reached_any = reached_any or reached
    _reason, gate = rows.get((command, "*", "unreached"), ("", "off"))
    unreached = gate == "on"  # an inactive row (an extra now installed, another interpreter) is no exemption
    if reached_any and unreached:
        problems.append(f"{command} | * | unreached: a path parameter is reached now, delete the row")
    if not reached_any and not unreached:
        problems.append(f"{command}: no path parameter is reached; add a filler to FILLERS in tests/cli_faults.py "
                        f"or a `{command} | * | unreached | why` row")
    return problems


@pytest.mark.parametrize("command", sorted(PARAMS))
def test_a_bad_path_is_refused_as_the_quickstart_says(command):
    """#1294: exit 2, no traceback, nothing left behind, no model call before the refusal."""
    problems = _problems(command)
    assert not problems, "\n" + "\n".join(problems)


def test_every_row_of_the_allowlist_names_a_command_and_a_case():
    """#1294: a row for a command, parameter or fault that no longer exists is stale."""
    stale = []
    for command, name, fault, _reason, _gate in ROWS:
        if command not in PARAMS:
            stale.append(f"{command} | {name} | {fault}: no command with a path parameter of that name")
        elif name == "*":
            if fault != "unreached":
                stale.append(f"{command} | * | {fault}: a `*` row says `unreached`")
        elif f"{command} | {name} | {fault}" not in _possible() and fault != "good":
            stale.append(f"{command} | {name} | {fault}: no such case")
        elif fault == "good" and name not in {p.name for p in PARAMS[command]}:
            stale.append(f"{command} | {name} | good: no such parameter")
    assert not stale, "\n" + "\n".join(stale)


def test_the_names_kept_by_hand_still_name_a_command_and_an_option():
    """#1294: the fillers, paths that are not paths, roles, confined options and own exit codes live in
    tests/cli_faults.py; a rename of a command or option fails here, on the pull request that renames it."""
    known = faults.commands()
    stale = []
    for table in (faults.FILLERS, faults.ROLES, faults.GOOD_CONTENT, faults.GOOD_TREE):
        stale += [f"{c} {o}" for (c, o) in table if c not in known or o not in faults.options_of(c)]
    for pair in (*faults.NOT_PATHS, *faults.CONFINED, *faults.PATHS):
        if pair[0] not in known or pair[1] not in faults.options_of(pair[0]):
            stale.append(" ".join(pair))
    stale += [c for c in (*faults.OWN_CODES, *faults.DOCUMENTED) if c not in known]
    assert not stale, f"no such command or option: {stale}"


def test_the_commands_the_docs_name_most_often_reach_a_path_parameter():
    """#1294: a documented command with only unreached rows would hide a bad path from the contract."""
    unreached = {c for c, name, _f, _r, _g in ROWS if name == "*"}
    assert not [c for c in faults.DOCUMENTED if c not in PARAMS or c in unreached]


def test_a_case_is_made_for_each_role(monkeypatch):
    """#1294: a file reader gets the file faults, a directory reader the directory ones, a writer its own."""
    monkeypatch.setattr(faults, "SYMLINKS_WORK", True)
    monkeypatch.setattr(faults, "MODES_ENFORCED", True)
    def faults_of(role: str, *, structured: bool = False, confined: bool = False) -> list[str]:
        return [c.fault for c in faults.cases(Param("c", "--p", False, role, structured, confined))]

    reader = faults_of("file-reader")
    assert {"missing", "directory", "dangling-link", "link-out-of-root", "dotdot", "absolute"} <= set(reader)
    assert "empty" not in reader and "empty" in faults_of("file-reader", structured=True)
    assert "directory" not in faults_of("dir-reader") and "not-a-directory" in faults_of("dir-reader")
    assert "dotdot" not in faults_of("dir-reader") and "dotdot" in faults_of("dir-reader", confined=True)
    assert set(faults_of("file-writer")) <= {"directory", "unwritable-parent"}
    assert set(faults_of("dir-writer")) <= {"not-a-directory", "unwritable-parent"}


_CASE = Case(Param("repo scan", "source", True, "dir-reader", False, False), "missing", True)


@pytest.mark.parametrize(("result", "expected"), [
    (Result(2, "", "Error: no such directory\n", 0, []), ""),
    (Result(5, "", "Traceback (most recent call last):\nOSError: boom\n", 0, []), "exit 5 with a traceback (OSError: boom)"),
    (Result(0, "", "", 0, []), "exit 0, nothing on stderr"),
    (Result(0, "", "warning\n", 0, []), "exit 0"),
    (Result(1, "", "Error\n", 1, []), "exit 1 after a model call"),
    (Result(2, "", "Error\n", 1, []), "a model call before the refusal"),
    (Result(2, "", "Error\n", 0, ["root/out.json"]), "exit 2 but leaves root/out.json behind"),
])
def test_the_judge_names_what_broke_the_contract(result, expected):
    """#1294: each break of the contract is named, and a clean refusal is not."""
    assert faults.fault_of(_CASE, result) == expected


def test_a_shape_that_may_be_accepted_may_not_crash():
    """#1294: a JSON list, `null` or string may be accepted or refused, never crash the command."""
    lenient = Case(Param("repo scan", "--x", False, "file-reader", True, False), "json-list", False)
    assert faults.fault_of(lenient, Result(0, "", "", 0, [])) == ""
    assert faults.fault_of(lenient, Result(2, "", "Error\n", 0, [])) == ""
    assert faults.fault_of(lenient, Result(5, "", "Traceback (most recent call last):\nKeyError: 'a'\n", 0, [])).startswith("exit 5")


def test_a_command_with_its_own_exit_codes_may_exit_1():
    """#1294: `repo run` and `eval check` also exit 1 on an input refusal (docs/quickstart.md)."""
    own = Case(Param("repo run", "--manifest", False, "file-reader", False, False), "missing", True)
    assert faults.fault_of(own, Result(1, "", "✗ no manifest\n", 0, [])) == ""
    assert faults.fault_of(_CASE, Result(1, "", "✗\n", 0, [])) == "exit 1"


def test_a_row_for_the_other_side_of_python_3_14_is_off(tmp_path):
    """#1294: `python <3.14:` and `python >=3.14:` rows apply on those interpreters only."""
    path = tmp_path / "rows.txt"
    path.write_text("a | b | missing | python <3.14: x\nc | d | missing | python >=3.14: y\ne | f | missing | z\n",
                    encoding="utf-8")
    gates = {row[0]: row[4] for row in _load_allowlist(path)}
    assert sorted(gates.values()) == ["off", "on", "on"] and gates["e"] == "on" and gates["a"] != gates["c"]


def test_a_without_row_is_off_once_its_module_imports(tmp_path):
    """A `without <module>:` row (an optional extra) applies only while the module cannot be imported, so the
    newest-deps run that installs the extra holds the command to the contract instead of failing on a stale row."""
    path = tmp_path / "rows.txt"
    path.write_text("a | * | unreached | without json: x\nb | * | unreached | without no_such_module_xyz: y\n"
                    "c | * | unreached | needs json: z\n"
                    "d | * | unreached | without no_such_package_xyz.sub: w\n", encoding="utf-8")
    gates = {row[0]: row[4] for row in _load_allowlist(path)}
    # A dotted module under a missing package is not importable, and parsing it does not raise.
    assert gates == {"a": "off", "b": "on", "c": "on", "d": "on"}


def test_the_ragas_row_follows_whether_the_extra_is_installed():
    """The ragas row is on exactly when its extra is missing (the locked PR run), off when installed."""
    import importlib.util

    gates = {c: gate for c, name, _f, _r, gate in ROWS if name == "*"}
    assert gates["eval score ragas"] == ("off" if importlib.util.find_spec("ragas") else "on")


def test_eval_score_reference_is_held_to_the_contract():
    """#1294: a file parameter named only by its JSON help (`--answers`, `--questions`, `-o`) is found."""
    names = {p.name for p in PARAMS.get("eval score reference", [])}
    assert {"--answers", "--questions", "-o"} <= names


@pytest.mark.parametrize("command", ["report eval", "report generate"])
def test_a_command_with_a_filler_refused_first_reaches_each_of_its_path_parameters(command):
    """#1294: a filler `{}` for `--eval` is refused first ("holds no evaluations"), hiding the other parameters."""
    unreached = []
    for param in PARAMS[command]:
        good = faults.run(command, None, param)
        if not any(faults.reached(faults.run(command, c), good) for c in faults.cases(param)):
            unreached.append(param.name)
    assert not unreached, unreached


def test_trace_consistency_is_held_to_the_contract():
    """#1294: a file named by its `JSON` or `YAML` metavar, or by an operand `traces`, is a path parameter."""
    names = {p.name for p in PARAMS.get("trace consistency", [])}
    assert {"--outcomes", "--contract"} <= names


UNREACHED_PARAMS = Path(__file__).parent / "data" / "cli_fault_unreached_params.txt"


def _exempt_commands(rows) -> set[str]:
    """The commands with an active `*` row: it says why none of their parameters is reached."""
    return {c for c, name, _f, _r, gate in rows if name == "*" and gate == "on"}


def test_an_inactive_wildcard_row_exempts_no_command_from_the_content_inventory():
    """An off `*` row (an extra now installed) is no exemption, as in `_problems`."""
    rows = [("a b", "*", "unreached", "why", "off"), ("c d", "*", "unreached", "why", "on"),
            ("e f", "--x", "missing", "why", "on")]
    assert _exempt_commands(rows) == {"c d"}


@pytest.mark.skipif(not faults.MODES_ENFORCED, reason="the unreadable case needs mode bits that are honoured")
def test_the_parameters_whose_content_cases_never_read_their_file_are_the_ones_listed():
    """#1976: a content-fault case that the command answers as it answers the good value never read its file. The
    parameters that still have such a case must be exactly the rows of `cli_fault_unreached_params.txt`."""
    listed = set(_load_unreached(UNREACHED_PARAMS).keys())
    exempt = _exempt_commands(ROWS)
    found = set()
    for command, params in PARAMS.items():
        for param in params if command not in exempt else []:
            good = faults.run(command, None, param)
            cases = [c for c in faults.cases(param) if c.fault in faults.CONTENT_FAULTS]
            if any(not faults.reached(faults.run(command, c), good) for c in cases):
                found.add(f"{command} | {param.name}")
    assert not found - listed, f"content cases never read their file; give a good value or filler, or list them: {sorted(found - listed)}"
    assert not listed - found, f"every case reads its file now; delete the rows: {sorted(listed - found)}"


def test_the_unreached_list_reads_its_rows_and_names_the_line_of_a_malformed_one(tmp_path):
    """#1976: a row without a parameter or a reason, or a parameter listed twice, fails with its line number."""
    good = tmp_path / "good.txt"
    good.write_text("# c\n\na b | --x | refuses first | and more\n", encoding="utf-8")
    assert _load_unreached(good) == {"a b | --x": "refuses first | and more"}
    for text, line in (("a b --x reason\n", 1), ("# c\na b | --x\n", 2), ("a b | | why\n", 1), ("a | --x | \n", 1),
                       ("a | --x | one\n\na | --x | two\n", 3)):
        bad = tmp_path / "bad.txt"
        bad.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=rf"^bad\.txt:{line}: "):
            _load_unreached(bad)


def test_the_long_answers_repeat_every_answer_of_the_fixture_whatever_its_text():
    """The `answers.v1` fixture's own answers are extended, not matched by their words."""
    doc = json.loads(faults._long_answers(json.dumps({"answers": [
        {"with_docs": {"answer": "a"}, "without_docs": {"answer": "b"}},
        {"with_docs": {"answer": "c"}, "without_docs": {"answer": "d"}}]})))
    assert [r[s]["answer"] for r in doc["answers"] for s in ("with_docs", "without_docs")] == [
        "a. " * 100, "b. " * 100, "c. " * 100, "d. " * 100]


def test_a_good_arms_run_names_its_plugin_set_by_a_sha256_digest():
    """#1976: `plugin_set_id` of the good `arms.v1` runs is `sha256:` and 64 hex digits, one per plugin set."""
    ids = {name: json.loads(faults._plugin_run(name))["plugin_set_id"] for name in ("none", "caveman")}
    assert all(re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in ids.values())
    assert ids["none"] != ids["caveman"]


def _digest() -> str:
    keys = sorted(f"{c} | {n} | {f}" for c, n, f, _r, _g in ROWS)
    return hashlib.sha256("\n".join(keys).encode()).hexdigest()[:12]


def test_the_allowlist_only_shrinks():
    """#1294: a row added to the allowlist needs `ALLOWLIST_ROWS` raised in the same change, where review sees it."""
    assert _digest() == faults.ALLOWLIST_DIGEST, (
        f"the rows differ from ALLOWLIST_DIGEST in tests/cli_faults.py: set it to {_digest()!r}, and ALLOWLIST_ROWS "
        f"to {len(ROWS)}; a row swapped for another is a new known failure, which needs a reviewer's say")
    assert len(ROWS) == faults.ALLOWLIST_ROWS, (
        f"{len(ROWS)} rows, ALLOWLIST_ROWS is {faults.ALLOWLIST_ROWS}: lower it when rows are deleted; "
        "a new row is a new known failure, which needs a reviewer's say")


def test_report_summary_refuses_an_absent_input_with_exit_2_only():
    """#1294: docs/quickstart.md gives `repo run` and `eval check` exit 1 beside 2, not `report summary`."""
    case = Case(Param("report summary", "inputs", True, "file-reader", True, False), "missing", True)
    assert faults.fault_of(case, Result(1, "", "missing input\n", 0, [])) == "exit 1"


def test_a_good_row_that_no_longer_crashes_is_stale():
    """#1294: a `good` row is checked like any other: it fails once the good value stops crashing."""
    param = next(p for p in PARAMS["report summary"] if p.name == "inputs")
    rows = {("report summary", "inputs", "good"): ("formerly crashed", "on")}
    problems, _ = _check_param("report summary", param, rows)
    assert any("no longer crashes" in p for p in problems)


def test_an_inactive_good_row_does_not_hide_a_crashing_good_value(monkeypatch):
    """An off row (another interpreter's crash) is no exemption on this one."""
    param = next(p for p in PARAMS["report summary"] if p.name == "inputs")
    real = faults.run

    def run(command, case, param=None):
        if case is None:
            return Result(5, "", "Traceback (most recent call last)\nboom", 0, [])
        return real(command, case, param)

    monkeypatch.setattr(faults, "run", run)
    rows = {("report summary", "inputs", "good"): ("crashed elsewhere", "off")}
    problems, _ = _check_param("report summary", param, rows)
    assert any("a good value crashes" in p for p in problems)


def test_a_path_named_by_its_default_or_its_second_spelling_is_found():
    """#1294: `docs check --spec` has only a path default; `-o/--out` is a writer by its second spelling."""
    assert "--spec" in {p.name for p in PARAMS["docs check"]}
    assert "--candidate" in {p.name for p in PARAMS["docs compare"]}
    for command in ("eval import", "eval score reference"):
        out = next(p for p in PARAMS[command] if p.name == "-o")
        assert out.role.endswith("writer"), (command, out.role)


def test_the_normaliser_reads_a_windows_temporary_path():
    """#1294: two runs that differ only in their temporary directory give the same answer on Windows too."""
    one = Result(2, "", "Error: no spec C:\\Users\\a\\Temp\\dokimi-faults-x1\\root\\s.yaml\n", 0, [])
    two = Result(2, "", "Error: no spec C:\\Users\\a\\Temp\\dokimi-faults-y2\\root\\s.yaml\n", 0, [])
    assert not faults.reached(one, two)


def _run_dir(tag: str) -> Path:
    """The root of a run of the harness, as `faults.run` names it."""
    return Path(tempfile.gettempdir()) / f"dokimi-faults-{tag}" / "root"


def _answer(*, err: str, given: str) -> Result:
    """One run of a command that refuses with ``err``: ``given`` is the value its parameter was typed as."""
    return Result(2, "", err, 0, [], given)


def test_a_case_that_differs_from_the_good_value_by_its_path_alone_is_not_reached():
    """#1961: a command that refuses the good value by its name answers every bad file by its name: none was read."""
    refusal_text = "Error: cannot load subject: subject descriptor must be .json or .toml, got {}\n"
    good_path, bad_path = str(_run_dir("a1") / "good" / "subject"), str(_run_dir("b2") / "bad")
    good = _answer(err=refusal_text.format(good_path), given=good_path)
    bad = _answer(err=refusal_text.format(bad_path), given=bad_path)
    assert not faults.reached(bad, good)
    # A value typed relative to the working directory is replaced too.
    in_tree_good = _answer(err="Error: path escapes the repository: good/manifest\n", given="good/manifest")
    in_tree_bad = _answer(err="Error: path escapes the repository: bad\n", given="bad")
    assert not faults.reached(in_tree_bad, in_tree_good)


def test_a_report_named_after_the_input_in_the_answer_is_not_a_difference_of_the_case():
    """#2057: `eval judge agreement` answers `saved to <dir>/answers_crossjudge.json`; the directory of the case alone is no read."""
    saved = "Cross-judge report saved to {} (+ .md)\n"
    good_dir, bad_dir = _run_dir("a1"), _run_dir("b2")
    good = Result(0, saved.format(good_dir / "good" / "answers_crossjudge.json"), "", 0, [], str(good_dir / "good" / "answers"))
    bad = Result(0, saved.format(bad_dir / "bad" / "answers_crossjudge.json"), "", 0, [], str(bad_dir / "bad" / "answers"))
    assert not faults.reached(bad, good)
    # A name derived from the stem alone, with no path in front of it, reads the same.
    good = Result(0, "wrote good/answers_crossjudge.json\n", "", 0, [], str(good_dir / "good" / "answers"))
    bad = Result(0, "wrote bad/answers_crossjudge.json\n", "", 0, [], str(bad_dir / "bad" / "answers"))
    assert not faults.reached(bad, good)
    # A different report is a different answer.
    other = Result(0, saved.format(bad_dir / "bad" / "other.json"), "", 0, [], str(bad_dir / "bad" / "answers"))
    assert faults.reached(other, good)


def test_a_value_inside_a_longer_name_in_the_answer_is_not_replaced():
    """A short value (`bad`) is replaced as a whole path, never as the start of another word (`bados`, `manifestos`) that would make two different names one."""
    good = _answer(err="Error: cannot read good/manifestos\n", given="good/manifest")
    case = _answer(err="Error: cannot read bados\n", given="bad")
    assert faults.reached(case, good)


def test_a_case_the_command_answers_by_what_the_file_holds_is_reached():
    """#1961: a refusal that names the content (not UTF-8, truncated) is the file read, so the case counts."""
    good = _answer(err="Error: cannot load subject: <path> is not valid TOML\n", given=str(_run_dir("a1") / "good" / "s"))
    bad_path = str(_run_dir("b2") / "bad")
    case = _answer(err=f"Error: cannot load subject: {bad_path} is not UTF-8 text\n", given=bad_path)
    assert faults.reached(case, good)
    assert faults.reached(Result(0, "", "", 0, [], "x"), Result(2, "", "", 0, [], "x"))


def test_a_reader_named_by_suffix_or_inside_its_tree_gets_a_value_the_command_opens(tmp_path):
    """#1961: `subjects run` refuses a name without `.toml` or `.json`; `repo scan --manifest` takes a path in the tree."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    subject = next(p for p in PARAMS["subjects run"] if p.name == "subject")
    manifest = next(p for p in PARAMS["repo scan"] if p.name == "--manifest")
    assert faults._good_value(subject, root) == str(root / "good" / "subject.toml")
    assert faults._bad_value(Case(subject, "empty", True), root, outside) == str(root / "bad" / "subject.toml")
    assert faults._good_value(manifest, root) == os.path.join("good", "manifest")
    assert faults._bad_value(Case(manifest, "empty", True), root, outside) == os.path.join("bad", "manifest")


def test_a_run_without_symlinks_still_finds_git_and_cleans_up(monkeypatch, tmp_path):
    """#1294: where a symlink cannot be made the run copies `git` and still removes its temporary directory."""
    def refuse(self, *_a, **_k):
        raise OSError("A required privilege is not held by the client")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    found = []
    monkeypatch.setattr(faults.cli, "main", lambda: found.append(shutil.which("git")))
    faults.run("repo scan", None)
    assert found and found[0] and Path(found[0]).name.startswith("git")
    assert list(tmp_path.iterdir()) == []


def test_a_run_ignores_an_inherited_response_cache(monkeypatch, tmp_path):
    """#1294: `DOKIMI_RESPONSE_CACHE` would hide a model request and write outside the sandbox."""
    seen = []
    monkeypatch.setenv("DOKIMI_RESPONSE_CACHE", str(tmp_path))
    monkeypatch.setattr(faults.cli, "main", lambda: seen.append(os.environ.get("DOKIMI_RESPONSE_CACHE")))
    faults.run("repo scan", None)
    assert seen == [None]


def test_a_run_drops_an_inherited_git_config_set(monkeypatch):
    """#1961: `GIT_CONFIG_COUNT` left without its `GIT_CONFIG_KEY_0` makes every git call of a good value fail."""
    for key, value in {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.x", "GIT_CONFIG_VALUE_0": "1"}.items():
        monkeypatch.setenv(key, value)
    seen = []
    monkeypatch.setattr(faults.cli, "main", lambda: seen.append(sorted(k for k in os.environ if k.startswith("GIT_CONFIG_"))))
    faults.run("repo scan", None)
    assert seen == [[]]


def test_a_git_fixture_ignores_an_inherited_repository_override(monkeypatch, tmp_path):
    """A `GIT_DIR` or `GIT_INDEX_FILE` of another checkout reaches neither the fixture's git nor the command."""
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run([git, "init", "-q", str(other)], check=True, capture_output=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "a.txt").write_text("a", encoding="utf-8")
    faults._commit(fixture)
    assert (fixture / ".git" / "HEAD").is_file()
    assert not (other / ".git" / "index").exists()
    seen = []
    monkeypatch.setattr(faults.cli, "main", lambda: seen.append(sorted(k for k in os.environ if k.startswith("GIT_"))))
    faults.run("repo scan", None)
    assert seen == [[]]
