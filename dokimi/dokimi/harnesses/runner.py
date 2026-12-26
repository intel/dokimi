# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Suite runner and summary logic for executable coding tasks."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
import random
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .task_journal import TaskJournal

from dokimi import process
from dokimi.eval import binary_stats
from dokimi.eval.stats import adjust_pvalues
from dokimi.measure import as_float, row_metrics
from dokimi.digest import key_bytes

from .docker_solver import DockerSolverHarness
from .models import DockerAddressPoolExhausted, HarnessResult, OperationRecord, TaskRunResult
from .network_policy import parse_override
from .registry import create_harness, find_with_skill_arm
from .tasks import TaskSpec


@dataclass
class TaskSuiteRunner:
    """Run a set of tasks through one or more harnesses.

    ``repeats`` runs every ``(task, harness)`` cell N times so pass-rate and
    cost carry variance (each repeat is a separate ``results[]`` row with a
    ``repeat`` index). N=1 reproduces the original single-shot behavior.
    """

    tasks: list[TaskSpec]
    harnesses: list[str]
    model: str | None = None
    baseline_harness: str | None = None
    output_root: Path = Path("results/task-runs")
    command_template: str | None = None
    dry_run: bool = False
    repeats: int = 1
    network: tuple[str, ...] = ()  # --network [PHASE=]MODE overrides, docker-* harnesses only
    # Starts the processes of every harness except the `docker-*` ones (docker_solver spawns its own).
    runner: process.Runner = field(default=process.run, repr=False)
    # Called with each results[] row once its cell ends, so a caller keeps the verdicts of a sweep that stops.
    on_row: Callable[[dict[str, Any]], None] = field(default=lambda row: None, repr=False)

    journal: TaskJournal | None = field(default=None, repr=False)

    order_seed: int | None = None
    max_budget_usd: float | None = None

    def _schedule(self, task_name: str, repeats: int) -> Iterator[tuple[str, int]]:
        """Optionally rotate a shuffled order so every arm occupies every position."""
        if self.order_seed is None:
            for harness in self.harnesses:
                for rep in range(1, repeats + 1):
                    yield harness, rep
            return
        rng = random.Random(f"{self.order_seed}:{task_name}")
        order = self.harnesses.copy()
        for rep in range(1, repeats + 1):
            shift = (rep - 1) % len(order)
            if not shift:
                rng.shuffle(order)
            for harness in order[shift:] + order[:shift]:
                yield harness, rep

    def planned_cells(self) -> Iterator[tuple[TaskSpec, str, int]]:
        return ((task, harness, rep) for task in self.tasks
                for harness, rep in self._schedule(task.name, max(1, self.repeats)))

    def validate_harnesses(self) -> None:
        """Build every harness id once; a bad id (e.g. a missing skill path)
        raises ``ValueError`` before any cell has run and been paid for."""
        for spec in self.network:
            parse_override(spec)
        for harness_id in self.harnesses:
            harness = self._create(harness_id)
            if self.network and not isinstance(harness, DockerSolverHarness):
                raise ValueError(f"--network applies to docker-* harnesses only, not {harness_id}")

    def _create(self, harness_id: str) -> Any:
        harness = create_harness(harness_id, command_template=self.command_template, runner=self.runner)
        if isinstance(harness, DockerSolverHarness):
            harness = replace(harness, network=tuple(self.network) or harness.network,
                              max_budget_usd=self.max_budget_usd)
        return harness

    def run(self) -> dict[str, Any]:
        self.validate_harnesses()
        generated_at = datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"
        rows: list[dict[str, Any]] = []
        repeats = max(1, self.repeats)
        if not self.dry_run:
            # A missing tool (bench, Compose v2) fails every cell the same way;
            # say so once instead of recording N identical errored cells.
            checked: set[type] = set()
            for harness_id in self.harnesses:
                harness = self._create(harness_id)
                preflight = getattr(harness, "preflight", None)
                if callable(preflight) and type(harness) not in checked:
                    checked.add(type(harness))
                    preflight()
        cells = self.planned_cells()
        for task, harness_id, rep in cells:
            row = self._cell_with_receipt(task, harness_id, rep)
            if repeats > 1:
                row["repeat"] = rep
            rows.append(row)
            self.on_row(row)
            if row["metrics"].get("setup_error_code") == DockerAddressPoolExhausted.code:
                break

        unattempted = []
        for task, harness_id, rep in cells:
            cached = self.journal.completed(task.name, harness_id, rep) if self.journal else None
            if cached is None:
                unattempted.append({"task": task.name, "harness": harness_id, "repeat": rep})
            else:
                rows.append(cached)
                self.on_row(cached)
        summary = summarize_task_results(rows, baseline_harness=self.baseline_harness)
        return {
            **({"unattempted": unattempted} if unattempted else {}),
            "schema_version": "task_runs.v1",
            "generated_at": generated_at,
            "model": self.model,
            "baseline_harness": self.baseline_harness,
            "harnesses": self.harnesses,
            "repeats": repeats,
            "tasks": [task.as_dict() for task in self.tasks],
            "results": rows,
            "summary": summary,
        }

    def _cell_with_receipt(self, task: TaskSpec, harness_id: str, rep: int) -> dict[str, Any]:
        if self.journal is None:
            return self._run_cell(task, harness_id, rep)
        cached = self.journal.completed(task.name, harness_id, rep)
        if cached is not None:
            return cached
        identity = self.journal.identity(task.name, harness_id, rep)
        attempt = self.journal.start(identity)
        row = self.journal.recover(task, identity, attempt, self.runner)
        if row is None:
            row = self._run_cell(task, harness_id, rep, attempt, identity)
        row["repeat"] = rep
        self.journal.record(attempt, identity, row)
        return row

    def _run_cell(self, task: TaskSpec, harness_id: str, rep: int, output_dir: Path | None = None,
                  identity: dict | None = None) -> dict[str, Any]:
        harness = self._create(harness_id)
        solver_started: bool | None = None

        def observe_solver(started: bool) -> None:
            nonlocal solver_started
            solver_started = started

        if isinstance(harness, DockerSolverHarness) and harness.mode == "claude":
            harness = replace(harness, on_solver_state=observe_solver)
        if identity is not None:
            harness = replace(harness, submission_identity=identity)
        output_dir = output_dir or cell_output_dir(self.output_root, task.name, harness_id, rep)
        try:
            result = harness.run(task, model=self.model, output_dir=output_dir, dry_run=self.dry_run)
        except Exception as exc:  # noqa: BLE001 - a bad cell leaves the rest of the sweep running
            result = _error_result(harness_id, task, output_dir, exc)
        row = TaskRunResult(task.name, harness_id, self.model, result).as_dict()
        if solver_started is not None:
            row["metrics"]["solver_started"] = solver_started
        return row


_COST_KEYS = (
    "cost_usd", "prompt_tokens", "completion_tokens", "total_tokens",
    "cache_read_tokens", "cache_write_tokens",
)


def _elapsed_seconds(value: Any) -> float:
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return 0.0
    return as_float(value) or 0.0


def _new_task_stats() -> dict[str, Any]:
    """The empty counters for one harness: _accumulate folds rows in, _finish reports them."""
    return {
        "n": 0,
        "passed": 0,
        "errored": 0,
        "_rewards": [],
        "elapsed_sec": 0.0,
        "operation_count": 0,
        "operations_by_type": {},
        # telemetry accumulators (LLM-backed harnesses only)
        "_cost_sum": 0.0,
        "_cost_known": 0,
        "_complete_receipts": 0,
        "_receipt_rows": 0,
        "_partially_priced": False,
        "_partial_cost": 0.0,
        "_tokens": {k: 0 for k in _COST_KEYS if k != "cost_usd"},
        "_tokens_known": {k: 0 for k in _COST_KEYS if k != "cost_usd"},
        "_by_task": {},   # task -> {"n", "passed", "errored"}
        "_skill_reported": 0,
        "_skill_invoked": 0,
    }


def _accumulate(stats: dict[str, Any], row: dict[str, Any]) -> None:
    """Fold one task result row into its harness's counters."""
    errored = is_errored(row)
    passed = bool(row.get("passed")) and not errored
    stats["n"] += 1
    stats["passed"] += 1 if passed else 0
    stats["errored"] += 1 if errored else 0
    reward = as_float(row.get("reward"))
    if reward is not None and not errored:
        stats["_rewards"].append(reward)
    stats["elapsed_sec"] += _elapsed_seconds(row.get("elapsed_sec"))
    metrics = row_metrics(row)
    stats["operation_count"] += _count(metrics.get("operation_count")) or 0
    by_type = metrics.get("operations_by_type")
    for op_type, count in (by_type.items() if isinstance(by_type, dict) else ()):
        counted = _count(count)
        if counted is not None:
            stats["operations_by_type"][op_type] = stats["operations_by_type"].get(op_type, 0) + counted
    # Cost/token telemetry (present when an LLM harness emitted a UsageRecord).
    # bool is an int subclass: cost_usd=True is not a price.
    _accumulate_cost(stats, metrics)
    for key in stats["_tokens"]:
        tokens = _count(metrics.get(key))
        if tokens is not None:
            stats["_tokens"][key] += tokens
            stats["_tokens_known"][key] += 1
    # Skill use, for harnesses that write metrics.n_skill_invocations;
    # rows that do not are left out of the rate, as are errored rows.
    invocations = _count(metrics.get("n_skill_invocations"))
    if invocations is not None and not errored:
        stats["_skill_reported"] += 1
        stats["_skill_invoked"] += 1 if invocations > 0 else 0
    # Per-task breakdown (which tasks the harness solves).
    task = row.get("task")
    if task is not None:
        bucket = stats["_by_task"].setdefault(task, {"n": 0, "passed": 0, "errored": 0})
        bucket["n"] += 1
        bucket["passed"] += 1 if passed else 0
        bucket["errored"] += 1 if errored else 0


def _accumulate_cost(stats: dict[str, Any], metrics: dict[str, Any]) -> None:
    cost = as_float(metrics.get("cost_usd"))
    if cost is not None and cost >= 0:
        stats["_cost_sum"] += cost
        stats["_cost_known"] += 1
    coverage = metrics.get("cost_coverage")
    if isinstance(coverage, dict):
        stats["_receipt_rows"] += 1
        if coverage.get("status") == "complete" and cost is not None and cost >= 0:
            stats["_complete_receipts"] += 1
        elif coverage.get("status") == "partial":
            stats["_partially_priced"] = True
            stats["_partial_cost"] += as_float(coverage.get("known_subtotal_usd")) or 0.0


def _finish(stats: dict[str, Any]) -> None:
    """Replace the counters in ``stats``, in place, with the reported fields: rates, intervals, cost, per-task."""
    # An errored cell gives no verdict, so it is out of the denominator: a
    # counted 0 would charge infrastructure to the treatment (as in McNemar).
    stats["scored"] = stats["n"] - stats["errored"]
    stats["pass_rate"] = _rate(stats["passed"], stats["scored"])
    # Same denominator as pass_rate: an errored cell is not a trial.
    confidence = binary_stats.PASS_RATE_CI_CONFIDENCE
    lo, hi = binary_stats.wilson_interval(stats["passed"], stats["scored"], confidence)
    stats["pass_rate_ci"] = {"lo": lo, "hi": hi, "confidence": confidence, "method": "wilson"}
    reported = stats.pop("_skill_reported")
    invoked = stats.pop("_skill_invoked")
    stats["skill_invocation_rate"] = round(invoked / reported, 4) if reported else None
    stats["skill_invocation_n"] = reported
    rewards = stats.pop("_rewards")
    stats["avg_reward"] = round(mean(rewards), 4) if rewards else None
    stats["elapsed_sec"] = round(stats["elapsed_sec"], 4)
    # Finalize telemetry: only surface cost when at least one call was priced.
    cost_known = stats.pop("_cost_known")
    cost_sum = stats.pop("_cost_sum")
    # A token sum over no row that reported it is unknown, not 0 (an arm of
    # rows without usage, such as a provider that never answered).
    known = stats.pop("_tokens_known")
    tokens = {k: (v if known[k] else None) for k, v in stats.pop("_tokens").items()}
    total = as_float(cost_sum) if cost_known else None
    stats["cost"] = {
        "total_cost_usd": round(total, 6) if total is not None else None,
        "cost_known_n": cost_known,
        # Only when every row was priced: a partial sum over passes would
        # understate what a pass costs.
        "cost_per_pass_usd": (
            round(total / stats["passed"], 6)
            if total is not None and stats["passed"] and cost_known == stats["n"] else None
        ),
        **tokens,
    }
    complete = stats.pop("_complete_receipts")
    any_priced = stats.pop("_partially_priced") or cost_known
    partial_cost = stats.pop("_partial_cost")
    if stats.pop("_receipt_rows"):
        known_usd = as_float(cost_sum + partial_cost) if any_priced else None
        stats["cost"]["known_subtotal_usd"] = known_usd
        stats["cost"]["receipt_coverage"] = (
            "unknown" if known_usd is None else "complete" if complete == stats["n"] else "partial"
        )
    by_task = stats.pop("_by_task")
    stats["per_task"] = {
        t: {"n": v["n"], "passed": v["passed"], "errored": v["errored"],
            "pass_rate": _rate(v["passed"], v["n"] - v["errored"])}
        for t, v in sorted(by_task.items())
    }


def _compare_to_baseline(per_harness: dict[str, dict[str, Any]], rows: list[dict[str, Any]],
                         baseline_harness: str) -> dict[str, dict[str, Any]]:
    """Each treatment harness against the baseline: pass-rate deltas, normalized gain and McNemar."""
    comparisons: dict[str, dict[str, Any]] = {}
    base = per_harness[baseline_harness]
    base_pass = base.get("pass_rate")
    outcomes, attempted = _outcomes_by_cell(rows)
    for harness, stats in per_harness.items():
        # The probe and the oracle are no treatment: as a McNemar row they
        # would only enlarge the Holm family and dilute a real arm's p.
        if harness == baseline_harness or _is_control_harness(harness):
            continue
        pass_rate = stats.get("pass_rate")
        base_cost = base["cost"].get("total_cost_usd")
        arm_cost = stats["cost"].get("total_cost_usd")
        # Unpaired deltas are withheld when an error hit one arm only: that arm
        # would look like fewer passes and less cost. McNemar uses shared cells.
        comparable = _errored_cells(outcomes, attempted, harness) == _errored_cells(
            outcomes, attempted, baseline_harness)
        arm_exact = _exact_rate(stats["passed"], stats["scored"])
        base_exact = _exact_rate(base["passed"], base["scored"])
        comparisons[harness] = {
            "baseline_harness": baseline_harness,
            "pass_rate_delta": (
                round(pass_rate - base_pass, 4)
                if isinstance(pass_rate, float) and isinstance(base_pass, float)
                and comparable
                else None
            ),
            # Withheld with pass_rate_delta, for the same reason.
            "normalized_gain": (
                None if not comparable
                else binary_stats.normalized_gain(arm_exact, base_exact)
            ),
            "normalized_change": (
                None if not comparable
                else binary_stats.normalized_change(arm_exact, base_exact)
            ),
            "errored": stats["errored"],
            "baseline_errored": base["errored"],
            "passed_delta": (
                stats.get("passed", 0) - base.get("passed", 0) if comparable else None
            ),
            "operation_count_delta": stats.get("operation_count", 0) - base.get("operation_count", 0),
            "cost_delta_usd": (
                round(arm_cost - base_cost, 6)
                if isinstance(arm_cost, (int, float)) and isinstance(base_cost, (int, float))
                and comparable
                else None
            ),
            "mcnemar": _paired_binary_test(
                outcomes, attempted, harness, baseline_harness
            ),
        }
    _correct_across_harnesses(comparisons)
    return comparisons


def summarize_task_results(
    rows: list[dict[str, Any]],
    *,
    baseline_harness: str | None = None,
) -> dict[str, Any]:
    per_harness: dict[str, dict[str, Any]] = {}
    for row in rows:
        harness = row["harness"]
        stats = per_harness.setdefault(harness, _new_task_stats())
        _accumulate(stats, row)
    for stats in per_harness.values():
        _finish(stats)

    comparisons: dict[str, dict[str, Any]] = {}
    if baseline_harness and baseline_harness in per_harness:
        comparisons = _compare_to_baseline(per_harness, rows, baseline_harness)

    summary: dict[str, Any] = {"per_harness": per_harness, "comparisons": comparisons}
    gaps = _discovery_gaps(rows, per_harness)
    if gaps:
        summary["discovery_gaps"] = gaps
    return summary


def _discovery_gaps(rows: list[dict[str, Any]],
                    per_harness: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """With-skill pass rate minus discovery pass rate, per ``-skill-discover`` arm run beside its pair.

    The two arms differ by the treatment notice only, so the gap is what the
    skill gives when it is announced and the agent does not find it alone. It is
    withheld (``None``) when the arms ran or lost different cells, as for
    ``pass_rate_delta``.
    """
    outcomes, attempted = _outcomes_by_cell(rows)
    gaps: dict[str, dict[str, Any]] = {}
    for harness, stats in per_harness.items():
        pair = find_with_skill_arm(harness, per_harness)
        if pair is None:
            continue
        with_rate, discover_rate = per_harness[pair]["pass_rate"], stats["pass_rate"]
        # Two arms with the same discovered gap are comparable only if they attempted
        # the same cells and errored on the same subset. The two checks are kept apart
        # in the summary, so the report can say which one withheld the gap.
        attempted_match = attempted.get(harness) == attempted.get(pair)
        errored_match = (_errored_cells(outcomes, attempted, harness)
                         == _errored_cells(outcomes, attempted, pair))
        comparable = attempted_match and errored_match
        gaps[harness] = {
            "with_skill_harness": pair,
            "with_skill_pass_rate": with_rate,
            "discover_pass_rate": discover_rate,
            "gap": (round(with_rate - discover_rate, 4)
                    if comparable and with_rate is not None and discover_rate is not None
                    else None),
            "attempted_cells_match": attempted_match,
            "errored_cells_match": errored_match,
            "with_skill_invocation_rate": per_harness[pair]["skill_invocation_rate"],
            "discover_invocation_rate": stats["skill_invocation_rate"],
        }
    return gaps


def _outcomes_by_cell(
    rows: list[dict[str, Any]],
) -> tuple[dict[str, dict[tuple, bool]], dict[str, set[tuple]]]:
    """``(verdicts, attempted)`` keyed by harness, over ``(task, repeat)`` cells.

    ``verdicts`` holds only cells that produced a real pass/fail. Rows whose
    harness raised (``metrics.error``) or whose solver CLI made no attempt
    (``metrics.solver_error``) are dropped: a docker build
    failure is missing data, not a verified failure, and counting it against the
    treatment would charge infrastructure flakiness to the skill.

    ``attempted`` holds every cell that was *tried*, errors included, because
    that is the denominator ``n_excluded`` has to be measured against — see
    :func:`_paired_binary_test`.
    """
    out: dict[str, dict[tuple, bool]] = {}
    attempted: dict[str, set[tuple]] = {}
    for row in rows:
        key = (row.get("task"), row.get("repeat", 1))
        attempted.setdefault(row["harness"], set()).add(key)
        # A dry-run cell ran nothing: it has no verdict to pair (#1306).
        if is_errored(row) or row_metrics(row).get("dry_run"):
            continue
        out.setdefault(row["harness"], {})[key] = bool(row.get("passed"))
    return out, attempted


def _errored_cells(
    outcomes: dict[str, dict[tuple, bool]], attempted: dict[str, set[tuple]], harness: str
) -> set[tuple]:
    return attempted.get(harness, set()) - set(outcomes.get(harness, {}))


def is_errored(row: dict[str, Any]) -> bool:
    """No verdict, not a 0: the harness raised (``metrics.error``), or the solver
    CLI made no attempt at all (``metrics.solver_error``, e.g. rejected credentials)."""
    metrics = row_metrics(row)
    return bool(metrics.get("error") or metrics.get("solver_error"))


_BENCHFLOW_PREFIXES = ("benchflow", "benchflow-skill", "benchflow-selfgen")


def _is_control_harness(harness: str) -> bool:
    """``docker-oracle``, ``docker-null``, the ``docker-probe*`` family and BenchFlow's ``oracle``
    agent (``benchflow[-skill|-selfgen]:oracle[:...]``): checks of the setup, not arms."""
    if harness in ("docker-oracle", "docker-null") or harness.split(":", 1)[0].startswith("docker-probe"):
        return True
    prefix, _, rest = harness.partition(":")
    return prefix in _BENCHFLOW_PREFIXES and rest.split(":", 1)[0] == "oracle"


def _count(value: Any) -> int | None:
    """A non-negative whole count, else ``None``. A bool is a flag, not a
    count (bool is an int subclass); ``1.0`` from a JSON round-trip is 1."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):  # float() of an int past the float range raises
        return value if value >= 0 else None
    if value < 0 or not float(value).is_integer():  # also rejects nan / inf
        return None
    return int(value)  # count-ok: value is a finite whole float of 0 or more (checked above)


def _rate(passed: int, scored: int) -> float | None:
    return round(passed / scored, 4) if scored else None


def _exact_rate(passed: int, scored: int) -> float | None:
    """Unrounded, for ratios of rates: rounding first skews them (2/3 vs 1/3 gave 0.5001)."""
    return passed / scored if scored else None


def _withheld_pair_record(
    shared: list[tuple],
    arm_cells: dict[tuple, bool],
    base_cells: dict[tuple, bool],
    n_excluded: int,
) -> dict[str, Any]:
    """Counts for a pairing too small for McNemar, with the exclusions kept.

    ``mcnemar_test`` returns None below two pairs. Dropping the whole record
    with it hid ``n_excluded``: one shared cell plus cells each harness
    attempted alone looked like no comparison, not a withheld one.
    """
    gained = lost = both_passed = both_failed = 0
    for key in shared:
        treatment, control = bool(arm_cells[key]), bool(base_cells[key])
        if treatment and not control:
            gained += 1
        elif control and not treatment:
            lost += 1
        elif treatment:
            both_passed += 1
        else:
            both_failed += 1
    n = len(shared)
    n_units = len({task for task, _repeat in shared})
    return {
        "test": "mcnemar_exact",
        "n": n,
        "n_units": n_units,
        "pseudo_replicated": n_units < n,
        "n_gained": gained,
        "n_lost": lost,
        "n_both_passed": both_passed,
        "n_both_failed": both_failed,
        "n_discordant": gained + lost,
        "n_excluded": n_excluded,
        "paired_pass_rate_delta": round((gained - lost) / n, 4),
        "ci_lo": None,
        "ci_hi": None,
        # No interval is computed, so no confidence level applies to it.
        "ci_confidence": None,
        "p_exact": None,
        "significant": None,
        # Filled by the family correction, which leaves a null p null.
        "p_adjusted": None,
        "significant_adjusted": None,
    }


def _paired_binary_test(
    outcomes: dict[str, dict[tuple, bool]],
    attempted: dict[str, set[tuple]],
    harness: str,
    baseline: str,
) -> dict[str, Any] | None:
    """McNemar's exact test for one harness against the baseline.

    Pairs on the ``(task, repeat)`` cell. Task identity is the real matching;
    lining repeats up by index is arbitrary between harnesses but keeps every
    comparison within one task, which is what the pairing is for. Cells missing
    on either side are excluded rather than treated as failures.

    ``None`` only when no cell is shared. A shared cell below the test's
    minimum still returns a record: the p-value stays null, and ``n_excluded``
    stays visible.
    """
    arm_cells = outcomes.get(harness, {})
    base_cells = outcomes.get(baseline, {})
    shared = sorted(set(arm_cells) & set(base_cells))
    if not shared:
        return None
    universe = attempted.get(harness, set()) | attempted.get(baseline, set())
    n_excluded = len(universe) - len(shared)
    res = binary_stats.mcnemar_test(
        [arm_cells[k] for k in shared],
        [base_cells[k] for k in shared],
        # The task, not the cell: repeats of one task are not independent pairs,
        # so with repeats > 1 the exact p is anti-conservative. mcnemar_test
        # records that rather than letting n stand in for the sample size.
        units=[task for task, _repeat in shared],
    )
    if res is None:
        return _withheld_pair_record(shared, arm_cells, base_cells, n_excluded)
    # How much was thrown away, so a shrunken n is visible in the artifact
    # instead of silently making the comparison look cleaner than it is.
    # Measured against the cells *attempted*, not the ones that survived:
    # counting only surviving cells missed every cell that errored on both
    # sides — the docker-is-broken case, where the loss is largest and the
    # artifact reported zero exclusions.
    res["n_excluded"] = n_excluded
    return res


def _correct_across_harnesses(
    comparisons: dict[str, dict[str, Any]], *, correction: str = "holm"
) -> None:
    """Adjust the McNemar p-values across the harnesses tested in this sweep.

    Every non-baseline harness answers the same "does this treatment solve more
    tasks?" question against one shared baseline, so they are one family, just
    as the treatment arms are on the judged track.

    ``correction`` feeds both the math and the recorded label. Naming the method
    twice — once as ``method=`` and once as a literal in the artifact — lets the
    two drift, so a reader could be told "holm" while BH was applied.
    """
    # A withheld record (p_exact None) tested nothing, so it is not in the family.
    tested = [
        h
        for h, cr in comparisons.items()
        if cr.get("mcnemar") and cr["mcnemar"].get("p_exact") is not None
    ]
    raw = [comparisons[h]["mcnemar"]["p_exact"] for h in tested]
    adjusted = adjust_pvalues(raw, method=correction)
    # The decision uses the unrounded adjusted p; the rounded one is recorded.
    exact = adjust_pvalues(raw, method=correction, rounded=False)
    for harness, adj, adj_exact in zip(tested, adjusted, exact, strict=True):
        mc = comparisons[harness]["mcnemar"]
        mc["p_adjusted"] = adj
        mc["correction"] = correction
        # Named so this family is not confused with the judged track's arm and
        # interaction families, which are corrected separately.
        mc["correction_family"] = "harnesses"
        mc["family_size"] = len(tested)
        mc["significant_adjusted"] = (
            None if adj_exact is None else bool(adj_exact < binary_stats.ALPHA)
        )


def _error_result(harness_id: str, task: TaskSpec, output_dir: Path, exc: Exception) -> HarnessResult:
    """Build a failed result for a cell whose harness raised, so the sweep
    survives. ``reward`` is ``None`` (the cell did not produce a verdict —
    distinct from a verified 0), and ``metrics.error`` carries the cause."""
    error = f"{type(exc).__name__}: {exc}"
    metrics: dict[str, Any] = {"error": error}
    if isinstance(exc, DockerAddressPoolExhausted):
        metrics.update(setup_error_code=exc.code, solver_started=False)
    return HarnessResult(
        harness=harness_id,
        task=task.name,
        command=[],
        returncode=1,
        elapsed_sec=0.0,
        reward=None,
        passed=False,
        stderr_tail=error,
        output_dir=str(output_dir),
        operations=[OperationRecord(type="harness", name=harness_id, status="error",
                                    metadata={"task": task.name})],
        metrics=metrics,
    )


def cell_output_dir(output_root: Path, task_name: str, harness_id: str, rep: int) -> Path:
    """Where one work cell (a task, a harness, a repeat) writes, under ``output_root``."""
    return output_root / task_name / _safe_id(harness_id) / f"run{rep}"


def _safe_id(value: str) -> str:
    """A directory name for a harness id. Characters Windows refuses, and a lone surrogate the file system cannot encode (U+D800..U+DC7F and U+DD00..U+DFFF; only U+DC80..U+DCFF map to a byte), become ``_`` and add a digest of the id, so ids that differ only in them stay apart."""
    name = value.replace("/", "_").replace(":", "_").replace(" ", "_")
    refused = r'[\\<>"|?*\ud800-\udc7f\udd00-\udfff]'
    if not re.search(refused, name):
        return name
    return re.sub(refused, "_", name) + "-" + hashlib.sha256(key_bytes(value)).hexdigest()[:8]
