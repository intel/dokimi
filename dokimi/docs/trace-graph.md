<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Trace graph: steps, hops and a gate on them

`dokimi trace graph` reads the ordered steps of a run from its normalized `events.jsonl` and compares runs of two
arms. It answers two questions the reward does not: how many steps a run took, and whether a shorter run still
did the steps the task needs. By default only testing is a policy step (`--require test`). Other steps (the build
before the run, the answer write) count only when the baseline data makes their absence fatal, or when named with
`--require`; a candidate that drops them can still be accepted, see Gate.

## Steps

Each event gives zero or more labels on the main thread's path:

| Event | Label |
|---|---|
| `command` | one label per part of the command: `checkout`, `install`, `test`, `build`, `run`, `author` (a redirect, `sed -i`, `cp`), `inspect` (`ls`, `git status`, `grep`), or `other` |
| `read` | `read` |
| `edit` | `author` |
| `tool` | its label from `TOOL_LABELS`: `Skill` is `load_skill`, reads `read`, search tools `search`, editors `author`; other names as they are |

Noise gets no label: `echo`, `cd`, `export`, loop keywords. A pure file read (`cat`, `sed -n`, `head`) gets none,
because its `read` event carries the step. A read that writes (a redirect, `sed -i`, sed's `w`) is `author`. A heredoc
body is not read, only its head. `bash -c '...'` counts as the command it runs. A pipeline is labelled per stage: the first
stage is its own command, and a later stage counts only when it does real work (`cat log | pytest` is a `test`). A
later filter (`grep`, `sort`) adds nothing; a later writer (`xargs rm`, `patch`) is `author`, but a `tee` after a stage
that did real work (`pytest | tee log`) logs it and adds nothing, as a redirect after a command does not. Probes,
denied calls and subagent events are left out.

The path is the label sequence with repeats collapsed. **hops** = its length, **loops** = hops that revisit a label.

```
dokimi trace graph shape runs/*/events.jsonl
```

## Gate

```
dokimi trace graph gate manifest.json --baseline v0 [--candidate v1] [--require test] [--json]
```

`--require` defaults to `test`. Pass `--require ''` to drop the policy.

`manifest.json` is a list of runs, `{"task", "arm", "reward", "events"}`, with `events` relative to the manifest.

Required steps are inferred per task from labels present in every passing baseline run. A label is required when
the runs without it have a pass rate of at most one half. Those runs can come from the baseline itself or from
other arms in the manifest. The candidate being judged and the control arm `none` are excluded from this evidence.
Adding or removing another arm can change the verdict. A policy step given with `--require` is required whenever
every passing baseline run has it. A pair of required steps is a required order when every passing baseline run
has the first before the second.

A candidate is accepted when, paired by task, with a bootstrap over tasks:

- reward does not drop by more than `--margin` (0.10, lower bound of the CI);
- the share of runs keeping every required step does not drop by more than `--must-margin` (0.05);
- the share of runs keeping every required order does not drop by more than `--must-margin`;
- excess (non-required labels on the path) falls, with the CI entirely below 0.

With the default `--require test`, a candidate that skips testing is rejected even when its reward holds. Testing is
a policy step, not a path to shorten. Use `--require ''` only when a task truly needs no policy step.

Exit status is 1 when a candidate is rejected.
