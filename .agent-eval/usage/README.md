<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Dokimi Usage evals

These host tasks measure whether a coding agent can use Dokimi to complete
three documented user workflows. Each task supplies a starting workspace,
a deterministic verifier and a pair of controls.

| Task | What it checks |
| --- | --- |
| [Create a skill from notes](tasks/create-skill-from-notes/instruction.md) | Turn an expert interview into a new skill, cover the main case, an exception and a scope boundary, and validate the question import and leak report. |
| [Assess repository guidance](tasks/assess-repository-guidance/instruction.md) | Find stale guidance links, check the scan's exit status, and produce a Codex reach plan for root and nested instructions. |
| [Compare skill results](tasks/compare-skill-results/instruction.md) | Score saved baseline and skill answers and detect both improvements and regressions before a release decision. |

Install this checkout's CLI and put it on `PATH`. From `dokimi/`, after
`make dev`:

```sh
uv pip install --python ../.venv/bin/python --no-deps -e .
export PATH="$(cd ../.venv/bin && pwd):$PATH"
suite="$(cd ../.agent-eval/usage && pwd)"

dokimi eval check "$suite/tasks" --controls --mode host \
    --out-dir results/usage-controls --json
dokimi eval coverage "$suite/tasks" --graph "$suite/need-graph.json" \
    --controls-report results/usage-controls/eval-controls.json --min 0.7 \
    --set create-skill-from-notes=create-skill-from-notes \
    --set assess-repository-guidance=assess-repository-guidance \
    --set compare-skill-results=compare-skill-results \
    --map results/usage-coverage-map.json --out results/usage-coverage.json --json
```

The positive controls complete the workflows. The negative controls swap the
active and expired lease actions, return the wrong exit status for stale
guidance, or recommend shipping despite a regression when the comparison
script is replayed. The six control runs work offline
with the installed CLI. In the repository task, the reach report is a dry-run
plan. In the comparison task, the saved answers are scored with deterministic
checks. The three explicit mappings keep coverage checks offline and write the
map and report under `results/`.

On passing live sessions, the harness awards process points for unattended
completion, completion within 240 seconds, a complete output count of up to
8,192 tokens, and a successful read and citation of the supplied CLI reference.
The repository audit also earns recovery points when the same audit command
first fails on the planted missing file and succeeds after restoration. The
instructions request separate tool calls so the log records each outcome.
The other tasks have no planted recovery case. The speed budget uses agent
completion as the upper bound on time to a checker-verified result. The
initial budgets are fixed so both agents run under the same rubric.

To measure agent performance through a LiteLLM route, install the Claude Code
and Codex CLIs and set `LITELLM_KEY`, `MODEL_ENDPOINT`, `CLAUDE_MODEL` and
`CODEX_MODEL`. Preview the 18 sessions before starting any model calls:

```sh
dokimi agent run --tasks "$suite/tasks" --mode host --reps 3 \
    --agent "claude-code=$CLAUDE_MODEL" --agent "codex=$CODEX_MODEL" \
    --route litellm --endpoint "$MODEL_ENDPOINT" \
    --out-dir results/usage-agents --dry-run --json
```

Remove `--dry-run` to run the sessions in a disposable host environment.
The runner executes each task's checker and the submitted Python scripts on
that host. See the [agent runner guide](../../dokimi/docs/coding-harnesses.md)
for other routes and configuration.
