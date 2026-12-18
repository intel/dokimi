# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""repo hits judge / repo hits sheet: judged recall over the credited pairs of a batch's replay cells
(contract §4.5, §9; https://github.com/intel/dokimi/issues/291)."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import traceback
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Callable, NoReturn

from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_USAGE
from dokimi.files import InputError

from ._output import exit_on_unwritable
from dokimi.commands._shared import judge_ref


def _batch(args: argparse.Namespace) -> Path:
    batch_dir = Path(args.batch_dir)
    if not batch_dir.is_dir():
        raise InputError(f"not a directory: {batch_dir}")
    return batch_dir


def _read(batch_dir: Path, args: argparse.Namespace) -> tuple[dict[str, Any], list[Any], Any]:
    """The batch's pairs, the judge checked against its answer models, and the labels; exit 2 on a bad input."""
    from dokimi.repos.hits_calibration import read_labels
    from dokimi.repos.hits_judge import HitsInputError, answer_models, check_judge, read_pairs
    from dokimi.repos.report import CellFileError

    try:
        found, pairs = read_pairs(batch_dir)
        check_judge(args.judge, answer_models(batch_dir))
        labels = read_labels(Path(args.labels), pairs) if args.labels else None
    except (CellFileError, HitsInputError) as exc:  # before any judge call
        raise InputError(str(exc)) from exc
    return found, pairs, labels


def _cost(meter: Any, max_usd: float | None) -> dict[str, Any]:
    """The envelope's ``cost`` for a judge run: what the calls spent against ``--max-usd``, if one was given; the
    cap's remainder counts what earlier runs of the judge spent on the batch too."""
    spent = round(meter.spent_usd, 6)
    remaining = None if max_usd is None else round(max(max_usd - meter.earlier_usd - spent, 0.0), 6)
    return {"spent_usd": spent, "calls": meter.calls, "cap_usd": max_usd,
            "remaining_usd": None if meter.unpriced or meter.earlier_unpriced else remaining,
            "priced": None if not meter.calls else not meter.unpriced}


def _stopped(exc: Exception, done: Any, code: int, args: argparse.Namespace, more: str = "") -> NoReturn:
    """A ``✗`` line for a run :func:`.hits_judge.judge_cells` stopped: the calls made, their cost, what stays.
    With ``--json`` the failed document carries that cost too (the exit-code fallback would report $0)."""
    from dokimi.repos.hits_judge import HITS_JUDGED

    print(f"✗ {exc}; stopped there after {done.meter.calls} judge call(s), {done.meter.spend()}; "
          f"the {len(done.docs)} cell(s) written before keep their {HITS_JUDGED}{more}", file=sys.stderr)
    if args.json:
        from dokimi import cli_output

        error = cli_output.error_object("input", str(exc)) if code == EXIT_USAGE else None
        cli_output.emit(cli_output.envelope("repo hits judge", run_id=cli_output.current_run_id(), status="failed",
                                            reason=str(exc), error=error, cost=_cost(done.meter, args.max_usd)))
    sys.exit(code)


@contextlib.contextmanager
def _locked(batch_dir: Path) -> Iterator[None]:
    """``repo run``'s :func:`.runner.batch_lock` while the run reads and writes the cells; exit 1 when another
    holds it (``repo run`` rewrites ``_eval/content`` and regrades cells), exit 2 when it cannot be taken."""
    from dokimi.repos.runner import BatchBusy, batch_lock

    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(batch_lock(batch_dir))
        except BatchBusy as exc:
            print(f"✗ {exc}", file=sys.stderr)
            sys.exit(EXIT_FAILURE)
        except OSError as exc:  # a read-only batch: an output that cannot be written, as `sheet`'s
            print(f"✗ cannot lock {batch_dir / '_eval' / 'lock'}: {exc.strerror or exc}", file=sys.stderr)
            sys.exit(EXIT_USAGE)
        yield


def cmd_repo_hits_judge(args: argparse.Namespace) -> None:
    """Label each credited replay pair with a judge model; write each cell's hits_judged.json."""
    from dokimi.repos.hits_judge import estimate, format_estimate

    batch_dir = _batch(args)
    if args.dry_run:  # writes nothing: no lock
        found, pairs, _ = _read(batch_dir, args)
        planned = estimate(batch_dir, found, pairs, args.judge)
        if args.json:
            from dokimi import cli_output

            cli_output.emit_leaf("repo hits judge", planned)
        else:
            print(format_estimate(planned))
        return
    _read(batch_dir, args)  # a bad input is refused (exit 2) before the lock makes `_eval`; re-read under the lock
    with _locked(batch_dir):  # before the pairs are used, so a `repo run` cannot change them mid-run
        _judge(batch_dir, args)


def _failed_after_calls(exc: Exception, done: Any, args: argparse.Namespace, code: str, message: str) -> NoReturn:
    """A failure after the judge's calls, with --json: the document carries the cost of those calls, so a $0
    document does not say the run was free and safe to retry. The exit code is the one main gives ``code``
    (input 2; infra 5, with the traceback on stderr as a crash has)."""
    from dokimi import cli_output

    if code == "infra":
        traceback.print_exc()
    cli_output.emit(cli_output.error_document("repo hits judge", code, message, run_id=cli_output.current_run_id(),
                                              reason=message, cost=_cost(done.meter, args.max_usd)))
    sys.exit(cli_output.EXIT_OF_ERROR[code])


def _judge(batch_dir: Path, args: argparse.Namespace) -> None:
    from dokimi import llm_cli
    from dokimi.repos.hits_calibration import calibrate
    from dokimi.repos.hits_judge import HitsWriteError, JudgeFailing, Judged, Meter, format_summary, judge_cells, summary

    found, pairs, labels = _read(batch_dir, args)
    done = Judged(meter=Meter(args.max_usd))  # made here, so a crash after the calls still knows what they cost
    try:
        judge_cells(batch_dir, found, pairs, args.judge, args.max_usd, done=done)
        calibration = calibrate(labels, done.labels(), pairs) if labels is not None else None
        result = summary(found, pairs, args.judge, done, calibration)
    except HitsWriteError as exc:  # an output write, as `sheet`'s: exit 2
        _stopped(exc, exc.done, EXIT_USAGE, args)
    except JudgeFailing as exc:  # the provider refuses every call (an auth error, a missing key): exit 1
        _stopped(exc, exc.done, EXIT_FAILURE, args, ", and the cell in progress gets none")
    except (InputError, llm_cli.SamplingError) as exc:  # bad input, not a bug: exit 2 as main reports it
        if args.json:
            _failed_after_calls(exc, done, args, "input", str(exc) or type(exc).__name__)
        raise
    except Exception as exc:
        if not args.json:
            raise
        _failed_after_calls(exc, done, args, "infra", f"{type(exc).__name__}: {exc}")
    if args.json:
        from dokimi import cli_output

        cli_output.emit_leaf("repo hits judge", result, status="budget_stopped" if done.stopped else "complete",
                             reason=(done.meter.stop or "the judge stopped before every cell was judged") if done.stopped else None,
                             cost=_cost(done.meter, args.max_usd))
    else:
        print(format_summary(result))
    if done.stopped:  # a cap that left work undone: inconclusive, the judged cells keep their files
        sys.exit(EXIT_INCONCLUSIVE)


def cmd_repo_hits_sheet(args: argparse.Namespace) -> None:
    """Sample credited replay pairs, stratified by arm and answer model, for a person to label (no LLM)."""
    from dokimi.repos.hits_calibration import labelled_entries, sheet
    from dokimi.repos.hits_judge import HitsInputError, read_pairs
    from dokimi.repos.report import CellFileError

    batch_dir = _batch(args)
    out = Path(args.out)
    try:
        _, pairs = read_pairs(batch_dir)
        labelled = labelled_entries(out)  # an existing file that cannot be read is not replaced
    except (CellFileError, HitsInputError) as exc:
        raise InputError(str(exc)) from exc
    entries = sheet(pairs, args.per_arm, args.seed)
    if labelled:  # a person's labels are not replaced by a fresh sheet
        raise InputError(f"{out} holds a sheet with {labelled} labelled entr{'y' if labelled == 1 else 'ies'}; "
                         "move it aside or pass another --out")
    with exit_on_unwritable(out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8", errors="replace")
    left = [p for p in pairs if p.problem is not None]
    if left:
        print(f"{len(left)} pair(s) left out, full text not found (see `repo hits judge`)", file=sys.stderr)
    per_row = Counter((e["arm"], e["model"]) for e in entries)
    print(f"wrote {len(entries)} pair(s) to label to {out}"
          + "".join(f"; {arm} ({model}): {n} of {sum(p.row == (arm, model) and p.problem is None for p in pairs)}"
                    for (arm, model), n in sorted(per_row.items())))


def register(repo_sub, positive_int, usd: Callable[[str], float]) -> None:
    hits_p = repo_sub.add_parser(
        "hits", help="Judged recall over the credited pairs of dokimi:review_replay cells: a judge's labels, "
        "and a sample of the pairs for a person to label")
    hits_sub = hits_p.add_subparsers(dest="hits_cmd", required=True)

    judge_p = hits_sub.add_parser(
        "judge", help="Label each credited (thread, finding) pair same point, related or unrelated with a judge "
        "model, reading the full texts; write <cell>/hits_judged.json with recall_judged (<= recall)")
    judge_p.add_argument("batch_dir", help="<out>/<batch> of `repo run`")
    judge_p.add_argument("--judge", required=True, type=judge_ref, metavar="PROVIDER/MODEL",
                         help="The judge; refused when it runs the model of any answer of the batch")
    judge_p.add_argument("--labels", default=None, metavar="FILE",
                         help="A `repo hits sheet` file with `label` filled in: report agreement and Cohen's kappa "
                         "per arm and answer model between the person and the judge")
    judge_p.add_argument("--max-usd", type=usd, default=None, dest="max_usd", metavar="X",
                         help="Start no new judge call once this much has been spent, counting what earlier runs "
                         "of this judge spent on the batch (_eval/hits_judge.json: pass a higher X, or remove the file to start "
                         "the cap again; exit 3 if a cell was left); "
                         "after a judge reply with no known price no further call starts, since the cap cannot "
                         "be enforced (drop --max-usd to run unmetered)")
    judge_p.add_argument("--dry-run", action="store_true", dest="dry_run",
                         help="Count the pairs and estimate the cost at list price; make no call")
    judge_p.add_argument("--json", action="store_true", help="Print cli_output.v1 on stdout (the summary under data)")
    judge_p.set_defaults(func=cmd_repo_hits_judge, emits_cli_output=True, cli_kind="repo hits judge")

    sheet_p = hits_sub.add_parser(
        "sheet", help="Write a JSON list of credited pairs with their full texts and `label: null` for a person "
        "to label, N per arm and answer model (no LLM)")
    sheet_p.add_argument("batch_dir", help="<out>/<batch> of `repo run`")
    sheet_p.add_argument("--out", required=True, metavar="FILE",
                         help="The sheet to write; refused (exit 2) when FILE holds a sheet with a label set or "
                         "cannot be read")
    sheet_p.add_argument("--per-arm", type=positive_int, default=25, dest="per_arm", metavar="N",
                         help="Pairs per arm and answer model, all of theirs when they have fewer (default 25)")
    sheet_p.add_argument("--seed", type=int, default=0, metavar="N",
                         help="Seed of the draw: the same seed gives the same sheet (default 0)")
    sheet_p.set_defaults(func=cmd_repo_hits_sheet)
