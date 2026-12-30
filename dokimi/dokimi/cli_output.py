# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``--json`` document of a leaf: ``cli_output.v1`` (issue #94 §2.7, stage F2).

A leaf that opts in prints exactly one document on stdout when it succeeds, on an input error (exit
2) and on a crash (exit 5). Logs go to stderr. ``data`` holds the leaf's own payload; every other
key has the meaning the proposal gives it. The schema is ``dokimi/schemas/cli_output.v1.json``.
"""

from __future__ import annotations

import json
import math
from argparse import Namespace
from typing import TYPE_CHECKING, Any

from dokimi._version import __version__
from dokimi import artifacts
from dokimi.artifacts import SCHEMA_DIR
from dokimi.dokimi_commit import dokimi_commit
from dokimi.exit_codes import EXIT_INFRA, EXIT_USAGE
from dokimi.files import InputError

if TYPE_CHECKING:
    from dokimi.spend import Spend

SCHEMA_VERSION = "cli_output.v1"
STATUSES = ("complete", "partial", "budget_stopped", "cancelled", "failed")
ERROR_CODES = ("moved", "input", "no_credentials", "infra")
#: The exit code of each error code, as §2.6 gives them. ``moved`` and ``input`` are exit 2.
EXIT_OF_ERROR = {
    "moved": EXIT_USAGE,
    "input": EXIT_USAGE,
    "no_credentials": EXIT_USAGE,
    "infra": EXIT_INFRA,
}


def _zero_cost() -> dict[str, Any]:
    """A leaf that makes no model call: nothing spent, no cap."""
    return {"spent_usd": 0.0, "cap_usd": None, "remaining_usd": None, "estimate_kind": None,
            "calls": 0, "priced": None}


def current_run_id() -> str | None:
    """The run id this process writes, or None when ``DOKIMI_RUN_ID`` is malformed: the error path must not raise again."""
    try:
        return artifacts.run_id()
    except InputError:
        return None


def envelope(kind: str, *, run_id: str | None = None, status: str = "complete", verdict: str | None = None,
             reason: str | None = None, error: dict[str, Any] | None = None,
             summary: dict[str, Any] | None = None, subjects: list[dict[str, Any]] | None = None,
             artifacts: dict[str, Any] | None = None, cost: dict[str, Any] | None = None,
             limits: list[dict[str, Any]] | None = None, next_steps: list[dict[str, Any]] | None = None,
             data: Any = None) -> dict[str, Any]:
    """One ``cli_output.v1`` document. ``verdict=None`` means the leaf issues no verdict."""
    if status not in STATUSES:
        raise ValueError(f"unknown cli_output status {status!r}")
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "run_id": run_id,
        "status": status,
        "verdict": verdict,
        "reason": reason,
        "error": error,
        "summary": {"dokimi_version": __version__, "dokimi_commit": dokimi_commit(),
                    **{k: v for k, v in (summary or {}).items() if k not in ("dokimi_version", "dokimi_commit")}},
        "subjects": list(subjects or []),
        "artifacts": artifacts,
        "cost": {**_zero_cost(), **(cost or {})},
        "limits": list(limits or []),
        "next": list(next_steps or []),
        "data": data,
    }


def cost_of(*, spent_usd: float | None = 0.0, calls: int = 0, cap_usd: float | None = None,
            estimate_kind: str | None = None, priced: bool | None = None,
            by_role: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The ``cost`` of a leaf that spent ``spent_usd`` over ``calls`` calls against ``cap_usd``.

    ``spent_usd=None`` means a call had no price: no remainder is stated then, and ``priced`` is False.
    ``priced`` overrides that when the leaf knows how many of its calls were priced. ``estimate_kind`` names what
    ``spent_usd`` is when the leaf did not meter its calls (``estimate``). ``by_role`` splits the totals by role
    and is left out of the block when None.
    """
    if priced is None:
        priced = None if not calls else spent_usd is not None
    spent = round(spent_usd or 0.0, 6)
    remaining = None if cap_usd is None or priced is False else round(max(cap_usd - spent, 0.0), 6)
    block = {"spent_usd": spent, "cap_usd": cap_usd, "remaining_usd": remaining,
             "estimate_kind": estimate_kind, "calls": calls, "priced": priced}
    return block if by_role is None else {**block, "by_role": by_role}


def cost_from_spend(spend: Spend, *, cap_usd: float | None = None) -> dict[str, Any]:
    """Keep the known subtotal and flag any unpriced calls in a metered run."""
    return cost_of(spent_usd=spend.spent_usd, calls=spend.calls, cap_usd=cap_usd,
                   priced=not spend.unpriced_calls if spend.calls else None)


def agent_session_cost(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Report agent-session spend rounded to six decimal places."""
    total = sum_agent_session_cost(rows)
    return {**total, "spent_usd": round(total["spent_usd"], 6)}


def sum_agent_session_cost(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Add agent-session spend without rounding and count calls the evidence supports."""
    calls = priced_calls = 0
    spent = 0.0
    for row in rows:
        price = row.get("cost_usd")
        turns = row.get("turns")
        count = turns if isinstance(turns, int) and not isinstance(turns, bool) and turns > 0 else 0
        if not count and (row.get("model_activity")
                          or any((row.get(key) or 0) > 0 for key in ("cost_usd", "tokens_in", "tokens_out"))):
            count = 1  # One observed call is a lower bound when the adapter cannot count the turns.
        calls += count
        if price is None or not count:
            continue
        try:
            total = spent + price
        except OverflowError:
            continue
        if math.isfinite(total):
            spent = total
            priced_calls += count
    if any(row.get("agent_timeout") is True and row.get("cost_usd") is None for row in rows):
        return {"spent_usd": spent, "calls": calls, "priced": False}  # a killed session's bill is unknown
    return {"spent_usd": spent, "calls": calls, "priced": priced_calls == calls if calls else None}


def emit_estimate(kind: str, data: Any, *, cap_usd: float | None,
                  refusal: str | None = None, written: str | None = None, limit_code: str = "max_usd") -> None:
    """The document of a paid leaf's price preview: ``--dry-run`` (status ``complete``) or a budget refusal
    before the first call (status ``budget_stopped``, the refusal under ``limits``). Any estimate is in ``data``.
    ``written`` names the one file a dry run still writes (``--items-out``). The caller exits 3 on a refusal."""
    cost = cost_of(cap_usd=cap_usd)
    if refusal is None:
        what = "nothing was written" if written is None else f"only {written} was written"
        emit_leaf(kind, data, reason=f"dry run: no model was called, {what}", cost=cost)
        return
    emit_leaf(kind, data, status="budget_stopped", reason=refusal, cost=cost,
              limits=[{"code": limit_code, "text": refusal}])


def limit_code_of(data: Any, stop: BaseException | None = None) -> str:
    """The ``limits`` code of a budget stop: ``max_calls`` when the run's partial block, or the ``reason`` of the
    ``stop`` itself (a finished result whose second judge the call cap stopped has no partial block), says --max-calls stopped it."""
    block = data.get("partial") if isinstance(data, dict) else None
    reason = block.get("reason") if isinstance(block, dict) else None
    return "max_calls" if "call_cap" in (reason, getattr(stop, "reason", None)) else "max_usd"


def stop_document(kind: str, data: Any, stop: SystemExit, *, limit_code: str = "max_usd",
                  reason: str | None = None, **fields: Any) -> dict[str, Any]:
    """The document of a run that stopped with ``stop`` (#94 F2, X1).

    Exit 3 is a budget stop: status ``budget_stopped``, the message under ``limits``. Any other exit is ``partial``
    when the run kept a result (``data`` is not None) and ``failed`` when it kept none. ``reason`` overrides the
    message, which otherwise is the stop's own text; an int-coded ``SystemExit(3)`` has no text of its own. The
    caller prints this, then re-raises ``stop`` to keep its exit code.
    """
    from dokimi.exit_codes import EXIT_INCONCLUSIVE

    text = str(stop)
    if not text or text == str(stop.code):
        text = f"the run stopped (exit {stop.code})"
    message = reason or text
    budget = stop.code == EXIT_INCONCLUSIVE
    limits = [{"code": limit_code, "text": message}] if budget else []
    status = "budget_stopped" if budget else ("partial" if data is not None else "failed")
    return envelope(kind, run_id=current_run_id(), status=status, reason=message, data=data, limits=limits, **fields)


def write_failure_document(kind: str, exc: BaseException, cost: dict[str, Any], *, help_argv: list[str] | None = None,
                           subjects: list[dict[str, Any]] | None = None,
                           artifacts: dict[str, Any] | None = None) -> dict[str, Any]:
    """The document of a run that made its paid calls and then failed to write its output (#94 F2): the cost of the
    calls is kept. An input refusal is exit 2 and names the leaf's help step; any other failure is ``failed``. The
    caller prints this, then re-raises ``exc`` (cli.py then sees a printed document and keeps the exit code)."""
    reason = f"the run made its calls, then it failed: {str(exc) or type(exc).__name__}"
    if isinstance(exc, InputError):
        doc = error_document(kind, "input", str(exc) or type(exc).__name__, run_id=current_run_id(), reason=reason,
                             cost=cost)
        doc["next"] = input_help_steps(help_argv)
        return doc
    # the exit is 5 (infra) and the error says so, as the crash document does
    return envelope(kind, run_id=current_run_id(), status="failed", reason=reason, subjects=subjects,
                    artifacts=artifacts, cost=cost,
                    error=error_object("infra", str(exc) or type(exc).__name__))


def free_step(argv: list[str], why: str) -> dict[str, Any]:
    """One ``next`` entry for a command that costs nothing to run: ``spends`` false, ``est_usd`` 0 (#941)."""
    return {"argv": argv, "why": why, "spends": False, "est_usd": 0, "kind": "sequence"}


def input_help_steps(help_argv: list[str] | None) -> list[dict[str, Any]]:
    """The free help step of an input error: the leaf's ``--help`` names what it accepts (#94 F2)."""
    return [free_step(help_argv, "Show the arguments and inputs this command accepts.")] if help_argv else []


def input_help_argv(args: Namespace) -> list[str] | None:
    """Read the configured leaf help command after argument parsing."""
    return getattr(args, "_leaf_help_argv", None)


def error_object(code: str, message: str, *, field: str | None = None) -> dict[str, Any]:
    """The ``error`` of a document: ``code`` (one of :data:`ERROR_CODES`); only ``infra`` is retryable."""
    if code not in ERROR_CODES:
        raise ValueError(f"unknown cli_output error code {code!r}")
    return {"code": code, "message": message, "retryable": code == "infra", "field": field}


def error_document(kind: str, code: str, message: str, *, field: str | None = None, run_id: str | None = None,
                   reason: str | None = None, cost: dict[str, Any] | None = None) -> dict[str, Any]:
    """The document of a run that stopped on ``code``: status ``failed``, ``reason`` says why."""
    return envelope(kind, run_id=run_id, status="failed", reason=reason, cost=cost,
                    error=error_object(code, message, field=field))


_printed = False


def emit(doc: dict[str, Any]) -> None:
    """Print the one document on stdout."""
    global _printed
    text = json.dumps(doc, indent=2)  # strict: a value JSON cannot hold raises, as save_artifact refuses it
    _printed = True  # only once serialized: a raise leaves the fallback document to print
    print(text)


def printed() -> bool:
    """True once this process has printed its document (cli.py checks it before a fallback document)."""
    return _printed


def reset() -> None:
    """Forget the document of an earlier run in this process (cli.main calls it once per run)."""
    global _printed
    _printed = False


def emit_leaf(kind: str, data: Any, **fields: Any) -> None:
    """Print a leaf's success document: its payload under ``data``, this process's run id."""
    emit(envelope(kind, run_id=current_run_id(), data=data, **fields))


def finding(level: str, code: str, message: str, file: str | None = None, line: int | None = None,
            script: str | None = None, path: str | None = None, sparse: bool = False) -> dict[str, Any]:
    """One entry of a subject's ``findings``. ``warning`` is spelled ``warn``.

    ``script`` (#961) is only present for a finding about a bundled script: its path relative to the skill directory.
    ``path`` (#942) is only present for a finding about a file other than the SKILL.md in ``file``: its path relative
    to the skill directory; ``line`` then counts lines in ``path``, else in ``file``. ``sparse`` leaves a null
    ``line`` out of the entry.
    """
    entry: dict[str, Any] = {"level": "warn" if level == "warning" else level, "code": code, "message": message,
                             "file": file, "line": line}
    if sparse and line is None:  # #942: a catalog check finding has `line` only when the check knows it
        del entry["line"]
    if script is not None:
        entry["script"] = script
    if path is not None:
        entry["path"] = path
    return entry


def quiet_stdout():
    """While a --json leaf runs, its human-readable prints go to stderr: stdout holds only the document."""
    import contextlib
    import sys

    return contextlib.redirect_stdout(sys.stderr)


def schema_document() -> dict[str, Any]:
    """The schema itself, for ``dokimi data schema show cli_output.v1``."""
    return json.loads((SCHEMA_DIR / f"{SCHEMA_VERSION}.json").read_text(encoding="utf-8"))
