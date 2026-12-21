# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Arms runs, one or a matrix of them, from a typed run configuration.

``arms run``, ``arms matrix-run`` and ``subjects run`` each build an :class:`ArmsRunConfig`
once from their parsed flags; a matrix cell is that config with the cell's model, provider,
harness and plugins put in (:func:`cell_config`). :func:`run_arms` checks the config, builds
the arms, the judge and the :class:`~dokimi.eval.arm_runner.ArmRunner`, and returns the
``arms.v1`` output; :func:`run_matrix` does that for every cell, after checking them all.
Paths, saving, the rollup and exit codes stay with the commands.
"""

from __future__ import annotations

import copy
import functools
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from dokimi.defaults import (
    DEFAULT_ANSWER_MODEL,
    DEFAULT_ANSWER_PROVIDER,
    DEFAULT_JUDGE_PROVIDER,
    DEFAULT_RETRIEVAL_TOP_K,
    JUDGE_MODEL_FOR_PROVIDER,
)
from dokimi.eval.arms_refusals import refuse_cli_arms, refuse_cli_cell, refuse_cli_cell_model, refuse_task_harness
from dokimi.eval.cells import HARNESS_ARMS_RUNNER, MatrixCellDescriptor
from dokimi.eval.judge_context import JUDGE_CONTEXT_ARM
from dokimi.eval.question_text import EmptyQuestionError
from dokimi.judge_rule import JudgeIsAnswerer, answerers_family, default_judge, default_judge_conflict
from dokimi.llm_cli import backend as cli_backend, check_signed_in as check_clis_signed_in
from dokimi.files import InputError
from dokimi.model_names import check_bedrock_model, direct_model_provider, warn_judge_independence
from dokimi.records import question_id

if TYPE_CHECKING:
    from dokimi.eval import Judge, JudgePanel
    from dokimi.eval.arm_runner import ArmRunner

logger = logging.getLogger(__name__)


class _DefaultJudgeProvider(str):
    """The judge provider left out: equal to the default name, told apart from a named one by identity."""


JUDGE_PROVIDER_DEFAULT = _DefaultJudgeProvider(DEFAULT_JUDGE_PROVIDER)


class _FollowedJudgeProvider(str):
    """The CLI answerer's provider copied into the judge: a matrix cell reverts it."""


class _FollowedDefaultJudge(str):
    """The left-out judge picked on the CLI answerer's CLI: a matrix cell takes the matrix default judge instead."""


class DeferredJudge(str):
    """The provider's default judge, left out, where it is the answerer: refused at run start, not at construction.

    A str, so a :func:`dataclasses.replace` copy (a matrix cell) keeps the marker.
    """


@dataclass(frozen=True)
class ArmsRunConfig:
    """Everything an arms run reads besides its arm specs and its questions.

    The field names are the ``dest`` names of the ``arms run`` flags, and a value is in the
    flag's form (``plugins`` and ``judge_panel`` stay comma-separated). A default is what
    ``arms run`` runs with when the flag is left out, so a command without the flag
    (``subjects run`` has no ``--temperature``) runs with it too.
    """

    product: str
    model: str = DEFAULT_ANSWER_MODEL
    provider: str = DEFAULT_ANSWER_PROVIDER
    harness: str = HARNESS_ARMS_RUNNER
    plugins: str = ""
    #: The matrix cell this run is, stamped into the output; ``None`` outside a matrix.
    matrix_cell: str | None = None
    context7_id: str | None = None
    baseline_arm: str = "baseline"
    stats_correction: str = "holm"
    judge: bool = False
    #: Left out, the default judge on ``judge_provider`` that is not the answerer's family (``model``), as for ``--judge-model``.
    judge_model: str = JUDGE_MODEL_FOR_PROVIDER
    judge_provider: str = JUDGE_PROVIDER_DEFAULT
    judge_temperature: float | None = None
    judge_panel: str = ""
    top_k: int = DEFAULT_RETRIEVAL_TOP_K
    rerank_threshold: float = 0.3
    max_iterations: int = 6
    max_tokens: int | None = None
    grounded_from_topics: bool = False
    temperature: float | None = None
    seed: int | None = None
    # A seed the answer route does not take: ``seed`` is then None and the run records it as unsupported.
    unsupported_seed: int | None = None
    session_turns: int | None = None
    turn_reminder: str | None = None
    concurrency: int = 5
    #: What the judge is shown about the treatment material: ``arm`` (each arm's own material, the default)
    #: or ``baseline`` (no material on any arm, as a baseline arm's judge sees it).
    judge_context: str = JUDGE_CONTEXT_ARM

    def __post_init__(self) -> None:
        if self.judge_context != JUDGE_CONTEXT_ARM and not self.judge:
            raise ValueError(f"--judge-context {self.judge_context} needs --judge: with no judge there is "
                             "nothing to withhold, and the answers artifact would keep the withheld text")
        if self.judge_model is JUDGE_MODEL_FOR_PROVIDER:
            # The shared rule (judge_rule.default_judge): not the answerer's family, on the judge's provider.
            # A CLI answerer with the provider left out judges on its CLI, as ``arms run --provider claude-cli`` does.
            left_out = self.judge_provider is JUDGE_PROVIDER_DEFAULT
            provider = None if (left_out and cli_backend(self.provider)) else self.judge_provider
            try:
                model, picked = default_judge(self.model, provider, self.provider)
            except JudgeIsAnswerer:
                # Construction does not refuse. The provider's default judge stays, and run start refuses it when it is
                # still the answerer (refuse_deferred_self_judge). A run that does not judge keeps it, as before.
                model, picked = DeferredJudge(default_judge(None, self.judge_provider)[0]), self.judge_provider
            if provider is None:
                if not isinstance(model, DeferredJudge):
                    model = _FollowedDefaultJudge(model)
                object.__setattr__(self, "judge_provider", picked)
            object.__setattr__(self, "judge_model", model)
        elif (self.judge and self.matrix_cell is None and self.judge_provider is JUDGE_PROVIDER_DEFAULT
              and cli_backend(self.provider)):
            # An explicit judge model with the provider left out judges on a CLI answerer's CLI, as the left-out one does.
            # Not for a matrix cell: its replace() would follow the cell's CLI, not the matrix's.
            object.__setattr__(self, "judge_provider", _FollowedJudgeProvider(self.provider))
        elif self.judge_provider is JUDGE_PROVIDER_DEFAULT:
            provider = direct_model_provider(self.judge_model, self.judge_provider, claude_alias=True)
            object.__setattr__(self, "judge_provider", provider)


def refuse_deferred_self_judge(config: ArmsRunConfig) -> None:
    """Refuse a judged run whose deferred default judge is the answerer (the one run-start check of the default rule).

    An explicit judge model is never refused here: that is warn-only, as ``warn_self_judging`` says.
    """
    # A matrix cell is warned, not refused: one judge serves every cell, as on the CLI (the changelog says so).
    if (config.judge and config.matrix_cell is None and isinstance(config.judge_model, DeferredJudge)
            and answerers_family(config.model, config.judge_model)):
        conflict = default_judge_conflict(config.model, config.judge_model)
        raise JudgeIsAnswerer(f"--judge-provider {config.judge_provider}: {conflict}; pass --judge-model as well")


class LibraryIdError(ValueError):
    """No library id can be named for a doc arm, so the run stops before any answer."""


class ProbeError(ValueError):
    """A sampling probe, a real call before the run, failed: a run failure (exit 1), not a refused input."""


class MatrixCellError(ValueError):
    """A matrix cell refused or failed its run: the reason's message, the cell's name, and whether
    the cell was refused in setup (``usage``, exit 2) or failed while it ran (exit 1)."""

    def __init__(self, cell: str, reason: Exception, *, usage: bool) -> None:
        super().__init__(str(reason))
        self.cell = cell
        self.usage = usage


def cell_config(config: ArmsRunConfig, cell: MatrixCellDescriptor) -> ArmsRunConfig:
    """*config* as matrix cell *cell* runs it: the cell's name, model, provider, harness, plugins."""
    judge_model, judge_provider = config.judge_model, config.judge_provider
    # The matrix judge follows no cell's CLI, so the base config's CLI follow reverts to the default.
    if isinstance(judge_provider, _FollowedJudgeProvider):
        judge_provider = JUDGE_PROVIDER_DEFAULT
    if isinstance(judge_model, _FollowedDefaultJudge):  # left out: the default with no answerer, as the CLI matrix
        judge_model, judge_provider = default_judge(None, JUDGE_PROVIDER_DEFAULT)[0], JUDGE_PROVIDER_DEFAULT
    return replace(config, matrix_cell=cell.name, model=cell.model, provider=cell.provider,
                   harness=cell.harness, plugins=",".join(cell.plugin_specs),
                   judge_model=judge_model, judge_provider=judge_provider)


def validate_supported_matrix_harnesses(cells) -> None:
    """Reject matrix harness labels that the in-process runner cannot execute."""
    unsupported = [
        cell.harness
        for cell in cells
        if cell.harness != HARNESS_ARMS_RUNNER
    ]
    if unsupported:
        raise ValueError(
            "matrix cells only support harness='arms-runner' until other runners are wired; "
            "unsupported harnesses: "
            + ", ".join(sorted(set(unsupported)))
        )


def _doc_arms(treatments):
    """Yield ``(arm, top_level)`` for each doc arm, past plugins and ``+`` stacks."""
    from dokimi.treatments.arms import DocTreatment, MCPAgentTreatment

    doc_arm_types = (DocTreatment, MCPAgentTreatment)
    for treatment in treatments:
        unwrapped = getattr(treatment, "inner", treatment)
        if isinstance(unwrapped, doc_arm_types):
            yield unwrapped, True
        for sub in getattr(unwrapped, "treatments", None) or []:
            sub = getattr(sub, "inner", sub)
            if isinstance(sub, doc_arm_types):
                yield sub, False


def resolve_doc_library_id(treatments, product: str, explicit_id=None, registry=None):
    """Resolve the library id of every doc arm, before plugin wrapping.

    Each ``DocTreatment`` or ``MCPAgentTreatment``, top-level or inside a ``+``
    stack, keeps its own id in ``library_id``, so an ``mcp:`` source's ``;id=``
    applies to its own arm whatever the arm order. The return value is the first
    top-level doc arm's id (the run-wide id the records carry), or ``None``
    without one.

    Same order as the ``answers``/``questions`` commands: explicit flag (an
    empty one counts as unset), then the ``;id=`` of an ``mcp:`` source, then
    the product's ``context7_id`` in ``products.yaml``, then the client's own
    resolution. When no id can be named the ``ValueError`` is raised to the
    caller, which stops the run: substituting the product name would query an
    id that does not exist and record an empty-retrieval doc arm as a
    measurement. Other failures (an unreachable MCP server, say) still fall
    back to the product name for that arm, which the arm reports.
    """
    from dokimi.mcp.factory import resolve_library_id_for_product

    def resolve(arm):
        if explicit_id:
            arm.library_id = explicit_id
            return explicit_id
        try:
            arm.library_id = resolve_library_id_for_product(
                product, arm.mcp_client, registry=registry
            )
        except ValueError:
            raise
        except Exception:
            logger.warning("library id for %r not resolved; using the product name", product,
                           exc_info=True)
            arm.library_id = product
        return arm.library_id

    first = None
    for arm, top_level in _doc_arms(treatments):
        lib_id = resolve(arm)
        if top_level and first is None:
            first = lib_id
    if first is None and explicit_id:
        return explicit_id
    return first


def _offered_skill_names(treatments) -> set:
    """The names of the skills any arm in *treatments* offers, past plugins and stacks."""
    from dokimi.treatments import SkillAgentTreatment, SkillCatalogTreatment

    def leaves(t):
        t = getattr(t, "inner", t)
        for sub in getattr(t, "treatments", None) or [t]:
            yield sub

    known: set = set()
    for t in treatments:
        for sub in leaves(t):
            if isinstance(sub, SkillCatalogTreatment):
                known.update(s.name for s in sub.skills)
            elif isinstance(sub, SkillAgentTreatment):
                known.add(sub.skill.name)
    return known


def validate_expected_skills(questions: list[dict], treatments) -> None:
    """Refuse ``expected_skill`` labels the selection summary cannot score.

    Checked before any call is spent: a label of the wrong type crashes the
    summary after the run, and a name no skill arm offers silently scores as a
    miss. Names are checked only when some arm offers skills.
    """
    known = _offered_skill_names(treatments)
    for i, q in enumerate(questions):
        if "expected_skill" not in q:
            continue
        label = q["expected_skill"]
        qid = question_id(q)
        qid = f"#{i}" if qid is None else qid
        names = label if isinstance(label, list) else [label] if label is not None else []
        if not all(isinstance(n, str) and n for n in names):
            raise ValueError(f"question {qid}: expected_skill must be a skill name, a list of "
                             f"names, or null; got {label!r}")
        unknown = [n for n in names if known and n not in known]
        if unknown:
            raise ValueError(f"question {qid}: expected_skill names no offered skill: "
                             f"{', '.join(unknown)}")


def check_sampling_support(config: ArmsRunConfig) -> ArmsRunConfig:
    """Reject sampling flags the answer provider would refuse on every answer, except a seed
    an API route does not take: that run goes on unseeded, warned once and recorded as
    ``unsupported_seed``. Returns the config to run."""
    from dokimi.llm import sampling_refusals
    from dokimi.llm_sampling import refusal_clause, warn_seed_dropped

    bad = sampling_refusals(
        config.model, config.provider,
        temperature=config.temperature,
        seed=config.seed,
    )
    seed_dropped = "seed" in bad and cli_backend(config.provider) is None
    if seed_dropped:
        del bad["seed"]
    if bad:
        raise ValueError(
            f"Provider '{config.provider}' does not support {refusal_clause(bad)} for "
            f"model '{config.model}'. Drop the flag(s); every answer would "
            "otherwise fail and the report would show null scores."
        )
    if seed_dropped:
        warn_seed_dropped(config.model, config.provider)
        config = replace(config, seed=None, unsupported_seed=config.seed)
    probe_sampling(config.model, config.provider, config.temperature, config.seed)
    return config


SAMPLING_PROBE_PROMPT = "Reply with OK."
SAMPLING_PROBE_REPLY_TOKENS = 16


@functools.lru_cache(maxsize=None)
def probe_sampling(model: str, provider: str, temperature, seed) -> None:
    """One short real call with the requested sampling, so a value the provider
    rejects (gpt-5 accepts only temperature=1) fails before the run, not per answer."""
    if temperature is None and seed is None:
        return
    from dokimi.llm import llm_call_with_usage

    try:
        llm_call_with_usage(SAMPLING_PROBE_PROMPT, model=model, provider=provider,
                            max_tokens=SAMPLING_PROBE_REPLY_TOKENS, temperature=temperature, seed=seed)
    except Exception as exc:
        # litellm's own table refused the value while building the request, so nothing was sent.
        # Matched by class name, as dokimi.llm.is_retryable does.
        if type(exc).__name__ == "UnsupportedParamsError":
            raise ValueError(
                f"Provider '{provider}' refuses temperature={temperature}, seed={seed} for "
                f"model '{model}' before any call: {exc}"
            ) from exc
        raise ProbeError(
            f"Probe call to '{provider}/{model}' with temperature={temperature}, "
            f"seed={seed} failed, so every call in the run would too: {exc}"
        ) from exc


def _refuse_judged_session(config: ArmsRunConfig) -> None:
    """Refused before any answer is paid for: a session is measured, not judged."""
    if config.session_turns is not None and config.judge:
        raise ValueError("--session-turns is measurement-only; drop --judge")


def _treatments(config: ArmsRunConfig, specs: list[str], questions: list[dict]):
    """The arms of *specs*, wrapped in the config's plugins: (treatments, library id, plugin set)."""
    from dokimi.plugins import (
        create_plugins,
        plugin_set_metadata,
        validate_plugins_for_harness,
        wrap_treatments,
    )
    from dokimi.treatments import create_treatments

    treatments = create_treatments(specs, top_k=config.top_k, rerank_threshold=config.rerank_threshold)
    validate_expected_skills(questions, treatments)
    try:
        library_id = resolve_doc_library_id(treatments, config.product, config.context7_id)
    except ValueError as exc:
        raise LibraryIdError(str(exc)) from exc
    plugins = create_plugins([s.strip() for s in config.plugins.split(",") if s.strip()])
    validate_plugins_for_harness(plugins, config.harness)
    treatments = wrap_treatments(treatments, plugins)
    plugin_set = plugin_set_metadata(plugins)
    print(f"Arms: {', '.join(t.name for t in treatments)}")
    if config.matrix_cell:
        print(f"Matrix cell: {config.matrix_cell}")
    print(f"Model: {config.provider}/{config.model}, harness: {config.harness}")
    print(f"Plugins: {plugin_set['plugin_set']} ({plugin_set['plugin_set_id']})")
    return treatments, library_id, plugin_set


def retrieval_stamp(config: ArmsRunConfig, specs: list[str]) -> dict[str, float] | None:
    """The ``retrieval`` object of the run's arms file (#1999): ``top_k`` when an arm asks a doc source for docs,
    and ``rerank_threshold`` when a ``docs`` or ``mcp`` arm reranks them; ``None`` for a run with no such arm."""
    from dokimi.treatments.specs import retrieval_kinds

    kinds = retrieval_kinds(specs)
    stamp: dict[str, float] = {"top_k": config.top_k} if kinds else {}
    if kinds & {"docs", "mcp"}:
        stamp["rerank_threshold"] = config.rerank_threshold
    return stamp or None


def _check_judge(config: ArmsRunConfig, questions: list[dict]) -> None:
    """Refuse what the judge would refuse on every score, before any answer is paid for."""
    from dokimi.eval.question_text import require_question_text
    from dokimi.llm import sampling_refusals
    from dokimi.llm_sampling import refusal_clause

    # The judge refuses a blank question; here, that is before any answer is paid for.
    # Every question is answered and then judged, so every one is checked.
    for i, q in enumerate(questions):
        require_question_text(q, i)
    check_bedrock_model(config.judge_provider, config.judge_model)  # before any answer is paid for
    bad_judge = sampling_refusals(
        config.judge_model, config.judge_provider,
        temperature=config.judge_temperature,
    )
    if bad_judge:
        raise ValueError(
            f"Judge provider '{config.judge_provider}' does not support "
            f"{refusal_clause(bad_judge)} for model '{config.judge_model}'. Drop the "
            "flag; every score would otherwise be null."
        )
    probe_sampling(config.judge_model, config.judge_provider, config.judge_temperature, None)
    warn_self_judging(config)


def warn_self_judging(config: ArmsRunConfig) -> bool:
    """Warn, without refusing, when the judge (or every panel role) is the answer model.

    ``--judge-panel`` runs each role on ``judge_model``, so one check covers both judges.
    """
    return warn_judge_independence(config.provider, config.model,
                                   config.judge_provider, config.judge_model,
                                   context="judged run")


def _build_judge(config: ArmsRunConfig):
    """The single judge or the panel the config names; an unsupported judge provider raises here."""
    from dokimi.eval import Judge, JudgePanel
    from dokimi.eval.panel import JUDGE_ROLES, JudgeConfig

    panel_roles = [r.strip() for r in config.judge_panel.split(",") if r.strip()]
    if not panel_roles:
        return Judge(model=config.judge_model, provider=config.judge_provider,
                     temperature=config.judge_temperature)
    unknown = [r for r in panel_roles if r not in JUDGE_ROLES]
    if unknown:
        raise ValueError(
            f"Unknown --judge-panel role(s): {', '.join(unknown)}. "
            f"Available: {', '.join(JUDGE_ROLES)}"
        )
    # A panel reports grader spread and agreement per answer, which a
    # single judge structurally cannot — judge choice alone moves scores.
    return JudgePanel(
        judges=[
            JudgeConfig(role=r, model=config.judge_model,
                        provider=config.judge_provider,
                        temperature=config.judge_temperature)
            for r in panel_roles
        ],
    )


def _judge_records(runner, judge, config: ArmsRunConfig, records: list[dict]):
    from dokimi.eval import JudgePanel

    if isinstance(judge, JudgePanel):
        roles = [j.role for j in judge.judges]
        print(f"Judging arms with a {len(roles)}-judge panel: {', '.join(roles)}")
    else:
        print("Judging arms...")
    return runner.judge(
        judge, config.product, records,
        baseline_arm=config.baseline_arm, concurrency=config.concurrency,
    )


@dataclass
class PreparedArms:
    """What a run needs, built and checked before any answer is paid for."""

    runner: ArmRunner
    judge: Judge | JudgePanel | None
    library_id: str | None
    checkpoint_fingerprint: str | None = None
    completed: dict[int, dict] | None = None


def prepare_arms(config: ArmsRunConfig, specs: list[str], questions: list[dict], *,
                 checkpoint: bool = False, resume_from: Path | None = None,
                 checkpoint_outputs: tuple[tuple[str, Path], ...] = ()) -> PreparedArms:
    """Setup and every refusal: the config, the arms, the plugins, the sampling, the judge.

    Nothing here answers a question. A refused input raises ``ValueError`` (a usage error, exit 2),
    a doc arm with no library id raises :class:`LibraryIdError`, and a failed sampling probe, a real
    call, raises :class:`ProbeError` (a run failure, exit 1).
    """
    from dokimi.eval.arm_runner import ArmRunner
    from dokimi.eval.arms_checkpoint import checkpoint_setup
    from dokimi.eval.session import check_session_questions

    _refuse_judged_session(config)
    refuse_task_harness(config)
    refuse_deferred_self_judge(config)  # reads only the config: before the probe and the library lookup
    if config.session_turns is not None:
        check_session_questions(questions, config.session_turns)
    treatments, library_id, plugin_set = _treatments(config, specs, questions)
    refuse_cli_arms(config, treatments)
    identity, restored = (
        checkpoint_setup(asdict(config), treatments, questions, resume_from, outputs=checkpoint_outputs)
        if checkpoint or resume_from is not None else (None, None)
    )
    check_clis_signed_in((config.provider, config.judge_provider if config.judge else None))
    config = check_sampling_support(config)
    judge = None
    if config.judge:
        _check_judge(config, questions)
        judge = _build_judge(config)

    runner = ArmRunner(
        treatments,
        model=config.model,
        provider=config.provider,
        max_iterations=config.max_iterations,
        harness=config.harness,
        plugin_set=plugin_set,
        matrix_cell=config.matrix_cell,
        max_tokens=config.max_tokens,
        grounded_from_topics=config.grounded_from_topics,
        stats_correction=config.stats_correction,
        temperature=config.temperature,
        seed=config.seed,
        unsupported_seed=config.unsupported_seed,
        session_turns=config.session_turns,
        turn_reminder=config.turn_reminder,
        judge_context_mode=config.judge_context,
        retrieval=retrieval_stamp(config, specs),
    )
    if restored is not None:
        runner.judge_context = restored.context
        print(f"Restored {len(restored.records)}/{len(questions)} completed questions from {resume_from}")
    return PreparedArms(runner, judge, library_id, identity, None if restored is None else restored.records)


def partial_output(runner: ArmRunner, config: ArmsRunConfig, records: list[dict]) -> dict:
    """The ``arms.v1`` output of a run that is still answering: the questions done so far, unjudged,
    with a ``partial`` block saying how many of the questions asked for they are (#228 step 4)."""
    # A copy: build_output stamps the records, and the run's own records must reach the judge as they are.
    output = runner.build_output(config.product, copy.deepcopy(records), baseline_arm=config.baseline_arm)
    output["partial"] = {"questions_requested": runner.questions_requested, "questions_recorded": len(records)}
    return output


def run_prepared(prepared: PreparedArms, config: ArmsRunConfig, questions: list[dict],
                 on_partial: Callable[[dict], None] | None = None) -> dict:
    """Answer *questions* with a prepared run, judge them when it has a judge, and return the
    ``arms.v1`` output. A failure here is a run failure (exit 1), not a refused input.

    *on_partial* gets the :func:`partial_output` each time a question is answered, so a caller can
    save what is paid for before the run ends; an exception from it stops the run.
    """
    def save_partial(done: list[dict]) -> None:
        assert on_partial is not None
        output = partial_output(prepared.runner, config, done)
        if prepared.checkpoint_fingerprint is not None:
            output["partial"]["resume_fingerprint"] = prepared.checkpoint_fingerprint
        on_partial(output)

    records = prepared.runner.run(
        library_name=config.product,
        questions=questions,
        library_id=prepared.library_id,
        concurrency=config.concurrency,
        on_record=None if on_partial is None else save_partial,
        completed=prepared.completed,
    )
    evaluations = None if prepared.judge is None else _judge_records(prepared.runner, prepared.judge, config, records)
    output = prepared.runner.build_output(
        config.product, records, evaluations=evaluations, baseline_arm=config.baseline_arm,
        judge=prepared.judge,
    )
    if prepared.completed is not None:
        output["resumed_questions"] = len(prepared.completed)
    if prepared.runner.stop_error is not None:  # the artifact says the run stopped, not that it completed
        output["terminated"] = {
            "reason": str(prepared.runner.stop_error),
            "questions_requested": prepared.runner.questions_requested,
            "questions_recorded": len(records),
        }
    return output


def run_arms(config: ArmsRunConfig, specs: list[str], questions: list[dict]) -> dict:
    """Answer *questions* in every arm of *specs*, judge them when ``config.judge``, and
    return the ``arms.v1`` output. Everything that can be refused is refused before the first answer."""
    return run_prepared(prepare_arms(config, specs, questions), config, questions)


def check_matrix(config: ArmsRunConfig, cells: list[MatrixCellDescriptor],
                 specs: list[str] | None = None) -> None:
    """Refuse a matrix with a cell the in-process runner cannot run, or whose provider would
    refuse the sampling on every answer, or (with *specs*) a CLI cell given an agentic arm.
    Raises ``ValueError`` or ``InputError`` naming the first such cell, or :class:`ProbeError`
    when the cell's sampling probe fails."""
    for cell in cells:
        try:
            validate_supported_matrix_harnesses([cell])
        except ValueError as exc:
            raise ValueError(f"matrix cell '{cell.name}': {exc}") from exc
    for cell in cells:
        refuse_cli_cell_model(cell)
        try:
            cell_cfg = cell_config(config, cell)
            check_sampling_support(cell_cfg)
            if specs is not None:
                refuse_cli_cell(cell_cfg, specs)
        except (ValueError, InputError) as exc:  # keep the type: InputError (exit 2), ProbeError (exit 1)
            raise type(exc)(f"matrix cell '{cell.name}': {exc}") from exc


def run_matrix(config: ArmsRunConfig, cells: list[MatrixCellDescriptor], specs: list[str],
               questions: list[dict],
               on_cell: Callable[[MatrixCellDescriptor, dict], None],
               before_run: Callable[[], None] | None = None,
               on_partial: Callable[[MatrixCellDescriptor, dict], None] | None = None) -> None:
    """Run *config* in every cell in turn, handing each cell and its ``arms.v1`` output to
    *on_cell* as soon as the cell finishes, so a later cell's failure keeps the earlier ones.
    *before_run* is called once every cell is set up, before the first answer; *on_partial*
    gets the cell and its partial output as each question is answered (:func:`run_prepared`).

    Every cell is checked (:func:`check_matrix`) before the first one is paid for. A cell
    that fails raises :class:`MatrixCellError` naming it, with ``usage`` set when the cell was
    refused in setup; a bad question record (``EmptyQuestionError``) and :class:`LibraryIdError`
    are not a cell's and pass through.
    """
    check_matrix(config, cells, specs)
    prepared_cells = []
    for cell in cells:  # every cell is set up and probed before the first answer
        cell_cfg = cell_config(config, cell)
        try:
            prepared_cells.append((cell, cell_cfg, prepare_arms(cell_cfg, specs, questions)))
        except (EmptyQuestionError, LibraryIdError):
            raise
        except (ValueError, OSError, RecursionError) as exc:
            raise MatrixCellError(cell.name, exc, usage=not isinstance(exc, ProbeError)) from exc
    if before_run is not None:
        before_run()
    for cell, cell_cfg, prepared in prepared_cells:
        try:
            output = run_prepared(prepared, cell_cfg, questions,
                                  None if on_partial is None else functools.partial(on_partial, cell))
        except (ValueError, OSError, RecursionError) as exc:
            raise MatrixCellError(cell.name, exc, usage=False) from exc
        on_cell(cell, output)
        if "terminated" in output:  # a run-wide failure: the cell is saved, the matrix does not go on
            raise MatrixCellError(cell.name, RuntimeError(output["terminated"]["reason"]), usage=False)
