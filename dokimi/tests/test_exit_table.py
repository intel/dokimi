# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A decision table of exit codes: the paid commands against the faults of their model (#2036, #2387).

The "Exit codes" section of docs/quickstart.md decides one outcome (0, 1, 3, 5) for a run whose model stops on a
budget, an unpriced call or a provider error. Each command implements that decision on its own, and each fix so
far changed one command. Here one fault-injecting model (``tests/exit_table_model.py``) drives each command
through one scenario, and the exit code of ``dokimi.cli.main`` is compared with the code the doc gives for that
cell. A cell the doc does not decide, and a cell that fails a decided one, are rows of ``tests/exit_table_undecided.txt``: the
count is pinned, and a row leaves the file when the doc decides the cell or the defect is fixed. Every paid leaf of
the parser tree has a row or a reason; a command that takes no ``--max-usd`` runs no cap scenario. Every sentence a cell cites keeps verbatim fragments of the doc, and a test reads
them in the doc's "Exit codes" section, so a doc edit fails the table until its rows are updated.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dokimi import caching, cli, cli_routes, llm
from tests import lost_call_commands
from tests.exit_table_model import SCENARIOS, FaultModel, Scenario
from tests.exit_table_rows import COMMANDS as BASE_ROWS
from tests.exit_table_rows import KIND_SCENARIOS, Command, Quote
from tests.exit_table_rows import LEAF_OF as BASE_LEAVES
from tests.exit_table_rows_judges import JUDGES, LEAF_OF_JUDGES
from tests.exit_table_rows_more import LEAF_OF_MORE, MORE
from tests.exit_table_rows_uncapped import LEAF_OF_UNCAPPED, NO_ROW_UNCAPPED, UNCAPPED

COMMANDS = [*BASE_ROWS, *MORE, *JUDGES, *UNCAPPED]
LEAF_OF = {**BASE_LEAVES, **LEAF_OF_MORE, **LEAF_OF_JUDGES, **LEAF_OF_UNCAPPED}
BY_NAME = {c.name: c for c in COMMANDS}

BASELINE = Path(__file__).with_name("exit_table_undecided.txt")
#: The rows of the baseline file: cells the doc does not decide and cells that fail a decided one. It only shrinks.
BASELINE_ROWS = 0
UNDECIDED_REASON = "the doc does not decide"
DEFECT_REASONS = ("#", "defect: ")

#: A capped paid leaf with no row, and why.
NO_ROW: dict[str, str] = {
    "agent run": "runs agents as subprocesses: cap outcomes use simulated sessions in tests/test_agent_run_spend_caps.py",
    "scan choice": "uses several provider routes: cap outcomes use the route fixtures in tests/test_scan_choice_spend_caps.py",
    "memory dream": "needs snapshot and event fixtures; cap refusal is covered in tests/test_memory_dream_cli.py",
    "memory recall": "needs matched full and scoped plans; cap refusal is covered in tests/test_memory_dream_cli.py",
    "repo run": "needs Docker: its cells run an agent in a container, which the fake model does not stand behind",
    "eval coverage": "maps evals with one call each: its cap stop is covered in tests/test_eval_coverage.py",
    "skill pilot": "uses a preflight estimate: budget and unpriced route refusals are covered in tests/test_skill_pilot.py",
    "visibility review": "uses a shared reservation journal: cap and resume outcomes are covered in tests/test_visibility_review_run.py",
    "visibility review-questions": "uses the same bounded runner and standalone fixtures in tests/test_visibility_review_run.py",
}

CELLS = [pytest.param(c, s, id=f"{c.name.replace(' ', '-').replace(':', '')}-{s.id}")
         for c in COMMANDS for s in SCENARIOS if c.only is None or s.id in c.only]


def read_baseline(path: Path = BASELINE) -> dict[tuple[str, str], tuple[int, str]]:
    """``command | scenario | actual code | reason`` per line; blank lines and ``#`` lines are comments."""
    rows: dict[tuple[str, str], tuple[int, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, scenario, code, reason = (part.strip() for part in line.split("|"))
        assert (name, scenario) not in rows, f"{name} {scenario} twice in the baseline"
        rows[(name, scenario)] = (int(code), reason)
    return rows


def run_cell(command: Command, scenario: Scenario, tmp: Path, monkeypatch, capsys) -> tuple[int, str, FaultModel]:
    """Run one command under one scenario through ``cli.main``: its exit code, the last line of its stderr, the model."""
    monkeypatch.delenv(caching.RESPONSE_CACHE_ENV, raising=False)
    # only llm.py's retry sleep: a retry costs no time here
    monkeypatch.setattr(llm, "time", SimpleNamespace(time=time.time, sleep=lambda _seconds: None))
    if command.pricing_in_response:
        # litellm prices a reply from its response object, which the adapter does not build: price it off ``_cost``
        monkeypatch.setattr(llm, "_safe_completion_cost", lambda resp, *a, **k: getattr(resp, "_cost", None))
    if command.group == "uncapped":
        lost_call_commands.isolate(monkeypatch, tmp)
    cap = command.caps.get(scenario.id, scenario.cap if scenario.cap is not None else command.s6[1])
    target = command.s6[0] if scenario.id == "S6" else command.target
    argv = command.argv(tmp, cap)
    model = FaultModel(command.base, scenario, target, command.make_reply, command.select, command.s2_from)
    monkeypatch.setattr("sys.argv", ["dokimi", *argv])
    code: Any = 0
    message = ""
    with llm.use_adapter(model):
        try:
            cli.main()
        except SystemExit as stop:
            # a message as the code is printed by Python, which exits 1 (what the shell sees)
            code = 0 if stop.code is None else stop.code if isinstance(stop.code, int) else 1
            message = "" if isinstance(stop.code, int) or stop.code is None else str(stop.code)
    lines = (capsys.readouterr().err + message).strip().splitlines()
    return code, lines[-1] if lines else "", model


@pytest.mark.parametrize("command, scenario", CELLS)
def test_the_exit_code_of_a_command_under_a_fault_is_the_one_the_doc_gives(command, scenario, tmp_path, monkeypatch,
                                                                         capsys):
    code, last, model = run_cell(command, scenario, tmp_path, monkeypatch, capsys)
    expected, quote = command.expected[scenario.id]
    known = read_baseline().get((command.name, scenario.id))
    where = f"{command.name} under {scenario.id} ({scenario.summary}); last stderr line: {last!r}"
    if scenario.id == "S5":
        # exit 0 alone is also what an unretried failure gives: the fault must have fired and the faulted request itself been answered on its retry
        assert model.faulted == [(command.target, 1)], f"{where}: the transient fault did not fire on the target prompt"
        assert model.recovered == [(command.target, 2)], f"{where}: the faulted request was never retried and answered"
    if scenario.id in command.saved:  # the report file is the checkpoint that decides exit 3 from exit 1
        assert (tmp_path / "report.json").exists() == command.saved[scenario.id], f"{where}: the saved report differs"
    if known is not None:
        assert code == known[0], (f"{where}: the baseline has exit {known[0]} ({known[1]}) and the run gave {code}: "
                                  "a change of an undecided cell is a decision; a fixed defect leaves the baseline")
        return
    assert expected is not None, f"{where}: the doc decides nothing and the baseline has no row; exit {code}"
    allowed = expected if isinstance(expected, tuple) else (expected,)
    assert code in allowed, f"{where}: the doc gives {expected} ({quote!r}); got {code}"


def test_the_baseline_holds_the_undecided_cells_and_the_known_defects_and_only_those():
    baseline = read_baseline()
    cells = {(c.name, s.id): c.expected[s.id] for c in COMMANDS for s in SCENARIOS if c.only is None or s.id in c.only}
    assert len(baseline) == BASELINE_ROWS, "the baseline only shrinks: lower BASELINE_ROWS when a row leaves it"
    assert sorted(set(baseline) - set(cells)) == [], "a baseline row names no cell of the table"
    for key, (code, reason) in baseline.items():
        expected, _quote = cells[key]
        if expected is None:
            assert reason == UNDECIDED_REASON, f"{key}: an undecided cell says {UNDECIDED_REASON!r}"
        else:
            allowed = expected if isinstance(expected, tuple) else (expected,)
            assert reason.startswith(DEFECT_REASONS), f"{key}: the doc decides this cell, so its row names a defect"
            assert code not in allowed, f"{key}: the baseline row agrees with the doc: remove it"
    missing = [key for key, (expected, _quote) in cells.items() if expected is None and key not in baseline]
    assert missing == [], "an undecided cell needs a baseline row with its actual code"


def exit_codes_section(doc: str) -> str:
    """The "Exit codes" section of a doc, its whitespace (and so its line wraps) squeezed to single spaces."""
    start = doc.index("\n## Exit codes\n")
    end = doc.find("\n## ", start + 1)
    return " ".join(doc[start:end if end != -1 else None].split())


def fragments_not_in(section: str, commands: list[Any]) -> list[tuple[str, str, str]]:
    """The (command, scenario, fragment) of a decided cell whose cited doc fragment is not in the section."""
    gone = []
    for command in commands:
        for scenario, (code, quote) in command.expected.items():
            if code is None:
                continue
            for fragment in getattr(quote, "fragments", ()) or ("",):
                if not fragment or " ".join(fragment.split()) not in section:
                    gone.append((command.name, scenario, fragment))
    return gone


def test_every_sentence_a_decided_cell_cites_is_still_in_the_exit_codes_section_of_the_doc():
    doc = (Path(__file__).resolve().parents[1] / "docs" / "quickstart.md").read_text(encoding="utf-8")
    assert fragments_not_in(exit_codes_section(doc), COMMANDS) == [], "the doc's Exit codes section changed: update the rows"


def test_a_fragment_the_doc_lost_and_a_cell_with_no_fragment_are_found():
    doc = "# Q\n\n## Exit codes\n\n| 0 | The command ran and,\nif it checks something, the check passed. |\n\n## Next\n\nmore\n"
    section = exit_codes_section(doc)
    ok = SimpleNamespace(name="a", expected={"S0": (0, Quote("q", "The command ran and, if it checks something"))})
    edited = SimpleNamespace(name="b", expected={"S0": (0, Quote("q", "The command ran and, if it checks nothing"))})
    bare = SimpleNamespace(name="c", expected={"S0": (0, "a quote with no fragment"), "S8": (None, "")})
    assert fragments_not_in(section, [ok, edited, bare]) == [
        ("b", "S0", "The command ran and, if it checks nothing"), ("c", "S0", "")]
    assert "more" not in section, "the section ends at the next heading"


def paid_leaves() -> dict[str, bool]:
    """The paid leaves of the parser tree, as ``a b c``, each with whether it takes ``--max-usd``."""
    found: dict[str, bool] = {}

    def walk(parser, path: tuple[str, ...]) -> None:
        subs = [a for a in parser._actions if type(a).__name__ == "_SubParsersAction"]
        if not subs and cli_routes.cost_of(path) == cli_routes.PAID:
            found[" ".join(path)] = "--max-usd" in {o for a in parser._actions for o in a.option_strings}
        for action in subs:
            for name, child in action.choices.items():
                walk(child, (*path, name))

    walk(cli.build_parser(), ())
    return found


def capped_rows_of_uncapped_leaves(commands: list[Any], leaves: dict[str, str], capped: set[str]) -> list[str]:
    """The rows of a leaf with no ``--max-usd`` that run a cap scenario."""
    return sorted(c.name for c in commands if leaves[c.name] not in capped
                  and (c.only is None or not set(c.only) <= set(KIND_SCENARIOS)))


def leaves_without_a_row(capped: set[str], rows: set[str], exceptions: dict[str, str]) -> list[str]:
    """The capped leaves that have neither a row nor an exception with its reason."""
    return sorted(leaf for leaf in capped if leaf not in rows and not exceptions.get(leaf))


def stale_exceptions(capped: set[str], rows: set[str], exceptions: dict[str, str]) -> list[str]:
    """The exceptions for a leaf that has a row now, or takes no ``--max-usd`` any more."""
    return sorted(leaf for leaf in exceptions if leaf in rows or leaf not in capped)


def test_every_paid_leaf_has_a_row_or_an_exception_with_its_reason():
    rows = {LEAF_OF[c.name] for c in COMMANDS}
    paid = paid_leaves()
    capped = {leaf for leaf, takes_cap in paid.items() if takes_cap}
    uncapped = set(paid) - capped
    assert leaves_without_a_row(capped, rows, NO_ROW) == [], "a capped command needs a row in exit_table_rows.py"
    assert stale_exceptions(capped, rows, NO_ROW) == [], "an exception names a leaf with a row, or an uncapped one"
    assert leaves_without_a_row(uncapped, rows, NO_ROW_UNCAPPED) == [], "a command needs a row or its reason"
    assert stale_exceptions(uncapped, rows, NO_ROW_UNCAPPED) == [], "an exception names a leaf with a row, or a capped one"
    assert sorted(rows - set(paid)) == [], "a row drives a leaf that is not a paid leaf"
    assert capped_rows_of_uncapped_leaves(COMMANDS, LEAF_OF, capped) == [], "a row of an uncapped leaf runs no cap scenario"


def test_a_row_of_an_uncapped_leaf_that_runs_a_cap_scenario_is_found():
    commands = [SimpleNamespace(name=n, only=only) for n, only in
                (("all", None), ("cap", ("S0", "S1")), ("kind", KIND_SCENARIOS), ("capped", None))]
    leaves = {"all": "a", "cap": "b", "kind": "c", "capped": "d"}
    assert capped_rows_of_uncapped_leaves(commands, leaves, {"d"}) == ["all", "cap"]


def test_a_leaf_with_no_row_and_no_exception_is_found_and_so_is_a_stale_exception():
    capped = {"a b", "c", "d e f"}
    assert leaves_without_a_row(capped, {"a b"}, {"c": "needs Docker"}) == ["d e f"]
    assert leaves_without_a_row(capped, {"a b"}, {"c": "", "d e f": "needs Docker"}) == ["c"], "a reason is required"
    assert stale_exceptions(capped, {"a b"}, {"a b": "x", "c": "y", "gone": "z"}) == ["a b", "gone"]


def test_every_row_names_its_leaf_and_every_name_is_a_row():
    assert sorted(set(LEAF_OF) ^ set(BY_NAME)) == []
