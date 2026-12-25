# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Wire the novelty stages into one analysis of one artifact against one model.

Stage order is a dependency order, not a preference: the need graph must exist before
value can be judged (relevance comes from outside the artifact), and the paired probes
must exist before categories can use the measured known/new axis instead of asking a
model what it knew.

Every stage is skippable, because cost is real — the measurement is
``atoms × probes × arms × (answer + grade)`` — and a cheap run that says what it skipped
is more useful than an expensive run nobody starts. Each skip appends a warning to the
artifact so a partial run is never quoted as a full sweep.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import atoms as atoms_mod
from . import attribute, bundle as bundle_mod
from . import classify, items as items_mod
from . import measure, needs, probes, provenance, report, retention, shorten, spans
from . import panel as panel_mod
from . import panel_grade
from . import panel_record as panel_record_mod
from .artifact import load_artifact_text  # noqa: F401  (public path: novelty.analyze)
from .analyze_partial import Progress, stopped_record
from .client import LLMClient, SpendCapReached, roll_up_cost, warn_extractor_judge
from .retention import RetentionOracle
from .tiers import DEFAULT_SETTINGS, RunSettings


@dataclass
class AnalyzeConfig:
    """What to run and how much of it."""

    artifact_ref: str
    artifact_kind: str = "skill"
    name: str = ""
    description: str = ""
    frontmatter: str = ""
    max_atoms: int | None = DEFAULT_SETTINGS["max_atoms"]
    paraphrases: int = DEFAULT_SETTINGS["paraphrases"]
    reversals: bool = DEFAULT_SETTINGS["reversals"]
    arms: tuple[str, ...] = (measure.BASELINE_ARM, "full")
    budgets: tuple[float, ...] = (0.75, 0.5)
    concurrency: int = 5
    allow_self_judge: bool = False
    verify_faithfulness: bool = DEFAULT_SETTINGS["verify_faithfulness"]
    classify_content: bool = DEFAULT_SETTINGS["classify_content"]
    shorten_artifact: bool = DEFAULT_SETTINGS["shorten_artifact"]
    # Check each atom against the span the extractor cited for it. Cheap (one cached oracle
    # verdict per cited pair, mostly resolved lexically) and it decides whether the span
    # views may assert a colour: 0.19 of atoms in the study were unrecoverable from their
    # cited file, so a run that skips this must not present attribution as confirmed.
    confirm_carriers: bool = DEFAULT_SETTINGS["confirm_carriers"]
    placebo_text: str | None = None
    context_framing: str = "reference"
    cache_dir: Path | None = None
    seed: int = 0
    # Measured over the study corpus, 0.72 of a skill's words live outside `SKILL.md`, so
    # an entry-point-only run says little about a progressive-disclosure artifact. The
    # flag is recorded in `run_config` because the two modes are not comparable cells.
    include_resources: bool = False
    resource_roles: tuple[str, ...] | None = None
    # The named cost tier these settings came from, and the flags that overrode it
    # (`tiers.resolve_settings` fills both via `RunSettings.config_fields`). Recorded in
    # `run_config.tier`, with the forfeits that follow from the settings above, and in the
    # artifact's warnings, so a cheap run cannot be quoted as a sweep.
    tier: str | None = None
    tier_overrides: dict[str, Any] = field(default_factory=dict)


def _run_config(config: "AnalyzeConfig") -> dict:
    """What decided this cell's numbers beyond the models: two cells compare only if these match."""
    framing = {} if config.context_framing == "reference" else {
        "context_framing": config.context_framing}
    return {
        **framing,
        "seed": config.seed,
        "attribution_scoring": "strict",
        "max_atoms": config.max_atoms,
        "paraphrases": config.paraphrases,
        "reversals": config.reversals,
        "arms": list(config.arms),
        "budgets": list(config.budgets),
        "include_resources": config.include_resources,
        "resource_roles": list(config.resource_roles) if config.resource_roles else None,
        "stages": {
            "verify": config.verify_faithfulness, "classify": config.classify_content,
            "shorten": config.shorten_artifact, "confirm_carriers": config.confirm_carriers,
        },
        "prompts_sha256": provenance.prompts_sha256(),
    }


@dataclass
class AnalyzeResult:
    """Everything one analysis produced, plus the renderable views.

    ``atoms`` are the atoms the run probed (a capped run's sample); ``extracted_atoms`` are every
    extracted atom, the set ``spans`` and ``attributions`` index, so each atom id they cite is there.
    """

    artifact: dict
    attributions: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    atoms: list = field(default_factory=list)
    spans: list = field(default_factory=list)
    measure_result: object | None = None
    extracted_atoms: list = field(default_factory=list)
    #: Set when ``--max-usd`` (or a call with no price) stopped the run: ``artifact`` is then the
    #: partial record (:mod:`.analyze_partial`) and this is its ``partial`` block.
    partial: dict | None = None
    #: What :mod:`.atom_verdicts` writes out; empty on a partial result, and the last three
    #: without classification.
    outcomes: dict = field(default_factory=dict)
    strict_outcomes: dict = field(default_factory=dict)
    verdicts: dict = field(default_factory=dict)
    categories: dict = field(default_factory=dict)
    conflicts: list = field(default_factory=list)
    #: Ids of the atoms the conflict check never compared with anything, and the extraction report.
    unchecked: list = field(default_factory=list)
    extraction: object | None = None
    #: The wordings (:class:`~dokimi.novelty.probes.ProbeSet`), with the calls that failed to make them.
    probe_set: object | None = None
    #: The faithfulness and need-graph calls that raised (``Progress.check_calls``).
    check_calls: list[str] = field(default_factory=list)
    #: The value-judgment and conflict-check calls that raised (``Progress.classify_calls``).
    classify_calls: list[str] = field(default_factory=list)
    #: The retention adjudication calls that raised (``RetentionOracle.failed_calls``).
    retention_calls: list[str] = field(default_factory=list)


def kind_agreement_warnings(rows: dict[str, dict]) -> list[str]:
    """Warn only where the gate would judge: same floor, same minimum atom count."""
    from ..gate.novelty_gate import DEFAULTS

    out: list[str] = []
    for arm, row in sorted(rows.items()):
        if (
            row["agreement"] is not None
            and row["n_atoms_multi_kind"] >= DEFAULTS["min_atoms_for_kind_agreement"]
            and row["agreement"] < DEFAULTS["min_kind_agreement"]
        ):
            reading = (
                "`redundant` in this arm is wording-matched recall rather than prior "
                "knowledge" if arm == measure.BASELINE_ARM
                else "those atoms' outcomes are a property of the phrasing"
            )
            out.append(
                f"in arm `{arm}`, {len(row['disagreeing'])} of {row['n_atoms_multi_kind']} "
                f"atoms asked by more than one probe kind got different verdicts per kind; "
                f"{reading}"
            )
    return out


def _refuse_cut_short(measure_result: measure.MeasureResult) -> None:
    """A measurement the cap cut short is not a finished report: stop before the paid classify
    and attribution stages. ``analyze`` keeps what was paid for as a partial record."""
    if measure_result.not_run or measure_result.ungraded:
        # An answer the judge never graded counts as not finished, like one never asked.
        not_run = measure_result.not_run + measure_result.ungraded
        reason, cause = measure_result.stop or ("spend_cap", "")
        if reason == "spend_cap":
            # The cap's own message (the cause) names the spend and the advice: say it once.
            detail = cause or ("spend cap reached. Raise --max-usd, or measure less (a cheaper "
                               "--tier, a lower --max-atoms)")
            raise SpendCapReached(
                f"the measurement stopped: {not_run} probe answers were not run or graded; {detail}"
            )
        # A call with no known price: raising --max-usd would not help, so the cause is named.
        raise SpendCapReached(
            f"the measurement stopped with {not_run} probe answers not run or graded: {cause}",
            reason=reason,
        )


def _raise_if_extraction_stopped(extraction: atoms_mod.ExtractionReport) -> None:
    """A cap that stopped extraction left a ``partial`` record on the report: stop here."""
    stopped = extraction.partial
    if stopped:
        raise SpendCapReached(stopped["message"], reason=stopped["reason"])


def analyze(
    text: str,
    config: AnalyzeConfig,
    *,
    extractor: LLMClient,
    answerer: LLMClient,
    judge: LLMClient,
    ref_digest: str | None = None,
    artifact_bundle: "bundle_mod.Bundle | None" = None,
    tier: dict | None = None,
    panel: tuple[LLMClient, ...] = (),
    aggregate: str = "median",
) -> AnalyzeResult:
    """Run the full pipeline over one artifact's text.

    A spend cap (or a call with no price) that stops it does not lose what it paid for: the
    result then has ``partial`` set and ``artifact`` is the partial record
    (:func:`~dokimi.novelty.analyze_partial.stopped_record`): the extracted atoms, the spans, the
    probe set once built and the probe answers and judgments so far, and no summary over them.
    A caller must check ``result.partial`` before it saves or reports ``artifact`` as a finished
    analysis: :func:`~dokimi.artifacts.save_artifact` refuses a partial ``novelty`` record.

    Args:
        text: The artifact body (frontmatter already split off into ``config``).
        config: What to run.
        extractor: Builds atoms, probe wordings, the need graph, and the value verdicts.
        answerer: The model under measurement.
        judge: Grades responses; must differ from ``answerer`` unless allowed.
        ref_digest: Content digest of the artifact, so a stored result can be tied to the
            exact bytes it was measured on. Defaults to the bundle's ``measured_digest``
            when ``artifact_bundle`` is given.
        tier: The older spelling of ``config.tier`` and ``config.tier_overrides``: a
            ``{"name", "overrides"}`` record. When supplied, it replaces both the config's
            tier and overrides entirely (no merge): a tier-passed run records only the
            overrides in the tier record, not combined with ``config.tier_overrides``.
        artifact_bundle: The resolved bundle ``text`` was rendered from. Supplying it adds
            per-file provenance: every span, atom and outcome can then be traced to the
            file it came from, which is the cut an author needs to decide what belongs in
            the body. Without it the run is entry-point-only and says so.
        panel: More judges besides ``judge`` (see :func:`measure.run_measurement`).
        aggregate: The panel's rule for one verdict per answer.
    """
    progress = Progress()
    try:
        return _analyze(text, config, extractor=extractor, answerer=answerer, judge=judge,
                        ref_digest=ref_digest, artifact_bundle=artifact_bundle, tier=tier,
                        progress=progress, panel=panel, aggregate=aggregate)
    except SpendCapReached as stop:
        # A cap in the verify or need-graph stage skips the warning of the failed checks: add it here.
        _note_failed_checks(progress)
        if ref_digest is None and artifact_bundle is not None:
            ref_digest = artifact_bundle.measured_digest()
        record = stopped_record(
            progress, stop, artifact_kind=config.artifact_kind, artifact_ref=config.artifact_ref,
            ref_digest=ref_digest, model=answerer.model, provider=answerer.provider,
            judge_model=judge.model, clients=[extractor, answerer, judge, *panel],
            provenance=provenance.provenance(
                artifact_digest=ref_digest, answerer_model=answerer.model,
                judge_model=judge.model, context_framing=config.context_framing),
            bundle=artifact_bundle.summary() if artifact_bundle is not None else {},
            judge_panel={"judges": [judge.model, *(m.model for m in panel)], "rule": aggregate}
            if panel else None)
        return AnalyzeResult(
            artifact=record, atoms=progress.atoms, spans=progress.spans,
            measure_result=progress.measure_result, extracted_atoms=progress.extracted,
            partial=record["partial"], extraction=progress.extraction, probe_set=progress.probe_set,
            check_calls=progress.check_calls, classify_calls=progress.classify_calls,
            retention_calls=progress.retention_calls)


def _note_failed_checks(progress: Progress) -> None:
    """Warn of the faithfulness and need-graph calls that raised, once, in the record a run saves."""
    if not progress.check_calls:
        return
    text = (
        f"{len(progress.check_calls)} faithfulness/need-graph call(s) failed (last error: "
        f"{progress.check_calls[-1]}); an atom whose check failed counts as unchecked, and a failed "
        "need graph is empty"
    )
    if text not in progress.warnings:
        progress.warnings.append(text)


def _note_extractor_vendor(extractor_model: str, answerer_model: str, warnings: list[str]) -> None:
    """Warn when the answer key's writer and the answerer share a vendor family.

    The extractor writes the answer key that grades the answerer's answers: one vendor on both sides
    favours the answerer's own family. Warned, never refused (the judge's check is the refusal).
    """
    if text := provenance.extractor_vendor_warning(extractor_model, answerer_model):
        print(f"WARNING {text}", file=sys.stderr)
        warnings.append(text)


@dataclass
class _Sampled:
    """What extraction and the sampling cap leave for the paid stages."""

    spans: list
    extraction: atoms_mod.ExtractionReport
    extracted: list
    atoms: list
    settings: RunSettings
    capped: bool
    sampling: str


@dataclass
class _Probed:
    """Faithfulness, the need graph, and the probe set the measurement asks."""

    faithfulness: dict | None
    graph: needs.NeedGraph
    relevance: dict
    probe_set: probes.ProbeSet


@dataclass
class _Measured:
    """The measurement, and what it says about each atom."""

    measure_result: measure.MeasureResult
    judge_panel: dict | None
    outcomes: dict
    strict_outcomes: dict
    by_knowledge_kind: dict


@dataclass
class _Classified:
    """Content categories, conflicts and attribution, and the retention oracle later stages call."""

    categories: dict[str, str]
    verdicts: dict[str, classify.AtomVerdict]
    conflicts: list[dict]
    conflict_coverage: dict | None
    unchecked: list[str]
    attributions: list
    oracle: RetentionOracle


@dataclass
class _Shortened:
    """Carrier confirmation, the shortening candidates, and the per-item statistics."""

    confirmation: dict | None
    candidates: list
    item_stats: dict


def _analyze(
    text: str,
    config: AnalyzeConfig,
    *,
    extractor: LLMClient,
    answerer: LLMClient,
    judge: LLMClient,
    ref_digest: str | None,
    artifact_bundle: "bundle_mod.Bundle | None",
    tier: dict | None,
    progress: Progress,
    panel: tuple[LLMClient, ...],
    aggregate: str,
) -> AnalyzeResult:
    """The pipeline of :func:`analyze`, one helper per stage in dependency order. Each helper
    writes ``progress`` where the straight-line body did, so a spend stop keeps the same record.
    """
    panel_grade.check_judges(
        (judge, *panel), aggregate,
        lambda member: measure.check_self_judge(member, answerer, config.allow_self_judge))
    relation = warn_extractor_judge(extractor.model, judge, extractor.provider)
    _note_extractor_vendor(extractor.model, answerer.model, progress.warnings)
    sampled = _extract_and_sample(text, config, extractor=extractor, tier=tier,
                                  progress=progress, relation=relation)
    probed = _verify_and_probe(sampled, config, extractor=extractor, progress=progress)
    measured = _measure_and_judge(text, sampled, probed, config, answerer=answerer, judge=judge,
                                  panel=panel, aggregate=aggregate, progress=progress)
    classified = _classify_and_attribute(sampled, probed, measured, config, extractor=extractor,
                                         answerer=answerer, judge=judge, panel=panel,
                                         progress=progress)
    shortened = _shorten_and_confirm(sampled, probed, measured, classified, config,
                                     answerer=answerer, progress=progress)
    return _assemble(sampled, probed, measured, classified, shortened, config,
                     extractor=extractor, answerer=answerer, judge=judge, panel=panel,
                     ref_digest=ref_digest, artifact_bundle=artifact_bundle, relation=relation,
                     progress=progress)


def _extract_and_sample(text: str, config: AnalyzeConfig, *, extractor: LLMClient,
                        tier: dict | None, progress: Progress, relation: dict) -> _Sampled:
    """Extraction, then the sampling cap: the atoms the paid stages see."""
    warnings: list[str] = progress.warnings
    span_list = progress.spans = spans.segment(text)
    extraction = progress.extraction = atoms_mod.ExtractionReport()
    extracted = progress.extracted = atoms_mod.extract_atoms(
        span_list, client=extractor, cap=config.max_atoms, report=extraction
    )
    progress.run_config = _run_config(config)  # a stop in extraction keeps this much of it
    _raise_if_extraction_stopped(extraction)
    # Spans, attribution and shortening's structure index every atom; the paid stages see the
    # cap's sample: https://github.com/intel/dokimi/issues/371
    atom_list = progress.atoms = atoms_mod.sample_atoms(extracted, span_list, config.max_atoms)
    warnings.extend(extraction.warnings(len(span_list)))
    settings = RunSettings.of(config)
    if tier:
        settings = replace(settings, tier=tier["name"],
                           overrides=dict(tier.get("overrides") or {}))
    # From what this run did, not the tier's text: an override, or a cap that kept every atom
    # (M <= n, so `sampled` is unset), changes which claims are forfeit.
    capped = extraction.sampled is not None
    warnings.extend(settings.warnings(sampled=capped))
    # A label for a sample only when the cap left atoms out; a cap the atoms meet is a full run.
    # Older runs recorded `cap-per-artifact:<n>`, the first n atoms in document order (#293).
    sampling = progress.sampling = f"cap-spread:{config.max_atoms}" if capped else "full"
    progress.run_config = {**_run_config(config), "tier": settings.tier_record(sampled=capped),
                           "extractor_judge": relation}
    if extraction.sampled:  # set only when the cap left atoms out
        warnings.append(report.cap_warning(extraction.as_dict()))
    if not atom_list:
        warnings.append("no atoms with span provenance were extracted; nothing to measure")
    return _Sampled(spans=span_list, extraction=extraction, extracted=extracted,
                    atoms=atom_list, settings=settings, capped=capped, sampling=sampling)


def _verify_and_probe(sampled: _Sampled, config: AnalyzeConfig, *, extractor: LLMClient,
                      progress: Progress) -> _Probed:
    """Faithfulness of the atoms, the need graph, and the probe wordings."""
    warnings: list[str] = progress.warnings
    atom_list, span_list = sampled.atoms, sampled.spans
    faithfulness = None
    if not config.verify_faithfulness:
        warnings.append(
            "atoms were not checked against the spans they came from (--no-verify): "
            "`faithfulness` is empty, so distortion by the extractor is unbounded for "
            "this run"
        )
    progress.stage = "verify"
    if config.verify_faithfulness and atom_list:
        faithfulness = progress.faithfulness = atoms_mod.verify_atoms(
            atom_list, span_list, client=extractor, failed=progress.check_calls)
        distorted = faithfulness.get("distorted", 0) + faithfulness.get("unsupported", 0)
        if distorted:
            warnings.append(
                f"{distorted} atoms are distorted or unsupported by their own spans; they "
                "stay in the set and are visible in atoms.faithfulness"
            )

    progress.stage = "need_graph"
    graph = needs.build_need_graph(
        config.name or config.artifact_ref, config.description, client=extractor, failed=progress.check_calls
    )
    _note_failed_checks(progress)
    if not graph.nodes:
        warnings.append(
            "the need graph is empty, so relevance fell back to a flat weight; `value` and "
            "out-of-scope detection are not meaningful for this run"
        )
    relevance = needs.match_atoms(atom_list, graph)

    progress.stage = "probes"
    progress.probe_set = probes.ProbeSet(probes=[])
    probe_set = probes.build_probe_set(
        atom_list, client=extractor,
        paraphrases=config.paraphrases, reversals=config.reversals,
        into=progress.probe_set,
    )
    # A generated wording that lost the version bound, or a "reversal" that never
    # reversed, corrupts the answer key the judge grades against. Rejects are dropped,
    # but a high reject rate also means the kind it hit was measured on a thinner probe
    # budget than the run claims, so it has to be visible.
    if probe_set.failed_calls:
        warnings.append(
            f"{len(probe_set.failed_calls)} wording call(s) failed (last error: "
            f"{probe_set.failed_calls[-1]}); the atoms in them have no reworded probe, and count "
            "as rejected wordings"
        )
    for kind, row in probe_set.fidelity.items():
        if row["generated"] and row["rejected"] / row["generated"] > 0.2:
            warnings.append(
                f"{row['rejected']} of {row['generated']} generated {kind} wordings failed "
                f"the fidelity check and were dropped "
                f"({', '.join(sorted(row['reasons']))}); {kind} probes cover "
                f"{row['kept']} of {len(atom_list)} atoms; the first rejected wordings are in "
                f"probes.by_kind.{kind}.rejected_examples"
            )
    return _Probed(faithfulness=faithfulness, graph=graph, relevance=relevance,
                   probe_set=probe_set)


def _measure_and_judge(text: str, sampled: _Sampled, probed: _Probed, config: AnalyzeConfig, *,
                       answerer: LLMClient, judge: LLMClient, panel: tuple[LLMClient, ...],
                       aggregate: str, progress: Progress) -> _Measured:
    """The paid measurement, and the per-atom outcomes and knowledge kinds it yields."""
    warnings: list[str] = progress.warnings
    progress.stage = "measurement"
    measure_result = progress.measure_result = measure.run_measurement(
        sampled.atoms, probed.probe_set.probes, text,
        answerer=answerer, judge=judge, arms=config.arms,
        concurrency=config.concurrency, allow_self_judge=config.allow_self_judge,
        placebo_text=config.placebo_text, seed=config.seed, framing=config.context_framing,
        panel=panel, aggregate=aggregate,
    )
    _refuse_cut_short(measure_result)
    judge_panel = panel_record_mod.panel_record(measure_result, aggregate, answerer.model)
    warnings.extend(panel_mod.panel_warnings(judge_panel))
    progress.stage = "classify"
    outcomes = measure.atom_outcomes(measure_result.runs, with_arm=measure_result.with_arm)
    strict_outcomes = measure.atom_outcomes(
        measure_result.runs, with_arm=measure_result.with_arm, scoring="strict")
    # What *kind* of knowledge the model lacked, not just how much (skill-novelty-evidence.md
    # §10.1). The slices are the actionable cut for an author; the caveats ride along in the report.
    by_knowledge_kind = {
        scoring: measure.outcomes_by_atom_kind(
            measure_result.runs, sampled.atoms,
            with_arm=measure_result.with_arm, scoring=scoring,
        )
        for scoring in ("lenient", "strict")
    }
    return _Measured(measure_result=measure_result, judge_panel=judge_panel, outcomes=outcomes,
                     strict_outcomes=strict_outcomes, by_knowledge_kind=by_knowledge_kind)


def _classify_and_attribute(sampled: _Sampled, probed: _Probed, measured: _Measured,
                            config: AnalyzeConfig, *, extractor: LLMClient,
                            answerer: LLMClient, judge: LLMClient,
                            panel: tuple[LLMClient, ...], progress: Progress) -> _Classified:
    """Content categories and conflicts, then which spans carried which atoms."""
    warnings: list[str] = progress.warnings
    atom_list, span_list = sampled.atoms, sampled.spans
    if config.allow_self_judge and panel_mod.same_as_answerer((judge, *panel), answerer):
        warnings.append(
            "judge and answerer are the same model (--allow-self-judge): scores are inflated"
        )
    categories: dict[str, str] = {}
    verdicts: dict[str, classify.AtomVerdict] = {}
    conflicts: list[dict] = []
    conflict_coverage = None
    unchecked: list[str] = []
    if config.classify_content and atom_list:
        judged = classify.ClassifyReport(failed_calls=progress.classify_calls)
        verdicts = classify.judge_value(
            atom_list, client=extractor, task=probed.graph.task_statement(), report=judged
        )
        # One call over the whole (capped) atom set compares every pair; the default batch of
        # 40 under a cap of 120 compared about a third of them. The prompt sends the same
        # statements once and the answer lists only conflicts, so the token cost is similar.
        conflicts = classify.detect_conflicts(
            atom_list, client=extractor, report=judged,
            batch=max(config.max_atoms or len(atom_list), 2),
        )
        classify.apply_conflicts(verdicts, conflicts)
        categories = classify.categorize(atom_list, verdicts, measured.strict_outcomes)
        warnings.extend(judged.warnings(len(atom_list)))
        unchecked = list(judged.unchecked)
        conflict_coverage = {
            "pairs_compared": judged.pairs_compared,
            "pairs_total": judged.pairs_total,
        }
    elif not config.classify_content:
        warnings.append("content categories were not judged (--no-classify)")

    progress.stage = "attribution"
    attributions = attribute.attribute_spans(
        span_list, sampled.extracted, outcomes=measured.strict_outcomes, categories=categories
    )
    oracle = RetentionOracle(client=extractor, cache_dir=config.cache_dir)
    progress.retention_calls = oracle.failed_calls  # one list: a stop in the shortening stage reads it too
    return _Classified(categories=categories, verdicts=verdicts, conflicts=conflicts,
                       conflict_coverage=conflict_coverage, unchecked=unchecked,
                       attributions=attributions, oracle=oracle)


def _shorten_and_confirm(sampled: _Sampled, probed: _Probed, measured: _Measured,
                         classified: _Classified, config: AnalyzeConfig, *,
                         answerer: LLMClient, progress: Progress) -> _Shortened:
    """Carrier confirmation, the shortening candidates, and the per-item statistics."""
    warnings: list[str] = progress.warnings
    atom_list, span_list = sampled.atoms, sampled.spans
    confirmation: dict | None = None
    if config.confirm_carriers and atom_list:
        confirmation = attribute.carrier_confirmation(
            span_list, atom_list, oracle=classified.oracle)
        if confirmation["n_unlocated"]:
            warnings.append(
                f"{confirmation['n_unlocated']} of {confirmation['n_atoms']} atoms were not "
                "recoverable from any span cited for them; they are reported as unlocated "
                "rather than attributed, and are not necessarily wrong (in the study the "
                "faithfulness check called 46 of 49 such atoms supported)"
            )
    elif not config.confirm_carriers:
        warnings.append(
            "span citations were not confirmed (--no-confirm-carriers): the span views "
            "report the extractor's citation as given"
        )
    candidates: list = []
    if config.shorten_artifact and atom_list:
        candidates = shorten.build_candidates(
            span_list, sampled.extracted, oracle=classified.oracle, budgets=config.budgets,
            relevance=probed.relevance, outcomes=measured.strict_outcomes,
            categories=classified.categories, seed=config.seed,
            scored_atoms=atom_list,
        )
        for candidate in candidates:
            candidate.text = shorten.render(
                span_list, candidate.kept_span_ids, frontmatter=config.frontmatter
            )
        warnings.extend(_unsafe_candidate_warnings(candidates))

    # Does an atom's own question and its rewording agree? A `redundant` that survives only
    # the artifact's phrasing is not prior knowledge (open question the kind split exists for).
    item_stats = {
        "kind_agreement": {
            arm: items_mod.kind_agreement(measured.measure_result.runs, arm=arm)
            for arm in (measure.BASELINE_ARM, measured.measure_result.with_arm)
        },
        "discrimination": items_mod.discrimination(
            [{"model": answerer.model, "runs": measured.measure_result.runs}],
            arm=measured.measure_result.with_arm,
        ),
    }
    warnings.extend(kind_agreement_warnings(item_stats["kind_agreement"]))
    return _Shortened(confirmation=confirmation, candidates=candidates, item_stats=item_stats)


def _bundle_summary(artifact_bundle: "bundle_mod.Bundle", span_list: list, extracted: list,
                    atom_list: list, outcomes: dict[str, str], warnings: list[str]) -> dict:
    """The bundle's own summary, with its pointer spans named and the outcomes cut by file."""
    bundle_summary = artifact_bundle.summary()
    pointer_ids = bundle_mod.pointer_spans(span_list, artifact_bundle)
    # Pointer spans carry no knowledge by design ("see `references/x.md`"), so they are
    # named rather than scored as waste; the renderer's per-file headings are the same.
    bundle_summary["pointer_spans"] = {
        "n": len(pointer_ids),
        "ids": sorted(pointer_ids),
        "tokens": sum(s.tokens for s in span_list if s.id in pointer_ids),
    }
    bundle_summary["by_source"] = _outcomes_by_source(
        span_list, extracted, {atom.id for atom in atom_list}, outcomes, artifact_bundle
    )
    warnings.extend(artifact_bundle.coverage_warnings())
    return bundle_summary


def _assemble(sampled: _Sampled, probed: _Probed, measured: _Measured, classified: _Classified,
              shortened: _Shortened, config: AnalyzeConfig, *, extractor: LLMClient,
              answerer: LLMClient, judge: LLMClient, panel: tuple[LLMClient, ...],
              ref_digest: str | None, artifact_bundle: "bundle_mod.Bundle | None",
              relation: dict, progress: Progress) -> AnalyzeResult:
    """The bundle view and the record the run is saved as."""
    warnings: list[str] = progress.warnings
    span_list, extracted = sampled.spans, sampled.extracted
    bundle_summary: dict = {}
    if artifact_bundle is not None:
        bundle_summary = _bundle_summary(artifact_bundle, span_list, extracted, sampled.atoms,
                                         measured.strict_outcomes, warnings)
        if ref_digest is None:
            ref_digest = artifact_bundle.measured_digest()

    oracle_warning = retention.error_warning(classified.oracle)
    if oracle_warning:
        warnings.append(oracle_warning)

    payload = report.build_novelty_artifact(
        artifact_kind=config.artifact_kind,
        artifact_ref=config.artifact_ref,
        artifact_tokens=sum(s.tokens for s in span_list),
        ref_digest=ref_digest,
        model=answerer.model,
        provider=answerer.provider,
        judge_model=judge.model,
        atoms=sampled.atoms,
        sampling=sampled.sampling,
        measure_result=measured.measure_result,
        span_summary=spans.span_summary(span_list, extracted),
        by_knowledge_kind=measured.by_knowledge_kind,
        probe_fidelity=probed.probe_set.as_dict(),
        items=shortened.item_stats,
        bundle=bundle_summary,
        attribution_summary=attribute.attribution_summary(
            classified.attributions, confirmation=shortened.confirmation
        ),
        categories=classify.category_counts(classified.categories) if classified.categories else {},
        faithfulness=probed.faithfulness,
        graph_summary=probed.graph.summary(),
        relevance=needs.relevance_summary(probed.relevance),
        retention_stats=classified.oracle.stats(),
        candidates=shortened.candidates,
        dead_weight=attribute.dead_weight(classified.attributions),
        sole_carriers=attribute.sole_carriers(classified.attributions),
        topics=attribute.topic_rollup(classified.attributions),
        conflicts=classified.conflicts,
        conflict_coverage=classified.conflict_coverage,
        extraction=sampled.extraction.as_dict(),
        cost=roll_up_cost([extractor, answerer, judge, *panel]),
        warnings=warnings,
    )
    payload["run_config"] = _run_config(config)
    payload["provenance"] = provenance.provenance(
        artifact_digest=ref_digest, answerer_model=answerer.model, judge_model=judge.model,
        context_framing=config.context_framing)
    payload["warnings"] = sorted({*payload["warnings"], *filter(None, [
        provenance.same_vendor_warning(payload["provenance"])])})
    payload["run_config"]["tier"] = sampled.settings.tier_record(sampled=sampled.capped)
    payload["run_config"]["extractor_judge"] = relation
    payload.update(panel_mod.panel_block(measured.judge_panel))
    return AnalyzeResult(
        artifact=payload,
        attributions=classified.attributions,
        candidates=shortened.candidates,
        atoms=sampled.atoms,
        spans=span_list,
        measure_result=measured.measure_result,
        extracted_atoms=extracted,
        outcomes=measured.outcomes,
        strict_outcomes=measured.strict_outcomes,
        verdicts=classified.verdicts,
        categories=classified.categories,
        conflicts=classified.conflicts,
        unchecked=classified.unchecked,
        extraction=sampled.extraction,
        probe_set=probed.probe_set,
        check_calls=progress.check_calls,
        classify_calls=progress.classify_calls,
        retention_calls=progress.retention_calls,
    )


def _unsafe_candidate_warnings(candidates: list) -> list[str]:
    """Why some shortening candidates are reported but not offered: a dropped protected span,
    or every span of an atom outside the cap's sample, which ``knowledge`` does not score."""
    warnings = []
    leaky = [c for c in candidates if c.protection < 1.0]
    if leaky:
        warnings.append(
            f"{len(leaky)} shortening candidates drop protected spans; they are reported "
            "so the knowledge-vs-protection gap is visible, not offered as accepted output"
        )
    lossy = [c for c in candidates if c.dropped_unscored_atoms]
    if lossy:
        warnings.append(
            f"{len(lossy)} shortening candidates drop every span of an atom outside the cap's "
            "sample, a loss `knowledge` does not score; they are reported, not offered as "
            "accepted output"
        )
    return warnings


def _outcomes_by_source(
    span_list: list, atom_list: list, sampled_ids: set[str], outcomes: dict[str, str],
    artifact_bundle,
) -> list[dict]:
    """The paired 2x2 cut by which bundle file carried the atom.

    This is the authoring decision the bundle view exists for: a reference file whose
    atoms are all `redundant` is a file the model already knows, and a reference file full
    of `added` is knowledge that may belong where the agent will actually read it. An atom
    is attributed to the file of its first cited span; an atom citing spans in two files
    is rare and counted once, at the first.

    ``n_atoms`` counts every extracted atom (``atom_list``); the outcome counts are over the
    probed ones (``sampled_ids``, a capped run's sample), and ``n_sampled`` is their number,
    so a file whose atoms all fell outside the sample reads ``n_atoms > 0, n_sampled: 0``.

    A file with spans no extraction call read carries ``n_spans_unread`` /
    ``tokens_unread``, and one that was not read at all has ``n_atoms: null`` and
    ``unread: true``: zero atoms from a file nobody read is not "this file yields no
    knowledge".
    """
    source_of_span = {span.id: artifact_bundle.source_of(span.start) for span in span_list}
    rows: dict[str, dict] = {}
    for atom in atom_list:
        source = next(
            (source_of_span[sid] for sid in atom.span_ids if sid in source_of_span), ""
        )
        row = rows.setdefault(source, {"source": source, "n_atoms": 0, "n_sampled": 0})
        row["n_atoms"] += 1
        row["n_sampled"] += atom.id in sampled_ids
        verdict = outcomes.get(atom.id)
        if verdict:
            row[verdict] = row.get(verdict, 0) + 1
    # A measured file that produced no atom is a result, not an absence: it is either
    # pointers and prose, or knowledge the extractor could not formalize -- unless no
    # extraction call read it, which is said below.
    for item in artifact_bundle.files:
        rows.setdefault(item.path, {"source": item.path, "n_atoms": 0, "n_sampled": 0})
    spans_of: dict[str, list] = {}
    for span in span_list:
        spans_of.setdefault(source_of_span[span.id], []).append(span)
    by_path = {item.path: item for item in artifact_bundle.files}
    for source, row in rows.items():
        item = by_path.get(source)
        row["role"] = item.role if item else "unknown"
        row["words"] = item.words if item else 0
        own = spans_of.get(source, [])
        unknown = [span for span in own if span.unknown]
        if unknown:
            row["n_spans_unread"] = len(unknown)
            row["tokens_unread"] = sum(span.tokens for span in unknown)
        if own and not row["n_atoms"] and all(span.unread for span in own):
            row["n_atoms"] = row["n_sampled"] = None
            row["unread"] = True
    return sorted(rows.values(), key=lambda r: (-r.get("added", 0), r["source"]))
