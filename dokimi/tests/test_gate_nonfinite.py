# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""No gate passes on a NaN (#1779): one property over the registry of tests/gate_registry.py.

A NaN as the value or as the threshold never gives a pass; an infinity passes only where the entry declares it, or
where the baseline (tests/data/gate_nonfinite_baseline.txt, which only shrinks) knows the pass. Every ``Check`` under
dokimi/gate/ has an entry or a line of ``NOT_A_COMPARISON``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import pytest

from tests import gate_registry as reg

BASELINE_PATH = Path(__file__).resolve().parent / "data" / "gate_nonfinite_baseline.txt"
# The row count of the baseline file: lower it when rows are deleted; a new row is a known pass that needs a reviewer's say.
BASELINE_ROWS = 32
LABELS = ("guarded upstream:", "no input reaches it:", "bug:")
CASES = [(entry, name) for entry in reg.ENTRIES for name in reg.inputs_of(entry)]


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, str]:
    """``{"gate | input": reason}`` of the rows of the file."""
    rows: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            gate, name, reason = line.split(" | ", 2)
            assert f"{gate} | {name}" not in rows, f"a row twice: {gate} | {name}"
            rows[f"{gate} | {name}"] = reason
    return rows


def problems(entry: reg.Entry, name: str, baseline: Mapping[str, str]) -> list[str]:
    """What is wrong with the entry's outcome at the input ``name``; empty when the property holds."""
    outs = reg.outcomes(entry, name)
    row = f"{entry.name} | {name}"
    declared, known = name in entry.infinity, row in baseline
    if "pass" not in outs:
        if declared:
            return [f"{row}: declared in infinity ({entry.infinity[name]!r}) but the gate no longer passes it "
                    f"(outcomes {sorted(outs)}): delete that line of the entry"]
        if known:
            return [f"{row}: the baseline row's pass is gone (outcomes {sorted(outs)}): delete the row in "
                    "tests/data/gate_nonfinite_baseline.txt and lower BASELINE_ROWS"]
        return []
    if reg.no_bar(entry, name):
        return [f"{row}: needs no row, the bar is no bar"] if known else []
    if declared and known:
        return [f"{row}: declared in infinity and in the baseline: keep one"]
    if declared or known:
        return []
    return [f"{row}: the gate gives a pass on {name} (outcomes {sorted(outs)}): make the gate fail, refuse it with a named "
            "error or report \"not measured\" (for a threshold read from a file or an option, `as_number(..., finite=True)` "
            "of dokimi/gate/_numbers.py or a validating type of cli_types); for an infinity that is the plain reading "
            "(`+inf` meets a floor), declare it in the entry's infinity with its reason; a row of "
            "tests/data/gate_nonfinite_baseline.txt is for a pass that stays, and needs a reviewer's say"]


@pytest.mark.parametrize("entry", reg.ENTRIES, ids=lambda e: e.name)
def test_an_entrys_passing_value_passes_and_its_failing_value_fails(entry: reg.Entry) -> None:
    """#1779: an adapter that cannot tell a pass from a fail proves nothing about a NaN."""
    assert reg._run(entry, entry.passing, entry.threshold) == "pass", f"{entry.name}: its passing value does not pass"
    got = reg._run(entry, entry.failing, entry.threshold)
    assert got == entry.fails_as, f"{entry.name}: its failing value gives {got!r}, not {entry.fails_as!r}"


@pytest.mark.parametrize(("entry", "name"), CASES, ids=[f"{e.name}-{n}" for e, n in CASES])
def test_no_gate_passes_on_a_nan_or_an_undeclared_infinity(entry: reg.Entry, name: str) -> None:
    """#1779: NaN as the value or the threshold is a fail, a refusal or not measured; an infinity passes only as declared."""
    found = problems(entry, name, load_baseline())
    assert not found, "\n".join(found)


def test_every_entry_is_well_formed() -> None:
    """#1779: unique names, declared infinities that name an input the entry runs, and a reason for each."""
    names = [e.name for e in reg.ENTRIES]
    assert len(set(names)) == len(names)
    for entry in reg.ENTRIES:
        runs = set(reg.inputs_of(entry))
        assert not re.search(r"\d", entry.name), f"{entry.name}: a name carries no sequence number"
        for name, reason in entry.infinity.items():
            assert name in runs and name.split(":")[1] != "nan", f"{entry.name}: infinity names {name}, which it does not run"
            assert reason.strip(), f"{entry.name}: infinity {name} has no reason"
        assert set(entry.guards) <= runs, f"{entry.name}: a guard for an input the entry does not run"
        assert entry.passing != entry.failing
        assert (entry.threshold is None) == (not any(i.startswith("threshold:") for i in runs))


def test_every_baseline_row_names_an_entry_an_input_and_a_reason_with_a_label() -> None:
    """#1779: a row that names no entry or no such input is stale; its reason starts with a label."""
    rows = load_baseline()
    stale = []
    for row, reason in rows.items():
        gate, name = row.split(" | ")
        entry = reg.BY_NAME.get(gate)
        if entry is None or name not in reg.inputs_of(entry):
            stale.append(f"{row}: names no entry or no input the entry runs")
        elif not reason.startswith(LABELS):
            stale.append(f"{row}: the reason starts with none of {', '.join(LABELS)}")
        elif reason.startswith("bug:") and not re.search(r"#(\d+|\{\{issue:f\d+\}\})", reason):
            stale.append(f"{row}: a bug row carries the number of its open issue")
    assert not stale, "\n".join(stale)


def test_the_baseline_only_shrinks() -> None:
    """#1779: the row count is pinned."""
    rows = load_baseline()
    assert len(rows) == BASELINE_ROWS, (
        f"{len(rows)} rows, BASELINE_ROWS is {BASELINE_ROWS}: lower it when rows are deleted; "
        "a new row is a known pass, which needs a reviewer's say")


GUARDED = [(row, reason) for row, reason in load_baseline().items() if reason.startswith("guarded upstream:")]


@pytest.mark.parametrize(("row", "reason"), GUARDED, ids=[row.replace(" | ", "-") for row, _ in GUARDED])
def test_a_guarded_upstream_row_names_a_guard_that_refuses_the_input(row: str, reason: str) -> None:
    """#1779: the row is checked, not only written: the entry's call of the guard refuses the input."""
    gate, name = row.split(" | ")
    guard = reg.BY_NAME[gate].guards.get(name)
    assert guard is not None, f"{row}: a guarded upstream row needs a call of its guard in the entry's guards"
    assert guard() is True, f"{row}: the guard no longer refuses {name}: {reason}"


def test_every_guard_of_an_entry_has_a_guarded_upstream_row() -> None:
    """#1779: a guard that no row relies on is stale."""
    rows = load_baseline()
    stale = [f"{e.name} | {name}" for e in reg.ENTRIES for name in e.guards
             if not rows.get(f"{e.name} | {name}", "").startswith("guarded upstream:")]
    assert not stale, "a guard with no guarded upstream row: " + "; ".join(stale)


# ── the gates under dokimi/gate/ are collected, not remembered ──────────────────────────────────────────────────────

def test_every_check_under_gate_has_an_entry_or_a_not_a_comparison_line() -> None:
    """#1779 step 4: a ``Check`` construction with neither fails, naming the file, the line, the check and the two ways out."""
    covered = reg.covered_checks()
    missing = [f"{c.file}:{c.line}: Check {c.name!r} has no entry in tests/gate_registry.py: add an entry whose "
               "`checks` names it, or a line of NOT_A_COMPARISON with the reason it compares no number with a threshold"
               for c in reg.constructions() if c.name not in covered]
    assert not missing, "\n".join(missing)


def test_an_entry_or_a_line_that_names_a_check_the_package_no_longer_builds_is_stale() -> None:
    """#1779 step 4: the other direction."""
    built = {c.name for c in reg.constructions()}
    stale = sorted(reg.covered_checks() - built)
    assert not stale, f"no Check under dokimi/gate/ is named {stale}: delete the entry's `checks` name or the line"


def test_the_collection_finds_the_checks_of_the_five_modules() -> None:
    """#1779: the constructions of the five modules are found, the two that take their name from a variable included."""
    found = reg.constructions()
    assert {c.file for c in found} >= {"critical_bands.py", "novelty_gate.py", "regression.py", "score_gate.py", "trust_gate.py"}
    assert {"_band_check", "_regression_check"} <= {c.name for c in found if c.file in ("critical_bands.py", "regression.py")}


def test_the_collection_reads_a_name_literal_and_the_building_function(tmp_path: Path) -> None:
    """#1779: ``name="x"`` is x; a name that is a variable is the function that builds the check."""
    (tmp_path / "g.py").write_text(
        "def a():\n    return Check(name='lit', passed=True)\n\n"
        "def b(name):\n    return Check(name=name, passed=True)\n\n"
        "def c(rows):\n    rows.append(Check(passed=True, name=f'x{1}'))\n", encoding="utf-8")
    assert [(c.line, c.name) for c in reg.constructions(tmp_path)] == [(2, "lit"), (5, "b"), (8, "c")]


def test_the_collection_reads_a_check_built_through_the_verdict_module_or_an_alias(tmp_path: Path) -> None:
    """#1779: ``verdict.Check(...)``, ``Check as GateCheck`` and the dotted module are found; an unrelated ``Check`` is not."""
    (tmp_path / "g.py").write_text(
        "from dokimi.gate import verdict\n"
        "from dokimi.gate import verdict as v\n"
        "from dokimi.gate.verdict import Check as GateCheck\n"
        "import dokimi.gate.verdict\n"
        "def a():\n    return verdict.Check(name='q', passed=True)\n"
        "def b():\n    return v.Check(name='al', passed=True)\n"
        "def c():\n    return GateCheck(name='gc', passed=True)\n"
        "def d():\n    return dokimi.gate.verdict.Check(name='dotted', passed=True)\n"
        "def e():\n    return other.Check(name='not_ours', passed=True)\n", encoding="utf-8")
    assert [(c.line, c.name) for c in reg.constructions(tmp_path)] == [(6, "q"), (8, "al"), (10, "gc"), (12, "dotted")]


def test_a_refusal_with_no_message_is_not_a_named_refusal() -> None:
    """#1779: a refusal of an entry carries a message, so a bare error that the entry's call lets through fails the property."""
    def bare(value: float, threshold: float | None) -> reg.Outcome:
        raise reg.InputError()

    with pytest.raises(AssertionError, match="a refusal only with a message"):
        reg.outcomes(_entry(bare, refuses=(reg.InputError,)), "value:nan")


def test_a_check_with_no_entry_is_reported_with_its_file_line_and_both_ways_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1779: the message of the collection test names what to do."""
    monkeypatch.setattr(reg, "NOT_A_COMPARISON", {k: v for k, v in reg.NOT_A_COMPARISON.items() if k != "order_independence"})
    with pytest.raises(AssertionError) as raised:
        test_every_check_under_gate_has_an_entry_or_a_not_a_comparison_line()
    text = str(raised.value)
    assert "novelty_gate.py:" in text and "'order_independence'" in text
    assert "`checks` names it" in text and "NOT_A_COMPARISON" in text


def test_a_not_a_comparison_line_for_a_check_that_is_gone_is_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1779: a line that names a check the package no longer builds fails."""
    monkeypatch.setattr(reg, "NOT_A_COMPARISON", {**reg.NOT_A_COMPARISON, "gone_check": "a reason"})
    with pytest.raises(AssertionError, match="gone_check"):
        test_an_entry_or_a_line_that_names_a_check_the_package_no_longer_builds_is_stale()


# ── the test's own messages ─────────────────────────────────────────────────────────────────────────────────────────

def _entry(call, infinity=None, direction="floor", **kw):
    return reg.Entry("t.gate", "t", direction, call, 0.9, 0.1, 0.5, infinity=infinity or {}, **kw)


def _passes_everything(value: float, threshold: float | None) -> reg.Outcome:
    return "pass"


def _fails_everything(value: float, threshold: float | None) -> reg.Outcome:
    return "fail"


def test_a_pass_on_a_nan_names_the_entry_the_input_and_the_ways_out() -> None:
    """#1779: the failure names the entry, the input, the outcome, and what to do."""
    (message,) = problems(_entry(_passes_everything), "value:nan", {})
    assert message.startswith("t.gate | value:nan: the gate gives a pass on value:nan (outcomes ['pass'])")
    for part in ("make the gate fail, refuse it with a named error", "\"not measured\"", "as_number(..., finite=True)",
                 "validating type of cli_types", "declare it in the entry's infinity", "needs a reviewer's say"):
        assert part in message


def test_an_infinity_that_passes_needs_a_declaration_or_a_row() -> None:
    """#1779: a pass on an infinity fails unless declared or a baseline row; a threshold of -inf on a floor needs neither."""
    entry = _entry(_passes_everything)
    assert len(problems(entry, "value:+inf", {})) == 1
    assert problems(_entry(_passes_everything, {"value:+inf": "`+inf` meets a floor"}), "value:+inf", {}) == []
    assert problems(entry, "value:+inf", {"t.gate | value:+inf": "bug: #1"}) == []
    assert problems(entry, "threshold:-inf", {}) == []
    assert len(problems(entry, "threshold:+inf", {})) == 1
    assert problems(_entry(_passes_everything, direction="ceiling"), "threshold:+inf", {}) == []


def test_a_declaration_or_a_row_that_is_not_needed_names_the_line_to_delete() -> None:
    """#1779 step 3: declarations and rows cannot go stale."""
    declared = _entry(_fails_everything, {"value:+inf": "`+inf` meets a floor"})
    (message,) = problems(declared, "value:+inf", {})
    assert "declared in infinity" in message and "delete that line of the entry" in message
    (row,) = problems(_entry(_fails_everything), "value:nan", {"t.gate | value:nan": "bug: #1"})
    assert "the baseline row's pass is gone" in row and "delete the row" in row


def test_a_declared_infinity_that_is_also_a_row_keeps_one() -> None:
    """#1779: one statement per pass."""
    entry = _entry(_passes_everything, {"value:+inf": "`+inf` meets a floor"})
    assert len(problems(entry, "value:+inf", {"t.gate | value:+inf": "bug: #1"})) == 1


def _raises_input_error(value: float, threshold: float | None) -> reg.Outcome:
    raise reg.InputError("a named refusal")


def _raises_type_error(value: float, threshold: float | None) -> reg.Outcome:
    raise TypeError("not a refusal")


def test_a_named_error_is_a_refusal_and_any_other_exception_is_a_crash() -> None:
    """#1779: a bare TypeError from deep inside is a crash, which fails the test with its traceback."""
    assert reg.outcomes(_entry(_raises_input_error, refuses=(reg.InputError,)), "value:nan") == {"refused"}
    with pytest.raises(TypeError):
        reg.outcomes(_entry(_raises_type_error, refuses=(reg.InputError,)), "value:nan")


def test_an_outcome_reads_a_check_left_out_by_what_the_verdict_says() -> None:
    """#1779: a check that is left out reads as the verdict does; an unmeasured one is not measured."""
    from dokimi.gate.verdict import Check, Verdict

    other = Check(name="other", passed=True)
    assert reg.of_check(Verdict(checks=[other]), "gone") == "pass"
    assert reg.of_check(Verdict(checks=[Check(name="other", passed=False)]), "gone") == "fail"
    assert reg.of_check(Verdict(checks=[Check(name="x", passed=True, measured=False), other]), "x") == "not measured"
    assert reg.of_check(Verdict(checks=[Check(name="x", passed=False)]), "x") == "fail"


def test_the_threshold_side_runs_only_for_an_entry_with_a_threshold() -> None:
    """#1779: a gate whose bar is a constant runs the value side only; a count or a share of booleans the threshold side."""
    constant = reg.BY_NAME["benchflow.reward"]
    assert reg.inputs_of(constant) == ["value:nan", "value:+inf", "value:-inf"]
    count = reg.BY_NAME["trust.min_questions"]
    assert reg.inputs_of(count) == ["threshold:nan", "threshold:+inf", "threshold:-inf"]
