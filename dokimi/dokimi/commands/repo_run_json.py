# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``--json`` document of `repo run` (#94 F2), kept out of commands/repo_run.py, which is at its size cap.

The exit codes are the batch table of ``repo_run._exit_of_batch`` (docs/quickstart.md); this module maps each one to
the document's verdict, status and error. A verdict is about the batch: each cell's grade is in ``data`` and in the
cells' result.json files, not here.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from dokimi import cli_output
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_INFRA

KIND = "repo run"


def batch_document(args: argparse.Namespace, batch_dir: Path, summary: dict[str, Any] | None,
                   stop: SystemExit | None) -> dict[str, Any]:
    """The document of one `repo run`. ``summary`` is the batch's summary (None when the batch never got one) and
    ``stop`` the exit that ended the run (None for exit 0)."""
    code = 0 if stop is None else stop.code
    started = bool(summary and (summary["ran"] or summary["skipped"]))  # some cell has a result
    cost = _cost(args, batch_dir, summary)
    common: dict[str, Any] = {"run_id": cli_output.current_run_id(), "cost": cost, "data": summary,
                              "artifacts": {"batch_dir": str(batch_dir)} if batch_dir.is_dir() else {},
                              "summary": _counts(args, summary)}
    if code == 0:  # every cell ran or was already done; the cells' grades are in data
        return cli_output.envelope(KIND, status="complete", verdict="pass", **common)
    if code == EXIT_INCONCLUSIVE:  # the batch budget alone left cells not started; the finished cells keep results
        reason = f"the batch budget stopped {(summary or {}).get('budget_stopped', 0)} cell(s) from starting"
        return cli_output.envelope(KIND, status="budget_stopped", verdict="inconclusive", reason=reason,
                                   limits=[{"code": "max_usd", "text": reason}], **common)
    if code == EXIT_INFRA:  # a crashed cell of the machinery, or docker itself
        message = getattr(stop, "message", None) or _first_infra_error(summary)
        return cli_output.envelope(KIND, status="failed", verdict="infra_error", reason=message,
                                   error=cli_output.error_object("infra", message), **common)
    if code == EXIT_FAILURE:
        if summary is None:  # refused before any cell: the source, the profile or the containers
            message = getattr(stop, "message", None) or "the batch did not start"
            return cli_output.envelope(KIND, status="failed", verdict="invalid", reason=message, **common)
        return cli_output.envelope(KIND, status="partial" if started else "failed", verdict="fail",
                                   reason=_failure_reason(summary), **common)
    return cli_output.envelope(KIND, status="failed", reason=f"exit {code}: see stderr", **common)


def _cost(args: argparse.Namespace, batch_dir: Path, summary: dict[str, Any] | None) -> dict[str, Any]:
    """The batch's spend against --max-usd. A run stopped before its summary still has what earlier invocations
    charged (``_eval/spend.json``); a total that cannot be read states no remainder, never the whole cap."""
    from dokimi.repos.batch_spend import _read_batch_spend

    if summary is not None:
        return cli_output.cost_of(spent_usd=summary["batch_spent_usd"], cap_usd=args.max_batch_usd)
    try:
        spent = _read_batch_spend(batch_dir)
    except ValueError:
        return cli_output.cost_of(spent_usd=None, cap_usd=args.max_batch_usd, priced=False)
    return cli_output.cost_of(spent_usd=spent, cap_usd=args.max_batch_usd)


def _counts(args: argparse.Namespace, summary: dict[str, Any] | None) -> dict[str, Any]:
    counts: dict[str, Any] = {"batch": args.batch}
    if summary is not None:
        counts.update(cells=summary["cells"], ran=summary["ran"], skipped=summary["skipped"],
                      crashed=len(summary["errors"]), not_started=summary["budget_stopped"],
                      unsupported=summary["unsupported"])
    return counts


def _first_infra_error(summary: dict[str, Any] | None) -> str:
    for err in (summary or {}).get("errors", []):
        if err.get("infra"):
            return f"{err['cell']}: {err['error']}"
    return "the batch hit an infrastructure failure"


def _failure_reason(summary: dict[str, Any]) -> str:
    parts = []
    if summary["errors"]:
        parts.append(f"{len(summary['errors'])} cell(s) crashed")
    if summary["probe_failed"]:
        parts.append("the host probe failed for " + ", ".join(summary["probe_failed"]))
    if not summary["ran"] and not summary["skipped"]:
        parts.append("no cell has a result")
    return "; ".join(parts) or "the batch failed"
