# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``repo compare --ledger``: one verdict per guidance rule, from the cases it was written to prevent.

A ledger (``repo_ledger.v1``, dokimi/docs/rule-ledger.md) gives each rule its hypothesis, the arm that
carries it, the task ids of the cases standing for the failures it prevents, and the date it was last
reviewed. Each rule is compared with its baseline by :func:`.compare.compare` over its own cases, so the
pairing, headroom and provenance warnings are those of ``repo compare``. The rules' p values are
Holm-corrected together here, not in the comparison's own family; a rule whose changed cases cannot
reach p < alpha stays out of that family.

Verdicts are computed, cutting is not: ``keep`` (the arm beats its baseline on the linked cases at
Holm-adjusted p below alpha), ``review`` (the baseline beats it at that level), ``insufficient-evidence``
(anything else, with the reason). A review date older than the policy allows is a warning, not a verdict.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from dokimi.artifacts import schema_errors
from dokimi.eval.comparison_verdict import ComparisonVerdict, decide
from dokimi.eval.pass_rate_interval import SCORE_METHODS
from dokimi.eval.sign_flip import ALPHA, EPS, min_sign_flip_p
from dokimi.eval.stats import adjust_pvalues
from dokimi.files import InputError, read_json_input

from .compare import PRIMARY, compare, load_batches, parse_selector, selector_matches
from .compare_interval import format_interval, format_value, includes_zero
from .compare_tasks import CompareError

KEEP, REVIEW, INSUFFICIENT = "keep", "review", "insufficient-evidence"
DEFAULT_REVIEW_DAYS = 180
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # repo_ledger.v1's rule id


class LedgerError(ValueError):
    """A ledger that cannot be read or does not validate; the message says where."""


@dataclass(frozen=True)
class Rule:
    id: str
    hypothesis: str
    arm: str
    cases: tuple[str, ...]
    reviewed: date
    baseline: str | None
    text: str | None
    source: str | None


@dataclass(frozen=True)
class Ledger:
    rules: tuple[Rule, ...]
    alpha: float
    review_within_days: int


def load_ledger(path: Path) -> Ledger:
    """The ledger in ``path``, validated against ``repo_ledger.v1`` and checked for duplicate ids."""
    try:
        raw = read_json_input(path)  # the shared reader: deep nesting is refused there too (RecursionError)
    except InputError as exc:
        raise LedgerError(f"ledger: {exc}") from exc
    errors = schema_errors("repo_ledger.v1", raw)
    if errors:
        raise LedgerError(f"{path}: " + "; ".join(errors))
    rules, seen = [], set()
    for entry in raw["rules"]:
        if not _ID.fullmatch(entry["id"]):  # the schema's pattern ends in `$`, which also matches before a newline
            raise LedgerError(f"{path}: rule id {entry['id']!r} is not a valid id")
        rule = _rule(entry, path)
        if rule.id in seen:
            raise LedgerError(f"{path}: rule id {rule.id!r} is listed twice")
        seen.add(rule.id)
        rules.append(rule)
    policy = raw.get("policy", {})
    alpha = float(policy.get("alpha", ALPHA))
    if not math.isfinite(alpha):  # json.loads reads NaN; it would make every verdict insufficient-evidence
        raise LedgerError(f"{path}: policy.alpha must be a finite number, not {alpha}")
    return Ledger(tuple(rules), alpha,
                  int(policy.get("review_within_days", DEFAULT_REVIEW_DAYS)))


def _rule(entry: dict[str, Any], path: Path) -> Rule:
    try:
        parse_selector(entry["arm"])
        if entry.get("baseline") is not None:
            parse_selector(entry["baseline"])
        reviewed = date.fromisoformat(entry["reviewed"])
    except ValueError as exc:  # a bad selector (CompareError is one) or an impossible date such as 2026-02-30
        raise LedgerError(f"{path}: rule {entry['id']!r}: {exc}") from exc
    if entry.get("baseline") == entry["arm"]:  # a typo would otherwise read as a verdict of not measured
        raise LedgerError(f"{path}: rule {entry['id']!r}: its arm {entry['arm']!r} is its own baseline")
    return Rule(id=entry["id"], hypothesis=entry["hypothesis"], arm=entry["arm"], cases=tuple(entry["cases"]),
                reviewed=reviewed, baseline=entry.get("baseline"), text=entry.get("rule"), source=entry.get("source"))


def evaluate(ledger: Ledger, batch_dirs: list[Path], baseline: str, models: list[str] | None = None,
             seed: int = 0, today: date | None = None, ledger_name: str = "") -> dict[str, Any]:
    """One result per rule and model: paired statistics, Holm-adjusted p, verdict and reason."""
    today = today or date.today()  # noqa: DTZ011 - a review is dated in the writer's local time, not UTC
    cells = load_batches(batch_dirs)[0]
    known = {c["task"] for c in cells}
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    for rule in ledger.rules:
        _check_arm(rule, rule.baseline or baseline, cells, ledger_name)
        rule_entries = _rule_entries(rule, batch_dirs, baseline, models, known, seed, warnings)
        age = (today - rule.reviewed).days
        stale = age < 0 or age > ledger.review_within_days
        if age < 0:
            note = f"review date {rule.reviewed.isoformat()} is after {today.isoformat()}: check the date"
        else:
            note = (f"review date {rule.reviewed.isoformat()} is {age} days old (policy: "
                    f"{ledger.review_within_days}): re-review the rule")
        for entry in rule_entries:
            entry.update(reviewed=rule.reviewed.isoformat(), days_since_review=age, stale=stale)
            if stale:  # a new list: error entries of one rule share their head's warnings list
                entry["warnings"] = [*entry["warnings"], note]
        entries += rule_entries
    _holm(entries, ledger.alpha)
    for entry in entries:
        entry["verdict"], entry["reason"] = _verdict(entry, ledger.alpha)
    return {"ledger": ledger_name, "alpha": ledger.alpha, "review_within_days": ledger.review_within_days,
            "today": today.isoformat(), "family": sum(_in_family(e, ledger.alpha) for e in entries),
            "rules": entries, "warnings": list(dict.fromkeys(warnings))}


def _check_arm(rule: Rule, base: str, cells: list[dict[str, Any]], ledger_name: str) -> None:
    """Refuse a rule whose arm is its baseline or also selects its cells: a typo, not a not-measured verdict."""
    where = f"{ledger_name}: " if ledger_name else ""
    if rule.arm == base:
        raise LedgerError(f"{where}rule {rule.id!r}: its arm {rule.arm!r} is its own baseline")
    arm_sel, base_sel = parse_selector(rule.arm), parse_selector(base)
    if any(selector_matches(arm_sel, c) and selector_matches(base_sel, c) for c in cells):
        raise LedgerError(f"{where}rule {rule.id!r}: its arm {rule.arm!r} also selects cells of its baseline "
                          f"{base!r}; name its batch (BATCH/ARM)")


def _head(rule: Rule, baseline: str, linked: int, missing: list[str]) -> dict[str, Any]:
    return {"rule": rule.id, "rule_text": rule.text, "source": rule.source, "hypothesis": rule.hypothesis,
            "arm": rule.arm, "baseline": baseline, "linked": linked, "missing": missing, "model": None,
            "measure": None, "paired": 0, "error": None, "mixed": False, "changed": 0, "headroom": None,
            "baseline_mean": None, "treatment_mean": None,
            "delta": {"mean": None, "lo": None, "hi": None, "method": None}, "up": 0, "down": 0, "tied": 0, "p": None, "p_holm": None, "unmeasured": 0, "warnings": []}


def _rule_entries(rule: Rule, batch_dirs: list[Path], default_baseline: str, models: list[str] | None,
                  known: set[str], seed: int, warnings: list[str]) -> list[dict[str, Any]]:
    """A rule's results: one per model with a paired gate or score measure, else one that says why not."""
    missing = [c for c in rule.cases if c not in known]
    present = [c for c in rule.cases if c in known]
    base = rule.baseline or default_baseline
    head = _head(rule, base, len(rule.cases), missing)
    requested = list(dict.fromkeys(models)) if models else [None]  # a repeated --model is one comparison
    if not present:  # the requested models stay named, one result each
        return [{**head, "model": model, "error": "no linked case has a finished cell"} for model in requested]
    entries: list[dict[str, Any]] = []
    # One comparison per --model: a model with no cell among this rule's cases fails only its own comparison.
    for model in requested:
        entries += _compared(rule, head, batch_dirs, base, [model] if model else None, present, seed, warnings)
    per_model = Counter(e["model"] for e in entries if not e["error"] and e["measure"] in PRIMARY)
    for entry in entries:
        entry["mixed"] = not entry["error"] and per_model[entry["model"]] > 1
    return entries


def _compared(rule: Rule, head: dict[str, Any], batch_dirs: list[Path], base: str, models: list[str] | None,
              present: list[str], seed: int, warnings: list[str]) -> list[dict[str, Any]]:
    """The rule's results of one compare() call, with its linked cases that did not pair, as warnings."""
    try:
        summary = compare(batch_dirs, base, [rule.arm], models, (), seed=seed, tasks=present, exact=True)
    except CompareError as exc:  # the arm or the baseline has no cell among this rule's cases
        # Without --model, every model that has a linked cell for either side keeps its own result.
        named: list[str | None] = list(models or _models_on_the_rule(batch_dirs, [rule.arm, base], present)) or [None]
        return [{**head, "model": model, "error": str(exc)} for model in named]
    model = models[0] if models else None
    warnings.extend(summary["warnings"])
    # Only a linked case whose outcome (the gate or score, or the whole task) did not pair counts: a missing
    # cost or turn count is metadata, and does not weaken the verdict.
    linked = [u for u in summary["unpaired"] if u["task"] in present and u["measure"] in (None, *PRIMARY)]
    rows = [r for r in summary["comparisons"] if r["measure"] in PRIMARY]
    if not rows:
        return _unmeasured(head, linked, model)
    out = [_entry(head, r) for r in rows]
    for entry in out:
        own = [u for u in linked if u["model"] == entry["model"]]
        if own:
            entry["warnings"].append(f"{len({u['task'] for u in own})} linked case(s) not paired: "
                                     + "; ".join(sorted({u["reason"] for u in own})))
    for unpaired in sorted({u["model"] for u in linked} - {r["model"] for r in rows}):  # not measured, and named
        reasons = sorted({u["reason"] for u in linked if u["model"] == unpaired})
        out.append({**head, "model": unpaired, "error": "; ".join(reasons)})
    return out


def _models_on_the_rule(batch_dirs: list[Path], selectors: list[str], tasks: list[str]) -> list[str]:
    """The models with a finished cell on one of the rule's linked tasks that matches one of the selectors."""
    parsed = [parse_selector(text) for text in selectors]
    cells, _ = load_batches(batch_dirs)
    return sorted({c["model"] for c in cells if c["task"] in tasks
                   and any(selector_matches(sel, c) for sel in parsed)})


def _unmeasured(head: dict[str, Any], linked: list[dict[str, Any]], model: str | None) -> list[dict[str, Any]]:
    """The results of a comparison with no gate or score row: one per model its unpaired linked cases name,
    so that models with no pair keep their identity, each with its own reason."""
    named = list(dict.fromkeys(u["model"] for u in linked)) or [model]
    out = []
    for name in named:
        reasons = sorted({u["reason"] for u in linked if u["model"] == name})
        out.append({**head, "model": name, "error": "; ".join(reasons) or "no linked case has cells in both arms"})
    return out


def _entry(head: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    d = row["delta"]
    out = {**head, "model": row["model"], "measure": row["measure"], "paired": row["n_tasks"],
           "baseline_mean": row["baseline_mean"], "treatment_mean": row["treatment_mean"],
           "delta": {"mean": d["mean"], "lo": d["lo"], "hi": d["hi"], "method": d["method"]}, "up": row["up"],
           "down": row["down"],
           "tied": row["tied"], "p": row["p"], "headroom": row["headroom"], "mixed": False,
           "changed": row["up"] + row["down"], "unmeasured": row["unmeasured"], "warnings": []}
    if row["headroom"]:
        out["warnings"].append(f"{row['measure']} headroom: {row['headroom']} (the cases cannot show an effect)")
    return out


def _in_family(entry: dict[str, Any], alpha: float) -> bool:
    """A result has a p, is not mixed (a gate-and-score rule has no single test), every pair was measured,
    and its changed cases can reach p < alpha: one that cannot only raises the others' multiplier."""
    return (entry["p"] is not None and not entry["mixed"] and not entry["unmeasured"]
            and min_sign_flip_p(entry["changed"]) < alpha)


def _holm(entries: list[dict[str, Any]], alpha: float) -> None:
    """``p_holm`` over every result in the family (the exact adjusted value); the others get none."""
    scored = [e for e in entries if _in_family(e, alpha)]
    for entry, adjusted in zip(scored, adjust_pvalues([e["p"] for e in scored], rounded=False), strict=True):
        entry["p_holm"] = adjusted


def _verdict(entry: dict[str, Any], alpha: float) -> tuple[str, str]:
    """The verdict of one result and why. Cutting a rule is left to a person."""
    if entry["error"] or not entry["paired"]:
        return INSUFFICIENT, f"not measured: {entry['error'] or 'no linked case has cells in both arms'}"
    if entry["unmeasured"]:
        return INSUFFICIENT, (f"{entry['unmeasured']} linked case(s) had a grader failure or an agent outage, "
                              "a 0 that is not a measurement: re-run them (not in the Holm family)")
    if entry["mixed"]:
        return INSUFFICIENT, ("the linked cases mix gate and score tasks: link one kind of task per rule "
                              "(not in the Holm family)")
    if entry["p"] is None:
        return INSUFFICIENT, "every linked case ties: there is no difference to test"
    if entry["p_holm"] is None:  # its changed cases cannot reach alpha: kept out of the family, raw p shown
        return INSUFFICIENT, (f"no significant difference from {entry['baseline']} (p {entry['p']:.4f}, alpha "
                              f"{alpha}); with {entry['changed']} changed case(s) no outcome reaches "
                              f"p < {alpha}: link more cases (not in the Holm family)")
    return _holm_verdict(entry, alpha)


def _holm_verdict(entry: dict[str, Any], alpha: float) -> tuple[str, str]:
    """The verdict of a result in the Holm family, its reason saying what ``decide`` read (#687)."""
    p, mean = entry["p_holm"], entry["delta"]["mean"]
    significant = p < alpha
    verdict = decide(mean, significant=significant, eps=EPS)
    if verdict is ComparisonVerdict.IMPROVED:
        return KEEP, f"beats {entry['baseline']} on its linked cases (p_holm {p:.4f} < {alpha})"
    if verdict is ComparisonVerdict.REGRESSED:
        return REVIEW, (f"{entry['baseline']} beats it on its linked cases (p_holm {p:.4f} < {alpha}): "
                        "a person decides whether to fix or cut the rule")
    if significant:
        why = f"within the tie width {EPS:g} of 0" if abs(mean) <= EPS else "not a number"
        return INSUFFICIENT, (f"significant (p_holm {p:.4f} < {alpha}), but the mean delta {mean:g} is {why}: "
                              "no direction to read")
    return INSUFFICIENT, f"no significant difference from {entry['baseline']} (p_holm {p:.4f}, alpha {alpha})"


def format_ledger(result: dict[str, Any]) -> str:
    """The rule results as text: one block per rule and model, the verdict first."""
    lines = [f"rule ledger {result['ledger']}: alpha {result['alpha']}, Holm over {result['family']} "
             f"result(s), reviews checked as of {result['today']}"]
    for e in result["rules"]:
        where = f"{e['rule']}: {e['arm']} vs {e['baseline']}" + (f", model {e['model']}" if e["model"] else "")
        lines.append(f"{where}, {e['measure'] or 'not measured'}: {e['verdict']}")
        if e["paired"]:
            d = e["delta"]
            ci = format_interval(d["lo"], d["hi"])  # an end is open (None) as sign_flip_summary leaves it
            label = "mean score" if e["measure"] == "score" else "pass rate"  # a score is not a success rate
            means = f"{format_value(e['baseline_mean'])} -> {format_value(e['treatment_mean'])}"
            lines.append(f"  paired {e['paired']} of {e['linked']} linked: {label} {means}, "
                         f"delta {format_value(d['mean'], signed=True)} {ci}, p {_p(e['p'])}, "
                         f"p_holm {_p(e['p_holm'])}, up/down/tied {e['up']}/{e['down']}/{e['tied']}")
        lines.append(f"  {e['reason']}")
        if e["paired"] and (note := _interval_note(e, result["alpha"])):
            lines.append(note)
        if e["missing"]:
            lines.append(f"  no finished cell for: {', '.join(e['missing'])}")
        lines.append(f"  hypothesis: {e['hypothesis']}")
        lines += [f"  warning: {w}" for w in e["warnings"]]
    lines += [f"warning: {w}" for w in result["warnings"]]
    return "\n".join(lines)


def _interval_note(e: dict[str, Any], alpha: float) -> str | None:
    """Why Tango's interval may exclude 0 on a result its p leaves undecided, or, on pass rates over runs, include 0
    on one its p decides (#2118), as ``repo compare`` notes it."""
    d = e["delta"]
    name, p = ("p", e["p"]) if e["p_holm"] is None else ("p_holm", e["p_holm"])
    if d["method"] not in SCORE_METHODS or p is None or includes_zero(d["lo"], d["hi"]) != (p < alpha):
        return None
    side = ("includes", "<") if p < alpha else ("excludes", "≥")
    return (f"  the interval {format_interval(d['lo'], d['hi'])} {side[0]} 0 but {name} {p:.4g} is {side[1]} {alpha}: "
            f"the interval is Tango's score interval, not the sign-flip test's; {name} decides this result")


def _p(value: float | None) -> str:
    return "-" if value is None else f"{value:.4f}"
