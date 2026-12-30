# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""questions subcommand group: generate, analyze, refine, review (was panel-review)."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Union

from dokimi import cli_flags, spend_preview
from dokimi.artifacts import checked_if_stamped
from dokimi.cli_model_ref import add_model_flag
from dokimi.cli_types import positive_usd
from dokimi.exit_codes import EXIT_FAILURE, EXIT_INCONCLUSIVE, EXIT_USAGE
from dokimi.llm import ANSWER_PROVIDERS, CALLER_CHOICES
from dokimi.commands._output import check_artifact_output, exit_on_rejected, exit_on_unwritable
from dokimi.commands._shared import stop_if_priced_plans
from dokimi.commands.datagen_rundir import (add_out_dir, copy_out, invalid_if_rejected, leaf_run, read_run,
                                            refuse_run_files)
from dokimi.commands.datagen_rundir import output_path as out_path
from dokimi.commands import questions_rundir
from dokimi.commands.lost_calls import exit_if_lost
from dokimi.commands.questions_rundir import print_validation_stats as print_validation_stats  # its old home
from dokimi.commands.questions_rundir import record_question_call_results
from dokimi.defaults import DEFAULT_GENERATOR_MODEL, DEFAULT_GENERATOR_PROVIDER
from dokimi.files import JSON_TYPES, InputError, read_json_input
from dokimi.digest import key_bytes
from dokimi.model_names import warn_recorded_self_judge
from dokimi.spend import SpendCap, SpendCapReached

from dokimi.spend_preview import CLASSIFY_REPLY_TOKENS, REVIEW_REPLY_TOKENS


def _load_questions_json(path: str):
    """Parse the questions file, or exit 2 naming it when it is missing, unreadable, a device or not JSON."""
    return read_json_input(path, flag="--questions")


def _extract_questions(questions_data, source: str) -> list:
    """Return the question list from object- or list-shaped JSON, or exit cleanly."""
    if isinstance(questions_data, dict):
        raw = questions_data.get("questions", [])
    elif isinstance(questions_data, list):
        raw = questions_data
    else:
        raise InputError(f"expected a JSON object or list of questions in {source}")
    if not isinstance(raw, list):
        raise InputError(f"'questions' must be a list in {source}")
    return raw


def _load_personas(path: str) -> list:
    """The ``personas`` list of a personas file, or exit 2 with a message naming the file."""
    data = read_json_input(path, flag="--personas")
    personas = data.get("personas") if isinstance(data, dict) else None
    if not isinstance(personas, list):
        raise InputError(f"{path} must be a JSON object with a 'personas' list")
    for persona in personas:
        if not isinstance(persona, dict) or not {"id", "name", "skill_level"} <= persona.keys():
            raise InputError(f"each persona in {path} must be an object with 'id', 'name' and "
                             f"'skill_level', got: {persona!r}")
    return personas


def _refuse_untyped_text(raw: list, source: str, *, objects: bool = False) -> None:
    """Exit 2 naming ``--questions``, the file, the record and its key when a question's ``question`` or ``text``
    holds a value that is neither a string nor null; with ``objects``, also a record that is not an object when
    another one is (a set the leaf reads as objects).

    Contract: docs/quickstart.md "Exit codes", a malformed input file exits 2. Read before any model call, so no
    call is paid for a set the command then refuses; an absent or null text is left to each leaf, as before.
    """
    from dokimi.records import question_id

    mixed = objects and any(isinstance(q, dict) for q in raw)
    for index, q in enumerate(raw):
        if not isinstance(q, dict):
            if mixed:
                raise InputError(f"--questions {source}: question {index} is "
                                 f"{JSON_TYPES[type(q)]}, not an object")
            continue
        qid = question_id(q)
        which = f"question {index}" + (f" (id {qid!r})" if qid is not None else "")
        for key in ("question", "text"):
            value = q.get(key)
            if value is not None and not isinstance(value, str):
                raise InputError(f"--questions {source}: {which}: `{key}` is "
                                 f"{JSON_TYPES[type(value)]}, not a string")


def _panel_questions(questions_data, source: str):
    """The question strings of a panel-review input, and the JSON they were read from for the self-judge warning.

    Accepts an object with ``questions``, an answers file (``answers``: the question is each record's
    ``question_text``), a plain object of values, or a list. The answers file's model answered the questions;
    it did not write them, so the recorded value is empty for it."""
    recorded = questions_data
    # Prefer explicit keys by presence (not truthiness) so an existing-but-empty list isn't overridden.
    if isinstance(questions_data, dict):
        if "questions" in questions_data:
            raw = questions_data["questions"]
        elif "answers" in questions_data:
            from dokimi.records import RecordError, read

            try:
                answers = read(questions_data, source=source, section="answers")
            except RecordError as exc:
                raise InputError(str(exc)) from exc
            raw = [{"question": r.question_text} for r in answers]
            recorded = {}
        else:
            raw = list(questions_data.values())
    else:
        raw = questions_data
    if not isinstance(raw, list):
        raise InputError("expected a list of questions")
    _refuse_untyped_text(raw, source)
    questions = [
        (q.get("question") or q.get("text") or "").strip() if isinstance(q, dict) else str(q)
        for q in raw if q
    ]
    return [q for q in questions if q], recorded  # drop empty strings


def _question_output_error(kind: str, args: argparse.Namespace, state: dict[str, Any],
                           cost: dict[str, Any] | None) -> dict[str, Any]:
    from dokimi import cli_output

    doc = cli_output.error_document(kind, "input", "see stderr", run_id=cli_output.current_run_id(),
                                    reason="exit 2: see stderr", cost=cost)
    if "data" in state:
        doc.update(status="partial", data=state["data"], artifacts=state["artifacts"])
    doc["next"] = cli_output.input_help_steps(cli_output.input_help_argv(args))
    return doc


def _emit_questions(kind: str, args: argparse.Namespace, state: dict[str, Any], stop: SystemExit | None) -> None:
    """The cli_output.v1 document of a --json run of ``kind``: the estimate (dry run or refusal), the run's data,
    or the stop that kept a partial result. A stop before any data still prints here: an input error (exit 2, with its help step) or a failed document."""
    from dokimi import cli_output

    gate = state.get("gate") or {}
    verdict = state.get("verdict")
    meter = state.get("meter")  # the client that made the calls: its spend is read only for the document
    cost = cli_output.cost_from_spend(meter.spend, cap_usd=args.max_usd) if meter is not None else None
    if verdict == spend_preview.DRY:
        cli_output.emit_estimate(kind, {"dry_run": True, "estimate": gate["estimate"]}, cap_usd=args.max_usd)
    elif verdict == spend_preview.REFUSED:
        cli_output.emit_estimate(kind, {"dry_run": False, "estimate": gate["estimate"], "refusal": gate["refusal"]},
                                 cap_usd=args.max_usd, refusal=gate["refusal"])
    elif stop is not None and stop.code == EXIT_USAGE:
        cli_output.emit(_question_output_error(kind, args, state, cost))
    elif stop is not None:
        cli_output.emit(cli_output.stop_document(kind, state.get("data"), stop, reason=state.get("reason"),
                                                 cost=cost, artifacts=state.get("artifacts")))
    elif "data" in state:
        cli_output.emit_leaf(kind, state["data"], status=state.get("status", "complete"), reason=state.get("reason"),
                             cost=cost, artifacts=state.get("artifacts"))


def _exit_on_failed_calls(state: dict[str, Any], *, json_mode: bool) -> None:
    """Exit 1 when the saved report has failed model calls: the same exit with and without --json (the reason
    goes to stderr in the human mode; the --json document carries it as its status and reason)."""
    if state.get("status") not in ("partial", "failed"):
        return
    if not json_mode:
        print(f"Error: {state.get('reason') or 'model calls failed'}", file=sys.stderr)
    sys.exit(EXIT_FAILURE)


def cmd_questions_panel_review(args: argparse.Namespace) -> None:
    """Panel review of question quality with 3 role-differentiated LLM reviewers.

    With --json the run's human output goes to stderr and one cli_output.v1 document is printed on stdout."""
    state: dict[str, Any] = {}
    if not getattr(args, "json", False):
        _panel_review(args, state)
        _exit_on_failed_calls(state, json_mode=False)
        return
    from dokimi import cli_output

    try:
        with cli_output.quiet_stdout():
            _panel_review(args, state)
    except SystemExit as stop:
        _emit_questions("eval questions review", args, state, stop)
        raise
    except Exception as exc:
        _emit_question_crash("eval questions review", args, state, exc)
        raise
    _emit_questions("eval questions review", args, state, None)
    _exit_on_failed_calls(state, json_mode=True)


def _record_review_checkpoint(state: dict[str, Any], product: str, out: Path, reviews_saved: int) -> None:
    if reviews_saved:
        state.update(data={"product": product, "output": str(out), "reviews_saved": reviews_saved},
                     artifacts={"out": str(out)})


def _emit_question_crash(kind: str, args: argparse.Namespace, state: dict[str, Any], exc: Exception) -> None:
    from dokimi import cli_output

    if (meter := state.get("meter")) is not None:
        cost = cli_output.cost_from_spend(meter.spend, cap_usd=args.max_usd)
        if cost["calls"]:
            cli_output.emit(cli_output.write_failure_document(
                kind, exc, cost, help_argv=cli_output.input_help_argv(args), artifacts=state.get("artifacts")))


def _kept_reviews(out: Path, reviews_saved: int) -> int:
    """An interrupted in-place write can damage the previously saved checkpoint."""
    from dokimi.artifacts import load_artifact, run_id

    try:
        if reviews_saved and out.is_file():
            checkpoint = load_artifact("question_panel", out)
            if checkpoint.get("run_id") == run_id() and checkpoint["total"] == reviews_saved:
                return reviews_saved
    except (InputError, OSError):
        pass
    return 0


def _check_report_writable(args: argparse.Namespace, path: Path) -> None:
    """Exit 2 before the first model call when the report cannot be saved at ``path`` (``--out``, else the default).

    With --out-dir the run directory holds the report, and refuse_run_files has checked --out (docs/quickstart.md, "Exit codes")."""
    if getattr(args, "out_dir", None) is None:
        check_artifact_output(str(path), keep_parents=False)


def _panel_review(args: argparse.Namespace, state: dict[str, Any]) -> None:
    from dokimi.questions.panel_reviewer import QuestionPanelReviewer, DEFAULT_REVIEWERS

    reviewers = [r.strip() for r in args.reviewers.split(",") if r.strip()] if args.reviewers else []
    reviewers = reviewers or DEFAULT_REVIEWERS  # a list that parses empty runs the panel's defaults
    unknown = [r for r in reviewers if r not in DEFAULT_REVIEWERS]
    if unknown:
        raise InputError(f"unknown reviewers: {unknown}. Valid: {DEFAULT_REVIEWERS}")

    refuse_run_files(args)
    read_run(args, "questions", "questions", "--questions")
    questions_data = _load_questions_json(args.questions)
    questions, recorded = _panel_questions(questions_data, args.questions)
    checked_if_stamped("questions", questions_data, args.questions, flag="--questions")  # a stamped file is the artifact it names

    output_path = out_path(args, None, "question_panel", f"reports/{args.product}_question_panel.json")
    cap = SpendCap(args.max_usd) if args.max_usd is not None else None
    reviewer = QuestionPanelReviewer(
        reviewers=reviewers, model=args.model,
        provider=args.provider, concurrency=args.concurrency, cap=cap,
    )
    state["meter"] = reviewer  # the calls this run makes are read for its document, stopped or not
    # Priced and refused before any client is built: a dry run or an over-cap estimate stops here.
    warn_recorded_self_judge(recorded, [(args.model, args.provider)], "eval questions review",
                             roles=("generator", "reviewer"))
    verdict = spend_preview.gate(lambda: reviewer.review_prompts(questions, args.product, args.limit),
                                 model=args.model,
                                 provider=args.provider, reply_tokens=REVIEW_REPLY_TOKENS,
                                 dry_run=args.dry_run, max_usd=args.max_usd,
                                 mid_run_stop_note=f"a stop mid-run exits {EXIT_INCONCLUSIVE} with saved reviews "
                                                   f"or exits {EXIT_FAILURE} before any review is saved",
                                 into=state.setdefault("gate", {}))
    state["verdict"] = verdict
    if verdict == spend_preview.DRY:
        return
    if verdict == spend_preview.REFUSED:
        sys.exit(EXIT_INCONCLUSIVE)
    _check_report_writable(args, output_path)

    n_eff = min(len(questions), args.limit) if args.limit else len(questions)
    print(f"Panel review: {n_eff} questions × {len(reviewers)} reviewers → {n_eff * len(reviewers)} LLM calls")
    print(f"Reviewers: {', '.join(reviewers)} | Model: {args.provider}/{args.model}\n")

    try:
        with leaf_run(args, leaf="questions review", model=f"{args.provider}/{args.model}", task=args.product,
                      inputs={"--questions": questions}, settings={"reviewers": reviewers, "limit": args.limit}) as run:
            output_path = out_path(args, run, "question_panel", str(output_path))
            with exit_on_unwritable(output_path), exit_on_rejected("question_panel"), \
                    invalid_if_rejected(run, "question_panel"):
                report = reviewer.review_questions(questions, library_name=args.product,
                                                    output_path=output_path, limit=args.limit)
            votes = [vote for q in report.questions for vote in q["votes"]]  # one call per reviewer per question
            failed = sum(vote["error"] is not None for vote in votes)
            if run is not None:
                run.made(failed < len(votes) or not votes, f"{report.total} questions reviewed; {failed} of "
                                                           f"{len(votes)} review calls failed")
    except SpendCapReached as exc:  # the reviews so far are in the report file, written after each question
        kept = (f"reviews made before the stop are in {output_path}" if reviewer.reviews_saved
                else "no complete review was saved before the stop")
        print(f"Error: the --max-usd cap was reached: {exc}; {kept}", file=sys.stderr)
        state.update(reason=f"the --max-usd cap was reached: {exc}; {kept}")
        _record_review_checkpoint(state, args.product, output_path, reviewer.reviews_saved)
        copy_out(args, "question_panel", output_path if reviewer.reviews_saved else None)
        sys.exit(EXIT_INCONCLUSIVE if reviewer.reviews_saved else EXIT_FAILURE)
    except (SystemExit, Exception):
        if getattr(args, "json", False):
            _record_review_checkpoint(state, args.product, output_path, _kept_reviews(output_path, reviewer.reviews_saved))
        raise

    s = report.summary
    print(f"\n{'─'*55}")
    print(f"Panel Review Summary: {args.product}")
    print(f"  Total reviewed : {report.total}")
    print(f"  ✅ Keep        : {s.get('keep', 0)}")
    print(f"  ✏️  Revise      : {s.get('revise', 0)}")
    print(f"  ❌ Drop        : {s.get('drop', 0)}")
    print(f"  Mean score     : {s.get('mean_panel_score', '—')}/100")
    if s.get("top_flags"):
        print(f"  Top issues     : {', '.join(f'{k}({v})' for k, v in s['top_flags'])}")
    print(f"\n✅ Full report: {output_path}")
    state.update(data={"product": args.product, "total": report.total, "summary": s},
                 artifacts={"out": str(output_path)})
    record_question_call_results(state, failed, len(votes))
    copy_out(args, "question_panel", output_path)


def cmd_questions_refine(args: argparse.Namespace) -> None:
    """Refine a question set: normalise schema, deduplicate, filter trivial, report gaps."""
    from dokimi.questions.refiner import QuestionRefiner, GapFiller, _count_difficulty

    from dokimi.questions.artifact import load_questions

    refuse_run_files(args)
    read_run(args, "questions", "questions", "--questions")
    # Refining is how a set is repaired, so it reads tolerantly without refusing; the refined
    # set is validated when it is written.
    try:
        raw = load_questions(args.questions, validate=False).questions
    except OSError as exc:
        raise InputError(f"cannot read {args.questions}: {exc}") from exc
    except ValueError as exc:  # ArtifactValidationError: malformed JSON structure
        raise InputError(str(exc)) from exc
    # the set above is upgraded to questions.v2 (the rename drops or merges a v1 `text`); the keys as written are checked
    written = _extract_questions(read_json_input(args.questions, flag="--questions"), args.questions)
    _refuse_untyped_text(written, args.questions, objects=True)

    target = {
        "beginner":     args.target_beginner,
        "intermediate": args.target_intermediate,
        "advanced":     args.target_advanced,
    }
    gap_filler = None
    if getattr(args, "fill_gaps", False):
        gap_filler = GapFiller(
            library_name=args.product,
            model=args.fill_model,
            provider=args.fill_provider,
        )
        print(f"Gap fill enabled: {args.fill_provider}/{args.fill_model}")
    refiner = QuestionRefiner(
        library_name=args.product,
        target_distribution=target,
        sim_threshold=args.sim_threshold,
        gap_filler=gap_filler,
    )
    questions_rundir.refuse_shared_ids(refiner, raw, args.questions)
    def _validate_before_fill(cleaned: list) -> None:
        # The set the gap filler extends must already be valid, so a set that would be refused
        # at save time fails here, before any paid model call.
        from dokimi.artifacts import validate_artifact
        from dokimi.questions.artifact import upgrade_questions

        validate_artifact("questions", upgrade_questions({
            "library": args.product,
            "total": len(cleaned),
            "difficulty_distribution": _count_difficulty(cleaned),
            "questions": cleaned,
        }))

    # Priced before any gap-fill call: a dry run or an over-cap plan stops here, and builds no client.
    if args.dry_run or args.max_usd is not None:
        if _price_refine(args, refiner, raw, gap_filler, _validate_before_fill):
            return
    if gap_filler is not None:  # a set the filler cannot extend is refused before the run directory is made
        questions_rundir.check_fillable(refiner, raw, _validate_before_fill)
    model = f"{args.fill_provider}/{args.fill_model}" if gap_filler else None
    settings = {"target": target, "sim_threshold": args.sim_threshold, "fill_gaps": bool(gap_filler)}
    with leaf_run(args, leaf="questions refine", model=model, task=args.product, inputs={"--questions": raw},
                  settings=settings) as run:
        out, report = questions_rundir.refine_into(args, refiner, raw, _validate_before_fill if gap_filler else None, run)
    print(f"\n✅ Refined questions saved to {out}")
    copy_out(args, "questions", out)
    exit_if_lost(report.fill_failed, report.fill_calls - report.fill_failed, "gap-fill call(s) failed", out)


def _price_refine(args: argparse.Namespace, refiner, raw: list, gap_filler, validate_before_fill) -> bool:
    """The `--dry-run` / `--max-usd` step of `eval questions refine`: True when the leaf stops here. Only --fill-gaps
    makes model calls, one per difficulty level with a gap; their prompts come from the cleaned set (`clean`), so the
    plan makes no call and builds no client. The set the filler would extend is validated first, as the run does."""
    from dokimi.artifacts import ArtifactValidationError
    from dokimi.questions.refiner import GAP_FILL_REPLY_TOKENS_PER_QUESTION

    report, gaps = refiner.clean(raw)
    if args.dry_run:  # a real run under --max-usd prints the report once, after its gap fill
        print(report.summary())
    if gap_filler is None or not gaps:
        return stop_if_priced_plans([], label="eval questions refine: no gap fill, so no model call", args=args)
    try:
        validate_before_fill(report.questions)
    except ArtifactValidationError as exc:
        raise InputError(str(exc)) from exc
    # One call per level with a gap, its reply priced at the questions that level asks for.
    plans = [(gap_filler.model, gap_filler.provider, [gap_filler.prompt_for(report.questions, level, count)], False,
              count * GAP_FILL_REPLY_TOKENS_PER_QUESTION) for level, count in gaps.items()]
    shape = ", ".join(f"{count} {level}" for level, count in gaps.items())
    label = (f"eval questions refine, {gap_filler.provider}/{gap_filler.model}: {len(plans)} gap-fill "
             f"call(s) for {shape}")
    return stop_if_priced_plans(plans, label=label, args=args)


def cmd_questions_analyze(args: argparse.Namespace) -> None:
    """Analyze question quality: difficulty distribution and triviality detection.

    With --json the run's human output goes to stderr and one cli_output.v1 document is printed on stdout."""
    state: dict[str, Any] = {}
    if not getattr(args, "json", False):
        _questions_analyze(args, state)
        _exit_on_failed_calls(state, json_mode=False)
        return
    from dokimi import cli_output

    try:
        with cli_output.quiet_stdout():
            _questions_analyze(args, state)
    except SystemExit as stop:
        _emit_questions("eval questions analyze", args, state, stop)
        raise
    except Exception as exc:
        _emit_question_crash("eval questions analyze", args, state, exc)
        raise
    _emit_questions("eval questions analyze", args, state, None)
    _exit_on_failed_calls(state, json_mode=True)


def _questions_analyze(args: argparse.Namespace, state: dict[str, Any]) -> None:
    from dokimi.questions.quality_analyzer import QuestionQualityAnalyzer
    from dokimi.questions.normalizer import normalize_questions

    refuse_run_files(args)
    read_run(args, "questions", "questions", "--questions")
    questions_data = _load_questions_json(args.questions)
    raw = _extract_questions(questions_data, args.questions)
    _refuse_untyped_text(raw, args.questions, objects=True)  # before the prompts are priced and any call is made
    checked_if_stamped("questions", questions_data, args.questions, flag="--questions")  # a stamped file is the artifact it names
    if raw and isinstance(raw[0], dict):
        normalized = normalize_questions(raw)
        questions = [q["question"] for q in normalized]
    else:
        questions = [str(q) for q in raw]

    cap = SpendCap(args.max_usd) if args.max_usd is not None else None
    analyzer = QuestionQualityAnalyzer(
        model=args.model,
        provider=args.provider,
        concurrency=args.concurrency,
        cap=cap,
    )
    state["meter"] = analyzer  # the calls this run makes are read for its document, stopped or not
    # Priced and refused before any client is built: a dry run or an over-cap estimate stops here.
    warn_recorded_self_judge(questions_data, [(args.model, args.provider)], "eval questions analyze",
                             roles=("generator", "reviewer"))
    verdict = spend_preview.gate(lambda: analyzer.classify_prompts(questions, args.product), model=args.model,
                                 provider=args.provider, reply_tokens=CLASSIFY_REPLY_TOKENS,
                                 dry_run=args.dry_run, max_usd=args.max_usd, into=state.setdefault("gate", {}))
    state["verdict"] = verdict
    if verdict == spend_preview.DRY:
        return
    if verdict == spend_preview.REFUSED:
        sys.exit(EXIT_INCONCLUSIVE)
    _check_report_writable(args, out_path(args, None, "question_quality", questions_rundir.QUALITY_REPORT.format(product=args.product)))

    print(f"Analyzing {len(questions)} questions for '{args.product}'...")
    print(f"Model: {args.provider}/{args.model} | concurrency: {args.concurrency}\n")

    try:
        with leaf_run(args, leaf="questions analyze", model=f"{args.provider}/{args.model}", task=args.product,
                      inputs={"--questions": questions}, settings={}) as run:
            output_path = questions_rundir.analyze_into(args, analyzer, questions, state, run)
    except SpendCapReached as exc:  # nothing is written before the report, so a stop here leaves no file
        print(f"Error: the --max-usd cap was reached: {exc}", file=sys.stderr)
        state["reason"] = f"the --max-usd cap was reached: {exc}; no report was written"
        sys.exit(EXIT_FAILURE)
    copy_out(args, "question_quality", output_path)


LABEL_SHARE = 0.25
_DOC_TEXT_CAP = 20_000_000  # mutation-ok[bump-int]: a cap one character larger stops the read at the same file


def _local_doc_text(doc_source: Optional[str]) -> Optional[str]:
    """The text of a ``local:<path>`` doc source (lower-cased), or None for any other source and whenever the text
    is not the whole of what the generator could read: the files are the ones ``LocalMarkdownClient`` reads (regular
    files, its suffixes and size limit), and none found, one unreadable or a total past the cap is None."""
    if not doc_source or not doc_source.startswith("local:"):
        return None
    from dokimi.mcp import MCPConnectionError
    from dokimi.mcp.local_markdown import LocalMarkdownClient

    root = Path(doc_source[len("local:"):]).expanduser()
    try:
        # a single file is read whatever its suffix, as the label may sit in any file the user pointed at
        paths = [root] if root.is_file() else LocalMarkdownClient(root)._collect_files()
        paths = sorted(paths)
        if not paths or sum(p.stat().st_size for p in paths) > _DOC_TEXT_CAP:
            return None
        return "\n".join(p.read_text(encoding="utf-8", errors="replace").lower() for p in paths)
    except (OSError, MCPConnectionError):
        return None


def label_overuse_warning(label: str, questions: list, *, subject: str,
                          doc_text: Union[None, str, Callable[[], Optional[str]]]) -> Optional[str]:
    """A warning when the product label reads as a thing to ask about: it is in more than a quarter of the questions
    and the docs never name it. ``doc_text`` None (docs not read locally, or not read in full) warns about
    nothing; a callable is called only once the label share is over the limit. Returns None when nothing is wrong."""
    texts = [str((q.get("text") or q.get("question") or "") if isinstance(q, dict) else q) for q in questions]
    if not texts:
        return None
    needle = label.strip().lower()
    hits = sum(needle in t.lower() for t in texts)
    if hits / len(texts) <= LABEL_SHARE:
        return None
    if callable(doc_text):
        doc_text = doc_text()
    if doc_text is None or needle in doc_text:
        return None
    hint = ("" if subject != label else
            "; pass --product-description with what the docs cover (e.g. \"NumPy and scikit-learn on Intel Xeon\")")
    return (f"{hits} of {len(texts)} questions name {label!r}, which the docs never mention: the generator took the "
            f"label for a real package{hint}")


def cmd_questions_generate(args: argparse.Namespace) -> None:
    """Generate questions from personas and seed topics."""
    from dokimi.commands._shared import load_runtime_config
    from dokimi.questions import RagasSeedExtractor

    refuse_run_files(args)
    config = load_runtime_config()

    _product_config = (config.get("products") or {}).get(args.product, {})

    # The prompts name the subject: the description when given, else the product label (#G-014)
    subject = getattr(args, "product_description", None) or args.product

    # Load personas
    read_run(args, "personas", "personas", "--personas")
    personas = _load_personas(args.personas)
    print(f"Loaded {len(personas)} personas from {args.personas}")

    # Get or extract topics
    if args.topics:
        topics = read_json_input(args.topics, flag="--topics")
        if not isinstance(topics, list):
            raise InputError(f"{args.topics} must be a JSON list of topics")
    else:
        print(f"Extracting seed topics for {args.product}...")

        # Setup documentation source client
        doc_source = getattr(args, "doc_source", "context7")
        from dokimi.mcp.factory import (
            create_doc_source_client,
            require_local_doc_source,
            resolve_library_id_for_product,
        )
        try:
            mcp_client = create_doc_source_client(doc_source)
        except ValueError as exc:  # an unknown or empty --doc-source is refused, not a traceback
            raise InputError(str(exc)) from exc
        # #1086: a missing local path would otherwise fall back to default seed topics and exit 0.
        require_local_doc_source(doc_source)
        context7_id = getattr(args, "context7_id", None)
        if context7_id:
            print(f"Using explicit Context7 library ID: {context7_id}")
        try:
            library_id = resolve_library_id_for_product(
                args.product, mcp_client, explicit_id=context7_id
            )
        except ValueError as exc:
            raise InputError(str(exc)) from exc

        # Keyed on the source as in the pipeline: a registered product has one library id for every source.
        # A description is part of the key: a rerun with another one must not get the topics of the label back.
        described = getattr(args, "product_description", None)
        source_key = hashlib.sha256(
            key_bytes(doc_source) + (b"\0" + key_bytes(described) if described else b"")).hexdigest()[:16]
        extractor = RagasSeedExtractor(mcp_client=mcp_client, cache_dir=Path(".cache/topics") / source_key)
        topics = extractor.extract_topics(
            library_id=library_id,
            library_name=subject,
            max_topics=20
        )
        print(f"✓ Extracted {len(topics)} seed topics")

    settings = {"subject": subject, "count": args.count, "validate": args.validate,
                "embeddings": getattr(args, "embeddings", None)}
    with leaf_run(args, leaf="questions generate", model=f"{args.provider}/{args.model}", task=args.product,
                  inputs={"--personas": personas, "topics": topics}, settings=settings) as run:
        questions, output_path, calls = questions_rundir.generate_into(args, subject, personas, topics, run)
    print(f"\n✅ Saved {len(questions)} questions to {output_path}")
    copy_out(args, "questions", output_path)
    warning = label_overuse_warning(args.product, questions, subject=subject,
                                    doc_text=lambda: _local_doc_text(getattr(args, "doc_source", None)))
    if warning:
        print(f"warning: {warning}", file=sys.stderr)
    print("note: these questions have no grading block, so `eval leak` cannot check them; bring expected "
          "answers in with `eval import` first")
    exit_if_lost(calls.lost, calls.kept, "model call(s) failed", output_path)


def register(eval_sub, positive_int) -> None:
    """Add the `eval questions` group and `eval import` (#94 M1)."""
    questions_p = eval_sub.add_parser("questions", help="Question generation")
    questions_sub = questions_p.add_subparsers(dest="questions_cmd", required=True)

    # questions generate
    gen_q_p = questions_sub.add_parser("generate", help="Generate questions from personas and topics")
    gen_q_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    gen_q_p.add_argument("--product-description", default=None, dest="product_description",
                         help="What the docs cover, named in the generation prompts in place of --product "
                              "(use when --product is a label, not a package name)")
    gen_q_p.add_argument("--personas", required=True, help="Path to personas JSON file")
    cli_flags.add(gen_q_p, "output", "--out", dest="output", default=None,
                  help="Output file (default: questions/{product}.json; with --out-dir, a copy only when given)")
    add_out_dir(gen_q_p, "questions.v2.json")
    gen_q_p.add_argument("--topics", default=None, help="Optional: path to topics JSON (auto-extracted if not provided)")
    gen_q_p.add_argument("--count", type=int, default=2, help="Questions per topic per persona")
    gen_q_p.add_argument("--validate", action="store_true", help="Enable validation and deduplication")
    gen_q_p.add_argument("--embeddings", default="auto", choices=["auto", "openai", "local"],
                         help="Embedding backend for deduplication: openai, local "
                              "(sentence-transformers, no API key), or auto "
                              "(openai when a key is set, else local)")
    add_model_flag(
        gen_q_p, "--model", dest="model", provider_dest="provider",
        providers=CALLER_CHOICES, default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help="LLM model for generation",
    )
    gen_q_p.add_argument("--doc-source", default="context7",
                         help="Documentation source for topic extraction: 'context7', 'local:<path>', 'url:<url>'")
    gen_q_p.add_argument("--context7-id", default=None, dest="context7_id",
                         help="Explicit Context7 library ID. Overrides auto-resolution.")
    gen_q_p.set_defaults(func=cmd_questions_generate)

    # questions analyze
    analyze_q_p = questions_sub.add_parser("analyze", help="Analyze question quality (difficulty + triviality)")
    analyze_q_p.add_argument("--questions", required=True, help="Path to questions JSON file")
    analyze_q_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    cli_flags.add(analyze_q_p, "output", "--out", dest="output", default=None,
                  help="Output report JSON (default: reports/{product}_question_quality.json; with --out-dir, a copy)")
    add_out_dir(analyze_q_p, "question_quality.v1.json")
    add_model_flag(
        analyze_q_p, "--model", dest="model", provider_dest="provider",
        providers=ANSWER_PROVIDERS, default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help="LLM model for classification",
    )
    analyze_q_p.add_argument("--concurrency", type=int, default=5, help="Parallel classification requests")
    analyze_q_p.add_argument("--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                             help=("Refuse before the first call if the cost estimate exceeds the cap or has no list price "
                               "(USD, exit 3). A mid-run stop exits 1 and discards the classifications."))
    cli_flags.add(analyze_q_p, "dry_run", "--dry-run", action="store_true", dest="dry_run",
                  help="Price the classification calls at list prices and print the estimate; call no model, "
                       "build no client, write nothing")
    analyze_q_p.add_argument("--json", action="store_true",
                             help="Print cli_output.v1 on stdout (the quality report under data; the estimate under "
                                  "a dry run or a refusal); the human output goes to stderr")
    analyze_q_p.set_defaults(func=cmd_questions_analyze, emits_cli_output=True, cli_kind="eval questions analyze")

    # questions refine
    refine_q_p = questions_sub.add_parser("refine", help="Refine question set: normalise, deduplicate, filter trivial, report gaps")
    refine_q_p.add_argument("--questions", required=True, help="Path to questions JSON file")
    refine_q_p.add_argument("--product", required=True, help="Product name (e.g., oneTBB)")
    cli_flags.add(refine_q_p, "output", "--out", dest="output", default=None,
                  help="Output refined JSON (default: questions/{product}_refined.json; with --out-dir, a copy)")
    add_out_dir(refine_q_p, "questions.v2.json")
    refine_q_p.add_argument("--target-beginner", type=int, default=10, dest="target_beginner",
                            help="Beginner questions wanted. Fewer are reported as a gap (default: 10)")
    refine_q_p.add_argument("--target-intermediate", type=int, default=10, dest="target_intermediate",
                            help="Intermediate questions wanted. Fewer are reported as a gap (default: 10)")
    refine_q_p.add_argument("--target-advanced", type=int, default=10, dest="target_advanced",
                            help="Advanced questions wanted. Fewer are reported as a gap (default: 10)")
    refine_q_p.add_argument("--sim-threshold", type=float, default=0.82, dest="sim_threshold",
                             help="Edit-distance similarity threshold for deduplication (default: 0.82, range 0-1)")
    from dokimi.eval.judge_plan import add_plan_flags

    add_plan_flags(refine_q_p)  # --dry-run: the report and the gap-fill estimate, no call, no file; --max-usd
    refine_q_p.add_argument("--fill-gaps", action="store_true", dest="fill_gaps",
                             help="Use LLM to generate questions for under-represented difficulty levels")
    refine_q_p.add_argument("--fill-model", default=DEFAULT_GENERATOR_MODEL, dest="fill_model",
                             help="Model that writes the questions for --fill-gaps")
    refine_q_p.add_argument("--fill-provider", default=DEFAULT_GENERATOR_PROVIDER, dest="fill_provider",
                             choices=["openai", "anthropic", "google"], help="Provider for --fill-model")
    refine_q_p.set_defaults(func=cmd_questions_refine)

    # questions review (was panel-review)
    panel_q_p = questions_sub.add_parser("review",
                                          help="Multi-agent panel review of question quality")
    panel_q_p.add_argument("--questions", required=True, help="Path to questions JSON file")
    panel_q_p.add_argument("--product", required=True, help="Product name (e.g., oneDAL)")
    cli_flags.add(panel_q_p, "output", "--out", dest="output", default=None,
                            help="Output report JSON (default: reports/{product}_question_panel.json; with --out-dir, "
                                 "a copy)")
    add_out_dir(panel_q_p, "question_panel.v1.json, rewritten after each question")
    add_model_flag(
        panel_q_p, "--model", dest="model", provider_dest="provider",
        providers=ANSWER_PROVIDERS, default_model=DEFAULT_GENERATOR_MODEL, default_provider=DEFAULT_GENERATOR_PROVIDER,
        help="Model the panel reviewers run on",
    )
    panel_q_p.add_argument("--reviewers", default=None,
                            help="Comma-separated reviewers (default: domain_expert,user_advocate,qa_engineer)")
    panel_q_p.add_argument("--concurrency", type=positive_int, default=6,
                           help="Review calls in flight at once")
    panel_q_p.add_argument("--limit", type=positive_int, default=None,
                            help="Review only first N questions")
    panel_q_p.add_argument("--max-usd", type=positive_usd, default=None, dest="max_usd", metavar="X",
                           help=("Refuse before the first call if the cost estimate exceeds the cap or has no list price "
                                 "(USD, exit 3). A mid-run stop exits 3 with saved reviews, or 1 if none were saved."))
    cli_flags.add(panel_q_p, "dry_run", "--dry-run", action="store_true", dest="dry_run",
                  help="Price the review calls at list prices and print the estimate; call no model, "
                       "build no client, write nothing")
    panel_q_p.add_argument("--json", action="store_true",
                           help="Print cli_output.v1 on stdout (the review summary under data; the estimate under "
                                "a dry run or a refusal); the human output goes to stderr")
    panel_q_p.set_defaults(func=cmd_questions_panel_review, emits_cli_output=True, cli_kind="eval questions review")

    from dokimi.commands import answer_formats

    answer_formats.register_import(eval_sub)  # eval import
