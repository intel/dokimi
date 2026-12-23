# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo compare``: treatment arms against a baseline arm over the cells of one or more batches.

The unit is the task, not the cell. Repetitions of one task share its
difficulty, and rep 1 of one arm has nothing to do with rep 1 of another, so
cells are first reduced to one value per (task, arm, model):

- **gate**: the share of cells that passed the task's gate (a grader failure
  counts as a failure, as in ``repo report``);
- **score**: the mean of ``score.metric`` for score-only tasks (a grader
  failure counts as 0);
- **cost_usd**, **turns**: the per-cell means the harness reported;
- **first_prompt_tokens**: the mean of ``result.json`` ``agent.first_prompt_tokens`` (what the first
  main-thread call was sent: start-up plus the task) over the cells that have it. Like a process count, it is
  compared only when both arms report it for some shared task: a batch run before it was recorded has none;
- **first_useful_s**, **first_useful_steps**: the median seconds and steps to the first useful result (``first_useful``
  in ``result.json``, :mod:`.useful`) over the cells that observed it; compared like ``first_prompt_tokens``;
- **first_useful_rate**: the share of the cells that declare a first useful result, and have a verdict (not
  `unobserved` or `timeout`) and whose `steps` is not past the measure bound, that observed one, per task; the header counts observed of measured cells per arm and
  the unmeasured ones;
- **metric:<name>**: the mean of ``grade.json`` ``metrics.<name>`` over the cells that report it (``true`` is 1),
  for ``--metric``; ``judge:recall_judged`` reads the cell's ``hits_judged.json`` instead (:mod:`.compare_judged`);
- **pass^k**: for ``--pass-k K``, the chance that K cells drawn from the
  task's n all pass its gate, ``C(c,K)/C(n,K)`` over c passes (τ-bench). The
  gate is the per-cell rate; pass^k says whether the task passes every time.
  A task with fewer than K cells has none;
- **path_distance**: for ``--path-stability``, the mean order distance of the
  tool paths (``events.jsonl``, main thread) over every pair of the task's
  cells, 0 the same steps in the same order, 1 nothing in common
  (:mod:`dokimi.context.consistency`). A task with under two traced cells has
  none. A negative delta is a steadier path, not a better one.

A task enters a comparison only when both arms have a value for it; the others
are listed as unpaired, with the reason (no cells in one arm, a task kind that
differs between the arms, a measure one arm lacks). Per measure the comparison
gives the mean per-task delta (treatment minus baseline) with a 95% interval
over tasks, the tasks that went up, down or stayed, and a two-sided sign-flip
permutation p on the per-task deltas: exact up to :data:`~dokimi.eval.sign_flip.EXACT_MAX` non-zero
deltas, Monte Carlo above. The interval inverts that test (:mod:`dokimi.eval.sign_flip`, ``delta.method``): every
shift theta the test on the deltas minus theta does not reject at 5%, uncorrected, so it excludes 0 exactly when
p < 0.05; an end is open (``None``) at 5 or fewer tasks, and both are when every task ties. At one cell per task and arm the deltas are -1, 0
or +1 and the exact p equals McNemar's exact test; a row whose every value is 0 or 1 takes Tango's score interval
(``delta.method`` ``tango_score``, :func:`~dokimi.eval.sign_flip.sign_flip_row`), which does not invert p, and so does a
gate row of pass rates over 2 or more runs a task, on counts its design effect scales (``tango_score_clustered``, #2118). Holm's correction runs over
the gate and score comparisons of one invocation; cost, turns and metrics are
descriptive and keep their raw p.

Three notes keep a row from being misread; none changes the delta, its interval or p. A gate or score row of 2+ tasks
whose interval includes 0 is inconclusive, not "no effect": the note gives ``mde``, a planning figure: an
approximate, uncorrected t-based estimate of the mean delta a two-sided 5% one-sample t test detects with 80% power
at the row's spread, ``(t_0.975 + t_0.80) * sd / sqrt(n)`` over the per-task deltas, t at ``n - 1`` degrees of
freedom (in every row; ``None`` for one task, no spread, or a spread so large the figure leaves the float range), not the power of the sign-flip test nor of the
Holm-corrected decision. The sign-flip p over k changed tasks cannot go below ``2 / 2**k``, so at 5 or fewer no
effect of any size reaches p < 0.05: ``mde`` is ``None`` there too, and the note says how low p can go instead.
``mde`` is ``None`` too where a gate or score row's ``p_holm_floor`` (its ``p_holm`` with its p at that floor and the
family's other p as observed, :mod:`.compare_reach`) is not below 0.05, and the note names Holm: that floor decides
whether ``mde`` is given, not its size. A row whose changed tasks cannot give p < 0.05 is outside that family (it can
never reject, so it adds nothing to the multiplier): its ``p_holm`` and ``p_holm_floor`` are ``None``. A gate or score row whose interval excludes 0 while its ``p_holm`` is 0.05
or more (Holm lifted its p across 0.05; the interval agrees with the raw p) has ``interval_p_disagree``: the
interval is uncorrected, and ``p_holm`` decides the row (the inconclusive note then gives way to this one). A
``tango_score`` or ``tango_score_clustered`` row has it too where its interval excludes 0 while ``p_holm`` (the raw p outside Holm's family) is
0.05 or more, as five tasks up and none down give (p 0.0625), and the note says the interval is Tango's: that p
decides the row. On 0/1 values Tango's interval includes 0 at no p below 0.05 from 2 to 60 tasks; on pass rates
over runs it can (ten tasks each one run in five up: p 0.002, [-0.010, +0.393]), and the flag and note say so. A
descriptive row with p below 0.05 is named on a line saying its p is uncorrected and outside Holm's family.

``--task`` limits a comparison to some task ids: the others are left out, not listed as unpaired, and the
summary's ``task_filter`` records the selection; without ``--arm``, its ``dropped_arms`` names an arm with no
finished cell among it, which drops out of the comparison.

A gate or score comparison also says whether its tasks had room to move (``headroom``), since a zero delta
on a task set nobody can fail, or nobody can pass, is not evidence of no effect. A task's top is 1.0 for
gate and the task's ``score.max`` for score (recorded in ``result.json``; a batch without it has no known
top, so its score rows are never at ceiling). A pair is at the top only when both arms reach it and tie: a
score past ``score.max`` is an effect, not a top. ``ceiling``: both arms at the top on every paired task;
``floor``: both arms at 0 on every paired task; ``near_ceiling``: neither, at least 2 paired tasks, the
baseline at the top on all but at most one, and the treatment nowhere below the baseline, so at most one task
can improve and a gain resting on one task has a sign-flip p of 1. A pair whose baseline and treatment tops
differ is on two scales. A grader failure or an agent outage (an error result with no turn count or at most
one turn, or a non-zero exit with no turn count that is not a timeout) in either arm scores a 0 that says the
measurement failed, not that the task had no room. Any other case has no flag: ``None``. The flag is a note;
p and Holm are unchanged.

Every ``result.json`` ``process`` count a cell of the compared arms reports
(:mod:`.process_counts`: ``process:<key>``, ``counter:<name>``) is a measure
too, the per-task mean over the cells that have it, descriptive like cost. A
count only one arm reports for the shared tasks of a (treatment, model) (an
older batch, a counter one arm added) is not compared and a warning names it.

Each selector's batches are reported with the stamp ``repo run`` pins a batch
to (``tree``, ``eval_dir`` digest, ``image``) and the harness versions of its
cells. A warning is printed, not an error, when a bare ``ARM`` pools cells of
several batches, when a batch of a comparison has no stamp to compare, or when
the two arms of a comparison ran from different ``eval_dir`` or ``image``
stamps or harness versions, or their cells of one model were answered by
different models (``model_resolved``): the deltas then mix the treatment with
whatever else changed between the batches. A cell answered by another model
than it asked for is warned about as in ``repo report``. An image ``repo run``
tagged from the tree's own revision follows the tree, so it is compared only
against an ``--image`` given explicitly.

A treatment arm that added a file or an MCP server (``result.json``
``uptake``) whose agents used it in none of their cells is warned about too: its
deltas measure the patch's text (a guidance line, say), not the tool.

``leak`` lists, per compared arm with a guidance history, the replay tasks it may have seen (:mod:`.compare_leak`).
"""

from __future__ import annotations

import json
import math
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from dokimi.context.consistency import Run, run_from_events
from dokimi.eval.sign_flip import (
    ALPHA,
    EPS,
    METHOD,
    min_sign_flip_p,
    pair_magnitudes,
    round_off_zero,
    sign_flip_row,
    tie_scale,
    tie_widths,
    within,
)
from dokimi.eval.stats import correct_family
from dokimi.eval.finite_delta import checked_delta, checked_mean
from dokimi.eval.pass_rate_interval import fewest_runs, score_counts
from dokimi.model_names import same_model

from .compare_judged import (check_reported, judge_names, judge_warnings, judged_cells, judged_lines,
                             read_judged)
from .compare_leak import format_leak, leak_check
from .compare_interval import (COLUMNS, column_widths, format_delta, format_interval, includes_zero, table_cells,
                               table_line)
from .compare_reach import holm_family, holm_floor, min_detectable
from .compare_tasks import CompareError, select_tasks
from .compare_values import finite_values, task_values
from .process_counts import as_measure, process_order, process_values
from .report import (load_cells, mismatch_warnings, model_mismatch, refuse_mixed_executions, resolved_models,
                     unmeasured_note, uptake_counts)
from .useful import USEFUL_MEASURES, useful_arms_line, useful_counts

#: Measures Holm's correction runs over.
PRIMARY = ("gate", "score")
#: Descriptive measures compared only when both arms report them for some shared task (an older batch has none).
REPORTED = ("process:", "counter:", "first_prompt_tokens", "first_useful")
#: Batch stamp keys that must agree between the arms of a comparison; ``tree`` is shown but may differ (another
#: revision of the repository is a treatment of its own).
STAMP_KEYS = ("eval_dir", "image", "graders")


def parse_selector(text: str) -> tuple[str | None, str]:
    """``ARM`` or ``BATCH/ARM`` (batch = the batch directory's name) as ``(batch, arm)``."""
    batch, sep, arm = text.rpartition("/")
    if not arm or (sep and not batch):
        raise CompareError(f"bad arm selector {text!r}: expected ARM or BATCH/ARM")
    return (batch or None), arm


def selector_matches(selector: tuple[str | None, str], cell: dict[str, Any]) -> bool:
    batch, arm = selector
    return cell["arm"] == arm and (batch is None or cell["batch"] == batch)


def load_batches(batch_dirs: list[Path], metrics: tuple[str, ...] = (),
                 paths: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
    """Finished cells of every batch, each with its ``batch``, the requested ``grade.json`` metrics and,
    for ``paths``, its tool path (``path``, ``None`` without ``events.jsonl``)."""
    names = [d.resolve().name for d in batch_dirs]  # resolved: Path('.').name is empty
    if len(set(names)) != len(names):
        raise CompareError(f"batch directories must have distinct names: {', '.join(names)}")
    cells, missing = [], []
    for batch_dir, name in zip(batch_dirs, names, strict=True):
        found, gone = load_cells(batch_dir)
        missing += [f"{name}/{cell}" for cell in gone]
        for rec in found:
            rec["batch"] = name
            rec["metrics"] = _grade_metrics(batch_dir / rec["cell"] / "grade.json", metrics) if metrics else {}
            read_judged(batch_dir / rec["cell"], rec, metrics)  # judge:<field>, from hits_judged.json
            if paths:
                rec["path"] = _cell_path(batch_dir / rec["cell"] / "events.jsonl")
            cells.append(rec)
    return cells, missing


def batch_stamp(batch_dir: Path) -> dict[str, str]:
    """What ``repo run`` pinned the batch to (``_eval/batch.json``); empty for a batch that has none."""
    try:
        stamp = json.loads((batch_dir / "_eval" / "batch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # RecursionError: nested too deeply to parse, read as no stamp
        return {}
    return {k: str(v) for k, v in stamp.items() if k in ("tree", *STAMP_KEYS)} if isinstance(stamp, dict) else {}


def compare(batch_dirs: list[Path], baseline: str, treatments: list[str] | None = None,
            models: list[str] | None = None, metrics: tuple[str, ...] = (), seed: int = 0,
            pass_k: int | None = None, path_stability: bool = False, tasks: list[str] | None = None,
            *, exact: bool = False) -> dict[str, Any]:
    """``exact``: p and the mean delta at full precision (the ledger's verdicts read them); otherwise rounded as
    printed. The interval's ends are at 4 places either way (2 significant digits where that would be 0): bisection only knows them within 1e-7."""
    metrics = tuple(dict.fromkeys(metrics))
    judge_names(metrics)  # a judge: field it cannot read is refused before any cell is
    if pass_k is not None and pass_k < 1:
        raise CompareError(f"--pass-k must be at least 1, got {pass_k}")
    found, missing = load_batches(batch_dirs, metrics, path_stability)
    cells, missing, task_filter = select_tasks(found, missing, tasks, batch_dirs)
    # the arms and metrics are checked among the selected cells, so a miss may be the selection's doing
    scope = " among the --task selection" if task_filter else ""
    _check_metrics(metrics, cells, scope)
    base_sel = parse_selector(baseline)
    if not any(selector_matches(base_sel, c) for c in cells):
        raise CompareError(f"no finished cell matches the baseline {baseline!r}{scope}")
    if task_filter is not None:  # without --arm, an arm that ran none of the selected tasks would drop out unsaid
        task_filter["dropped_arms"] = ([] if treatments is not None
                                       else sorted(_other_arms(found, base_sel) - _other_arms(cells, base_sel)))
    treatments = _treatments(cells, baseline, base_sel, treatments, scope)
    compared = _in_models([c for c in cells if any(selector_matches(parse_selector(t), c) for t in [baseline, *treatments])],
                          models)  # a judged-recall file of an excluded arm or model does not count
    refuse_mixed_executions(compared, "batch")  # only the rows compared: a mixed arm left out does not block
    check_reported(metrics, compared, scope)
    measures = ["gate", "score", *([f"pass^{pass_k}"] if pass_k else []),
                *(["path_distance"] if path_stability else []), "cost_usd", "turns", "first_prompt_tokens",
                *USEFUL_MEASURES, *(f"metric:{m}" for m in metrics)]
    base_cells = [c for c in cells if selector_matches(base_sel, c)]
    base_vals = task_values(base_cells, metrics, pass_k, path_stability)
    useful = {baseline: useful_counts(_in_models(base_cells, models))}
    rows: list[dict[str, Any]] = []
    unpaired: list[dict[str, Any]] = []
    one_arm: list[str] = []
    measures += _process_measures(cells, [baseline, *treatments])
    for text in treatments:
        treat_cells = [c for c in cells if selector_matches(parse_selector(text), c)]
        treat_vals = task_values(treat_cells, metrics, pass_k, path_stability)
        useful[text] = useful_counts(_in_models(treat_cells, models))
        unpaired += _one_arm_models(text, base_vals, treat_vals, models)
        shared_models = sorted({m for m, _ in base_vals} & {m for m, _ in treat_vals})
        for model in [m for m in shared_models if not models or m in models]:
            skipped = _compare_model(text, model, base_vals, treat_vals, measures, seed, rows, unpaired, exact=exact)
            if skipped:
                one_arm.append(f"{text} {model}: only one arm reports {', '.join(skipped)} for any shared task; "
                               "not compared")
    _check_models(models, rows, unpaired)
    _holm(rows)
    provenance = _provenance(batch_dirs, cells, baseline, treatments, models)
    provenance["warnings"] += one_arm
    arm_cells = {text: _in_models([c for c in cells if selector_matches(parse_selector(text), c)], models)
                 for text in [baseline, *treatments]}
    judged = judged_cells(metrics, arm_cells)
    provenance["warnings"] += judge_warnings(judged)
    return {"batches": [str(d) for d in batch_dirs], "baseline": baseline, "treatments": treatments,
            "task_filter": task_filter, "cells": len(cells), "missing": missing, **provenance,
            "first_useful": useful, "judged_cells": judged, "comparisons": rows, "unpaired": unpaired,
            "leak": leak_check(batch_dirs, arm_cells)}


def _one_arm_models(treatment: str, base_vals: dict[tuple[str, str], dict[str, Any]],
                    treat_vals: dict[tuple[str, str], dict[str, Any]], models: list[str] | None) -> list[dict[str, Any]]:
    """The tasks of a model only one arm ran: it has no task to pair, so every task is unpaired."""
    base_models, treat_models = {m for m, _ in base_vals}, {m for m, _ in treat_vals}
    out = []
    for model in sorted(base_models ^ treat_models):
        if not models or model in models:
            seen, gone = (base_vals, "treatment") if model in base_models else (treat_vals, "baseline")
            out += [_unpaired(treatment, model, t, None, f"no cells in {gone}") for m, t in sorted(seen) if m == model]
    return out


def _provenance(batch_dirs: list[Path], cells: list[dict[str, Any]], baseline: str,
                treatments: list[str], models: list[str] | None = None) -> dict[str, Any]:
    """``sources`` (each selector's batches), ``stamps`` (each batch's pin and harness versions), ``uptake`` (each
    treatment's cells that used what its arm added), ``warnings``."""
    names = [d.resolve().name for d in batch_dirs]
    stamps = {name: {**batch_stamp(d), "harness_versions": sorted({str(c.get("harness_version"))
                                                                   for c in cells if c["batch"] == name}),
                     "model_resolved": sorted({m for c in cells if c["batch"] == name for m in resolved_models(c)})}
              for d, name in zip(batch_dirs, names, strict=True)}
    sources = {text: sorted({c["batch"] for c in cells if selector_matches(parse_selector(text), c)})
               for text in [baseline, *treatments]}
    uptake = {text: uptake_counts([c for c in cells if selector_matches(parse_selector(text), c)
                                   and (not models or c["model"] in models)]) for text in treatments}
    return {"sources": sources, "stamps": stamps, "uptake": {k: v for k, v in uptake.items() if v is not None},
            "warnings": _provenance_warnings(cells, baseline, treatments, sources, stamps, models)}


def _models_equivalent(base_models: set[str], treat_models: set[str]) -> bool:
    """Whether base and treatment model sets are equivalent under same_model() logic.

    Two resolved model sets are equivalent if each model in one matches a model in the other
    under same_model(). For each base model, there must be a matching treatment model and the
    reverse; the set sizes may differ, since one arm can hold several spellings of the same model
    across repetitions.
    """
    if base_models == treat_models:
        return True
    # Each base model needs an equivalent treatment model (same_model is symmetric: one call per pair)
    for base_model in base_models:
        if not any(same_model(base_model, treat_model) for treat_model in treat_models):
            return False
    # Check the reverse: every treatment model matches some base model
    for treat_model in treat_models:
        if not any(same_model(treat_model, base_model) for base_model in base_models):
            return False
    return True


def _provenance_warnings(cells: list[dict[str, Any]], baseline: str, treatments: list[str],
                         sources: dict[str, list[str]], stamps: dict[str, dict[str, Any]],
                         models: list[str] | None = None) -> list[str]:
    """Pooled batches and stamp mismatches between the arms of each comparison; model checks only of ``models``."""
    out = [f"{text} pools cells of {len(batches)} batches ({', '.join(batches)}); name one as BATCH/ARM"
           for text, batches in sources.items() if parse_selector(text)[0] is None and len(batches) > 1]
    unstamped = set()
    for text in treatments:
        batches = sorted(set(sources[baseline]) | set(sources[text]))
        for b in batches if len(batches) > 1 else ():  # the arms of one batch share its pin
            if b not in unstamped and not any(k in stamps[b] for k in STAMP_KEYS):
                unstamped.add(b)
                out.append(f"batch {b} has no stamp (_eval/batch.json); its eval_dir, image and graders are not compared")
        for key in STAMP_KEYS:
            pinned = [b for b in batches if key in stamps[b]]
            if key == "image" and all(_built_from_tree(stamps[b]) for b in pinned):
                continue  # each image follows its own tree, and another tree is the treatment
            seen = {stamps[b][key] for b in pinned}
            if len(seen) > 1:
                out.append(f"{text} vs {baseline}: the batches ran from different {key} ({', '.join(sorted(seen))})")
        versions = {str(c.get("harness_version")) for sel in (baseline, text) for c in cells
                    if selector_matches(parse_selector(sel), c)}
        if len(versions) > 1:
            out.append(f"{text} vs {baseline}: cells ran on different harness versions ({', '.join(sorted(versions))})")
        out += _arm_warnings(cells, baseline, text, models)
    compared = [c for c in cells if (not models or c["model"] in models)
                and any(selector_matches(parse_selector(sel), c) for sel in (baseline, *treatments))]
    return out + mismatch_warnings(model_mismatch(compared))


def _arm_warnings(cells: list[dict[str, Any]], baseline: str, text: str, models: list[str] | None) -> list[str]:
    """Resolved-model mismatches between ``baseline`` and ``text``, and a treatment whose agent used nothing it added."""
    out = []
    arms = [[c for c in cells if selector_matches(parse_selector(sel), c) and (not models or c["model"] in models)]
            for sel in (baseline, text)]
    for model in sorted({c["model"] for c in arms[0]} & {c["model"] for c in arms[1]}):
        base, treat = ({m for c in arm if c["model"] == model for m in resolved_models(c)} for arm in arms)
        if base and treat and not _models_equivalent(base, treat):
            out.append(f"{text} vs {baseline}: model {model} was answered by {', '.join(sorted(base))} in "
                       f"baseline, {', '.join(sorted(treat))} in treatment")
    uptake = uptake_counts(arms[1])
    if uptake and uptake["cells"] and not uptake["used"]:
        out.append(f"{text}: the agent used none of what the arm added in {uptake['cells']} cell(s); "
                   "a delta measures the patch's text, not the tool")
    # A labelled cell on a host that misses its task (or could not be checked) is pooled like any other: say so.
    missed = sorted({c["task"] for arm in arms for c in arm if "host_match" in c and c["host_match"].get("met") is not True})
    if missed:
        out.append(f"{text} vs {baseline}: cells run in host label mode (--label-host or the manifest's "
                   "label_host) on a host that misses the task's requirements "
                   f"or could not be checked are pooled (tasks {', '.join(missed)}); not a measured pass")
    return out


def _built_from_tree(stamp: dict[str, Any]) -> bool:
    """Whether the stamped image is the one ``repo run`` tags from the tree (``dokimi/<id>:<sha12>``, or
    ``:worktree-<digest>`` for a working tree), not one ``--image`` named."""
    repo, _, tag = stamp.get("image", "").rpartition(":")
    revision = stamp.get("tree", "").rpartition("@")[2]
    return repo.startswith("dokimi/") and (tag.startswith("worktree-") or bool(revision) and tag == revision[:12])


def _process_measures(cells: list[dict[str, Any]], selectors: list[str]) -> list[str]:
    """The ``process`` counters any cell of the compared arms reports; none when no cell has ``process``."""
    sels = [parse_selector(text) for text in selectors]
    found = {k for c in cells if any(selector_matches(s, c) for s in sels) for k in process_values(c)}
    return sorted(found, key=process_order)


def _check_metrics(metrics: tuple[str, ...], cells: list[dict[str, Any]], scope: str = "") -> None:
    """A ``--metric`` that no finished cell reports is a typo or not a number: refuse it, not print nothing."""
    judged = judge_names(metrics)  # read after the arms are resolved, by check_reported
    unknown = [m for m in metrics if m not in judged and not any(m in c["metrics"] for c in cells)]
    if unknown:
        raise CompareError(f"no finished cell reports a numeric or boolean --metric {', '.join(unknown)}{scope}")


def _check_models(models: list[str] | None, rows: list[dict[str, Any]], unpaired: list[dict[str, Any]]) -> None:
    """A ``--model`` that no comparison has is a typo or a model of no shared task: refuse it, not print nothing."""
    unknown = sorted(set(models or ()) - {r["model"] for r in rows} - {u["model"] for u in unpaired})
    if unknown:
        raise CompareError(f"no compared cells for --model {', '.join(unknown)}")


def _holm(rows: list[dict[str, Any]]) -> None:
    """``p_holm`` on the gate and score rows, corrected as one family; their ``interval_p_disagree`` reads it.
    A row whose changed tasks cannot give p < :data:`ALPHA` is out of the family: its ``p_holm`` is None.
    ``p_holm_floor`` is a row's ``p_holm`` at its p floor: where it cannot go below :data:`ALPHA`, ``mde`` is None."""
    primary = [r for r in rows if r["measure"] in PRIMARY]
    ps = [r["p"] for r in primary]
    changed = [r["up"] + r["down"] for r in primary]
    for i, (row, (p, below)) in enumerate(zip(primary, correct_family(holm_family(ps, changed)), strict=True)):
        d = row["delta"]
        row["p_holm"] = p
        if below is not None:  # else the raw p decides, as sign_flip_summary compared it
            row["interval_p_disagree"] = includes_zero(d["lo"], d["hi"]) == below
        if p is not None:
            row["p_holm_floor"], reachable = holm_floor(ps, changed, i)
            row["mde"] = row["mde"] if reachable else None


def _in_models(cells: list[dict[str, Any]], models: list[str] | None) -> list[dict[str, Any]]:
    """The cells of the models compared (all of them without ``--model``)."""
    return [c for c in cells if not models or c["model"] in models]


def _compare_model(treatment: str, model: str, base_vals: dict[tuple[str, str], dict[str, Any]],
                   treat_vals: dict[tuple[str, str], dict[str, Any]], measures: list[str], seed: int,
                   rows: list[dict[str, Any]], unpaired: list[dict[str, Any]], *, exact: bool = False) -> list[str]:
    """Append one row per measure of one (treatment, model), and the tasks only one arm has.

    Returns the :data:`REPORTED` measures only one arm reports for any shared task: they are skipped, not unpaired.
    """
    base_tasks = {t for m, t in base_vals if m == model}
    treat_tasks = {t for m, t in treat_vals if m == model}
    for task in sorted(base_tasks ^ treat_tasks):
        unpaired.append(_unpaired(treatment, model, task, None,
                                  "no cells in " + ("treatment" if task in base_tasks else "baseline")))
    shared = sorted(base_tasks & treat_tasks)
    useful_ok = []  # the tasks whose first useful results pair: one kind in both arms, or a declaration in one
    for task in shared:
        b, t = base_vals[(model, task)]["kind"], treat_vals[(model, task)]["kind"]
        if b != t:  # batches of different eval trees: the primary result of this task has no pair
            unpaired.append(_unpaired(treatment, model, task, None, f"{b} task in baseline, {t} in treatment"))
        bk, tk = base_vals[(model, task)]["useful_kind"], treat_vals[(model, task)]["useful_kind"]
        if (bk and tk and bk != tk) or "mixed" in (bk, tk):  # a command's timing and an edit's are not one measure
            unpaired.append(_unpaired(treatment, model, task, "first_useful",
                                      f"first useful kinds differ: {bk} in baseline, {tk} in treatment"))
        else:
            useful_ok.append(task)
    skipped = []
    for measure in measures:
        tasks = useful_ok if measure.startswith("first_useful") else shared
        if measure.startswith(REPORTED):
            has = [any(vals[(model, t)]["values"].get(measure) is not None for t in tasks)
                   for vals in (base_vals, treat_vals)]
            if not all(has):  # an arm that reports none of it at all (an older batch) leaves no task out of a pair
                if any(has):
                    skipped.append(measure)
                continue
        row = _compare_measure(treatment, model, measure, tasks, base_vals, treat_vals, seed, unpaired, exact=exact)
        if row is not None:
            rows.append(row)
    return skipped


def _measure_pairs(treatment: str, model: str, shared: list[str], base_vals: dict[tuple[str, str], dict[str, Any]],
                   treat_vals: dict[tuple[str, str], dict[str, Any]], measure: str,
                   unpaired: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The paired tasks of one measure; the tasks lacking it go to ``unpaired``.

    ``pass^K`` and ``path_distance`` are optional: a score task has no ``pass^K``, and a task with too
    few cells for either is one line with a count, not one entry per task."""
    pairs, short = [], 0
    for task in shared:
        base, treat = base_vals[(model, task)], treat_vals[(model, task)]
        if measure in PRIMARY and not base["kind"] == treat["kind"] == measure:
            continue  # a task of the other kind, or one listed above
        if measure.startswith("pass^") and "score" in (base["kind"], treat["kind"]):
            continue  # pass^K is a gate measure: a score task has none to lack
        if measure.startswith("first_useful") and base["values"].get(measure) is None \
                and treat["values"].get(measure) is None:
            continue  # a task neither arm declares a first useful result for: no pair, and no warning
        pair = _pair(task, base, treat, measure)
        if pair is not None:
            pairs.append(pair)
        elif measure.startswith("pass^") or measure == "path_distance":
            short += 1
        else:
            lacking = [arm for arm, v in (("baseline", base), ("treatment", treat))
                       if v["values"].get(measure) is None]
            unpaired.append(_unpaired(treatment, model, task, measure, f"no {measure} in {' or '.join(lacking)}"))
    if short:
        unpaired.append(_unpaired(treatment, model, f"{short} task(s)", measure,
                                  f"too few cells in baseline or treatment for {measure}"))
    return pairs


def _compare_measure(treatment: str, model: str, measure: str, shared: list[str],
                     base_vals: dict[tuple[str, str], dict[str, Any]],
                     treat_vals: dict[tuple[str, str], dict[str, Any]], seed: int,
                     unpaired: list[dict[str, Any]], *, exact: bool = False) -> dict[str, Any] | None:
    """The row of one measure over the shared tasks of one (treatment, model), or None with no pair."""
    pairs = _measure_pairs(treatment, model, shared, base_vals, treat_vals, measure, unpaired)
    if not pairs:
        return None
    flag, extra = None, dict[str, int]()
    if measure in PRIMARY:
        tops = [(base_vals[(model, p["task"])]["top"], treat_vals[(model, p["task"])]["top"]) for p in pairs]
        failed = [base_vals[(model, p["task"])]["grader_failed"]
                  or treat_vals[(model, p["task"])]["grader_failed"] for p in pairs]
        flag = headroom(pairs, tops, failed)
        extra = {"unmeasured": sum(failed)} if exact else {}  # the ledger reads it; plain rows are unchanged
    return {"treatment": treatment, "model": model, "measure": measure,
            **sign_flip_summary(pairs, measure, seed=seed, exact=exact), "headroom": flag, **extra}


def headroom(pairs: list[dict[str, Any]], tops: list[tuple[float | None, float | None]],
             failed: list[bool] | None = None) -> str | None:
    """``ceiling``, ``floor``, ``near_ceiling`` or ``None`` for one gate or score comparison (module docstring).

    ``tops`` holds each pair's (baseline, treatment) top value, ``None`` where it is not known; ``failed``
    marks the pairs with a grader failure or an agent outage in either arm (its 0 is not a measurement).
    """
    if any(b != t for b, t in tops):
        return None  # two scales: neither "at the top" nor the delta compares
    if failed and any(failed):
        return None  # its 0 is not a measurement, at either end (a score.max of 0 would read it as the top)

    def at_top(value: float, top: float | None) -> bool:
        return top is not None and value >= top - EPS

    # score.max is what the oracle must reach, not a bound: a pair that moved past it is an effect, not a top
    base_top = [at_top(p["baseline"], b) and abs(p["treatment"] - p["baseline"]) <= EPS
                for p, (b, _) in zip(pairs, tops, strict=True)]
    if all(base_top) and all(at_top(p["treatment"], t) for p, (_, t) in zip(pairs, tops, strict=True)):
        return "ceiling"
    if all(abs(p["baseline"]) <= EPS and abs(p["treatment"]) <= EPS for p in pairs):
        return "floor"
    if (len(pairs) >= 2 and base_top.count(False) <= 1
            and all(p["treatment"] >= p["baseline"] - EPS for p in pairs)):
        return "near_ceiling"
    return None


def _unpaired(treatment: str, model: str, task: str, measure: str | None, reason: str) -> dict[str, Any]:
    """A task left out of the comparison: of every measure (``measure`` None), of the first useful ones
    (``first_useful``: the three ``first_useful_*`` measures) or of one."""
    return {"treatment": treatment, "model": model, "task": task, "measure": measure, "reason": reason}


def _other_arms(cells: list[dict[str, Any]], base_sel: tuple[str | None, str]) -> set[str]:
    """Every other arm that has cells; the baseline's own arm from another batch is named by its batch."""
    return {f"{c['batch']}/{c['arm']}" if c["arm"] == base_sel[1] else c["arm"]
            for c in cells if not selector_matches(base_sel, c)}


def _treatments(cells: list[dict[str, Any]], baseline: str, base_sel: tuple[str | None, str],
                treatments: list[str] | None, scope: str = "") -> list[str]:
    """The treatment selectors to compare, checked: each matches cells, and none of the baseline's."""
    if treatments is not None and not treatments:
        raise CompareError("no treatment arms named; leave --arm out to compare every other arm")
    if treatments is None:
        treatments = sorted(_other_arms(cells, base_sel))
    for text in treatments:
        sel = parse_selector(text)
        if sel == base_sel:
            raise CompareError(f"treatment {text!r} is the baseline")
        matched = [c for c in cells if selector_matches(sel, c)]
        if not matched:
            raise CompareError(f"no finished cell matches the treatment {text!r}{scope}")
        if any(selector_matches(base_sel, c) for c in matched):
            raise CompareError(f"treatment {text!r} also matches cells of the baseline {baseline!r}; "
                               "name its batch (BATCH/ARM)")
    # a repeated arm would double its rows and its share of Holm's family; so would two spellings of one arm
    treatments = list(dict.fromkeys(treatments))
    selected: dict[frozenset[tuple[str, str]], str] = {}
    for text in treatments:
        sel = parse_selector(text)
        key = frozenset((c["batch"], c["cell"]) for c in cells if selector_matches(sel, c))
        if key in selected:
            raise CompareError(f"treatments {selected[key]!r} and {text!r} select the same cells; name one")
        selected[key] = text
    return treatments


def _pair(task: str, base: dict[str, Any], treat: dict[str, Any], measure: str) -> dict[str, Any] | None:
    """One task's values of ``measure`` in both arms, or ``None`` when either arm has none.

    ``n_baseline``/``n_treatment`` count the cells behind each value: for a metric, the cells that report it.
    """
    bv, tv = base["values"].get(measure), treat["values"].get(measure)
    if bv is None or tv is None:
        return None
    out = {"task": task, "baseline": bv, "treatment": tv, "delta": checked_delta(tv, bv, CompareError, f"task '{task}'"),
           "n_baseline": base["n"][measure], "n_treatment": treat["n"][measure]}
    if measure.startswith("first_useful"):  # a compared task has one kind: the row shows which
        out["useful_kind"] = base["useful_kind"]
    return out


def sign_flip_summary(pairs: list[dict[str, Any]], measure: str = "gate", seed: int = 0, *,
                   exact: bool = False) -> dict[str, Any]:
    """Statistics over per-task pairs ``{task, baseline, treatment, delta, ...}``.

    This is the sign-flip summary of one repo-compare row: a permutation test on the signs of the deltas. It is not
    :func:`dokimi.eval.stats.paired_summary`, which describes eval records and runs no test; the two shared a name
    until this one was renamed ``sign_flip_summary``.

    The values are taken at full precision and rounded only in the output: rounded rates such as 1/3 and 2/3
    no longer sum to the same totals, which would move sign patterns across the observed one in the
    permutation test. Every measure's interval inverts the row's sign-flip test (:func:`~dokimi.eval.sign_flip.sign_flip_interval`,
    ``delta.method``), so it excludes 0 exactly when the raw p is below 0.05, except on a row of 0/1 values, which takes Tango's (``tango_score``),
    and on a gate row of pass rates over 2 or more runs a task, which takes Tango's on counts its design effect scales (``tango_score_clustered``, :func:`~dokimi.eval.pass_rate_interval.fewest_runs`, #2118); an end is ``None`` where it is open,
    as both are at 5 or fewer tasks, one task included, and when every task ties. ``mde`` and ``interval_p_disagree`` are the reading aids of
    the module docstring; both read the raw p here, and :func:`compare` revisits both on a gate or score row once
    Holm's p is known. ``measure`` is read for that gate row only: every other measure gets the same statistics.
    """
    deltas = [p["delta"] for p in pairs]
    values = [p["treatment"] for p in pairs], [p["baseline"] for p in pairs]
    magnitudes = pair_magnitudes(*values)
    widths = tie_widths(magnitudes, len(deltas))  # a tie is within float noise of the pair's own values
    changed = [m for m, d, w in zip(magnitudes, deltas, widths, strict=True) if abs(d) > w]  # the spread is read at their scale
    mean = checked_mean(deltas, CompareError)
    try:
        row = sign_flip_row(deltas, seed=seed, exact=exact, magnitudes=magnitudes, counts=score_counts(*values, fewest_runs(pairs) if measure == "gate" else None))
        sd = statistics.stdev(deltas) if len(deltas) > 1 else 0.0
    except OverflowError as exc:  # finite deltas whose sum or spread leaves the float range: no test to run
        raise CompareError("the deltas of the tasks are too large to test: a sum or a spread of them leaves the float range") from exc
    p, lo, hi = row["p"], row["ci_lo"], row["ci_hi"]
    reachable = min_sign_flip_p(row["n_changed"]) < ALPHA  # else no effect can be detected
    return {
        "n_tasks": len(pairs),
        "baseline_mean": _round(_mean([p["baseline"] for p in pairs])),
        "treatment_mean": _round(_mean([p["treatment"] for p in pairs])),
        "delta": {"mean": mean if exact else within(round_off_zero(mean, 4), lo, hi), "lo": lo, "hi": hi,
                  "method": row["method"]},
        "p": p,
        "p_holm": None,
        "p_holm_floor": None,
        "mde": _round(min_detectable(sd, len(deltas))) if sd > EPS * tie_scale(changed) and reachable else None,
        "interval_p_disagree": p is not None and includes_zero(lo, hi) == (p < ALPHA),
        "up": sum(d > w for d, w in zip(deltas, widths, strict=True)),
        "down": sum(d < -w for d, w in zip(deltas, widths, strict=True)),
        "tied": sum(abs(d) <= w for d, w in zip(deltas, widths, strict=True)),
        "tasks": [{**p, "baseline": _round(p["baseline"]), "treatment": _round(p["treatment"]),
                   "delta": _round(p["delta"])} for p in pairs],
    }


def format_compare(summary: dict[str, Any]) -> str:
    lines = _format_header(summary)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in summary["comparisons"]:
        groups[(row["treatment"], row["model"])].append(row)
    widths = column_widths([table_cells(r) for r in summary["comparisons"]])
    family = sum(r["p_holm"] is not None for r in summary["comparisons"])  # the rows Holm corrected together
    for (treatment, model), rows in groups.items():
        lines += ["", f"{treatment} vs {summary['baseline']}, model {model}",
                  table_line([header for header, _, _ in COLUMNS] + ["up/down/tied"], widths)]
        lines += [table_line(table_cells(r), widths) for r in rows]
        for r in rows:
            if r["measure"] in PRIMARY:
                moved = [t for t in r["tasks"] if round(t["delta"], 6)]  # below 5e-7 is float noise, not a change
                if moved:
                    lines.append(f"  {r['measure']} changed: " + ", ".join(
                        f"{t['task']} {format_delta(t['delta'])}" for t in sorted(moved, key=lambda t: t["delta"])))
                if r["headroom"]:
                    lines.append(f"  {r['measure']} {_headroom_note(r)}")
        lines += _reading_notes(rows, family)
    lines += format_leak(summary.get("leak", []))
    if summary["unpaired"]:
        shown = summary["unpaired"][:10]
        lines.append("unpaired: " + ", ".join(
            f"{u['task']} ({u['model']}, {u['reason']})" for u in shown)
            + (f" and {len(summary['unpaired']) - len(shown)} more" if len(summary["unpaired"]) > 10 else ""))
    if summary["missing"]:
        lines.append(f"{len(summary['missing'])} cells missing (no result.json): `repo report` lists them")
    lines += judged_lines(summary.get("judged_cells"))
    lines += [f"uptake: {text} used what its arm added in {u['used']}/{u['cells']} cell(s){unmeasured_note(u)}"
              for text, u in summary.get("uptake", {}).items()]
    lines += [f"warning: {w}" for w in summary["warnings"]]
    return "\n".join(lines)


def _reading_notes(rows: list[dict[str, Any]], family: int) -> list[str]:
    """One comparison's notes against a misreading (module docstring), ``family`` Holm's rows; no number changes."""
    out = []
    for r in rows:
        d, primary = r["delta"], r["measure"] in PRIMARY
        if primary and r["interval_p_disagree"]:  # Holm lifted p past ALPHA, or Tango's interval excludes 0 first
            name, p = ("p", r["p"]) if r["p_holm"] is None else ("p_holm", r["p_holm"])
            why = "uncorrected" if d["method"] == METHOD else "Tango's score interval, not the sign-flip test's"
            side = ("includes", "<") if includes_zero(d["lo"], d["hi"]) else ("excludes", "≥")  # includes: pass rates (#2118)
            out.append(f"  {r['measure']}: the interval {format_interval(d['lo'], d['hi'])} {side[0]} 0 but {name} "
                       f"{p:.4g} is {side[1]} {ALPHA}: the interval is {why}; {name} decides this row")
        elif primary and (note := _inconclusive_note(r, family)):
            out.append(note)
    low = [r["measure"] for r in rows if r["measure"] not in PRIMARY and r["p"] is not None and r["p"] < ALPHA]
    if low:
        out.append(f"  p < {ALPHA} on {', '.join(low)}: descriptive rows, their p uncorrected and outside Holm's "
                   "family, which covers gate and score only")
    return out


def _mde_text(mde: float) -> str:
    """``mde`` at 3 decimals; at 2 significant digits in scientific notation below 0.0005 (``2.6e-12``, not 0.000) and from 1e6."""
    if 0 < mde < 0.0005:
        return f"{mde:.1e}"
    return f"{mde:.3f}" if mde < 1e6 else f"{mde:.3e}"  # a figure near the float range is no 300-digit string


def _inconclusive_note(r: dict[str, Any], family: int) -> str | None:
    """The note of a gate or score row of 2+ tasks whose interval includes 0: its ``mde``, or why it has none."""
    if r["n_tasks"] < 2 or not includes_zero(r["delta"]["lo"], r["delta"]["hi"]):
        return None
    head = f"  {r['measure']} inconclusive: the interval includes 0; "
    if r["mde"] is not None:
        mde = _mde_text(r["mde"])
        return head + (f"an uncorrected t-test estimate puts the effect 80% power detects at this spread at about "
                       f"±{mde} ({r['n_tasks']} tasks), before Holm and not for the sign-flip test")
    changed, holm = r["up"] + r["down"], r["p_holm_floor"]
    if r["p"] is None or (floor := min_sign_flip_p(changed)) < ALPHA and holm < ALPHA:
        return None  # every delta tied, no spread, or an mde beyond the float range
    if floor >= ALPHA:
        return head + (f"with {changed} changed task{'' if changed == 1 else 's'} the sign-flip p cannot go below "
                       f"{floor:.4g}: no effect can reach p < {ALPHA} here")
    return head + (f"with Holm over {family} rows that can reach p < {ALPHA}, p_holm cannot go below {holm:.4g} "
                   f"here: no effect can reach p_holm < {ALPHA}")


def _headroom_note(row: dict[str, Any]) -> str:
    n, gate = row["n_tasks"], row["measure"] == "gate"
    if row["headroom"] == "ceiling":
        return (f"ceiling: both arms {'pass' if gate else 'reach score.max on'} all {n} paired tasks; "
                "no headroom to show an effect")
    if row["headroom"] == "floor":
        return f"floor: both arms {'fail' if gate else 'score 0 on'} all {n} paired tasks; no headroom to show an effect"
    return (f"near ceiling: the baseline {'passes' if gate else 'reaches score.max on'} all but at most one of "
            f"{n} paired tasks; too few can improve to show a gain")


def _format_header(summary: dict[str, Any]) -> list[str]:
    lines = [f"baseline {summary['baseline']}: {summary['cells']} finished cells in "
             f"{len(summary['batches'])} batch(es), {len(summary['missing'])} missing"]
    if summary.get("task_filter"):
        lines.append(f"  tasks: {len(summary['task_filter']['tasks'])} of {summary['task_filter']['of']} (--task)")
        if summary["task_filter"].get("dropped_arms"):
            lines.append(f"  not compared, no finished cell among the --task selection: "
                         f"{', '.join(summary['task_filter']['dropped_arms'])}")
    for text, batches in summary["sources"].items():
        lines.append(f"  {text}: {', '.join(batches)}")
    if (useful := useful_arms_line(summary.get("first_useful", {}))):
        lines.append("  " + useful)
    for name, stamp in summary["stamps"].items():
        shown = [f"{k} {stamp[k][:12] if k in ('eval_dir', 'graders') else stamp[k]}" for k in ("tree", *STAMP_KEYS) if k in stamp]
        lines.append(f"  batch {name}: " + ", ".join([*shown, "harness " + ", ".join(stamp["harness_versions"])]))
    return lines


def _cell_path(path: Path) -> Run | None:
    """A cell's main-thread tool path from its ``events.jsonl``; ``None`` when it has none."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except (ValueError, RecursionError):  # a deeply nested line is as unreadable as a broken one
            continue
    run = run_from_events(events, str(path))
    return run if run.events else None  # a crashed cell leaves no path; it is not a steady one


def _grade_metrics(path: Path, names: tuple[str, ...]) -> dict[str, float]:
    """The requested numeric or boolean ``metrics`` of a cell's ``grade.json``; absent ones are left out."""
    try:
        grade = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    found = grade.get("metrics") if isinstance(grade, dict) else None
    if not isinstance(found, dict):
        return {}
    out = {}
    for name in names:
        value = found.get(name)
        if isinstance(value, bool):
            out[name] = 1.0 if value else 0.0
        elif (num := as_measure(value)) is not None:  # NaN, inf and a huge number are not measurements
            out[name] = num
    return out


def _mean(values: list[Any]) -> float | None:
    nums = finite_values(values)
    return sum(nums) / len(nums) if nums else None


def _round(value: float | None) -> float | None:
    """``value`` at 6 places, or at 2 significant digits where that would be 0.0; ``None`` for a non-finite one."""
    if value is None:
        return None
    number = float(value)  # a numpy float64 would warn on overflow while rounding
    return round_off_zero(number, 6) if math.isfinite(number) else None

