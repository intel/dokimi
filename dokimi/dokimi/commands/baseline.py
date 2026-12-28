# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""baseline subcommand group: save, list, compare."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dokimi.artifacts import _write_target, save_artifact
from dokimi.atomic_write import write_bytes_atomic
from dokimi.model_names import model_identity, same_model
from dokimi.question_ids import refuse_repeats
from dokimi.commands import baseline_regression
from dokimi.commands._output import exit_on_rejected
from dokimi.exit_codes import EXIT_INVALID
from dokimi.files import InputError, read_json_input, read_json_input_bytes

BASELINES_DIR = Path("baselines/eval")


_JSON_TYPE_NAMES = {type(None): "null", list: "array", dict: "object", str: "string",
                    bool: "boolean", int: "number", float: "number"}


def _json_type(value: Any) -> str:
    return _JSON_TYPE_NAMES.get(type(value), type(value).__name__)


def _json_object(path: str | Path, data: Any) -> Dict[str, Any]:
    """``data`` read from ``path``, or :class:`InputError` naming the file when it is not a JSON object."""
    if not isinstance(data, dict):
        raise InputError(f"{path}: expected a JSON object, got {_json_type(data)}")
    return data


def _read_json_object(path: Path) -> Dict[str, Any]:
    """Read a JSON file that must hold an object, or raise :class:`InputError` naming the file and the problem."""
    return _json_object(path, read_json_input(path))


def _read_eval(path: str) -> Tuple[bytes, Dict[str, Any]]:
    """The eval file's bytes, read once, and the JSON object they hold, so the summary describes the copy;
    refused as :func:`_read_json_object` refuses it (``path`` as given, so ``""`` is refused as no file)."""
    raw, data = read_json_input_bytes(path)
    return raw, _json_object(path, data)


def baseline_index() -> Dict[str, Any]:
    """Load or create the baseline manifest; a corrupt one is an :class:`InputError`."""
    manifest_path = BASELINES_DIR / "manifest.json"
    if not manifest_path.exists():
        return {"baselines": []}
    manifest = _read_json_object(manifest_path)
    baselines = manifest.setdefault("baselines", [])
    if not isinstance(baselines, list):
        raise InputError(f'{manifest_path}: expected a "baselines" list, got {_json_type(baselines)}')
    for i, entry in enumerate(baselines):
        if not (isinstance(entry, dict) and isinstance(entry.get("name"), str)
                and isinstance(entry.get("path"), str) and isinstance(entry.get("summary", {}), dict)):
            raise InputError(f'{manifest_path}: baselines[{i}] must be an object with a string "name" and "path"'
                             ' and, if present, an object "summary"')
    return manifest


def _save_manifest(manifest: Dict[str, Any]) -> None:
    """Save the index as a ``baseline_manifest``; exit 1 when its schema refuses it (kept at ``manifest.json.rejected``)."""
    with exit_on_rejected("baseline_manifest"):
        save_artifact("baseline_manifest", manifest, BASELINES_DIR / "manifest.json")


def _compute_summary(eval_data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract key stats from an eval file."""
    from dokimi.records import ASK, BASELINE, CONTEXT, records

    evals = records(eval_data.get("evaluations", []), source="evaluations", kind="evaluations")
    # Unscored arms stay out of the means, as in the trust gate; ask questions are graded by their own rubric.
    valid = [e for e in evals if e.expected_outcome != ASK and e.delta is not None
             and e.score(CONTEXT) is not None and e.score(BASELINE) is not None]
    if not valid:
        return {}
    avg_with = sum(e.score(CONTEXT) or 0 for e in valid) / len(valid)
    avg_without = sum(e.score(BASELINE) or 0 for e in valid) / len(valid)
    avg_delta = sum(e.delta or 0 for e in valid) / len(valid)
    return {
        "n": len(valid),
        "avg_with": round(avg_with, 2),
        "avg_without": round(avg_without, 2),
        "avg_delta": round(avg_delta, 2),
    }


def _recorded_models(eval_data: Dict[str, Any]) -> Dict[str, Optional[Tuple[str, str]]]:
    """The (provider, model) an eval artifact records for its answerer and its judge.

    The judge is top-level (``judge_provider``/``judge_model``); the answerer is in
    ``run_metadata``. A panel (``judge_model: "panel(N)"``) records its judges only in
    ``panel_config.models``; it maps to ``("panel", <the judges' raw "provider/model" strings,
    sorted and comma-joined>)``, which ``_recorded_verdict`` splits and compares. A role the
    artifact does not record maps to ``None``.
    """
    meta = eval_data.get("run_metadata")
    if not isinstance(meta, dict):
        meta = {}

    def pair(provider: Any, model: Any) -> Optional[Tuple[str, str]]:
        if any(not isinstance(v, str) or not v.strip() or v.strip().lower() == "unknown"
               for v in (provider, model)):
            return None
        if model_identity(str(model))[0] in (None, "unknown"):  # no id after the route ("anthropic/"), or only "unknown"
            return None
        return str(provider), str(model)

    judge_model = eval_data.get("judge_model") or meta.get("judge_model")
    if str(judge_model or "").startswith("panel("):
        panel = eval_data.get("panel_config")
        models = panel.get("models") if isinstance(panel, dict) else None
        if not (isinstance(models, list) and all(isinstance(m, str) and "/" in m
                                                and pair(*m.split("/", 1)) is not None for m in models)):
            models = []
        judge = ("panel", ",".join(sorted(models))) if models else None
    else:
        judge = pair(eval_data.get("judge_provider") or meta.get("judge_provider"), judge_model)
    return {
        "answer": pair(meta.get("answer_provider"), meta.get("answer_model")),
        "judge": judge,
    }


def _model_mismatches(baseline_data: Dict[str, Any],
                      eval_data: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Per role (answer, judge): lines for a recorded model that differs between the two
    runs, and the roles that cannot be verified: a side does not record them, or they are a dated
    snapshot against an undated alias (see ``_recorded_verdict``).

    Two model names with the same id, snapshot and route (a Bedrock alias and its profile, one model
    behind another route) count as one model.
    """
    base, cur = _recorded_models(baseline_data), _recorded_models(eval_data)
    lines, unverified = [], []
    for role in ("answer", "judge"):
        b, c = base[role], cur[role]
        if not (b and c):
            unverified.append(role)
            continue
        verdict = _recorded_verdict(b, c)
        if verdict == "mismatch":
            lines.append(f"{role} model: baseline {b[0]}/{b[1]}, current {c[0]}/{c[1]}")
        elif verdict == "unverified":
            unverified.append(role)
    return lines, unverified


def _same_identity(x: str, y: str) -> bool:
    """Whether two model names have the same id, snapshot date and route-free identity (``model_identity``)."""
    ix = model_identity(x)
    return bool(ix[0]) and ix == model_identity(y)


def _pairs_up(xs: List[str], ys: List[str]) -> bool:
    """Whether every name in ``xs`` can be paired with a different name in ``ys`` that ``same_model`` matches.
    ``same_model`` is not transitive (a snapshot matches its alias, two snapshots do not match each other),
    so the pairing uses augmenting paths rather than greedy first-match."""
    partner: dict[int, int] = {}  # index in ys -> index in xs

    def place(i: int, tried: set[int]) -> bool:
        for j, y in enumerate(ys):
            if j in tried or not same_model(xs[i], y):
                continue
            tried.add(j)
            if j not in partner or place(partner[j], tried):
                partner[j] = i
                return True
        return False

    return all(place(i, set()) for i in range(len(xs)))


def _recorded_verdict(b: Tuple[str, str], c: Tuple[str, str]) -> str:
    """How two recorded (provider, model) pairs compare: ``"match"``, ``"unverified"`` or ``"mismatch"``.

    ``match``: the same id and snapshot (a panel: the same number of judges, and the same multiset of
    identities). ``unverified``: ``same_model`` links them, but they are not exactly equal: a dated snapshot
    against its undated alias, which does not record which snapshot answered, so ``--strict`` cannot
    verify it. Anything else is a ``mismatch``.
    """
    if (b[0] == "panel") != (c[0] == "panel"):
        return "mismatch"
    if b[0] != "panel":
        if _same_identity(b[1], c[1]):
            return "match"
        return "unverified" if same_model(b[1], c[1]) else "mismatch"
    xs, ys = b[1].split(","), c[1].split(",")
    if len(xs) != len(ys):
        return "mismatch"
    if not all(model_identity(x)[0] for x in xs + ys):  # a judge with no id is no model: no pair of them is the same
        return "mismatch"
    if Counter(model_identity(x) for x in xs) == Counter(model_identity(y) for y in ys):
        return "match"
    return "unverified" if _pairs_up(xs, ys) else "mismatch"


def cmd_baseline_save(args: argparse.Namespace) -> None:
    """Save an eval result as a named baseline."""
    from datetime import datetime, timezone

    eval_path = Path(args.from_eval)
    manifest = baseline_index()  # first: a corrupt manifest fails fast and leaves no orphan file
    raw, eval_data = _read_eval(args.from_eval)
    product = args.product or eval_data.get("product", "unknown")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    name = args.name or f"{product}-{timestamp}"

    from dokimi.records import RecordError

    try:
        summary = _compute_summary(eval_data)
    except RecordError as exc:
        raise InputError(f"{eval_path}: {exc}") from exc

    BASELINES_DIR.mkdir(parents=True, exist_ok=True)
    dest = BASELINES_DIR / f"{name}.json"
    if dest.exists():
        raise InputError(f"Baseline already exists: {dest} (choose a different --name)")
    copy = _write_target(dest)  # a dangling link at dest is written through, as save_artifact and main do
    write_bytes_atomic(copy, raw)  # as it is: the eval's own run envelope, not this run's

    manifest["baselines"].append({
        "name": name,
        "product": product,
        "saved_at": timestamp,
        "path": str(dest),
        "summary": summary,
    })
    try:
        _save_manifest(manifest)
    except BaseException:
        _remove_copy(copy)
        raise

    print(f"✅ Saved baseline '{name}' → {dest}")
    if summary:
        print(f"   n={summary['n']}  with={summary['avg_with']}  without={summary['avg_without']}  delta={summary['avg_delta']:+}")


def _remove_copy(copy: Path) -> None:
    """Remove a copy no manifest lists (it would block a retry under the same name); one that cannot be
    removed is named on stderr, so the manifest's failure still decides the exit."""
    try:
        copy.unlink(missing_ok=True)
    except OSError as exc:
        print(f"Error: cannot remove {copy}, which no manifest lists: {exc.strerror or exc}; "
              "remove it before saving under this name again", file=sys.stderr)


def cmd_baseline_list(args: argparse.Namespace) -> None:
    """List all saved baselines."""
    manifest = baseline_index()
    baselines = manifest.get("baselines", [])
    product_filter = getattr(args, "product", None)

    if product_filter:
        baselines = [b for b in baselines if b.get("product") == product_filter]

    if not baselines:
        print("No baselines saved yet.")
        print("Run: dokimi baseline save --from-eval eval/oneTBB.json --product oneTBB")
        return

    print(f"{'Name':<35} {'Product':<12} {'Saved':<17} {'n':>4} {'with':>6} {'without':>8} {'delta':>7}")
    print("─" * 95)
    for b in baselines:
        s = b.get("summary", {})
        print(
            f"{b['name']:<35} {str(b.get('product','?')):<12} {str(b.get('saved_at','?')):<17}"
            f" {str(s.get('n','?')):>4} {str(s.get('avg_with','?')):>6} {str(s.get('avg_without','?')):>8}"
            f" {str(s.get('avg_delta', 'n/a')):>7}"
        )


def _pick_entry(args: argparse.Namespace, baselines: list, eval_data: dict) -> dict:
    # Find baseline: by name or latest for same product
    if args.baseline:
        entry = next((b for b in baselines if b["name"] == args.baseline), None)
        if not entry:
            raise InputError(f"Baseline '{args.baseline}' not found.")
    else:
        product = args.product or eval_data.get("product")
        candidates = [b for b in baselines if b.get("product") == product] if product else baselines
        if not candidates:
            candidates = baselines
        entry = candidates[-1]   # most recent
    return entry


def _manifest_entry(args: argparse.Namespace, eval_data: dict) -> Tuple[dict, dict]:
    """The manifest entry ``--baseline`` names (the latest for the product when it names none), and the eval it holds."""
    manifest = baseline_index()
    baselines = manifest.get("baselines", [])

    if not baselines:
        raise InputError("No baselines found. Save one first:\n"
                         "  dokimi baseline save --from-eval eval/oneTBB.json --product oneTBB")

    entry = _pick_entry(args, baselines, eval_data)
    return entry, _read_json_object(Path(entry["path"]))


def _has_entry(name: str) -> bool:
    """Whether the manifest holds an entry saved under ``name``: one saved as ``baseline:NAME`` before that prefix
    named a runs baseline is still read by its name."""
    return any(b["name"] == name for b in baseline_index()["baselines"])


def _pointed_entry(ref: str) -> Tuple[dict, dict]:
    """``baseline:NAME``: the eval artifact of the run a runs baseline points to (docs/runs.md), as an entry like
    the manifest's, saved when the pointer was, and the eval it holds. The manifest is not read."""
    from dokimi.records import RecordError
    from dokimi.runs.baseline import resolve_pointer

    pointer, path = resolve_pointer(ref, "eval")
    data = _read_json_object(path)
    try:
        summary = _compute_summary(data)
    except RecordError as exc:
        raise InputError(f"{path}: {exc}") from exc
    return {"name": ref, "saved_at": pointer.saved_at_iso, "path": str(path), "summary": summary}, data


def _report_model_checks(args: argparse.Namespace, entry: dict, baseline_data: dict, eval_data: dict) -> None:
    mismatches, unverified = _model_mismatches(baseline_data, eval_data)
    strict = getattr(args, "strict", False) or baseline_regression.enabled(args)
    policy = "--strict" if getattr(args, "strict", False) else "regression gate"
    base_rec, cur_rec = _recorded_models(baseline_data), _recorded_models(eval_data)
    for role in unverified:
        b, c = base_rec[role], cur_rec[role]
        if b and c:
            print(f"⚠ {role} model not verified: baseline {b[0]}/{b[1]}, current {c[0]}/{c[1]} "
                  f"(an undated alias does not say which snapshot answered)", file=sys.stderr)
            continue
        sides = [name for name, rec in (("baseline", base_rec), ("current eval", cur_rec)) if rec[role] is None]
        print(f"⚠ {role} model not recorded in {' and '.join(sides)}; not compared", file=sys.stderr)
    if unverified and strict:
        print(f"❌ {policy} cannot verify the {' and '.join(unverified)} model against "
              f"baseline '{entry['name']}'", file=sys.stderr)
        raise SystemExit(EXIT_INVALID)  # not comparable: a model cannot be verified (§2.6)
    if mismatches:
        detail = "".join(f"\n  {line}" for line in mismatches)
        if strict:
            print(f"❌ Baseline '{entry['name']}' was scored with different models ({policy}):{detail}",
                  file=sys.stderr)
            raise SystemExit(EXIT_INVALID)  # not comparable: the models differ (§2.6)
        print(f"⚠ Baseline model warning: '{entry['name']}' was scored with different models;"
              f" the changes below mix the model change with the content change.{detail}",
              file=sys.stderr)


def _print_metric_table(cur_summary: dict, base_summary: dict) -> None:
    print(f"{'Metric':<20} {'Baseline':>10} {'Current':>10} {'Change':>8}")
    print("─" * 52)
    for k, label in [("avg_with", "Context avg"), ("avg_without", "Baseline avg"), ("avg_delta", "Avg delta")]:
        b_val = base_summary.get(k, "?")
        c_val = cur_summary.get(k, "?")
        try:
            change = f"{c_val - b_val:+.2f}"
        except TypeError:
            change = "?"
        print(f"{label:<20} {str(b_val):>10} {str(c_val):>10} {change:>8}")


def _answer_rows(data: Dict[str, Any], path: str, flag: str) -> list:
    """The answer evaluations of an eval file, refused when two share an id: the compare keeps one per id."""
    from dokimi.records import ASK, records

    rows = records(data.get("evaluations", []), source=path, kind="evaluations")
    answer_rows = [(i, e) for i, e in enumerate(rows) if e.expected_outcome != ASK]
    refuse_repeats(((i, e.question_id, ("",)) for i, e in answer_rows), where=f"{flag} {path}")
    return [e for _, e in answer_rows]


def cmd_baseline_compare(args: argparse.Namespace) -> None:
    """Compare an eval result against a saved baseline."""
    baseline_regression.require_gate_for_min_matched(args)
    eval_path = Path(args.eval)
    eval_data = _read_json_object(eval_path)
    from dokimi.runs.baseline import is_ref

    if args.baseline and is_ref(args.baseline) and not _has_entry(args.baseline):
        entry, baseline_data = _pointed_entry(args.baseline)
    else:
        entry, baseline_data = _manifest_entry(args, eval_data)

    # Read both record lists before the model checks: a malformed file is an InputError (exit 2), not the --strict verdict.
    # Ask questions are graded by their own rubric: the compare and the regression gate see the answer rows only.
    baseline_records = _answer_rows(baseline_data, entry["path"], "--baseline")
    baseline_evals = {e.key: e for e in baseline_records}
    current_evals = _answer_rows(eval_data, str(eval_path), "--eval")

    _report_model_checks(args, entry, baseline_data, eval_data)

    print(f"Comparing against baseline: {entry['name']} (saved {entry.get('saved_at', '?')})\n")

    deltas_changed = []
    n_compared = 0  # questions scored on both sides: the only ones a "no change" can be about
    for e in current_evals:
        q_id = e.question_id
        base_e = baseline_evals.get(e.key)
        if not base_e:
            continue
        cur_delta = e.delta
        base_delta = base_e.delta
        if cur_delta is not None and base_delta is not None:
            n_compared += 1
            moved = cur_delta - base_delta
            if abs(moved) >= 1:
                deltas_changed.append((q_id, base_delta, cur_delta, moved, e.question_text[:60]))

    # Overall summary
    cur_summary = _compute_summary(eval_data)
    base_summary = entry.get("summary", {})

    _print_metric_table(cur_summary, base_summary)

    if deltas_changed:
        print("\nQuestions with notable changes (|Δ| ≥ 1):")
        print(f"  {'ID':<20} {'base_δ':>7} {'cur_δ':>7} {'change':>7}  Question")
        print("  " + "─" * 80)
        for q_id, bd, cd, ch, txt in sorted(deltas_changed, key=lambda x: -abs(x[3])):
            print(f"  {q_id:<20} {bd:>7} {cd:>7} {ch:>+7}  {txt}")
    elif not n_compared:
        print(f"\n⚪ Nothing to compare (0 scored): no question is scored in both the baseline and "
              f"the current eval ({len(current_evals)} current, {len(baseline_evals)} baseline evaluations).")
    else:
        print(f"\n✅ No notable changes vs baseline ({n_compared} of {len(current_evals)} questions compared).")

    baseline_regression.check(args, baseline_records, current_evals)


def register(sub, positive_int) -> None:
    """Add the `baseline` subcommand group."""
    bl_p = sub.add_parser("baseline", help="Save and compare eval baselines")
    bl_sub = bl_p.add_subparsers(dest="baseline_cmd", required=True)

    # baseline save
    bl_save = bl_sub.add_parser("save", help="Save an eval result as a named baseline")
    bl_save.add_argument("--from-eval", required=True, help="Path to eval JSON file")
    bl_save.add_argument("--product", default=None, help="Product name (e.g., oneTBB)")
    bl_save.add_argument("--name", default=None, help="Baseline name (auto-generated if omitted)")
    bl_save.set_defaults(func=cmd_baseline_save)

    # baseline list
    bl_list = bl_sub.add_parser("list", help="List saved baselines")
    bl_list.add_argument("--product", default=None, help="Filter by product")
    bl_list.set_defaults(func=cmd_baseline_list)

    # baseline compare
    bl_cmp = bl_sub.add_parser("compare", help="Compare eval result vs saved baseline")
    bl_cmp.add_argument("--eval", required=True, help="Path to current eval JSON file")
    bl_cmp.add_argument("--product", default=None, help="Product name for baseline lookup")
    bl_cmp.add_argument("--baseline", default=None,
                        help="Baseline name in baselines/eval/ (latest if omitted), or baseline:NAME for the eval "
                             "artifact of the run a runs baseline points to")
    bl_cmp.add_argument("--strict", action="store_true",
                        help="Exit 4 instead of warning when the baseline's answer or judge model "
                             "differs from the current eval's")
    bl_cmp.add_argument("--max-context-drop", type=baseline_regression.threshold, default=None,
                        help="Gate on the mean matched context-score drop in score points (equality passes)")
    bl_cmp.add_argument("--max-lift-drop", type=baseline_regression.threshold, default=None,
                        help="Gate on the mean matched (context minus baseline) lift drop in score points")
    bl_cmp.add_argument("--min-matched", type=positive_int, default=None,
                        help="Minimum matched scored questions under a regression gate (default: 1); "
                             "needs --max-context-drop or --max-lift-drop; complete coverage and "
                             "matching known models are always required")
    bl_cmp.set_defaults(func=cmd_baseline_compare)
