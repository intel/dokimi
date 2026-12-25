# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The bad-path cases of ``tests/test_cli_fault_contract.py`` (#1294), generated from ``cli.build_parser()``.

``docs/quickstart.md`` ("Exit codes") says a missing, unreadable or malformed input file, or an output
file that cannot be written, is a bad invocation and exits 2, and a crash is exit 5. This module finds
every path parameter of the parser tree, builds the bad paths each role gets, runs a command in-process
as ``cli.main`` runs it, and says what broke the contract. The names kept by hand (the fillers, the
paths that are not paths, the commands with their own exit codes, the confined parameters) are the
constants below; ``test_cli_fault_contract.py`` fails when one no longer names a command or option.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from importlib.resources import files as package_files
from pathlib import Path
from typing import Literal

import pytest

from dokimi import cli, llm
from dokimi.visibility_workflow import artifact_digest
from tests import cli_fault_fixtures
from tests.cli_fault_allowlist import load_allowlist as load_allowlist
from tests.cli_reach import reached  # noqa: F401 - the contract's tests call faults.reached
from tests.cli_refusal import refusal

# ---- Names kept by hand -------------------------------------------------------------------------

# Words for an argument the harness cannot guess, always given: (command, option or operand) -> argv words.
FILLERS: dict[tuple[str, str], list[str]] = {
    ("agent run", "--agent"): ["claude-code=openai/gpt-4o-mini"],
    ("explore run", "--all"): [],
    ("eval install", "--dry-run"): [],
    ("repo hits judge", "--judge"): ["openai/gpt-4o-mini"],
    ("scan choice", "--model"): ["openai/fixture"],
    ("scan choice", "--judge"): ["anthropic/fixture"],
    ("scan choice", "--mode"): ["web"],
    ("scorecard build", "product"): ["Fixture"],
    ("scorecard build", "--profile"): ["wheel"],
    ("skill capture-help", "command"): ["--", sys.executable, "--help"],
    **{("skill pilot", flag): ["openai/gpt-4.1-mini"] for flag in ("--model", "--judge")},
    ("skill status", "name"): ["s"],
    ("skill propose", "--skillopt-python"): ["python"],
    ("recheck", "id"): ["F-0123456789AB"],
    ("recheck", "--dry-run"): [],
    ("tasks run", "--all"): [],
    ("tasks ablate", "--tasks"): ["demo"],
    ("tasks ablate", "--target-lines"): ["5"],
    ("tasks ablate", "--control-lines"): ["6"],
    ("tasks ablate", "--dry-run"): [],
    ("content novelty audit", "--out"): ["audit.csv"],
    ("arms run", "--arm"): ["baseline"],
    ("arms matrix-run", "--arm"): ["baseline"],
    ("arms run", "--matrix-cell"): ["c"],
    ("benchmark run", "--library"): ["y"],
    ("benchmark preflight", "--library"): ["y"],
    ("benchmark batch", "--model"): ["claude-cli/haiku"],
    ("benchmark batch", "--judge"): ["claude-cli/sonnet"],
    ("benchmark run", "--model"): ["claude-cli/haiku"],
    ("benchmark run", "--judge"): ["claude-cli/sonnet"],
    ("catalog novelty", "--max-usd"): ["1"],
    ("catalog routing", "--out"): ["routing.json"],
    ("catalog show", "name"): ["y"],
    ("repo security", "--baseline"): ["guidance:none"],
    ("content novelty ground", "--tool"): ["git"],
    ("visibility generate", "--evidence-only"): [],
    ("visibility generate", "--product"): ["Demo"],
    ("visibility usage", "--dry-run"): [],
    ("visibility usage", "--harness"): ["command:echo {prompt_quoted}"],
}

# An optional path given a good value in every run: without it the command reads data that ships only with a source
# checkout, and an installed package refuses every row the same way before the parameter under test is reached.
ALWAYS_GIVEN: set[tuple[str, str]] = {
    ("explore run", "--tasks-root"),
    ("tasks ablate", "--tasks-root"),
    ("benchmark run", "--registry"),
    ("benchmark preflight", "--registry"),
    ("benchmark batch", "--registry"),
    ("catalog show", "--registry"),
    ("catalog routing", "--queries-by-skill"),
    ("trace consistency", "traces"),
    ("skill propose", "--training"),
    ("memory dream", "--out"),
}

# A word the heuristics read as a path although the option holds something else: (command, option).
NOT_PATHS: set[tuple[str, str]] = {
    ("arms matrix-run", "--arm"),
    ("arms run", "--arm"),
    ("memory budget", "--memory-root"),
    ("memory usage", "--memory-root"),
    ("memory event", "--memory-root"),
    ("memory dream", "--memory-root"),
    ("skill create", "--answer-for"),  # A field label. Its help mentions the required --json flag.
    ("report eval", "--name"),
    ("runs export", "run"),
    ("content novelty analyze", "--model"),
    ("tasks run", "--command-template"),
    ("tasks run", "--tasks"),
    ("tasks ablate", "--tasks"),
    ("tasks ablate", "--source"),
    ("trace consistency", "--arm"),
    ("answers generate", "--name"),
    ("arms run", "--name"),
    ("arms matrix-run", "--name"),
    ("repo run", "--timeout"),
    ("repo run", "--max-usd-per-cell"),
    ("repo hits judge", "--max-usd"),  # its help names _eval/hits_judge.json
    ("repo run", "--arm"),
    ("repo compare", "--metric"),
    ("repo reach", "--scenarios"),
    ("catalog show", "name"),
    ("skill check", "skill"),
    ("eval triggers generate", "--questions"),
    ("eval judge agreement", "--product"),
    ("eval judge agreement", "--baseline-arm"),
    ("eval judge validate", "--product"),
    ("eval judge wording", "--product"),
    ("eval score pairwise", "--product"),
    ("eval score pairwise", "--baseline-arm"),
    ("eval score pairwise", "--name"),
    ("eval score checklist", "--name"),
    ("eval score reference", "--name"),
    ("report opportunities", "--repository"),
    ("eval import", "--task"),
    ("catalog novelty", "--model"),
    ("content novelty probe", "--model"),
    ("evaluate", "--name"),
    ("eval score pointwise", "--name"),
    ("eval check", "--arm"),
    ("benchmark run", "--name"),
    ("benchmark batch", "--name"),
    ("repo security", "--baseline"),
    ("repo security", "--skills-root"),  # a prefix of the paths it prints: nothing is read from it
}

# A path parameter whose declaration says nothing of a path (no name, help, metavar, type or default).
PATHS: set[tuple[str, str]] = {
    ("docs compare", "--candidate"),
    ("memory recall", "full_plan"),
    ("memory recall", "scoped_plan"),
}

# A parameter the words of its name and help put in the wrong role: (command, option) -> role.
# `--artifact` is a bare text file unless it is written `skill:<dir>`, and the harness gives it a bare path.
ROLES: dict[tuple[str, str], str] = {
    ("eval inspect", "path"): "dir-reader",
    ("scan review", "scan"): "file-reader",
    ("catalog check", "--upstream"): "dir-reader",
    ("catalog provenance", "--upstream"): "dir-reader",
    ("memory ground", "--repo"): "dir-reader",
    ("memory apply", "--repo"): "dir-reader",
    ("memory dream", "--repo"): "dir-reader",
    ("skill drift", "--skill"): "dir-reader",
    ("tasks regrade", "--task"): "dir-reader",
    ("tasks ablate", "--skill"): "dir-reader",
    ("content novelty audit", "--atoms"): "file-reader",
    ("content novelty audit", "--probes"): "file-reader",
    ("content novelty analyze", "--artifact"): "file-reader",
    ("content novelty atoms", "--artifact"): "file-reader",
    ("content novelty probe", "--artifact"): "file-reader",
    ("content shorten", "--artifact"): "file-reader",
    ("catalog check", "--jsonl"): "file-writer",
    ("eval coverage", "--graph"): "file-reader",
    ("eval draft-evals", "--graph"): "file-reader",
    ("content novelty ground", "--header"): "file-reader",
    ("visibility generate", "repo"): "dir-reader",
    ("visibility import-queries", "--write-manifest"): "file-writer",
}

_RUNNABLE_MANIFEST = (
    '{"schema":"repo_manifest.v1","id":"x","source":{"url":"https://example.invalid/x"},"eval_dir":".agent-eval",'
    '"guidance":{"globs":["**/AGENTS.md"]},"image":{"dockerfile":".agent-eval/Dockerfile"},'
    '"entry_points":{"grade":"python3 {eval_dir}/grade.py grade {run_dir}"},"tasks":".agent-eval/tasks"}')

# What a good file of a reader holds when `{}` is refused first: (command, option) -> text.
_DREAM_PLAN = (Path(__file__).parent / "fixtures/artifacts/memory_dream.v1.json").read_text(encoding="utf-8")
# `memory recall` takes a full plan and a scoped one of the same snapshots: the fixture with its brief made scoped.
_SCOPED_PLAN = json.dumps({**json.loads(_DREAM_PLAN), "brief": {**json.loads(_DREAM_PLAN)["brief"], "mode": "scoped"}})

GOOD_CONTENT: dict[tuple[str, str], str | bytes] = {
    ("memory event", "logs"): '{"type":"user","message":{"content":"Task"}}\n',
    ("memory apply", "plan"): _DREAM_PLAN,
    ("memory budget", "logs"): '{"type":"user","message":{"content":"Task"}}\n',
    ("memory rollback", "plan"): _DREAM_PLAN,
    ("memory recall", "full_plan"): _DREAM_PLAN,
    ("memory recall", "scoped_plan"): _SCOPED_PLAN,
    ("memory recall", "cases"): '[{"case": "c1", "prompt": "p", "expected_fact": "f", "expected_output": "o"}]',
    ("memory usage", "logs"): '{"type":"user","message":{"content":"Task"}}\n',
    ("memory dream", "--log"): '{"type":"user","message":{"content":"Task"}}\n',
    ("memory dream", "--protect"): '["MEMORY.md"]',
    ("scan review", "scan"): (Path(__file__).parent / "fixtures/artifacts/choice_scan.v1.json").read_text(encoding="utf-8"),
    ("recheck", "--findings"): (Path(__file__).parent / "fixtures/artifacts/findings.v1.json").read_text(encoding="utf-8"),
    ("scorecard findings", "observations"): '{"product":"fixture","profile":"wheel","component":null,"findings":[]}',
    ("scan choice", "--answer-key"): (Path(__file__).parent / "fixtures/artifacts/answer_key.v1.json").read_text(encoding="utf-8"),
    ("release check", "spec"): '{"schema_version":"release_check_spec.v1","product":"fixture","profile":"wheel"}',
    ("subjects run", "subject"): '[subject]\nid = "x"\nkind = "repo"\nref = "/src/x"\n',
    ("eval check", "--manifest"): _RUNNABLE_MANIFEST,
    ("eval install", "manifest"): '{"product":"Fixture"}',
    ("repo run", "--manifest"): _RUNNABLE_MANIFEST,
    ("repo scan", "--manifest"): '{"schema":"repo_manifest.v1","id":"x","guidance":{"instructions":"all"}}',
    ("eval check", "--suite"): '{"schema":"suite_manifest.v1","id":"s","repos":{"sc":"https://example.invalid/scaffold@'
                               + "a" * 40 + '"},"tasks":[{"id":"t1","repo":"sc"}]}',
    ("repo run", "--suite"): '{"schema":"suite_manifest.v1","id":"s","repos":{"sc":"https://example.invalid/scaffold@'
                             + "a" * 40 + '"},"tasks":[{"id":"t1","repo":"sc"}]}',
    ("eval import", "path"): '{"skill_name":"x","evals":[{"id":1,"prompt":"p","expectations":["e"]}]}',
    ("benchmark batch", "--registry"): '{"products":{"y":{"name":"y"}}}',
    ("benchmark preflight", "--registry"): '{"products":{"y":{"name":"y"}}}',
    ("benchmark run", "--registry"): '{"products":{"y":{"name":"y"}}}',
    ("catalog list", "--registry"): '{"products":{"y":{"name":"y"}}}',
    ("catalog show", "--registry"): '{"products":{"y":{"name":"y"}}}',
    ("catalog intents", "--intents"): '{"domains":{}}',
    ("catalog check", "--upstream-manifest"): '{"schema":"dokimi.upstream.v1","name":"u","skills":[]}',
    ("catalog provenance", "--upstream-manifest"): '{"schema":"dokimi.upstream.v1","name":"u","skills":[]}',
    ("eval questions generate", "--personas"): '{"personas":[]}',
    ("memory diff", "--protect"): "[]",
    ("trace inspect", "traces"): '{"type":"system","subtype":"init","model":"m","tools":["Read"]}\n',
    ("trace prefilter", "sessions"): '{"type":"user","message":{"role":"user","content":"Task"}}\n',
    ("report eval", "--eval"): '{"evaluations": [{"question_id": "q1"}]}',
    ("report generate", "--eval"): '{"evaluations": [{"question_id": "q1"}]}',
    ("report generate", "--questions"): "[]",
    ("content novelty probe", "--atoms"): '{"atoms": []}',
    ("content novelty audit", "--atoms"):
        '{"atoms":[{"id":"a","answer":"yes","span_ids":["s"]}],"spans":[{"id":"s","text":"yes"}]}',
    ("content novelty audit", "--probes"):
        '{"model":"m","runs":[{"atom_id":"a","question":"Q?","probe_kind":"direct",'
        '"arm":"full","response":"yes","verdict":"correct_complete"}]}',
}


def _artifact(name: str) -> str:
    """A file of ``tests/fixtures/artifacts/``: the smallest good file of a reader that checks a shape (#1976)."""
    return (Path(__file__).parent / "fixtures/artifacts" / name).read_text(encoding="utf-8")


def _plugin_run(plugin_set: str, skill_arm: str = "skill") -> str:
    """A judged run for plugin deltas or the named skill required before reading a training snapshot."""
    scores = {"q1": {"baseline": {"aggregate": 60}, skill_arm: {"aggregate": 80}}}
    return json.dumps({
        "schema_version": "arms.v1", "library_name": "x", "model": "m", "provider": "openai", "harness": "agent",
        "judge_model": "j", "judge_provider": "openai", "plugin_set": plugin_set, "plugin_set_id": "sha256:" + hashlib.sha256(plugin_set.encode()).hexdigest(),
        "plugins": [], "arms": ["baseline", skill_arm], "baseline_arm": "baseline", "total_questions": 1,
        "answers": [{"question_id": "q1", "question_text": "t",
                     "arms": {a: {"answer": f"{a} answer", "metrics": {"raw_answer_chars": 9, "final_answer_chars": 9}}
                              for a in ("baseline", skill_arm)}}],
        "evaluations": [{"question_id": "q1", "scores": scores["q1"]}], "cost_summary": {}})


_SCORES_REPLY = json.dumps({"reasoning": "r", **dict.fromkeys(
    ("correctness", "completeness", "specificity", "code_quality", "actionability", "aggregate"), 80)})
_QUESTIONS = _artifact("questions.v1.json")
_ANSWERS = _artifact("answers.v1.json")
_GUIDANCE_MANIFEST = '{"schema":"repo_manifest.v1","id":"x","guidance":{"instructions":"all"}}'


def _long_answers(text: str) -> str:
    """``text``, an ``answers.v1`` file, with every answer repeated to 100 sentences."""
    doc = json.loads(text)
    for row in doc["answers"]:
        for side in ("with_docs", "without_docs"):
            row[side]["answer"] = (row[side]["answer"] + ". ") * 100
    return json.dumps(doc)


_LONG_ANSWERS = _long_answers(_ANSWERS)
_NOVELTY = _artifact("novelty.v1.json")
_ATOMS = _artifact("novelty_atoms.v1.json")
_CELLS = '{"cells":[{"name":"c","model":"m","provider":"openai","harness":"agent"}]}'
_VISIBILITY_SCENARIOS = _artifact("visibility_scenarios.v1.json")
_VISIBILITY_DISCOVERY = _artifact("visibility_discovery.v1.json")
_VISIBILITY_DIGEST = artifact_digest(json.loads(_VISIBILITY_SCENARIOS))
_VISIBILITY_REVIEW = json.dumps({
    **json.loads(_artifact("visibility_review.v1.json").replace('"cluster"', '"cpu-clustering"')),
    "scenarios_sha256": _VISIBILITY_DIGEST,
})
_VISIBILITY_FIT = json.dumps({**json.loads(_VISIBILITY_DISCOVERY), "scenarios_sha256": _VISIBILITY_DIGEST})
_TASK_RUNS = json.loads(_artifact("task_runs.v1.json"))
_VISIBILITY_LINK = dict(product="Demo Library", commit="a" * 40, scenario_tasks={"cpu-clustering": "t0"},
                        task_input_sha256={"t0": "0" * 64})


def _visibility_run(harness: str) -> str:
    return json.dumps({**_TASK_RUNS, "harnesses": [harness], "visibility": _VISIBILITY_LINK,
                       "results": [row for row in _TASK_RUNS["results"] if row["harness"] == harness]})


_VISIBILITY_REQUESTS = "\n".join(
    json.dumps(dict(id=name, query=query, intent_id=name, family="data", capability=name,
                    applicability="supported", constraints=[]))
    for name, query in (("cluster", "How do I cluster data?"), ("sort", "How do I sort data?"))
)
# Appended after the table above, so that no line of it moves (#1976). A key given again here replaces the one above:
# the `{}`-free file of `memory diff --protect` and `report generate --questions` differs from an empty list.
GOOD_CONTENT.update({
    ("skill drift", "spec"): _artifact("skill_drift_spec.v1.json").replace('"install-1.txt"', '"skill/install-1.txt"'),
    ("arms matrix-run", "--questions"): _QUESTIONS,
    ("arms matrix-run", "--matrix-cells"): _CELLS,
    ("arms run", "--questions"): _QUESTIONS,
    ("arms run", "--matrix-cells"): _CELLS,
    ("arms plugin-delta", "--baseline"): _plugin_run("none"),
    ("arms plugin-delta", "--plugin-json"): _plugin_run("caveman"),
    ("catalog routing", "--queries-by-skill"): '{"s":["q"]}',
    ("catalog list", "--intents"): '{"domains":{}}',
    ("catalog show", "--intents"): '{"domains":{}}',
    ("content novelty retest", "--baseline"): _NOVELTY,
    ("content novelty retest", "--retest"): _NOVELTY,
    ("content novelty view", "--novelty"): _NOVELTY,
    ("content novelty view", "--atoms"): _ATOMS,
    ("content novelty ground", "--atoms"): _ATOMS,
    ("content shorten", "--atoms"): '{"atoms": []}',  # an atoms file without `atoms` is refused (#2038)
    ("benchmark run", "--questions-from"): _QUESTIONS,
    ("evaluate", "--questions"): _QUESTIONS,
    ("eval questions analyze", "--questions"): _QUESTIONS,
    ("eval questions review", "--questions"): _QUESTIONS,
    ("eval questions generate", "--topics"): '["t"]',
    ("eval score reference", "--questions"): _QUESTIONS,
    ("eval score checklist", "--questions"): _QUESTIONS,
    ("eval score checklist", "--answers"): _plugin_run("none"),
    ("eval score ragas", "--answers"): _ANSWERS,
    ("eval judge agreement", "--answers"): _plugin_run("none"),
    ("eval judge agreement", "--questions"): _QUESTIONS,
    ("eval judge agreement", "--checklist"): _artifact("checklist.v1.json"),
    ("eval judge agreement", "--pairwise"): _artifact("pairwise.v1.json"),
    ("eval judge agreement", "--validity"): _artifact("judge_validity.v1.json"),
    ("eval leak", "questions"): _artifact("questions.v2.json"),
    ("report generate", "--questions"): _QUESTIONS,
    ("report opportunities", "inputs"): _artifact("repo_static.v1.json"),
    ("memory diff", "--protect"): '["MEMORY.md"]',
    ("trace consistency", "traces"): '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read","input":{"file_path":"a"}}]}}\n',
    ("trace consistency", "--contract"): '{"actions":{"read":{"tool":"Read"}},"rules":[]}',
    ("trace consistency", "--outcomes"): "{}",
    ("repo reach", "--manifest"): _GUIDANCE_MANIFEST,
    ("content novelty ground", "--header"): "int cblas_x(void);\n",
    ("skill propose", "--training"): _plugin_run("none", "skill:s"),
    ("skill propose", "--training-questions"): _QUESTIONS,
    ("skill pilot", "--questions"): '{"schema_version":"questions.v2","questions":[{"id":"q","question":"Task?",'
                                    '"grading":{"checks":[{"type":"judge","criterion":"Names the behavior."}]}}]}',
    ("skill create", "--resume-from"): package_files("dokimi.skills").joinpath("templates", "brief.md")
    .read_text(encoding="utf-8").replace("{{skill_name}}", "x"),
    ("repo reach", "--from"): _artifact("guidance_reach.v1.json"),
    ("eval native-import", "log"):
        '{"eval":{"model":"m"},"samples":[{"id":1,"input":"q","output":{"completion":"a"},"scores":{"match":{"value":"C"}}}]}',
    ("eval coverage", "--graph"): _artifact("need_graph.v1.json"),
    ("eval draft-evals", "--map"): _artifact("coverage_map.v1.json"),
    ("eval draft-evals", "--graph"): _artifact("need_graph.v1.json"),
    ("eval tasks propose", "--graph"): _artifact("need_graph.v1.json"),
    ("eval leak", "--split"): '{"dev":["demo-Q001"],"val":["q_001"],"test":["q_002"]}',
    ("eval leak", "--proposer"): '["demo-Q001"]',
    ("eval judge validate", "--answers"): _LONG_ANSWERS,
    ("eval judge wording", "--answers"): _LONG_ANSWERS,
    ("eval leak", "--lock"): '{"schema_version":"split_lock.v1","assignment":{},"contents":{}}',
    ("eval score reference", "--answers"):
        '{"answers":[{"question_id":"q_001","question_text":"t","without_docs":{"answer":"a","tokens":1}}]}',
    ("visibility generate", "--index"): b"\x0a\x00",  # A SCIP Index with an empty metadata message.
    ("visibility generate", "--query-families"): _artifact("visibility_query_families.v1.json"),
    ("visibility generate", "--user-requests"): '{"id":"cluster","query":"How do I cluster data?"}',
    ("visibility repair-controls", "scenarios"): _VISIBILITY_SCENARIOS,
    ("visibility repair-controls", "--review"): _VISIBILITY_REVIEW,
    ("visibility repair-controls", "--discovery"): _VISIBILITY_FIT,
    ("visibility import-queries", "requests"): _VISIBILITY_REQUESTS,
    ("visibility import-queries", "--reuse-manifest"): _artifact("visibility_split_manifest.v1.json"),
    ("visibility qualify", "--oracle"): _visibility_run("skill"),
    ("visibility qualify", "--negative"): _visibility_run("noskill"),
    ("visibility report", "discovery"): _VISIBILITY_DISCOVERY,
    ("visibility report", "--usage"): _visibility_run("skill"),
    ("visibility review", "scenarios"): _VISIBILITY_SCENARIOS,
    ("visibility review", "--intents"): _artifact("visibility_intents.v1.json").replace('"Demo"', '"Demo Library"'),
    ("visibility run", "scenarios"): _VISIBILITY_SCENARIOS,
    ("visibility usage", "scenarios"): _VISIBILITY_SCENARIOS,
    ("visibility usage", "--instruction-addon"): "Save the clustering output.\n",
})

# Files a good directory of a reader must hold to be accepted: (command, option) -> {file name: text}.
GOOD_TREE: dict[tuple[str, str], dict[str, str]] = {
    ("memory budget", "snapshot"): {"MEMORY.md": "# Memory\n"},
    ("memory ground", "snapshot"): {"MEMORY.md": "# Memory\n"},
    ("memory usage", "snapshot"): {"MEMORY.md": "# Memory\n"},
    ("catalog check", "--upstream"): {"s/SKILL.md": "---\nname: s\n---\nBody\n"},
    ("catalog provenance", "--upstream"): {"s/SKILL.md": "---\nname: s\n---\nBody\n"},
    ("memory ground", "--repo"): {"README.md": "x\n"},
    ("memory apply", "--repo"): {"README.md": "x\n"},
    ("memory dream", "--repo"): {"README.md": "x\n"},
    ("memory dream", "snapshot"): {"MEMORY.md": "# Memory\n"},
    ("eval inspect", "path"): {"task.toml": 'schema_version = "1.0"\n', "instruction.md": "Do it.\n"},
    ("tasks ablate", "--tasks-root"): {"demo/task.toml": "[metadata]\n", "demo/instruction.md": "Do it.\n"},
    ("tasks ablate", "--skill"): {"SKILL.md": "---\nname: skill\ndescription: d\n---\nRule\nControl\n"},
    ("tasks regrade", "--task"): {"task.toml": 'schema_version = "1.0"\n', "instruction.md": "Do it.\n"},
    ("scan replay", "archive"): {"pilot-sklearnex-dokimi-2026-11.md":
        "## A1 — scikit-learn-intelex\n| **All** | 1 | 1 (100%) | 1 (100%) | 1 (100%) | 1 (100%) |\n"},
    ("explore run", "--tasks-root"): {
        "t.yaml": "id: t\nquery: q\nreferences:\n  - path: a.py\nrepo_root: .\n"},
}

_SKILL = {"s/SKILL.md": "---\nname: s\ndescription: d\n---\nBody\n"}
GOOD_TREE.update({
    ("eval draft-evals", "evals"): {"evals.json": '{"skill_name":"x","evals":[{"id":"e1","prompt":"p","expectations":["e"]}]}'},
    ("catalog routing", "catalog"): _SKILL,
    ("eval leak", "skill"): {"SKILL.md": _SKILL["s/SKILL.md"]},
    ("catalog check", "--root"): _SKILL,
    ("catalog novelty", "root"): _SKILL,
    ("skill pilot", "--skill"): {"SKILL.md": _SKILL["s/SKILL.md"]},
    ("skill propose", "skill"): {"SKILL.md": _SKILL["s/SKILL.md"]},
    ("skill drift", "--skill"): {
        "SKILL.md": "Use the example/server image.\n",
        "install-1.txt": "Pull example/server.\n",
    },
    ("skill routing", "artifact"): {"SKILL.md": _SKILL["s/SKILL.md"]},
    ("skill sensitivity", "artifact"): {"SKILL.md": _SKILL["s/SKILL.md"]},
    ("repo security", "batch"): {"c/result.json": '{"task":"t","arm":"guidance:none","model":"m"}'},
    ("benchmark preflight", "--questions-root"): {"y_golden.json": _QUESTIONS},
    ("eval graph", "skill"): {"SKILL.md": _SKILL["s/SKILL.md"]},
    ("visibility generate", "--documents"): {"README.md": "# Clustering\n\nCluster data on a CPU.\n"},
    ("visibility generate", "repo"): {"README.md": "# Clustering\n\nCluster data on a CPU.\n"},
    ("visibility usage", "--tasks-root"): {
        "demo-lib-cluster/task.toml": 'version = "1.0"\n',
        "demo-lib-cluster/instruction.md": "Cluster the data.\n",
    },
})

# A reader the command refuses unless its name ends so: the good file and every bad one carry the suffix (#1961).
SUFFIXES: dict[tuple[str, str], str] = {
    ("subjects run", "subject"): ".toml",
    ("eval import", "path"): ".json",
}

# A reader the command takes as a path inside the repository, given relative to the working directory, which is the
# repository (`WHEN_TESTING` gives `.` for its source): an absolute path is refused first as leaving it (#1961).
IN_TREE: set[tuple[str, str]] = {
    ("eval check", "--manifest"),
    ("eval check", "--suite"),
    ("repo run", "--manifest"),
    ("repo run", "--suite"),
    ("repo scan", "--manifest"),
    ("repo reach", "--manifest"),
}

# Words given only while the parameter is under test, to get past what refuses first: (command, parameter) -> {option
# or operand: argv words, None for its good value, False to omit it}. Some cases bypass docker (#1961).
_SOURCE_HERE: dict[str, list[str] | None] = {"source": ["."]}
_RUN_FILLERS: dict[str, list[str] | None] = {"--arm": ["guidance:none"], "--bin": [sys.executable]}
WHEN_TESTING: dict[tuple[str, str], dict[str, list[str] | None | Literal[False]]] = {
    ("repo scan", "--manifest"): _SOURCE_HERE,
    ("eval check", "--manifest"): _SOURCE_HERE,
    ("eval check", "--suite"): {**_SOURCE_HERE, "--manifest": None},
    ("repo run", "--manifest"): {**_SOURCE_HERE, **_RUN_FILLERS},
    ("repo run", "--suite"): {**_SOURCE_HERE, **_RUN_FILLERS, "--manifest": None},
    **{("repo run", name): {**_SOURCE_HERE, **_RUN_FILLERS} for name in ("--harness", "--manifest-file")},
    ("repo run", "source"): _RUN_FILLERS,
    ("catalog check", "--jsonl"): {"--per-skill": []},
    ("catalog list", "--subjects-root"): {"--kind": ["subject"]},
    ("catalog list", "--intents"): {"--domain": ["x"]},
    ("catalog provenance", "--root"): {"--upstream-manifest": None},
    ("eval leak", "--lock"): {"--split": None},
    ("arms run", "--resume-from"): {"--matrix-cells": None},
    ("skill create", "--resume-from"): {"--json": []},
    ("skill pilot", "--out-dir"): {"--execute": [], "--max-usd": ["1"]},
    ("eval leak", "--proposer"): {"--split": None},
    ("eval judge agreement", "--questions"): {"--grounded": []},
    ("eval tasks list", "--repo-root"): {"--format": ["localization"]},
    **{("repo reach", name): {**_SOURCE_HERE, "--model": ["m"]}
       for name in ("--manifest", "--manifest-file", "--harness", "--work-dir", "--cache-dir", "source")},
    ("content novelty ground", "--header"): {"--prefix": ["cblas_"]},
    ("content novelty ground", "--shared-lib"): {"--prefix": ["cblas_"]},
    ("visibility generate", "--index"): {"repo": None, "--revision": ["HEAD"]},
    ("visibility generate", "--query-families"): {"--documents": None},
    ("visibility generate", "--user-requests"): {"--documents": None, "--evidence-only": False},
    ("visibility generate", "--out"): {"--documents": None},
}
# Commands that open their source `.` as a git repository: the working directory is one, holding the eval tree of
# `_RUNNABLE_MANIFEST` (#1961).
GIT_ROOT = {"eval check", "repo run"}
ROOT_FILES = {".agent-eval/Dockerfile": "FROM scratch\n", ".agent-eval/grade.py": "", ".agent-eval/tasks/.keep": ""}

# Directory readers whose good value is a git checkout with one commit of its `GOOD_TREE` files (#1961).
GIT_DIRS: set[tuple[str, str]] = {
    ("catalog check", "--upstream"),
    ("catalog provenance", "--upstream"),
    ("memory ground", "--repo"),
    ("memory apply", "--repo"),
    ("memory dream", "--repo"),
    ("visibility generate", "repo"),
}

# Additional entries live in tests/cli_fault_fixtures.py to keep this file within its length cap.
cli_fault_fixtures.extend(GOOD_CONTENT, GOOD_TREE, WHEN_TESTING, IN_TREE, FILLERS, GIT_DIRS, ROLES)

# Any row added, deleted or swapped changes this count or digest (#1294), so review sees it; a row is added only for a
# case that a better good value made the contract reach (#1976), never to excuse a new failure.
ALLOWLIST_ROWS = 32
ALLOWLIST_DIGEST = "592b69c6970b"

# Commands whose input refusals are not all exit 2 (docs/quickstart.md, "Exit codes"): they may also exit 1.
OWN_CODES: dict[str, frozenset[int]] = {
    "repo run": frozenset({1, 2}),
    "eval check": frozenset({1, 2}),
}

# Parameters whose help confines them to a root: they also get `..`, absolute and out-of-root paths.
CONFINED: set[tuple[str, str]] = {
    ("catalog check", "--tasks-subdir"),
}

# Commands the docs name most often: they must keep a reached path parameter.
DOCUMENTED = ("catalog check", "eval native-import", "repo report", "repo scan", "report summary", "skill check")

_ISOLATED_ENV_DROP = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.I)
_NAME_WORDS = {"path", "paths", "file", "files", "dir", "dirs", "directory", "root", "out", "output",
               "md", "json", "log", "logs", "checkout", "folder", "traces"}
_HELP_PATH = re.compile(r"\b(file|files|path|paths|dir|directory|directories|folder|checkout|json|jsonl)\b", re.I)
_DIR_WORDS = {"dir", "dirs", "directory", "root", "folder", "checkout", "source"}
_WRITER_WORDS = {"out", "output", "save", "dest", "destination"}
_STRUCTURED = re.compile(r"json|ya?ml|toml", re.I)


@dataclass(frozen=True)
class Param:
    """One path parameter: ``command`` (``"repo scan"``), ``name`` (the option, or the operand's dest)."""

    command: str
    name: str
    positional: bool
    role: str  # file-reader | dir-reader | file-writer | dir-writer
    structured: bool
    confined: bool


@dataclass(frozen=True)
class Case:
    """One bad path given to one parameter. ``fault`` names the kind (``missing``, ``unreadable`` ...)."""

    param: Param
    fault: str
    refuse: bool  # the command must refuse it (exit 2); otherwise it may accept it, but not crash

    @property
    def id(self) -> str:
        return f"{self.param.command} | {self.param.name} | {self.fault}"


@dataclass
class Result:
    code: int
    out: str
    err: str
    calls: int
    left: list[str]
    path: str = ""  # the value the parameter under test was given, as typed


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z]+", text.lower()) if t}


def _leaves(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], argparse.ArgumentParser]]:
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        yield path, parser
    for sub in subs:
        for name, child in sorted(sub.choices.items()):
            yield from _leaves(child, (*path, name))


def _name(action: argparse.Action) -> str:
    return action.option_strings[0] if action.option_strings else action.dest


_FILE_SUFFIXES = {".yaml", ".yml", ".json", ".jsonl", ".md", ".toml", ".txt"}


def _path_default(default: object) -> bool:
    """A default such as ``benchmarks/spec.v1.yaml``: a string with a directory part and a file suffix."""
    return isinstance(default, str) and "/" in default and Path(default).suffix in _FILE_SUFFIXES


def _name_words(action: argparse.Action) -> set[str]:
    """The words of every spelling of the option (``-o`` and ``--out``), or of the operand's name."""
    return _tokens(" ".join(action.option_strings or [action.dest]).replace("-", " ").replace("_", " "))


def _is_path(command: str, action: argparse.Action) -> bool:
    if isinstance(action, (argparse._HelpAction, argparse._VersionAction)) or action.nargs == 0:
        return False
    if action.choices is not None or (command, _name(action)) in NOT_PATHS:
        return False
    if (command, _name(action)) in PATHS or _path_default(action.default):
        return True
    if action.type in (int, float) or getattr(action.type, "__name__", "") in {"positive_int", "float", "int"}:
        return False
    # `baseline:NAME|FILE` is a path when one of its alternatives is.
    metavars = {part.upper() for part in str(action.metavar).split("|")}
    if action.type is Path or metavars & {"FILE", "PATH", "DIR", "DIRECTORY", "DIR...", "JSON", "YAML", "TOML", "JSONL"}:
        return True
    if _name_words(action) & _NAME_WORDS:
        return True
    return bool(_HELP_PATH.search(action.help or ""))


def _param(command: str, action: argparse.Action) -> Param:
    name = _name(action)
    words = _name_words(action)
    text = " ".join(map(str, (action.help, action.metavar, action.default)))
    help_ = (action.help or "").lower()
    writer = bool(words & _WRITER_WORDS) or bool(re.match(r"\s*(write|save|output)s?\b", help_)) or "written" in help_
    directory = bool(words & _DIR_WORDS) or str(action.metavar).upper().startswith("DIR") or (
        "director" in help_ and "file" not in help_)
    kind = "dir" if directory else "file"
    role = ROLES.get((command, name), f"{kind}-{'writer' if writer else 'reader'}")
    kind = role.split("-")[0]
    return Param(command, name, not action.option_strings, role,
                 bool(_STRUCTURED.search(text + " " + name)) and kind == "file" and not writer,
                 (command, name) in CONFINED)


@cache
def _parser() -> argparse.ArgumentParser:
    """The parser tree, built once for the harness and for ``cli.main`` (through ``run()``).

    A parse writes only per-parse state on it (``_LeafParser._json_argv``), set before it is read.
    """
    return cli.build_parser()


def path_params() -> dict[str, list[Param]]:
    """Every path parameter of every command, from ``cli.build_parser()``: ``{"repo scan": [Param, ...]}``."""
    found: dict[str, list[Param]] = {}
    for path, leaf in _leaves(_parser()):
        command = " ".join(path)
        params = [_param(command, a) for a in leaf._actions if _is_path(command, a)]
        if params:
            found[command] = params
    return found


_path_params = cache(path_params)


def _leaf(command: str) -> argparse.ArgumentParser:
    return next(leaf for path, leaf in _leaves(_parser()) if " ".join(path) == command)


def commands() -> set[str]:
    """Every leaf command of the parser tree."""
    return {" ".join(p) for p, _ in _leaves(_parser())}


def options_of(command: str) -> set[str]:
    """The option strings and operand names of one leaf command."""
    return {s for a in _leaf(command)._actions for s in (a.option_strings or [a.dest])}


def _platform_notes() -> tuple[bool, bool]:
    """Whether a mode 000 file refuses a read here, and whether symlinks can be made."""
    base = Path(tempfile.mkdtemp(prefix="dokimi-faults-probe-"))
    try:
        probe = base / "p"
        probe.write_text("x", encoding="utf-8")
        probe.chmod(0)
        try:
            probe.read_text(encoding="utf-8")
            modes = False
        except OSError:
            modes = True
        probe.chmod(0o600)
        try:
            (base / "l").symlink_to(probe)
            links = True
        except (OSError, NotImplementedError):
            links = False
        return modes, links
    finally:
        shutil.rmtree(base, ignore_errors=True)


MODES_ENFORCED, SYMLINKS_WORK = _platform_notes()

_CONTENT = {
    "empty": (b"", True),
    "invalid-utf8": (b"\xff\xfe\x00{", True),
    "truncated-json": (b'{"a": [1, 2', True),
    "json-list": (b"[]", False),
    "json-null": (b"null", False),
    "json-string": (b'"text"', False),
}

# The faults that put a bad file under a parameter that reads it; a case of one that the command answers as it answers
# the good value never read its file (#1976).
CONTENT_FAULTS = frozenset({*_CONTENT, "unreadable"})


def cases(param: Param) -> list[Case]:
    """The bad paths ``param`` gets, by its role (``#1294``)."""
    reader = param.role.endswith("reader")
    kind = param.role.split("-")[0]
    out: list[Case] = []

    def add(fault: str, refuse: bool = True) -> None:
        out.append(Case(param, fault, refuse))

    if reader:
        add("missing")
        add("directory" if kind == "file" else "not-a-directory")
        add("unreadable")
        add("dangling-link")
        if param.confined or kind == "file":
            add("link-out-of-root", param.confined)
            add("dotdot", param.confined)
            add("absolute", param.confined)
        if param.structured:
            for fault, (_, refuse) in _CONTENT.items():
                add(fault, refuse)
    else:
        add("directory" if kind == "file" else "not-a-directory")
        add("unwritable-parent")
        if param.confined:
            add("link-out-of-root")
            add("dotdot")
            add("absolute")
    return [c for c in out if _applicable(c)]


def _applicable(case: Case) -> bool:
    """A case needing mode bits or symlinks is dropped where the platform does not honour them."""
    if case.fault in {"unreadable", "unwritable-parent"} and not MODES_ENFORCED:
        return False
    return not (case.fault in {"dangling-link", "link-out-of-root"} and not SYMLINKS_WORK)


# ---- Running a command ---------------------------------------------------------------------------


def _snapshot(*roots: Path) -> set[str]:
    seen: set[str] = set()
    for root in roots:
        for here, dirs, files in os.walk(root, onerror=lambda _e: None):
            seen.update(os.path.join(here, n) for n in (*dirs, *files))
    return seen


def _file_name(param: Param) -> str:
    """The name of the good file of a reader, which every bad file of a file reader keeps in the directory `bad` (#2057).

    A command that writes a report beside its input names it after the input (`answers_crossjudge.json`), so a bad file
    that had another name would answer differently without the command having read it.
    """
    key = param.command, param.name
    if key == ("skill create", "--resume-from"):
        return "brief.md"
    return re.sub(r"\W+", "_", param.name).strip("_") + SUFFIXES.get(key, "")


def _bad_path(param: Param, root: Path) -> Path:
    """Where the bad value of ``param`` is made: the good file's name in `bad` for a file reader, `bad` otherwise."""
    if param.role == "file-reader":
        (root / "bad").mkdir(exist_ok=True)
        return root / "bad" / _file_name(param)
    return root / ("bad" + SUFFIXES.get((param.command, param.name), ""))


def _good_value(param: Param, root: Path) -> str:
    """A value that reads (or writes) fine: a ``{}`` JSON file, an empty directory, a fresh output path."""
    stem = re.sub(r"\W+", "_", param.name).strip("_")
    kind, role = param.role.split("-")
    if role == "reader":
        target = root / "good" / _file_name(param)
        if kind == "dir":
            target.mkdir(parents=True, exist_ok=True)
            for name, text in GOOD_TREE.get((param.command, param.name), {}).items():
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                (target / name).write_text(text, encoding="utf-8")
            if (param.command, param.name) in GIT_DIRS:
                _commit(target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_good_content(target, param)
        return _typed(param, str(target), root)
    (root / "good").mkdir(parents=True, exist_ok=True)
    return str(root / "good" / f"{stem}_out")


def _write_good_content(path: Path, param: Param) -> None:
    content = GOOD_CONTENT.get((param.command, param.name), "{}")
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    if (param.command, param.name) in cli_fault_fixtures.EXECUTABLE:
        path.chmod(0o700)


def _commit(target: Path) -> None:
    """Make ``target`` a git checkout with one commit of what it holds."""
    git = shutil.which("git")
    if not git:
        return
    identity = ["-c", "user.name=x", "-c", "user.email=x@example.invalid", "-c", "commit.gpgsign=false"]
    for words in (["init", "-q"], ["add", "-A"], [*identity, "commit", "-q", "-m", "x"]):
        subprocess.run([git, "-C", str(target), *words], check=True, capture_output=True, env=_git_env())


def _git_env() -> dict[str, str]:
    """The environment without any ``GIT_*`` variable, so a fixture's git never reaches another checkout's repository or index."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _typed(param: Param, value: str, root: Path) -> str:
    """``value`` as it is typed: relative to the working directory for an `IN_TREE` parameter."""
    if (param.command, param.name) in IN_TREE and value.startswith(str(root) + os.sep):
        value = os.path.relpath(value, root)
    return value + cli_fault_fixtures.TYPED_SUFFIX.get((param.command, param.name), "")


def _outside(fault: str, param: Param, root: Path, outside: Path) -> str:
    """A path that leads out of ``root`` to a valid target: a link, a `..` path or an absolute one."""
    kind = param.role.split("-")[0]
    target = outside / ("t" if kind == "dir" else _file_name(param))
    if kind == "dir":
        target.mkdir()
    else:
        _write_good_content(target, param)
    if fault == "link-out-of-root":
        link = _bad_path(param, root)
        link.symlink_to(target)
        return _typed(param, str(link), root)
    return os.path.join("..", outside.name, target.name) if fault == "dotdot" else str(target)


def _bad_value(case: Case, root: Path, outside: Path) -> str:
    """Build the bad path under ``root`` (the working directory) or ``outside`` it, and return it as typed."""
    fault, kind = case.fault, case.param.role.split("-")[0]
    bad = _bad_path(case.param, root)
    if fault in {"link-out-of-root", "dotdot", "absolute"}:
        return _outside(fault, case.param, root, outside)
    if fault == "directory":
        bad.mkdir()
    elif fault == "not-a-directory":
        bad.write_text("x", encoding="utf-8")
    elif fault == "unreadable":
        if kind == "dir":
            bad.mkdir()
            (bad / "x").write_text("{}", encoding="utf-8")
        else:
            bad.write_text("{}", encoding="utf-8")
        bad.chmod(0)
    elif fault == "dangling-link":
        bad.symlink_to(root / "nothing-here")
    elif fault == "unwritable-parent":
        bad = root / "ro" / "child"
        bad.parent.mkdir()
        bad.parent.chmod(0o500)
    elif fault != "missing":  # a content fault
        bad.write_bytes(_CONTENT[fault][0])
    return _typed(case.param, str(bad), root)


def _filler(command: str, action: argparse.Action, params: dict[str, Param], root: Path) -> list[str]:
    """The words that satisfy a required argument the case is not about."""
    name = _name(action)
    if (command, name) in FILLERS:
        return list(FILLERS[(command, name)])
    if name in params:
        return [_good_value(params[name], root)]
    if action.choices:
        return [str(next(iter(action.choices)))]
    if action.nargs == 0:
        return []
    if action.type in (int, float) or getattr(action.type, "__name__", "") in {"positive_int", "float", "int"}:
        return ["1"]
    return ["x"]


def _argv(command: str, target: Param | None, value: str | None, root: Path) -> list[str]:
    """``command`` with every required argument filled; ``target`` gets ``value``."""
    params = {p.name: p for p in _path_params().get(command, [])}
    options: list[str] = []
    operands: list[str] = []
    given = WHEN_TESTING.get((command, target.name), {}) if target else {}
    for action in _leaf(command)._actions:
        if isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
            continue
        name = _name(action)
        is_target = target is not None and name == target.name
        if not is_target and given.get(name) is False:
            continue
        required = action.required if action.option_strings else action.nargs not in ("?", "*")
        if not (required or is_target or name in given or (command, name) in FILLERS or (command, name) in ALWAYS_GIVEN):
            continue
        if is_target:
            words = [str(value)]
        elif name in given:
            words = [_good_value(params[name], root)] if given[name] is None else list(given[name] or [])
        else:
            words = _filler(command, action, params, root)
        if action.option_strings:
            options.extend([action.option_strings[0], *words])
        else:
            operands.extend(words)
    return [*command.split(), *options, *operands]


def run(command: str, case: Case | None, param: Param | None = None) -> Result:
    """Run ``command`` in-process as ``cli.main`` runs it: offline, a recording fake for every model call.

    ``case`` is the bad path to give ``param`` (the case's own parameter by default); with no case,
    ``param`` gets a good value. Provider keys are unset, ``PATH`` holds only ``git``, and the working
    directory, ``HOME`` and a sibling directory are snapshotted to see what a refusal leaves behind.
    """
    param = param or (case.param if case else None)
    base = Path(tempfile.mkdtemp(prefix="dokimi-faults-"))
    root, outside, home, tools = base / "root", base / "outside", base / "home", base / "bin"
    for d in (root, outside, home, tools):
        d.mkdir()
    git = shutil.which("git")
    response = {
        "visibility run": "[]",
        "visibility generate": '[{"request_id":"cluster","applicability":"unknown",'
                               '"reason":"Unconfirmed","evidence_refs":[]}]',
        "visibility review": '{"intent_id":"cluster","realistic":true,"grounded":true,'
                             '"valid_control":true,"measurable_usage":true,"reason":"Same task"}',
        "eval score checklist": "YES",
        "eval judge wording": _SCORES_REPLY,
        "eval score panel": _SCORES_REPLY,
        "eval score pointwise": _SCORES_REPLY,
    }.get(command, cli_fault_fixtures.RESPONSES.get(command, "{}"))
    adapter = llm.FakeAdapter(respond=lambda _request: response)
    try:
        if git:
            try:
                (tools / "git").symlink_to(git)
            except (OSError, NotImplementedError):  # no symlink privilege: a copy of the executable serves
                shutil.copy2(git, tools / Path(git).name)
        cli_fault_fixtures.add_tools(command, tools)
        if git and command in GIT_ROOT and param and (command, param.name) in WHEN_TESTING:
            subprocess.run([git, "init", "-q", str(root)], check=True, capture_output=True, env=_git_env())
            for name, text in ROOT_FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
        value = _bad_value(case, root, outside) if case else (_good_value(param, root) if param else None)
        argv = _argv(command, param, value, root)
        before = _snapshot(base)
        with pytest.MonkeyPatch.context() as patch:
            # GIT_CONFIG_COUNT without the GIT_CONFIG_KEY_<n> dropped above makes every git call exit 128, and GIT_DIR or GIT_INDEX_FILE points git at another checkout: drop every GIT_*.
            for key in [k for k in os.environ if _ISOLATED_ENV_DROP.search(k) or k.startswith("GIT_")]:
                patch.delenv(key)
            patch.delenv("DOKIMI_RESPONSE_CACHE", raising=False)  # a cached reply hides the request and lands outside
            patch.setenv("PATH", str(tools))
            patch.setenv("HOME", str(home))
            patch.setenv("USERPROFILE", str(home))
            patch.setenv("DOKIMI_RUNS_DIR", str(root / "results"))
            patch.chdir(root)
            patch.setattr(sys, "argv", ["dokimi", *argv])
            patch.setattr(cli, "build_parser", _parser)  # a parse writes only _json_argv, set before it is read
            with llm.use_adapter(adapter), refusal() as outcome:
                handler = logging.StreamHandler(sys.stderr)  # warnings reach stderr as they do outside pytest
                handler.setLevel(logging.WARNING)
                logging.getLogger().addHandler(handler)
                try:
                    cli.main()
                finally:
                    logging.getLogger().removeHandler(handler)
        left = sorted(os.path.relpath(p, base) for p in _snapshot(base) - before)
        return Result(outcome.code, outcome.out, outcome.err, len(adapter.requests), left, value or "")
    finally:
        for here, dirs, _files in os.walk(base):
            for name in dirs:
                try:
                    os.chmod(os.path.join(here, name), 0o700)
                except OSError:
                    pass
        shutil.rmtree(base, ignore_errors=True)


def fault_of(case: Case, result: Result) -> str:
    """What broke the contract, or "" when the command held to it."""
    allowed = {2} | set(OWN_CODES.get(case.param.command, ()))
    if "Traceback (most recent call last)" in result.err or result.code == 5:
        last = [ln for ln in result.err.strip().splitlines() if ln.strip()]
        return f"exit {result.code} with a traceback ({last[-1][:90] if last else 'no message'})"
    if result.code == 0 and not case.refuse:
        return ""
    if result.code == 0:
        return "exit 0" + ("" if result.err.strip() else ", nothing on stderr")
    if result.code not in allowed and case.refuse:
        return f"exit {result.code}" + (" after a model call" if result.calls else "")
    if result.calls and case.refuse:
        return "a model call before the refusal"
    if result.left:
        return f"exit {result.code} but leaves {result.left[0]} behind"
    return ""
