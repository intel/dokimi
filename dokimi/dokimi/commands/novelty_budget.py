# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""What a run that ``--max-usd`` stops leaves behind, and what a run is expected to cost.

A stopped atoms, probe or analyze run is kept as ``<out stem>.partial.json``, beside the file it
would have written: a partial result never replaces a finished one, and the readers that take an
atoms file, a probe file or a ``novelty.json`` refuse a partial one.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from dokimi.commands.novelty_routing_report import partial_destinations, partial_exit_code, stop_partial

if TYPE_CHECKING:
    from dokimi.spend import SpendCapReached


def partial_destination(out: Path) -> Path:
    """The first of ``<stem>.partial.json``, ``<stem>.partial2.json``, ... that is free or already
    holds a partial result, so a stopped run never replaces a finished one. The sidecar rules are
    the routing report's (a symlink is not followed, a FIFO is not read). A name that is the file
    ``out`` resolves to (a symlinked ``out``, dangling or not) is passed over: the save of ``out``
    would land in it. The names are compared by :func:`_resolved`'s key, case and Unicode form aside."""
    target = _resolved(out)
    return next(p for p in partial_destinations(Path(out)) if _resolved(p) != target)


def _resolved(path: Path) -> str:
    """A comparison key for the file ``path`` resolves to: NFC and case-folded, since a dangling link keeps
    its target's spelling and macOS file systems ignore both case and normalization form."""
    return unicodedata.normalize("NFC", os.path.realpath(path)).casefold()


def fresh_partial_destination(out: Path) -> Path:
    """The first of ``<stem>.partial.json``, ``<stem>.partial2.json``, ... where nothing is yet
    (a symlink counts), so a run never replaces the checkpoint an earlier crashed run left, whatever
    its ``--out`` spelling. A name that is the file ``out`` resolves to is passed over as in
    :func:`partial_destination`."""
    target = _resolved(out)
    return next(p for p in partial_destinations(Path(out))
                if _resolved(p) != target and not os.path.lexists(p))


def partial_write(out: Path, write: Callable[[Path], object]) -> Path:
    """Run ``write`` on the first sidecar beside ``out`` that takes a partial result. A read-only
    file that holds one refuses the write, and is passed over for the next name, as the routing
    report's save does; a new file that is refused is raised."""
    for dest in partial_destinations(Path(out)):
        try:
            write(dest)
        except PermissionError:
            if not dest.exists():
                raise
            continue
        return dest
    raise RuntimeError("unreachable: the sidecar names never run out")


def exit_partial(summary: str, path: Path, note: str = "", *, reason: str, failed: str = "") -> NoReturn:
    """Stop with a message that names the partial file, as a run the cap stopped must; ``reason`` is the
    stop's (``partial["reason"]``) and picks the exit code (:func:`partial_exit_code`). A model call that
    failed earlier in the run (``failed``, from :func:`failed_calls_note`) ends the message and makes the
    exit 1, as :func:`~dokimi.commands.novelty_routing_report.stop_if_partial` does."""
    message = f"{summary}; the partial result is in {path}{note}"
    if failed:
        message, reason = f"{message}; {failed}, so this exits 1", "failed_calls"
    stop_partial(message, reason, path=path)


# mutation-ok[bump-int]: n_spans only words the extraction part, which every caller that passes one also gives it
def failed_calls_note(extraction=None, probe_set=None, n_spans: int = 0, *, measure_result=None,
                      check_calls: list[str] | None = None,
                      classify_calls: list[str] | None = None,
                      retention_calls: list[str] | None = None) -> str:
    """What model calls failed in a run that went on, or ``""``: the extraction calls that left spans unread
    (``extraction``, an :class:`~dokimi.novelty.atoms.ExtractionReport`), the wording calls that raised
    (``probe_set``), the answer and grade calls that raised (``measure_result``, a
    :class:`~dokimi.novelty.measure.MeasureResult`), the faithfulness and need-graph calls that raised
    (``check_calls``, what ``verify_atoms`` and ``build_need_graph`` put in their ``failed``) and the
    value-judgment and conflict-check calls that raised (``classify_calls``, ``ClassifyReport.failed_calls``) and the retention adjudication calls that raised (``retention_calls``,
    ``RetentionOracle.failed_calls``).
    A reply that did not parse is not a failed call."""
    parts = []
    if extraction is not None and extraction.failed_spans:
        parts.append(f"{extraction.failed_spans} of {n_spans} spans were lost to extraction calls that "
                     f"failed (last error: {extraction.call_error})")
    if probe_set is not None and probe_set.failed_calls:
        parts.append(f"{len(probe_set.failed_calls)} wording call(s) failed "
                     f"(last error: {probe_set.failed_calls[-1]})")
    if measure_result is not None and measure_result.failed_calls:
        parts.append(f"{len(measure_result.failed_calls)} answer/grade call(s) failed "
                     f"(last error: {measure_result.failed_calls[-1]})")
    if check_calls:
        parts.append(f"{len(check_calls)} faithfulness/need-graph call(s) failed (last error: {check_calls[-1]})")
    if classify_calls:
        parts.append(f"{len(classify_calls)} value/conflict call(s) failed (last error: {classify_calls[-1]})")
    if retention_calls:
        parts.append(f"{len(retention_calls)} retention call(s) failed (last error: {retention_calls[-1]})")
    return "; ".join(parts)


def analyze_failed_calls(result) -> str:
    """:func:`failed_calls_note` of an :class:`~dokimi.novelty.analyze.AnalyzeResult`."""
    return failed_calls_note(getattr(result, "extraction", None), getattr(result, "probe_set", None),
                             len(getattr(result, "spans", ())),
                             measure_result=getattr(result, "measure_result", None),
                             check_calls=getattr(result, "check_calls", None),
                             classify_calls=getattr(result, "classify_calls", None),
                             retention_calls=getattr(result, "retention_calls", None))


def exit_if_calls_failed(failed: str, path: Path | None, judge2_stop: SpendCapReached | None = None) -> None:
    """Exit 1 once the result is written and printed when a model call failed and the run went on.

    ``path`` is the file the result is in; ``None`` for a result that was only printed. ``judge2_stop`` is the
    stop that ended the second judge (``stamp``'s return, a :class:`~dokimi.spend.SpendCapReached`): the result
    is kept with its ``judge2.stopped``, and the exit is the code of the stop's ``reason`` (3 for a cap, 1 for
    a permanent error), or 1 when a call failed too."""
    if failed or judge2_stop is not None:
        where = f"the result is in {path}" if path is not None else "the result is printed above"
        reason = "failed_calls" if failed or judge2_stop is None else getattr(judge2_stop, "reason", "")
        note = "; ".join(part for part in (failed, f"second judge stopped: {judge2_stop}" if judge2_stop else "") if part)
        stop_partial(f"{note}; {where}, so this exits {partial_exit_code(reason)}", reason)


def response_cache_active() -> bool:
    """Whether the calls this run paid for are in the response cache (``DOKIMI_RESPONSE_CACHE``)."""
    from dokimi.caching import response_cache_dir, response_store_failed

    try:
        cache = response_cache_dir()
    except ValueError:  # the variable names a file: no call was cached
        return False
    # Every paid call has gone through the cache by now: a dir missing or read-only kept none,
    # and one whose write failed (a full disk) may have lost some.
    return cache is not None and os.access(cache, os.W_OK) and not response_store_failed(cache)


def replay_hint(reason: str = "spend_cap") -> str:
    """How a rerun gets the calls this run paid for back at $0: the response cache, which must
    have been set on the run that paid (every novelty call goes through it). A higher
    ``--max-usd`` is advised only for a ``spend_cap`` stop: a call with no price is refused
    whatever the cap, so that stop is cured by a price or by dropping the cap."""
    from dokimi.caching import RESPONSE_CACHE_ENV

    if response_cache_active():
        rerun = ("a higher --max-usd" if reason == "spend_cap"
                 else "the error fixed," if reason == "permanent_error"
                 else "a higher --max-calls" if reason == "call_cap"
                 else "the model priced, or without --max-usd,")
        return (f". Rerun with {rerun} and the same {RESPONSE_CACHE_ENV}: the calls "
                "already paid for replay at $0 (a cut-off or unusable reply is asked again)")
    return (f". {RESPONSE_CACHE_ENV} was not set on this run or could not be written, so a "
            "rerun pays for these calls again; set it to a writable directory before the next "
            "run to replay them at $0")


def save_analyze_partial(result, out: Path) -> NoReturn:
    """Keep what a stopped ``analyze`` paid for beside ``out`` and exit, naming the file.

    ``result`` is a :class:`~dokimi.novelty.analyze.AnalyzeResult` with ``partial`` set. The
    record goes to the sidecar rules of ``atoms`` and ``probe`` (never over a finished
    ``novelty.json``).
    """
    partial = result.partial
    cause = partial.get("cause")
    summary = f"{partial['message']} ({cause})" if cause else partial["message"]
    failed = analyze_failed_calls(result)
    exit_partial(summary, write_run(result.artifact, out, partial),
                 replay_hint(partial["reason"]), reason=partial["reason"], failed=failed)


def write_run(payload: dict, out: Path, partial: dict | None = None) -> Path:
    """Write a run's record to ``out``; a run the cap stopped (``partial``) goes beside it."""
    if partial:
        payload.update(status="partial", partial=partial)
    text = json.dumps(payload, indent=2)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not partial:
        out.write_text(text, encoding="utf-8", errors="replace")
        return out
    return partial_write(out, lambda dest: dest.write_text(text, encoding="utf-8", errors="replace"))


#: The probe record's summary blocks over the runs a partial file keeps. judge2 too: the
#: shared cap refuses the second judge, so its block is a stop record or empty.
PARTIAL_SUMMARIES = ("paired", "arms", "abstentions", "reversal_resisted",
                     "reversal_resisted_by_arm", "reversal_paired", "confidence_correlation",
                     "judge2", "judge_panel")


def save_probe_run(payload: dict, out: Path, *, done: int, not_run: int,
                   stop: tuple[str, str] | None = None, ungraded: int = 0, failed: str = "") -> Path:
    """Write a probe measurement; one the cap stopped keeps its ``done`` answers and exits.

    ``stop`` is the reason and message of the call the cap refused: a call with no known price
    is named as such, not as a ``--max-usd`` stop. ``ungraded`` answers were paid for and kept,
    but never graded, so the file is partial too. ``failed`` is :func:`failed_calls_note`."""
    if not not_run and not ungraded:
        return write_run(payload, out)
    reason, cause = stop or ("spend_cap", "")
    left = f"; {ungraded} of them not graded" if ungraded else ""
    if reason == "spend_cap":
        message = f"--max-usd stopped the probes with {done} of {done + not_run} answers{left}"
    else:
        message = f"the probes stopped with {done} of {done + not_run} answers{left}: {cause}"
    partial = {"reason": reason, "calls_done": done, "calls_planned": done + not_run,
               "message": message}
    # The jobs run arm by arm, so a cut leaves the arms uneven: the summaries over the answers
    # kept would read as results next to status "partial". The runs stay; the summaries go.
    panel = payload.get("judge_panel")
    for block in PARTIAL_SUMMARIES:
        if block in payload:
            payload[block] = None
    if panel:
        payload["judge_panel"] = {k: panel[k] for k in ("judges", "rule") if k in panel}
    exit_partial(message, write_run(payload, out, partial), reason=reason, failed=failed)


def save_probe_measure(payload: dict, out: Path, result, failed: str = "") -> Path:
    """Save a probe measurement from its :class:`~dokimi.novelty.measure.MeasureResult`."""
    return save_probe_run(payload, out, done=len(result.runs), not_run=result.not_run,
                          stop=result.stop, ungraded=result.ungraded, failed=failed)


def save_atoms_run(atoms, spans, out: Path, partial: dict | None, *, failed: str = "", **record) -> Path:
    """Save an atom set (:func:`~dokimi.novelty.atoms.save_atoms`); a cap-stopped one goes beside
    ``out`` and exits (1 when a model call ``failed`` too)."""
    from dokimi.novelty.atoms import save_atoms

    if not partial:
        save_atoms(atoms, spans, out, partial=None, **record)
        return out
    dest = partial_write(out, lambda side: save_atoms(atoms, spans, side, partial=partial,
                                                      **record))
    exit_partial(partial["message"], dest, reason=partial["reason"], failed=failed)


def verify_or_partial(sample, spans, client, failed: list[str] | None = None) -> dict | None:
    """Check the sampled atoms' faithfulness; a cap that stops the check keeps every atom,
    unchecked, as a partial result. The calls that raised are added to ``failed``."""
    from dokimi.novelty.atoms import verify_atoms
    from dokimi.novelty.client import SpendCapReached

    try:
        verify_atoms(sample, spans, client=client, failed=failed)
    except SpendCapReached as exc:
        # Extraction may have left spans unread before the check ran: count those as unread.
        read = len(spans) - sum(span.unread for span in spans)
        message = (f"--max-usd stopped the faithfulness check with {read} of {len(spans)} "
                   "spans read") if exc.reason == "spend_cap" else (
                   f"the faithfulness check stopped with {read} of {len(spans)} spans read: "
                   f"{exc}")
        return {"reason": exc.reason, "stage": "verify", "spans_read": read,
                "spans_total": len(spans), "message": message}
    return None


def run_estimate(args: argparse.Namespace, settings, text: str, estimate_usd) -> tuple[dict, int]:
    """The run's estimate, with ``expected_usd`` at list prices, and the artifact's token count.

    ``estimate_usd`` is the command's pricing (``dokimi.novelty.cost.estimate_usd``), looked up
    by the caller at call time, so a test that patches ``cost.estimate_usd`` takes effect.
    """
    from dokimi.novelty import cost
    from dokimi.novelty.measure import parse_arms
    from dokimi.novelty.spans import segment
    from dokimi.files import InputError

    try:
        arms = parse_arms(args.arms)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    spans = segment(text)
    n_tokens = sum(span.tokens for span in spans)
    n_arms = len(arms)
    estimate = settings.estimate(
        len(spans), n_tokens=n_tokens, budgets=tuple(args.budgets), n_arms=n_arms
    )
    context_share = (n_arms - 1 - ("no_artifact_repeat" in args.arms)) / n_arms
    estimate["expected_usd"] = estimate_usd(
        args, n_tokens, estimate["estimate"]["by_role"], settings.tier, context_share=context_share,
    )
    cost.add_role_usd(args, estimate, n_tokens, settings.tier, context_share)
    cost.add_panel_calls(args, estimate["estimate"])  # after the price, which counts each judge itself
    return estimate, n_tokens


def print_run_estimate(args: argparse.Namespace, settings, text: str, estimate_usd) -> None:
    """Name what the run is expected to cost before the first paid call (stderr)."""
    from dokimi.novelty.tiers import FITTED_TOKENS_MAX

    estimate, n_tokens = run_estimate(args, settings, text, estimate_usd)
    usd = estimate["expected_usd"]
    if usd is None:  # estimate_usd has already said why
        return
    label = f"--tier {settings.tier}" if settings.tier else "default settings"
    cap = (f"--max-usd {args.max_usd:g} stops it at that cap" if args.max_usd is not None
           else "--max-usd caps it")
    low = " (a low projection for this size)" if n_tokens > FITTED_TOKENS_MAX else ""
    print(f"Expected ~${usd:.2f}{low} for this run at list prices ({label}); {cap}",
          file=sys.stderr)


def print_estimate_only(args: argparse.Namespace, settings, text: str, estimate_usd) -> dict:
    """The ``--dry-run`` output of ``analyze``: the projection as JSON, and what it rests on. Returns the estimate."""
    from dokimi.novelty import cost
    from dokimi.novelty.tiers import FITTED_TOKENS_MAX

    estimate, n_tokens = run_estimate(args, settings, text, estimate_usd)
    # Every arm but the baseline is priced as carrying the artifact; a placebo of another
    # length is not read.
    if n_tokens > FITTED_TOKENS_MAX:
        estimate["usd_extrapolated"] = True
        print(f"expected_usd extrapolates: the artifact has {n_tokens} tokens and the "
              f"profiles were fitted on artifacts up to {FITTED_TOKENS_MAX}; the projection "
              "ran low as the artifact grew", file=sys.stderr)
    print(json.dumps(estimate, indent=2))
    least_sure = cost.least_sure_line(estimate)
    if least_sure:
        print(least_sure, file=sys.stderr)
    print("Estimate only, nothing was measured. ~4 calls per paired probe is the "
          "measured shape; batch sizes and retries move the real figure.",
          file=sys.stderr)
    if args.max_usd is None:
        print(
            "expected_usd prices the calls by role at list prices, from a token profile "
            "fitted on measured runs: a longer artifact or longer answers cost more, and "
            "a model with no price gives null. Pass --max-usd to stop the run at a "
            "dollar figure.",
            file=sys.stderr,
        )
    return estimate
