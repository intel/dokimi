# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The rows of the exit-code table for the paid commands that take no ``--max-usd`` (#2387).

A cap scenario cannot reach them, so a row runs ``KIND_SCENARIOS`` alone. An uncapped paid leaf with no row
has its reason in ``NO_ROW_UNCAPPED``.
"""

from __future__ import annotations

from tests import lost_call_commands
from tests.exit_table_rows import KIND_SCENARIOS, Q0, Q_CRASH, Argv, Command, Quote, _both

_NAMES = ("`answers generate`, `evaluate`, `benchmark run`, `benchmark batch`, `arms run`, `arms matrix-run`, "
          "`subjects run`, `eval questions generate` and `eval score reference` exit 1 once they have saved their files "
          "when a model call was lost and the run went on")

Q_LOST = Quote(_NAMES, _NAMES)


def _argv(leaf: str) -> Argv:
    return lambda tmp, _cap: lost_call_commands.COMMANDS[leaf](tmp)


def _row(leaf: str) -> Command:
    cells = {"S0": (0, Q0), "S3": (1, Q_LOST), "S4": (1, Q_LOST), "S5": (0, Q0),
             "S7": ((1, 5), _both(Q_LOST, Q_CRASH))}
    return Command(leaf, _argv(leaf), lost_call_commands.reply_text, cells, only=KIND_SCENARIOS, group="uncapped")


UNCAPPED = [_row(leaf) for leaf in lost_call_commands.COMMANDS]
LEAF_OF_UNCAPPED = {command.name: command.name for command in UNCAPPED}

#: An uncapped paid leaf with no row, and why.
NO_ROW_UNCAPPED: dict[str, str] = {
    "catalog trigger-probe": "asks the Claude Code harness as a subprocess, which the fake model does not stand "
                             "behind: tests/test_trigger_probe.py",
    "delivery scan": "grades each script in a Docker container, which this table does not start: "
                     "tests/test_delivery.py",
    "eval redteam": "a failed --judge call leaves the question not measured, which the doc gives 3, not 1: "
                    "tests/test_redteam.py",
    "eval install": "runs agent sessions as subprocesses, which the fake model does not stand behind: "
                    "tests/test_eval_install.py",
    "eval score panel": "counts lost votes against a quorum, a rule of its own in the doc: "
                        "tests/test_panel_score_exit.py",
    "eval score ragas": "its judge is a LangChain model from the `ragas` extra, not a call of llm.use_adapter (#2253)",
    "explore run": "its arms make no call through llm: a model runs only inside a `command:` arm's subprocess (#2253)",
    "recheck": "reruns one recorded finding, a live agent or a Choice scan, from a record this table does not build: "
               "tests/test_scorecard_findings.py",
    "repo reach": "runs a harness binary as a subprocess: tests/test_repo_reach.py",
    "repo skill-reach": "runs a harness binary as a subprocess: tests/test_skill_reach.py",
    "skill propose": "its default engine needs a SkillOpt interpreter (--skillopt-python), and it exits 5 with a "
                     "traceback on a failed model call (#2388): tests/test_skill_propose.py",
    "tasks run": "runs agent commands as subprocesses, which the fake model does not stand behind (#2253)",
    "visibility generate": "needs product evidence collected from sources, and exits 5 with a traceback on a failed "
                           "model call (#2388): tests/test_visibility_workflow.py",
    "visibility repair-controls": "needs a scenario bundle and a review of it, and exits 5 with a traceback on a "
                                  "failed model call (#2388): tests/test_visibility_workflow.py",
    "visibility review": "needs a scenario bundle and reference intents; it exits 1 on a failed review: "
                         "tests/test_visibility_workflow.py",
    "visibility run": "needs a scenario bundle; it exits 1 on a failed trial: tests/test_visibility_workflow.py",
    "visibility usage": "runs agent harnesses over a task suite, which the fake model does not stand behind (#2253)",
}
