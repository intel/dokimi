# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""benchmark subcommand group: run, batch."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from pathlib import Path
from typing import Any, Callable, Iterator, List, cast

from dokimi import cli_flags
from dokimi.cli_model_ref import add_model_flag
from dokimi.eval.judge_sampling import check_judge_sampling
from dokimi.llm import CALLER_CHOICES, PROVIDER_ALIASES, PROVIDERS, credential_env_var, resolve_api_key, resolve_model
from dokimi.model_names import warn_judge_independence as _warn_judge_independence
from dokimi.eval.judge import JUDGE_PROVIDERS
from dokimi.defaults import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_ANSWER_PROVIDER,
    DEFAULT_CONCURRENCY,
    DEFAULT_JUDGE_PROVIDER,
    DEFAULT_MAX_TOKENS_PER_QUESTION,
    DEFAULT_RESULTS_SUFFIX,
    JUDGE_MODEL_FOR_PROVIDER,
    JUDGE_MODEL_HELP,
)
from dokimi.commands._shared import resolve_top_k
from dokimi.commands.library import load_registry
from dokimi.exit_codes import EXIT_FAILURE, EXIT_USAGE
from dokimi.llm_cli import SamplingError
from dokimi.files import InputError, refuse_device, unlistable
from dokimi.model_names import check_bedrock_model


def _refuse_judge_sampling(args: argparse.Namespace) -> None:
    """Exit 2 before any answer is paid for when the judge would refuse later: a CLI judge given a
    temperature, or a Bedrock name Bedrock cannot run."""
    provider = getattr(args, "judge_provider", DEFAULT_JUDGE_PROVIDER)
    model = getattr(args, "judge_model", None)
    check_bedrock_model(provider, model or "")
    try:
        check_judge_sampling(provider, model,
                             getattr(args, "judge_temperature", None), None)
    except SamplingError as exc:
        raise InputError(str(exc)) from exc


def _run_single_library(entry, output_dir: str, model: str, provider: str, judge_model: str, judge_provider: str = DEFAULT_JUDGE_PROVIDER, doc_source_override=None, max_tokens_per_question: int = DEFAULT_MAX_TOKENS_PER_QUESTION, force_regen: bool = False, concurrency: int = DEFAULT_CONCURRENCY, questions_from=None, questions_root=None, judge_temperature=None, judge_placeholder=False, registry=None, cell=None) -> dict:
    """Run full evaluation pipeline for one ProductEntry. Returns result dict.

    *cell* (``pipeline_run.PipelineCell``) is the run directory's cell: it takes the checkpoint and the files written."""
    from dokimi.commands.arms import pipeline_checkpoint
    from dokimi.mcp.factory import require_local_doc_source
    from dokimi.orchestrator import EvaluationPipeline, EvaluationSettings
    from pathlib import Path as _Path

    doc_source = doc_source_override or (entry.doc_sources[0] if entry.doc_sources else "context7")
    # #1477: before the pipeline creates the output directories, one of which may be the source path
    require_local_doc_source(doc_source)
    out = _Path(output_dir)

    print(f"\n{'='*60}")
    print(f"  Library : {entry.name} ({entry.key})")
    print(f"  Source  : {doc_source}")
    print(f"  Output  : {out}")
    print(f"{'='*60}")

    _warn_judge_independence(
        answer_provider=provider,
        answer_model=model,
        judge_provider=judge_provider,
        judge_model=judge_model,
        context=f"benchmark:{entry.key}",
    )

    pipeline = EvaluationPipeline(settings=EvaluationSettings(
        product=entry.name,
        repo=entry.repo,
        description=entry.description,
        output_dir=out,
        model=model,
        provider=provider,
        judge_model=judge_model,
        judge_provider=judge_provider,
        judge_temperature=judge_temperature,
        judge_placeholder=judge_placeholder,
        # The resolver finds entry.context7_id via product_key, after an mcp: ;id=;
        # passed as the explicit id it would beat ;id= (#310).
        context7_id=None,
        doc_source=doc_source,
        max_tokens_per_question=max_tokens_per_question,
        top_k=resolve_top_k(None),
        force_regen=force_regen,
        questions_from=questions_from,
        product_key=entry.key,
        registry=registry,
        questions_root=_Path(questions_root) if questions_root else None,
        # the answered questions, until the answers file is saved (#1004)
        checkpoint=cell.checkpoint if cell is not None else pipeline_checkpoint,
    ))
    if cell is not None:
        cell.watch(pipeline)
    result = pipeline.run(concurrency=concurrency)
    if cell is not None:
        cell.returned(result)
    return {"library": entry.key, "name": entry.name, "status": "ok", "result": result}


def _key_error(provider: str) -> str | None:
    """Why *provider* has no key to send, or ``None``: the key is read as the run reads it."""
    var = credential_env_var(provider)
    if var is None:  # off the table: litellm reads the vendor's own variable, unknown here
        return None
    try:
        if resolve_api_key(provider):
            return None
    except ValueError as exc:
        return f"{exc} ({var}, provider {provider})"
    if os.environ.get(var):
        return f"{var} for provider {provider} names an empty key file"
    return f"missing {var} for provider {provider}"


def _credential_error(provider: str, status=None) -> str | None:
    """Why *provider* cannot run here, or ``None``: no key to send, or a CLI not signed in.

    *status* is the provider's ``llm_cli.detect`` result when the caller already has it.
    """
    from dokimi import llm_cli

    if llm_cli.backend(provider) is None:
        return _key_error(provider)
    status = status or llm_cli.detect(provider)
    if not status.installed:
        return f"{provider}: '{status.binary}' is not installed"
    if status.authenticated is False:
        return f"{provider}: '{status.binary}' is not signed in ({status.hint})"
    return None


def _provider_checks(providers: list[str], notes: list[str] | None = None,
                     refusals: list[str] | None = None) -> tuple[list[str], list[str]]:
    """The errors (a missing key, a CLI not installed or signed in) and warnings for *providers*.

    A CLI provider is probed once: ``detect`` runs ``--version`` and ``auth status``, and two
    probes of a flaky ``auth status`` could give an error-free pass and a warning in one preflight.
    A signed-in login that comes from the settings file is appended to *notes*, when given, and
    every error to *refusals*: a missing key and a CLI not installed or not signed in are both a
    missing provider credential, an input refusal (exit 2).
    """
    from dokimi import llm_cli

    names = sorted(set(providers))
    statuses = {n: llm_cli.detect(n) for n in names if llm_cli.backend(n) is not None}
    errors = [e for e in (_credential_error(n, statuses.get(n)) for n in names) if e]
    if refusals is not None:
        refusals.extend(errors)
    warnings = [w for w in (_login_warning(n, statuses.get(n)) for n in names) if w]
    if notes is not None:
        notes.extend(f"{n}: signed in ({s.source})" for n, s in statuses.items() if s.authenticated and s.source)
    return errors, warnings


def _keyless_route(canonical: str, route: str) -> list[str] | None:
    """``None`` unless the call needs no key of *canonical*: then the providers it still checks.

    Vertex ADC and AWS keys need none; an unreadable ``file:`` key of the configured provider
    (read on every call) or Bedrock token is still refused.
    """
    if route == "vertex_ai":
        try:
            resolve_api_key(canonical)
        except ValueError:
            return [canonical]
        return []
    if canonical != "amazon-bedrock" and route != "bedrock":
        return None
    if canonical != "amazon-bedrock":
        try:
            if resolve_api_key(canonical):
                return []  # the configured provider's key is sent as the token; the AWS variable is unused
        except ValueError:
            return [canonical]  # every call reads this file, so an unreadable one is refused
    try:
        resolve_api_key("amazon-bedrock")  # an absent token is IAM
    except ValueError:
        return ["amazon-bedrock"]
    return []


def _credential_providers(args: argparse.Namespace) -> list[str]:
    """The providers whose key or login a run of *args* needs, by the route each call takes (#967).

    A CLI backend takes its login whatever the model name says. `vertex_ai/` (ADC) and `bedrock/`
    (AWS keys) routes, and `amazon-bedrock`, need no key of the configured provider, but a `file:`
    key of it (read on every call) or AWS_BEARER_TOKEN_BEDROCK that cannot be read is refused; a `gemini/`
    route needs GEMINI_API_KEY or GOOGLE_API_KEY; another provider's route needs that provider's key;
    a route off the table (`azure/`, `ollama/`) needs none when the configured key is unset.
    """
    from dokimi import llm_cli

    pairs = [
        (args.provider, getattr(args, "model", "")),
        (getattr(args, "judge_provider", DEFAULT_JUDGE_PROVIDER), getattr(args, "judge_model", "")),
    ]
    providers = []
    for provider, model in pairs:
        canonical = PROVIDER_ALIASES.get(provider, provider)
        if llm_cli.backend(canonical) is not None:
            providers.append(canonical)
            continue
        resolved = resolve_model(str(model), provider)
        route = resolved.split("/", 1)[0]
        keyless = _keyless_route(canonical, route)
        if keyless is not None:
            providers.extend(keyless)
            continue
        off_table = "/" in resolved and route not in ("gemini", *PROVIDERS)
        if route != canonical and canonical != "openai-codex" and (off_table or route in ("gemini", *PROVIDERS)):
            # The call sends the configured provider's key when it has one (an unreadable file is
            # refused); with none, litellm reads the route provider's own variable.
            try:
                has_key = bool(resolve_api_key(canonical))
            except ValueError:
                has_key = True
            if not has_key and off_table:
                continue  # litellm reads the route's own variables (azure/, ollama/): no key to check
            if not has_key:
                canonical = "google-vertex" if route == "gemini" else route
                try:
                    unset = not resolve_api_key(canonical)
                except ValueError:
                    unset = False  # an unreadable file is refused, not rescued by GOOGLE_API_KEY
                if route == "gemini" and unset and os.environ.get("GOOGLE_API_KEY"):
                    continue
        providers.append(canonical)
    return providers


def _refuse_missing_credentials(args: argparse.Namespace) -> None:
    """Exit 2 before any directory or model call when a provider has no key or login (#967).

    ``benchmark preflight`` makes the same check; ``run`` and ``batch`` made none and failed in
    the first model call, after the output directories existed. A login that could not be
    checked is a warning on stderr, as in preflight.
    """
    errors, warnings = _provider_checks(_credential_providers(args))
    for item in warnings:
        print(f"  ⚠ {item}", file=sys.stderr)
    if errors:
        # #967: a missing credential is an input refusal (exit 2), as in `benchmark preflight`.
        raise InputError("\n".join(errors))


def _login_warning(provider: str, status=None) -> str | None:
    """A warning when a CLI provider's login could not be checked (no answer from ``auth status``)."""
    from dokimi import llm_cli

    if llm_cli.backend(provider) is None:
        return None
    status = status or llm_cli.detect(provider)
    if status.installed and status.authenticated is None:
        return f"{provider}: could not check the login ('{status.binary} auth status' gave no answer)"
    return None


def _print_notes(notes: list[str]) -> None:
    """The login notes of a preflight: a signed-in login and where it comes from."""
    for note in notes:
        print(f"  {note}")


def _resolved_benchmark_plan(entry, args: argparse.Namespace) -> dict:
    doc_source = getattr(args, "doc_source", None) or (entry.doc_sources[0] if entry.doc_sources else "context7")
    output_dir = getattr(args, "output_dir", None) or f"results/{entry.key}{DEFAULT_RESULTS_SUFFIX}"
    return {
        "target": entry.key,
        "name": entry.name,
        "description": entry.description,
        "repo": entry.repo,
        "doc_source": doc_source,
        "output_dir": output_dir,
        "answer": f"{args.provider}/{args.model}",
        "judge": f"{args.judge_provider}/{args.judge_model}",
        "questions_from": getattr(args, "questions_from", None),
        "questions_root": getattr(args, "questions_root", None),
        "retrieval": f"semantic-only, top_k={resolve_top_k(None)}",
        "arms": "without_docs vs with_docs",
        "max_tokens_per_question": getattr(args, "max_tokens", DEFAULT_MAX_TOKENS_PER_QUESTION),
        "concurrency": getattr(args, "concurrency", DEFAULT_CONCURRENCY),
    }


def _print_plan(plan: dict) -> None:
    print("Resolved benchmark plan")
    for key, value in plan.items():
        if value is not None:
            print(f"  {key}: {value}")


def _check_questions_from(questions_from: str, key: str) -> tuple[Path, list, str | None]:
    """The resolved --questions-from file, its records, and a message when it is unusable."""
    from dokimi.orchestrator.pipeline import load_questions_payload, resolve_questions_from_path

    qf = resolve_questions_from_path(Path(questions_from), key)
    if not qf.exists():
        return qf, [], f"questions source not found: {qf}"
    try:
        refuse_device(qf, "--questions-from")  # before the read: /dev/zero ends in a MemoryError with no message
    except InputError as exc:
        return qf, [], str(exc)
    try:
        records = load_questions_payload(qf)
    except Exception as exc:  # noqa: BLE001 - any load failure is reported as an invalid source
        return qf, [], f"questions source invalid: {qf} ({exc})"
    if not records:
        return qf, [], f"questions source is empty: {qf}"
    return qf, records, None


def _check_golden_set(questions_root: str, key: str, refuse: Callable[[str], None], out_dir: str) -> None:
    """Preflight the golden set under a questions root, and the set cached in ``out_dir`` against it; each
    problem is an input refusal."""
    from dokimi.orchestrator.pipeline import load_questions_payload

    root = Path(questions_root)
    golden = root / f"{key.lower()}_golden.json"
    why = unlistable(root)  # before Python 3.14, is_file() under a root that cannot be listed raises PermissionError (#2020)
    if why or not root.is_dir():
        return refuse(f"--questions-root: {root} {why}" if why else f"questions root not found: {root}")
    if not golden.is_file():
        refuse(f"questions root has no golden set: {golden}")
        return
    try:
        golden_questions = load_questions_payload(golden)
        print(f"  golden questions: {golden} ({len(golden_questions)} items)")
        if not golden_questions:
            refuse(f"golden set is empty: {golden}")
            return
        bad = next((i for i, q in enumerate(cast(List[Any], golden_questions)) if not isinstance(q, dict)), None)
        if bad is not None:
            refuse(f"golden set item {bad} is not a dict: {golden}")
            return
    except Exception as exc:  # noqa: BLE001 - any load failure refuses the run, with its message
        refuse(f"golden set invalid: {golden} ({exc})")
        return
    from dokimi.commands.pipeline_run import check_cached_set

    check_cached_set(out_dir, key, golden, golden_questions, refuse)


def _refuse_unusable_paths(plan: dict, refuse: Callable[[str], None]) -> bool:
    """Refuse an output dir that cannot be made and written, before anything makes a directory; True when it is, or
    when the questions root is not a directory or holds no golden set (_check_golden_set names that refusal). The probe
    makes nothing that stays (#1309: an existing directory passes mkdir, so a file made in it shows it takes files)."""
    from dokimi.commands._output import probe_output_dir

    refused = False
    try:
        probe_output_dir(plan["output_dir"])
    except OSError as exc:
        refuse(f"output dir not writable: {plan['output_dir']} ({exc})")
        refused = True
    root = None if plan["questions_from"] else plan["questions_root"]  # --questions-from takes precedence
    if root:
        golden = Path(root) / f"{plan['target'].lower()}_golden.json"
        refused = refused or unlistable(root) is not None or not (Path(root).is_dir() and golden.is_file())  # _check_golden_set names it
    return refused


def _check_doc_source(plan: dict, entry: Any, refuse: Callable[[str], None], errors: list[str],
                      warnings: list[str]) -> None:
    """The doc source must build. A --doc-source value the factory rejects is a refusal (exit 2);
    a source that cannot be built is a failed check (exit 1)."""
    from dokimi.mcp.factory import create_doc_source_client, require_local_doc_source

    try:  # the factory reads no file; a remote source is not probed
        require_local_doc_source(plan["doc_source"])
    except ValueError as exc:  # InputError: a missing or unreadable local path
        refuse(str(exc))
        return
    try:
        create_doc_source_client(plan["doc_source"])
        if plan["doc_source"] == "context7" and getattr(entry, "context7_id", None):
            print(f"  context7_id: {entry.context7_id}")
        elif plan["doc_source"] == "context7":
            warnings.append("context7 id not pinned; client will resolve by target name")
    except ValueError as exc:
        refuse(f"doc source invalid: {plan['doc_source']} ({exc})")
    except Exception as exc:  # noqa: BLE001 - the source cannot be reached or built: a failed check
        errors.append(f"doc source check failed: {plan['doc_source']} ({exc})")


def cmd_benchmark_preflight(args: argparse.Namespace) -> None:
    """Validate the resolved benchmark plan without running LLM calls."""
    registry = load_registry(args)
    try:
        entry = registry.get(args.library)
    except KeyError as exc:
        raise InputError(str(exc)) from exc

    plan = _resolved_benchmark_plan(entry, args)
    _print_plan(plan)

    # Refusals are missing or invalid inputs and credentials (exit 2, as `benchmark run` refuses
    # them). The other errors are failed checks (exit 1): a CLI provider not installed or signed in.
    refusals: list[str] = []
    notes: list[str] = []
    errors, warnings = _provider_checks(_credential_providers(args), notes, refusals)
    _print_notes(notes)

    def refuse(message: str) -> None:
        refusals.append(message)
        errors.append(message)

    # A path that is refused is known before the doc source is built, which makes its cache directory (docs/quickstart.md, "Exit codes").
    if not _refuse_unusable_paths(plan, refuse):
        _check_doc_source(plan, entry, refuse, errors, warnings)

    if plan["questions_from"]:
        qf, questions, problem = _check_questions_from(plan["questions_from"], entry.key)
        if problem:
            refuse(problem)
        else:
            print(f"  questions: {qf} ({len(questions)} items)")

    # Check golden set only if no external questions source (--questions-from takes precedence)
    if plan["questions_root"] and not plan["questions_from"]:
        _check_golden_set(plan["questions_root"], entry.key, refuse, plan["output_dir"])

    same = _warn_judge_independence(
        answer_provider=args.provider,
        answer_model=args.model,
        judge_provider=args.judge_provider,
        judge_model=args.judge_model,
        context=f"preflight:{entry.key}",
    )
    if same:
        warnings.append("judge and answer model are identical")

    if warnings:
        print("Warnings:")
        for item in warnings:
            print(f"  ⚠ {item}")
    if errors:
        print("Errors:", file=sys.stderr)
        for item in errors:
            print(f"  ✗ {item}", file=sys.stderr)
        # A missing credential or input is a usage refusal (2), even with a failed check beside it;
        # a failed check alone is a failed gate (1).
        sys.exit(EXIT_USAGE if refusals else EXIT_FAILURE)
    print("✅ Preflight OK")


def _library_kwargs(args: argparse.Namespace, registry) -> dict:
    """The `_run_single_library` arguments every pipeline run of `benchmark run` and `batch` shares."""
    return dict(
        model=args.model,
        provider=args.provider,
        judge_model=args.judge_model,
        judge_provider=getattr(args, "judge_provider", DEFAULT_JUDGE_PROVIDER),
        doc_source_override=getattr(args, "doc_source", None),
        max_tokens_per_question=getattr(args, "max_tokens", DEFAULT_MAX_TOKENS_PER_QUESTION),
        concurrency=getattr(args, "concurrency", DEFAULT_CONCURRENCY),
        questions_root=getattr(args, "questions_root", None),
        judge_temperature=getattr(args, "judge_temperature", None),
        judge_placeholder=getattr(args, "judge_placeholder", False),
        registry=registry,
    )


@contextlib.contextmanager
def _benchmark_run(args: argparse.Namespace, targets: list, reps: int = 1) -> Iterator:
    """The run directory of a `benchmark run` or `batch`, its plan written, and its cells (docs/run-directories.md)."""
    from dokimi.commands.pipeline_run import PipelineRun, plan
    from dokimi.runs.rundir import open_run
    from dokimi.runs.scan import runs_root

    with open_run(runs_root().path, name=getattr(args, "run_name", None)) as run:
        print(f"Run directory: {run.path}")
        model = f"{args.provider}/{args.model}"  # as the judge: one model on two providers is two cells
        run.write_plan(plan(targets, model=model, judge=f"{args.judge_provider}/{args.judge_model}", reps=reps))
        yield PipelineRun(run, model=model)


def _target(entry, args: argparse.Namespace, out_dir, questions_from=None, questions_file=None):
    """The target of ``entry``, whose first pass writes to ``out_dir``: its suite is the file that pass answers."""
    from dokimi.commands.pipeline_run import Target, cached_set, golden_set

    if questions_from is None and (found := cached_set(out_dir, entry.key, getattr(args, "force_regen", False))
                                   or golden_set(getattr(args, "questions_root", None), entry.key)):
        questions_from, questions_file = str(found), found
    source = _resolved_benchmark_plan(entry, args)["doc_source"]
    return Target(entry.key, source, questions_from, questions_file, _registry_library(entry, source))


def _registry_library(entry, source: str) -> str | None:
    """The registry's ``context7_id`` where the resolver retrieves with it (mcp/factory.py): ``context7``, or an
    ``mcp:`` source without its own ``;id=``. Other sources read their own path or URL."""
    if not isinstance(source, str) or source != "context7" and not source.startswith("mcp:"):
        return None
    own_id = any(k.strip() == "id" and v.strip() for k, _, v in (o.partition("=") for o in source.split(";")[1:]))
    return None if own_id else getattr(entry, "context7_id", None)


def _source_problems(targets: list) -> dict[str, InputError]:
    """Each target's missing ``local:``/``okf:`` doc source (#1477), by key, checked before the run directory opens:
    a source that names it would exist by the time the pipeline checks. So is a blank one (``doc_sources: [null]``
    in the registry, which takes the list as given)."""
    from dokimi.mcp.factory import require_local_doc_source

    problems = {}
    for target in targets:
        try:
            if not isinstance(target.doc_source, str) or not target.doc_source.strip():
                raise InputError(f"library {target.key!r} has a blank doc source: give one in the registry's "
                                 "doc_sources or with --doc-source")
            require_local_doc_source(target.doc_source)
        except InputError as exc:
            problems[target.key] = exc
    return problems


def _refuse_sources_in_the_run(targets: list, problems: dict[str, InputError], name: str | None) -> None:
    """A batch's missing source at or in its run directory refuses the batch, as `run` does: opening the run would
    make it exist, and the next run would read the run's files as its docs."""
    from dokimi.commands.pipeline_run import source_in_the_run

    for target in targets:
        if target.key in problems and source_in_the_run(target.doc_source, name):
            raise problems[target.key]


def cmd_benchmark_run(args: argparse.Namespace) -> None:
    """Run full evaluation pipeline for a single registered library, in a run directory."""
    from dokimi.commands.pipeline_run import refuse_out_dir_in_a_run

    _refuse_judge_sampling(args)
    registry = load_registry(args)
    try:
        entry = registry.get(args.library)
    except KeyError as exc:
        raise InputError(str(exc)) from exc

    output_dir = args.output_dir or f"results/{entry.key}{DEFAULT_RESULTS_SUFFIX}"
    n_runs = getattr(args, "multi_run", 1)
    questions_from = getattr(args, "questions_from", None)

    questions_file = None
    if questions_from:
        questions_file, _, problem = _check_questions_from(questions_from, entry.key)
        if problem:
            raise InputError(f"{problem}")

    _refuse_missing_credentials(args)
    # with --reps the passes write <out>_run<i>; <out> itself is refused alike, as with one pass
    for where in [output_dir, *(f"{output_dir}_run{i}" for i in range(1, n_runs + 1) if n_runs > 1)]:
        refuse_out_dir_in_a_run(where, getattr(args, "run_name", None))

    target = _target(entry, args, output_dir if n_runs == 1 else f"{output_dir}_run1", questions_from, questions_file)
    for refused in _source_problems([target]).values():
        raise refused
    with _benchmark_run(args, [target], reps=n_runs) as cells:
        if n_runs == 1:
            cell = cells.new_cell()
            with cells.measure(cell, entry.key):
                _run_single_library(entry, output_dir=output_dir, force_regen=getattr(args, "force_regen", False),
                                    questions_from=questions_from, cell=cell, **_library_kwargs(args, registry))
        else:
            _run_reps(entry, args, registry, cells, output_dir, n_runs)

    print(f"\n✅ Done: {entry.name}")


def _run_reps(entry, args: argparse.Namespace, registry, cells, output_dir: str, n_runs: int) -> None:
    """`benchmark run --reps N`: N passes, each in ``<out>_run<i>`` and in ``rep<i>/`` of the run directory."""
    import statistics as _stats

    questions_from = getattr(args, "questions_from", None)
    print(f"\n🔁 Multi-run mode: {n_runs} evaluation passes")
    run_averages = []
    first_run_dir = f"{output_dir}_run1"
    for i in range(1, n_runs + 1):
        run_dir = f"{output_dir}_run{i}"
        qfrom = questions_from if questions_from else (first_run_dir if i > 1 else None)
        print(f"\n  ── Run {i}/{n_runs} → {run_dir}")
        cell = cells.new_cell(f"rep{i}")
        with cells.measure(cell, entry.key, i):
            r = _run_single_library(entry, output_dir=run_dir, force_regen=(getattr(args, "force_regen", False) and i == 1),
                                    questions_from=qfrom, cell=cell, **_library_kwargs(args, registry))
        try:
            eval_summary = r["result"]["steps"]["evaluation"]["summary"]
            run_averages.append(eval_summary["with_avg"])
        except (KeyError, TypeError):
            pass
    if run_averages:
        std = _stats.stdev(run_averages) if len(run_averages) > 1 else 0.0
        mean = _stats.mean(run_averages)
        print(f"\n📊 Multi-run summary ({n_runs} runs): context-arm avg {mean:.1f} ± {std:.2f}")
        if std > 5.0:
            print("   ⚠️  High variance — scores are unstable (std > 5)")


def cmd_benchmark_batch(args: argparse.Namespace) -> None:
    """Run evaluation pipeline for multiple registered libraries, in one run directory."""
    from dokimi.commands.pipeline_run import refuse_out_dir_in_a_run, refuse_shared_cell_dirs

    _refuse_judge_sampling(args)
    registry = load_registry(args)

    if args.all_libraries or not args.libraries:
        entries = registry.list()
    else:
        keys = [k.strip() for k in args.libraries.split(",") if k.strip()]
        found: dict[str, Any] = {}
        for k in keys:
            try:
                entry = registry.get(k)
            except KeyError as exc:
                print(f"Warning: {exc}", file=sys.stderr)
                continue
            # a library named twice (in any case: the registry's lookup ignores it) runs once: a plan's
            # cell ids are unique (docs/run-directories.md)
            found.setdefault(entry.key, entry)
        entries = list(found.values())

    if not entries:
        raise InputError("No libraries to run.")
    refuse_shared_cell_dirs([entry.key for entry in entries])

    _refuse_missing_credentials(args)
    for entry in entries:
        refuse_out_dir_in_a_run(Path(args.output_dir) / f"{entry.key}{DEFAULT_RESULTS_SUFFIX}",
                                getattr(args, "run_name", None))

    print(f"Batch run: {len(entries)} libraries → {args.output_dir}")
    targets = [_target(entry, args, Path(args.output_dir) / f"{entry.key}{DEFAULT_RESULTS_SUFFIX}")
               for entry in entries]
    problems = _source_problems(targets)
    _refuse_sources_in_the_run(targets, problems, getattr(args, "run_name", None))
    with _benchmark_run(args, targets) as cells:
        results, failed = _run_entries(entries, args, registry, cells, problems)

        # Summary
        print(f"\n{'─'*50}")
        print(f"Batch complete: {len(results)} succeeded, {len(failed)} failed")
        for r in results:
            print(f"  ✅ {r['name']}")
        for f in failed:
            print(f"  ❌ {f['name']}: {f['error']}")

        if failed:  # the run ends incomplete by its cells: the failed ones are infra_error
            sys.exit(EXIT_FAILURE)


def _run_entries(entries: list, args: argparse.Namespace, registry, cells,
                 problems: dict[str, InputError] | None = None) -> tuple[list, list]:
    """Each library in ``<key>/`` of the run directory; a failed one is recorded and the batch goes on,
    unless --fail-fast. A library in ``problems`` (:func:`_source_problems`) fails with its error, unrun.
    Returns the results and the failures."""
    results = []
    failed = []
    for entry in entries:
        output_dir = str(Path(args.output_dir) / f"{entry.key}{DEFAULT_RESULTS_SUFFIX}")
        cell = cells.new_cell(entry.key)
        try:
            with cells.measure(cell, entry.key):
                if (problem := (problems or {}).get(entry.key)) is not None:
                    raise problem
                r = _run_single_library(entry, output_dir=output_dir, force_regen=getattr(args, "force_regen", False),
                                        cell=cell, **_library_kwargs(args, registry))
            results.append(r)
        except Exception as exc:  # noqa: BLE001 - one failed library is recorded; --fail-fast stops
            msg = f"FAILED: {entry.key} — {exc}"
            print(f"\n❌ {msg}", file=sys.stderr)
            failed.append({"library": entry.key, "name": entry.name, "status": "failed", "error": str(exc)})
            if args.fail_fast:
                print("Stopping (--fail-fast).", file=sys.stderr)
                break
    return results, failed


_FORCE_REGEN_HELP = ("Do not reuse the personas and questions cached in the output directory: "
                     "discover and generate them again, or re-read the golden set under "
                     "--questions-root. A run with a golden set or --questions-from discovers "
                     "no personas")


def register(sub, positive_int) -> None:
    """Add the `benchmark` subcommand group."""
    benchmark_p = sub.add_parser("benchmark", help="Run context benchmark for one or more registered targets")
    benchmark_sub = benchmark_p.add_subparsers(dest="benchmark_cmd", required=True)

    # benchmark run — single library from registry
    bench_run_p = benchmark_sub.add_parser("run", help="Run full benchmark for a registered target")
    bench_run_p.add_argument("--library", "--target", required=True, dest="library", help="Target key from registry (e.g., onetbb). --library kept as compatibility alias")
    bench_run_p.add_argument("--doc-source", default=None, dest="doc_source",
                             help="Override doc/context source (default: first in registry entry)")
    cli_flags.add(bench_run_p, "output", "--out-dir", default=None, dest="output_dir",
                  help="Output directory (default: results/{target}_final)")
    cli_flags.add(bench_run_p, "run_name", "--name", default=None, dest="run_name", metavar="NAME",
                  help="Name the run directory <runs root>/NAME instead of the run id (docs/run-directories.md)")
    add_model_flag(bench_run_p, "--model", dest="model", provider_dest="provider", providers=CALLER_CHOICES,
                   default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
                   help="Model under test (MODEL or PROVIDER/MODEL)")
    add_model_flag(bench_run_p, "--judge", dest="judge_model", provider_dest="judge_provider",
                   providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER,
                   default_provider=DEFAULT_JUDGE_PROVIDER, named_dest="judge_provider_named",
                   help=JUDGE_MODEL_HELP)
    bench_run_p.add_argument("--judge-temperature", type=float, default=None, dest="judge_temperature",
                             help="Judge sampling temperature, recorded as judge_temperature in the eval output (default: provider default)")
    bench_run_p.add_argument("--judge-placeholder", action="store_true", dest="judge_placeholder",
                             help="No effect, warned: a question with no document found is answered with the "
                                  "plain prompt and judged (eval score keeps the flag for older answers files)")
    bench_run_p.add_argument("--registry", default=None, help="Path to custom products.yaml")
    cli_flags.add(bench_run_p, "tokens", "--retrieval-tokens", metavar="N", type=positive_int,
                  default=DEFAULT_MAX_TOKENS_PER_QUESTION, dest="max_tokens",
                  help="Max tokens to retrieve per question from doc source (default: 4000)")
    bench_run_p.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY, dest="concurrency",
                             help="Parallel API calls for answering and judging (default: 5)")
    cli_flags.add(bench_run_p, "force", "--force", action="store_true", dest="force_regen",
                  help=_FORCE_REGEN_HELP)
    bench_run_p.add_argument("--questions-from", default=None, dest="questions_from",
                             help="Reuse questions from another run's output directory or JSON file. "
                                  "Skips question generation entirely — essential for fair multi-model "
                                  "comparisons (all models evaluated on the same question set). "
                                  "Example: --questions-from results/onedal_gpt51")
    bench_run_p.add_argument("--questions-root", default=None, dest="questions_root",
                             help="Directory where the golden question set "
                                  "<target>_golden.json is looked up, for example a "
                                  "checkout of the evaluation-content repository: "
                                  "--questions-root /path/to/content-repo/questions. "
                                  "Without it the run has no golden question set.")
    cli_flags.add(bench_run_p, "reps", "--reps", type=positive_int, default=1, dest="multi_run",
                  metavar="N",
                  help="Run answer generation + evaluation N times (default: 1). "
                       "N>=3 enables variance check in the trust gate. "
                       "Results are averaged; variance is measured for stability.")
    bench_run_p.set_defaults(func=cmd_benchmark_run)

    # benchmark preflight — validate plan, no LLM calls
    bench_pre_p = benchmark_sub.add_parser("preflight", help="Validate resolved benchmark plan without running LLM calls")
    bench_pre_p.add_argument("--library", "--target", required=True, dest="library", help="Target key from registry (e.g., onetbb)")
    bench_pre_p.add_argument("--doc-source", default=None, dest="doc_source", help="Override doc/context source")
    cli_flags.add(bench_pre_p, "output", "--out-dir", default=None, dest="output_dir", help="Output directory (default: results/{target}_final)")
    add_model_flag(bench_pre_p, "--model", dest="model", provider_dest="provider", providers=CALLER_CHOICES,
                   default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
                   help="Model under test (MODEL or PROVIDER/MODEL)")
    add_model_flag(bench_pre_p, "--judge", dest="judge_model", provider_dest="judge_provider",
                   providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER,
                   default_provider=DEFAULT_JUDGE_PROVIDER, named_dest="judge_provider_named",
                   help=JUDGE_MODEL_HELP)
    # Preflight makes no LLM call, but it plans the run that `benchmark run` makes, so it refuses the judge that run refuses.
    bench_pre_p.set_defaults(judge=True)
    bench_pre_p.add_argument("--registry", default=None, help="Path to custom products.yaml")
    cli_flags.add(bench_pre_p, "tokens", "--retrieval-tokens", metavar="N", type=positive_int,
                  default=DEFAULT_MAX_TOKENS_PER_QUESTION, dest="max_tokens",
                  help="Tokens of docs retrieved per question, as the planned run would use")
    bench_pre_p.add_argument("--concurrency", type=positive_int, default=DEFAULT_CONCURRENCY, dest="concurrency",
                             help="Concurrency the planned run would use (no call is made)")
    bench_pre_p.add_argument("--questions-from", default=None, dest="questions_from", help="Question-set source for fair comparison")
    bench_pre_p.add_argument("--questions-root", default=None, dest="questions_root",
                             help="Directory where <target>_golden.json is looked up "
                                  "(e.g. /path/to/content-repo/questions)")
    bench_pre_p.set_defaults(func=cmd_benchmark_preflight)

    # benchmark batch — multiple libraries
    bench_batch_p = benchmark_sub.add_parser("batch", help="Run pipeline for multiple libraries")
    bench_batch_p.add_argument("--libraries", default=None,
                               help="Comma-separated library keys (e.g., onetbb,onemkl). "
                                    "Omit or use --all for all registered libraries.")
    bench_batch_p.add_argument("--all", action="store_true", dest="all_libraries",
                               help="Run for all libraries in registry")
    cli_flags.add(bench_batch_p, "output", "--out-dir", default="results", dest="output_dir",
                  help="Parent directory for each library's results (default: results)")
    cli_flags.add(bench_batch_p, "run_name", "--name", default=None, dest="run_name", metavar="NAME",
                  help="Name the run directory <runs root>/NAME instead of the run id (docs/run-directories.md)")
    add_model_flag(bench_batch_p, "--model", dest="model", provider_dest="provider", providers=CALLER_CHOICES,
                   default_model=DEFAULT_ANSWER_MODEL, default_provider=DEFAULT_ANSWER_PROVIDER,
                   help="Model under test (MODEL or PROVIDER/MODEL)")
    add_model_flag(bench_batch_p, "--judge", dest="judge_model", provider_dest="judge_provider",
                   providers=JUDGE_PROVIDERS, default_model=JUDGE_MODEL_FOR_PROVIDER,
                   default_provider=DEFAULT_JUDGE_PROVIDER, named_dest="judge_provider_named",
                   help=JUDGE_MODEL_HELP)
    cli_flags.add(bench_batch_p, "tokens", "--retrieval-tokens", metavar="N", type=positive_int,
                  default=DEFAULT_MAX_TOKENS_PER_QUESTION, dest="max_tokens",
                  help="Max tokens to retrieve per question from doc source (default: 4000)")
    cli_flags.add(bench_batch_p, "force", "--force", action="store_true", dest="force_regen",
                  help=_FORCE_REGEN_HELP)
    bench_batch_p.add_argument("--registry", default=None, help="Path to custom products.yaml")
    bench_batch_p.add_argument("--questions-root", default=None, dest="questions_root",
                               help="Directory where each <target>_golden.json is looked "
                                    "up (e.g. /path/to/content-repo/questions)")
    bench_batch_p.add_argument("--fail-fast", action="store_true", dest="fail_fast",
                               help="Stop on first failure (default: continue all)")
    bench_batch_p.set_defaults(func=cmd_benchmark_batch)
