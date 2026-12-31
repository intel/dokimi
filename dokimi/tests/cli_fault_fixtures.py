# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Good values, fillers and missing arguments for the CLI bad-path contract.

``tests/cli_faults.py`` applies them to its tables with :func:`extend` after building the base tables, and
reads :data:`RESPONSES`, :data:`EXECUTABLE`, :data:`TYPED_SUFFIX` and :func:`add_tools` while it runs a command.
"""

from __future__ import annotations

import json
from pathlib import Path

from dokimi.digest import digest_text

_TESTS = Path(__file__).parent

# `eval tasks generate` reads --threads only with `--from replay` and --prs only with `--from prs`, and refuses any
# other flag of a source it does not read.
_FROM_REPLAY: dict[str, list[str] | None] = {"--from": ["replay"], "--threads": None}
_SOURCE_HERE: dict[str, list[str] | None] = {"source": ["."]}
PATH_PREFIXES = {("tools optimize-batch", "--candidate-arm"): ("candidate",)}


def _tool_batch() -> dict[str, str]:
    files = {}
    for arm in ("baseline", "candidate"):
        for family in ("training", "holdout"):
            cell = f"{arm}-{family}"
            files[f"{cell}/result.json"] = json.dumps({
                "arm": arm, "harness": "codex", "task": family, "family": family, "rep": 1, "model": "m",
                "score_task": False, "grade": {"success": True, "status": "graded", "score": None},
                "agent": {"timed_out": False, "over_budget": False, "is_error": False, "cost_usd": 0, "num_turns": 1},
            })
            files[f"{cell}/events.jsonl"] = '{"kind":"command","text":"catalog compact","rc":0}\n'
    return files

# The model reply of a command whose answer to the good file shows only after a usable reply (`{}` otherwise).
RESPONSES: dict[str, str] = {
    "eval score reference": "YES",
    "memory dream": '{"operations":[{"op":"archive","path":"notes.md","reason":"r"}]}',
}
# A good file the command runs as a program.
EXECUTABLE: set[tuple[str, str]] = {("skill propose", "--skillopt-python")}
# What is typed after the path: `repo fetch` takes a source pinned to a revision.
TYPED_SUFFIX: dict[tuple[str, str], str] = {("repo fetch", "source"): "@HEAD"}
# Programs a command runs on its input, put on PATH beside git. This `nm` fails on a file it cannot read, as nm does.
_TOOLS: dict[str, dict[str, str]] = {
    "content novelty ground": {"nm": '#!/bin/sh\nfor last; do :; done\n[ -r "$last" ] || exit 1\n'
                                     'echo "0000000000000000 T cblas_x"\n'},
}
_SKILL_MD = "---\nname: s\ndescription: d\n---\nBody\n"
# `delivery release` reads the three files before it needs a container: a policy with no required check is refused.
_DELIVERY = {
    "--manifest": {"profile": "p", "version": "1", "platform": "linux/amd64", "image": "i",
                   "artifact": {"sha256": "a"}, "docs": {"sha256": "d"}},
    "--tasks": {"tasks": {}},
    "--policy": {"version": "1", "profiles": {"p": {"required": []}}},
}


def add_tools(command: str, tools: Path) -> None:
    """Write the programs of ``command`` into the directory that is its ``PATH``."""
    for name, script in _TOOLS.get(command, {}).items():
        (tools / name).write_text(script, encoding="utf-8")
        (tools / name).chmod(0o700)


def _artifact(name: str) -> str:
    return (_TESTS / "fixtures/artifacts" / name).read_text(encoding="utf-8")


def _recheckable() -> str:
    """A finding with an evidence selector, a recorded agent session and a retest the harness's PATH can run."""
    report = json.loads(_artifact("findings.v1.json"))
    finding = report["findings"][0]
    finding.update(selector={"kind": "agent_run", "task": "t", "arm": "base", "check": "c"}, retest=["git", "--version"])
    finding["scope"]["sessions"] = ["t/codex/m/base/1"]
    return json.dumps(report)


def _trained(run: str) -> str:
    """``run``, a judged arms.v1 artifact, with a complete answer of the exact skill that failed its question."""
    doc = json.loads(run)
    metadata = {"arm_kind": "skill", "skill_truncated": False,
                "skill_context_sha256": digest_text("# Skill: s\nd\n\nBody")}
    doc["answers"][0]["arms"]["skill:s"].update(truncated=False, metadata=metadata)
    doc["evaluations"][0]["scores"]["skill:s"]["aggregate"] = 10
    return json.dumps(doc)


def extend(good_content: dict, good_tree: dict, when_testing: dict, in_tree: set, fillers: dict,
           git_dirs: set, roles: dict) -> None:
    """Add the entries to the tables of ``tests/cli_faults.py``."""
    study = _artifact("tool_study.v1.json")
    graph = _artifact("tool_interface.v1.json")
    candidate = study.replace('"stock"', '"candidate"')
    good_content.update({
        ("tools inspect", "--mcp"): '{"tools":[]}',
        ("tools handoffs", "--trace"): '{"type":"assistant","message":{"content":[]}}',
        ("tools routing", "--suite"): _artifact("routing_study.v1.json"),
        ("tools routing", "--baseline"): _artifact("routing_study.v1.json").replace('"stock"', '"base"'),
        ("tools optimize", "--baseline"): study,
        ("tools replay-names", "--baseline"): graph,
        ("tools replay-names", "--candidate"): graph,
        ("tools optimize", "--candidate"): candidate,
        ("tools compare", "--baseline"): study,
        ("tools compare", "--candidate"): candidate,
        ("tools collect", "--graph"): graph,
        ("tools variants", "--suite"): study,
        ("tools variants", "--graph"): graph,
        ("tools optimize-batch", "--graph"): graph,
        ("tools optimize-batch", "--candidate-arm"): graph,
        ("eval tasks generate", "--threads"): '[{"number": 1, "reviewThreads": []}]',
        ("eval tasks generate", "--prs"): '[{"number": 1, "mergeCommit": null}]',
        ("scorecard import-sandbox", "scan"):
            '{"scanner_version":"0.4.1","product":"Fixture","date":"2026-12-14",'
            '"profiles":["wheel"],"profile_meta":{},"checks":[]}',
        ("scorecard import-sandbox", "manifest"): '{"product":"Fixture","profiles":[{"id":"wheel"}]}',
        **{("delivery release", name): json.dumps(doc) for name, doc in _DELIVERY.items()},
        ("recheck", "--findings"): _recheckable(),
        ("recheck", "--answer-key"): _artifact("answer_key.v1.json"),
        ("skill propose", "--skillopt-python"): "#!/bin/sh\necho '{}'\n",
        ("skill propose", "--training"): _trained(good_content[("skill propose", "--training")]),
        ("eval leak", "--proposer"): '["q_002"]',
        **{("skill propose", name): _artifact("questions.v1.json")
           for name in ("--train-questions", "--validation-questions", "--holdout-questions")},
        ("eval score reference", "--questions"):
            '{"schema_version":"questions.v2","questions":[{"id":"q_001","question":"t",'
            '"grading":{"checks":[{"type":"judge","criterion":"Names it."}]}}]}',
        ("repo compare", "--ledger"): '{"schema_version":"repo_ledger.v1","rules":[{"id":"r","hypothesis":"h",'
                                      '"arm":"y","cases":["t"],"reviewed":"2026-12-01"}]}',
        ("memory dream", "--protect"): '["notes.md"]',
        # A persona, so the topics are asked about: with none, any topics file gives no question.
        ("eval questions generate", "--personas"): '{"personas":[{"id":"p","name":"P","skill_level":"beginner"}]}',
    })
    batch = _tool_batch()
    for command in ("tools collect", "tools optimize-batch"):
        good_tree[(command, "directory")] = batch
        fillers[(command, "--arm")] = ["baseline"]
    for command in ("tools collect", "tools variants", "tools optimize-batch"):
        fillers[(command, "--operation")] = ["compact"]
    fillers[("tools optimize-batch", "--holdout-family")] = ["holdout"]
    cell = {"task": "t", "arm": "x", "model": "m", "rep": 1, "score_task": False,
            "grade": {"status": "graded", "pass": True, "success": True, "score": None, "reasons": []},
            "agent": {"cost_usd": 0.1, "num_turns": 1, "timed_out": False, "is_error": False, "rc": None,
                      "over_budget": False, "network": "none"}}
    good_tree.update({
        ("repo compare", "batch_dirs"): {"t__x__m__r1/meta.json": "{}", "t__x__m__r1/result.json": json.dumps(cell)},
        ("subjects run", "--tasks-root"): {"t/task.toml": 'schema_version = "1.0"\n', "t/instruction.md": "Do it.\n"},
        ("repo fetch", "source"): {"README.md": "x\n"},
        # Printed by the command arm below: it cites itself only when the arm ran in this tree.
        ("explore run", "--repo-root"): {"a.py": "<final_answer>\na.py:1\n</final_answer>\n"},
        ("docs check", "--root"): {"README.md": "x\n"},
        ("skill routing", "--keep-copies-under"): {"s/SKILL.md": _SKILL_MD},
        ("skill sensitivity", "--keep-copies-under"): {"s/SKILL.md": _SKILL_MD},
        ("catalog routing", "--keep-copies-under"): {"s/SKILL.md": _SKILL_MD},
        ("eval skill-coverage", "skill"): {"SKILL.md": _SKILL_MD},
    })
    good_tree[("memory dream", "snapshot")] = {**good_tree[("memory dream", "snapshot")], "notes.md": "A note.\n"}
    git_dirs.add(("repo fetch", "source"))
    roles[("scorecard build", "--pilot")] = "dir-reader"  # the pilot archive is a directory
    fillers[("scorecard import-sandbox", "--profile")] = ["wheel"]
    good_content[("trace consistency", "--outcomes")] = '{"traces": true}'
    live = {"--dry-run": False}
    judged = {**live, "--judge": ["openai/x"]}
    subject = {"subject": [str(_TESTS / "fixtures/cli_fault_subject.toml")]}
    against = {"--against": ["."]}
    search = {"--engine": ["gepa"], "--product": ["x"], "--answerer": ["openai/x"],
              "--training": False, "--skillopt-python": False}
    holdout = {"--product": ["x"], "--answerer": ["openai/x"]}
    when_testing.update({
        ("eval tasks generate", "--threads"): {"--from": ["replay"]},
        ("eval tasks generate", "--prs"): {"--from": ["prs"]},
        ("eval tasks generate", "--manifest"): {**_SOURCE_HERE, **_FROM_REPLAY},
        **{("eval tasks generate", name): _FROM_REPLAY
           for name in ("--manifest-file", "--prompt-file", "--cache-dir", "source")},
        ("recheck", "--evidence"): live,
        ("recheck", "--release-spec"): live,
        ("recheck", "--cwd"): live,
        ("recheck", "--answer-key"): judged,
        ("recheck", "--notes"): {**judged, "--answer-key": None},
        ("recheck", "--tasks"): {**live, "--out-dir": None},
        ("subjects run", "--novelty-artifact"): subject,
        ("subjects run", "--tasks-root"): {**subject, "--work-harnesses": ["codex"]},
        ("skill propose", "--train-questions"): {**search, "--validation-questions": None},
        ("skill propose", "--validation-questions"): {**search, "--train-questions": None},
        ("skill propose", "--holdout-questions"): holdout,
        ("skill routing", "--keep-copies-under"): against,
        ("skill sensitivity", "--keep-copies-under"): against,
        ("catalog routing", "--keep-copies-under"): {"catalog": ["."]},
        ("scorecard build", "--pilot"): {"--profile": ["sklearnex"], "product": False},
        ("docs check", "--root"): {"--spec": [str(_TESTS.parent / "benchmarks/spec.v1.yaml")]},
        ("eval score reference", "--answers"): {"--questions": None},
        # The oracle and empty arms never open the tree; a command arm runs in it.
        ("explore run", "--repo-root"): {"--tasks-root": [str(_TESTS / "fixtures/explore_no_root")],
                                         "--arm": ["command:git grep --no-index -h -e ."]},
        ("arms run", "--resume-from"): {"--matrix-cells": False, "--matrix-cell": False},
        ("repo fetch", "--cache-dir"): {"source": None},
        ("repo compare", "--ledger"): {"--baseline": ["x"]},
        ("eval tasks propose", "--map"): {"--evals": None},
        # These two take a name, not a file: get past the earlier refusal, so the row's reason is what answers.
        ("answers generate", "--doc-source"): {"--questions": [str(_TESTS / "fixtures/artifacts/questions.v1.json")]},
        ("subjects run", "--work-harnesses"): {**subject, "--tasks-root": None},
    })
    in_tree.add(("eval tasks generate", "--manifest"))
    in_tree.update((command, "--keep-copies-under")
                   for command in ("skill routing", "skill sensitivity", "catalog routing"))
