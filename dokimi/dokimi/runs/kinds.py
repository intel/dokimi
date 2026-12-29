# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Where each artifact kind keeps its subject, model and time, and what its contents count.

No field is shared by every kind (a questions set names its ``product``, an arms run its
``library_name``, a novelty run its ``artifact.ref``), so :data:`FIELDS` names, per kind of
:data:`dokimi.artifacts.SCHEMA_VERSIONS`, the schema paths to read. A kind without such a field
reads as empty: nothing is guessed from the file's path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dokimi.artifacts import SCHEMA_VERSIONS, SUPERSEDED_VERSIONS


@dataclass(frozen=True)
class KindFields:
    """Schema paths of one kind; each tuple is tried in order, the first that holds a value wins.

    A path contains dot-separated keys. A key ending in ``[]`` steps into every item of a list.
    A terminal ``{}`` reads a mapping's keys. All distinct values are kept (several subjects
    of a plan, mixed products of answers).
    ``counts`` are collections whose size ``runs show`` prints.
    """

    subject: tuple[str, ...] = ()
    model: tuple[str, ...] = ()
    time: tuple[str, ...] = ()
    counts: tuple[str, ...] = ()


FIELDS: dict[str, KindFields] = {
    "questions": KindFields(subject=("product", "library"), model=("model",),
                            time=("generated_at",), counts=("questions",)),
    "answers": KindFields(subject=("answers[].library_name",), model=("model",),
                          time=("generated_at",), counts=("answers",)),
    "eval": KindFields(model=("judge_model",), time=("evaluated_at",), counts=("evaluations",)),
    "arms": KindFields(subject=("library_name",), model=("model",), time=("generated_at",),
                       counts=("arms", "answers")),
    "matrix_rollup": KindFields(subject=("library_name",), time=("generated_at",),
                                counts=("cells",)),
    "plugin_delta": KindFields(subject=("library_name",), model=("model",), counts=("arms",)),
    "subject_scorecard": KindFields(subject=("subject.id",), time=("generated_at",),
                                    counts=("cells",)),
    "skill_evidence": KindFields(subject=("subject.id",), time=("generated_at",),
                                 counts=("results", "warnings")),
    "skill_drift": KindFields(subject=("skill",), time=("checked_at",)),
    "skill_drift_spec": KindFields(),
    "novelty": KindFields(subject=("artifact.ref",), model=("model",), time=("generated_at",),
                          counts=("conflicts", "warnings")),
    "novelty_atoms": KindFields(subject=("artifact_ref",), model=("model",),
                                counts=("atoms", "conflicts")),
    "delivery": KindFields(subject=("identity.profile",), model=("identity.model",), time=("date",),
                           counts=("required", "observations")),
    "novelty_retest": KindFields(subject=("items[].ref",), counts=("items", "warnings")),
    "routing": KindFields(subject=("artifact",), model=("model.model", "result.model.model")),
    "skill_sensitivity": KindFields(subject=("artifact",), model=("sensitivity.model",)),
    "task_runs": KindFields(model=("model",), time=("generated_at",),
                            counts=("tasks", "harnesses", "results")),
    "task_journal": KindFields(subject=("data.identity.task", "data.tasks{}"), model=("data.identity.model", "data.model"),
                               counts=("data.tasks", "data.harnesses", "data.files")),
    "visibility_scenarios": KindFields(subject=("product",), model=("model",),
                                       counts=("aliases", "evidence", "edges", "scenarios")),
    "visibility_discovery": KindFields(subject=("product",), model=("model",), counts=("aliases", "results")),
    "visibility_intents": KindFields(subject=("product",), counts=("intents",)),
    "visibility_query_families": KindFields(subject=("product",), counts=("families",)),
    "visibility_review": KindFields(subject=("product",), model=("model",), counts=("results",)),
    "visibility_journey": KindFields(),
    "visibility_questions": KindFields(subject=("product",), counts=("questions", "evidence")),
    "visibility_decision": KindFields(),
    "visibility_score": KindFields(),
    "visibility_question_review": KindFields(subject=("questions.product",), counts=("decisions", "results")),
    "visibility_review_checkpoint": KindFields(counts=("attempts",)),
    "visibility_split_manifest": KindFields(subject=("split.product",)),
    "agent_run": KindFields(subject=("profile",), model=("sessions[].model",), time=("generated_at",),
                            counts=("sessions", "usage", "pilot_usage")),
    "eval_controls": KindFields(counts=("tasks",)),
    "answer_key": KindFields(subject=("product",), counts=("questions", "tasks")),
    "choice_scan": KindFields(subject=("product",), model=("answers[].model",), time=("observed_at",), counts=("answers",)),
    "release_check_spec": KindFields(subject=("product",), counts=("retirements", "listings", "pages")),
    "release_check": KindFields(subject=("product",), counts=("items",)),
    "install_eval": KindFields(subject=("product",), counts=("coverage", "findings")),
    "explore_runs": KindFields(model=("model",), time=("generated_at",),
                               counts=("tasks", "arms", "results")),
    "guidance_reach": KindFields(subject=("repo.id",), model=("model",), time=("generated_at",),
                                 counts=("files", "scenarios", "records")),
    "skill_discovery": KindFields(model=("model",), time=("generated_at",),
                                  counts=("cases", "scenarios", "records")),
    "repo_readiness": KindFields(subject=("repo.id",), time=("generated_at",),
                                 counts=("files", "claims")),
    "tool_study": KindFields(subject=("variant",), model=("rows[].model",), counts=("rows",)),
    "routing_study": KindFields(subject=("variant",), model=("rows[].model",), counts=("rows", "catalog")),
    "tool_interface": KindFields(subject=("interface",), counts=("operations",)),
    "tool_preference": KindFields(model=("model",), time=("generated_at",),
                                  counts=("items", "results")),
    "repo_environment": KindFields(subject=("repo.tree",), time=("generated_at",),
                                   counts=("instructions", "findings")),
    "plan": KindFields(subject=("subjects[].id",), model=("models[]",), time=("generated_at",),
                       counts=("cells",)),
    "result": KindFields(time=("generated_at",), counts=("cells",)),
    "run": KindFields(time=("started_at",), counts=("artifacts",)),
    "repo_budget": KindFields(subject=("tree",), counts=("entries",)),
    "run_context": KindFields(subject=("harness",)),
    "effective_instructions": KindFields(subject=("repo.id",), model=("model",), time=("generated_at",),
                                         counts=("receipts",)),
    "task_inspect": KindFields(subject=("root",), counts=("items",)),
    "cli_routes": KindFields(counts=("roots", "leaves", "tombstones")),
    "report_summary": KindFields(counts=("checks", "subjects")),
    "context_trace_summary": KindFields(counts=("traces",)),
    "repo_ledger": KindFields(counts=("rules",)),
    "headroom": KindFields(counts=("items", "inputs")),
    "arms_reps": KindFields(subject=("library_name",), counts=("arms", "inputs")),
    "redteam": KindFields(subject=("questions_path",), model=("judge_model",),
                          counts=("violations", "questions")),
    "leak": KindFields(subject=("questions_path",), counts=("violations", "items")),
    "need_graph": KindFields(subject=("artifact_name",), counts=("nodes", "edges")),
    "eval_coverage": KindFields(subject=("graph.artifact_name",), counts=("gaps", "evals", "orphans")),
    "eval_drafts": KindFields(subject=("graph.artifact_name",), model=("model",),
                              counts=("evals", "targets")),
    "coverage_map": KindFields(counts=("entries",)),
    "skill_coverage": KindFields(subject=("skill.name",), model=("model.model",),
                                 counts=("requirements", "candidate_checks")),
    "catalog_eval": KindFields(subject=("root",), counts=("skills", "problems")),
    "catalog_similar": KindFields(counts=("duplicate_groups", "clusters", "edges")),
    "reach_matrix": KindFields(time=("generated_at",), counts=("runs", "cells")),
    "repo_hits_judged": KindFields(subject=("task",), model=("judge.model",), counts=("pairs",)),
    "security_report": KindFields(subject=("batch",), model=("arms[].model",), counts=("arms", "cells")),
    "ragas": KindFields(model=("ragas_model",)),
    "grounding": KindFields(counts=("per_question",)),
    "checklist": KindFields(model=("summary.judge",), counts=("questions",)),
    "judge_wording": KindFields(model=("summary.judge",)),
    "cross_judge": KindFields(counts=("unscored",)),
    "judge_validity": KindFields(model=("summary.judge",)),
    "pairwise": KindFields(model=("summary.judge",), counts=("errors",)),
    "personas": KindFields(subject=("product",), model=("model",), time=("generated_at",),
                           counts=("personas",)),
    "persona_analysis": KindFields(counts=("use_cases", "api_patterns", "topics")),
    "question_panel": KindFields(subject=("library_name",), time=("reviewed_at",), counts=("questions",)),
    "question_quality": KindFields(subject=("library_name",),
                                   counts=("questions", "trivial_questions", "recommendations")),
    "report_qa": KindFields(time=("generated_at",), counts=("records",)),
    "docling_sources": KindFields(counts=("files",)),
    "docs_run": KindFields(time=("run_manifest.generated_at",), counts=("docs",)),
    "dashboard": KindFields(subject=("products[].product",), model=("products[].judge_model",),
                            time=("generated_at",), counts=("products",)),
    "baseline_manifest": KindFields(subject=("baselines[].product",), counts=("baselines",)),
    "memory_event": KindFields(counts=("scope", "fallback_reasons")),
    "memory_probe": KindFields(model=("model",), counts=("trials",)),
    "memory_snapshot": KindFields(),
    "memory_dream": KindFields(model=("model",), counts=("operations",)),
    "opportunities": KindFields(subject=("items[].target",), counts=("inputs", "items")),
    "ai_ready_scorecard": KindFields(subject=("component", "product"), time=("observed_at",), counts=("actions", "fixes")),
    "findings": KindFields(subject=("component", "product"), counts=("findings",)),
}

#: Every schema_version an artifact may carry (current and superseded) -> its kind.
VERSION_KINDS: dict[str, str] = {
    **{v: kind for kind, versions in SUPERSEDED_VERSIONS.items() for v in versions},
    **{v: kind for kind, v in SCHEMA_VERSIONS.items()},
}


def _values(node: Any, keys: list[str]) -> list[str]:
    if not keys:
        return [node] if isinstance(node, str) and node else []
    key, rest = keys[0], keys[1:]
    if key.endswith("{}") and not rest:
        mapping = node.get(key[:-2]) if isinstance(node, dict) else None
        return list(mapping) if isinstance(mapping, dict) else []
    if key.endswith("[]"):
        items = node.get(key[:-2]) if isinstance(node, dict) else None
        return [v for item in items for v in _values(item, rest)] if isinstance(items, list) else []
    return _values(node.get(key), rest) if isinstance(node, dict) else []


def read_field(data: dict, paths: tuple[str, ...]) -> tuple[str, ...]:
    """The distinct non-empty strings at the first of ``paths`` that holds any, in order."""
    for path in paths:
        found = tuple(dict.fromkeys(_values(data, path.split("."))))
        if found:
            return found
    return ()


def contents(kind: str, data: dict) -> dict[str, int]:
    """Size of each declared collection present in this artifact."""
    sizes = {}
    for path in FIELDS[kind].counts:
        value: Any = data
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, (list, dict)):
            sizes[path] = len(value)
    return sizes
