<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Trace graph: steps, hops and a gate on them

`dokimi trace graph` reads the ordered steps of a run from its normalized `events.jsonl` and compares runs of two
arms. It answers two questions the reward does not: how many steps a run took, and whether a shorter run still
retained the steps inferred from the baseline. By default only testing is a policy step (`--require test`).
See Gate for how baseline coverage, absence evidence, and retention margins affect the verdict.

## Steps

Each event gives zero or more labels on the main thread's path:

| Event | Label |
|---|---|
| `command` | one label per part of the command: `checkout`, `install`, `test`, `build`, `run`, `author` (a redirect, `sed -i`, `cp`), `inspect` (`ls`, `git status`, `grep`), or `other` |
| `read` | `read` |
| `edit` | `author` |
| `tool` | its label from `TOOL_LABELS`: `Skill` is `load_skill`, reads `read`, search tools `search`, editors `author`; other names as they are |

Commands such as `echo`, `cd`, and `export` have no label on their own. A pure file read (`cat`, `sed -n`, `head`)
gets none because its `read` event carries the step. A file output redirect on one of these commands counts as
`author`, as do `sed -i` and sed's `w` command. A heredoc
body is not read, only its head. `bash -c '...'` counts as the command it runs. A pipeline is labelled per stage: the first
stage is its own command, and a later stage counts only when it does real work (`cat log | pytest` is a `test`). A
later filter (`grep`, `sort`) adds nothing; a later writer (`xargs rm`, `patch`) is `author`, but a `tee` after a stage
that did real work (`pytest | tee log`) logs it and adds nothing, as a redirect after a command does not. Probes,
denied calls and subagent events are left out. Shell function definitions contribute no steps. The labeller
classifies a function call by its name and does not expand the function body, so a test run only inside that
body can be absent from the graph.

The labeller recognizes test commands such as `mvn -q test`, `npm run test:unit`, `yarn jest`, `bundle exec rspec`,
`coverage run -m pytest`, `python -m tox`, `npx jest`, and `npx vitest`, as well as tests launched through `poetry run`.

The path is the label sequence with repeats collapsed. **hops** = its length, **loops** = hops that revisit a label.

```
dokimi trace graph shape runs/*/events.jsonl
```

## Gate

```
dokimi trace graph gate manifest.json --baseline v0 [--candidate v1] [--require test] [--json]
```

`--require` defaults to `test`. Pass `--require ''` to drop the policy.

`manifest.json` is a list of runs, `{"task", "arm", "reward", "events"}`. Use strings for `task` and `arm`.
The `events` path is relative to the manifest.

Required steps are inferred per task from labels present in every passing baseline run. For labels outside
`--optional`, there must be runs without the label and their pass rate must be at most one half. Those runs can
come from the baseline itself or from other arms in the manifest. The candidate being judged and the control
arm `none` are excluded from this evidence. Adding or removing another arm can change the verdict.

A policy step given with `--require` takes precedence over `--optional` and is required whenever every passing
baseline run for a task has it. For each candidate, the text report names the paired tasks where a policy step
could not be required. JSON reports those task IDs by label in `policy_step_missing_tasks` and lists labels that
apply to no paired task in `unapplied_policy_steps`. The verdict uses the steps that apply.
A pair of required steps is a required order when every passing baseline run has the first before the second.

The gate pairs runs by task and bootstraps the differences across tasks. All four checks use the 95%
confidence intervals.

- reward change has a lower bound at or above the negative of `--margin` (0.10).
- required-step retention has a lower bound at or above the negative of `--must-margin` (0.05).
- required-order retention has a lower bound at or above the same negative margin.
- excess (non-required labels on the path) has an upper bound below zero.

With the default `--require test`, testing is required for a task when every passing baseline run for that task
contains a test step. The gate measures required-step and required-order retention across the paired tasks,
using the configured margins. Check the per-run paths to see which runs tested.

Exit status is 1 when a candidate is rejected. The command exits 2 without a verdict for invalid inputs,
including a task the candidate ran whose baseline runs all fall below `--pass-at`, fewer than two paired
tasks, or using the `none` control arm as the baseline or candidate.
