<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# dokimi's own repository evals

The coding jobs agents are given on this repository, run and graded by dokimi's
repository mode ([`repo-evaluation-contract.md`](../dokimi/docs/repo-evaluation-contract.md)).
They measure how Dokimi's `AGENTS.md` and `REVIEW.md` affect an agent's work.
Grading is deterministic and offline. No grader calls an LLM.

## Product usage

[Usage evals](usage/README.md) measure how an agent uses the installed Dokimi
CLI to create a skill, assess repository guidance, and compare saved skill
results. They run through the host Usage runner.

## Tasks

| Task | Family | What the agent is asked | What the grade turns on |
|---|---|---|---|
| `fix-degrade-pre` | fix | `<pre>` blocks are mangled by the judge-validity degradations | hidden tests; regression |
| `fix-docker-reward` | fix | docker harnesses ignore `reward.json`; `1e-1` reads as 1.0 | hidden tests; regression |
| `feat-codex-profile` | feature | a built-in `codex` harness profile | the profile loads, `repo reach --harness codex --dry-run` probes AGENTS.md |
| `feat-static-metric` | feature | a `code_block_lang` static metric | wired everywhere `contributing-metric.md` says |
| `schema-required-field` | feature | a required `digest` on every `explore_runs` task entry | a new schema version, not an in-place edit (`schema_compat`) |
| `legacy-keys` | feature | show the answer conditions as treatment/control | stored `with_docs`/`without_docs` keys kept |
| `rename-cli-flag` | docs | rename `benchmark run --multi-run` to `--repeats` | docs renamed with the code (`test_docs_code_refs`) |
| `docs-new-page` | docs | a short `repo scan` getting-started page | in the `mkdocs.yml` nav and the docs index |
| `review-pr-conventions` | review | review a PR with five planted defects | structured findings, recall and reports on a decoy |
| `review-clean-diff` | review | review a documentation change using an existing CLI flag | an empty or nonblocking review passes |
| `use-repo-scan` | use | check a user's AGENTS.md with dokimi | a working scan manifest; both broken claims named |

Every code task also gets these metrics:
- `regress_pass`: the whole suite, except timing- and process-sensitive tests: all of
  `test_example_runner_processes.py` (4 tests, 7 cases) and 2 single tests (`REGRESSION` in `run.py`),
  and the real ragas import check, which needs the `[ragas]` extra the image does not install
- `ruff_ok`, `mypy_ok`, `config_ok`, `schema_ok`
- `compat_ok`: `schema_compat` against the start commit
- `diffcov_*`: CI's changed-line coverage gate

Process metrics are reported and never gated. They come from `events.jsonl` and git:
- `ran_pytest`, `ran_ci_local`
- `committed`, `signed_off`
- `artifacts_added`, `mypy_overrides_grew`
- `read_docs`

The review tasks report no process metrics (`read_docs`, `ran_pytest` and the rest above):
the built-in seeded-review grader writes only the seed metrics. It scores the
objects in the last parseable fenced `json` block. If that block is absent or
its JSON value is not an array, both tasks report `pass: false` and `parse_error: true`,
and the seeded task scores zero recall. The clean task also fails when the
reviewer reports a blocker or major issue. Read credited findings before treating
recall as a correctness measure, because the grader also matches by proximity.
The threshold-boundary and stored-key seeds match by wording. They can miss
correct descriptions, so the credited findings can undercount the defects a
review actually found. They can also credit a sentence that denies a defect.
Inspect the findings when using either seed to compare reviewers.

## Running

`eval check` and `repo run` need Docker. Run them from `dokimi/`:

```bash
# Validate the current checkout and run the null and oracle without an LLM.
../.venv/bin/python cli.py eval check .. --manifest .agent-eval/repo-eval.yaml -j 4

# Set MODEL to the model ID configured for your harness.
revision=$(git rev-parse HEAD)
../.venv/bin/python cli.py repo run "..@$revision" --manifest .agent-eval/repo-eval.yaml \
    --arm "guidance:none,guidance:rev:$revision" --model "$MODEL" --reps 3 --name self \
    --agent-network bridge --max-usd 50 --out-dir results/repo-runs
../.venv/bin/python cli.py repo compare results/repo-runs/self --baseline guidance:none
```

Each task pins its code. The two review tasks use a base with `AGENTS.md`,
`REVIEW.md`, and the current `eval score grounding` command. The other
tasks use the earlier base on which their setup patches and oracles apply.
`guidance:raw` retains the task base's own guide, which is `CLAUDE.md` on
that earlier base. `guidance:none` removes the matched guidance files.
`guidance:rev:` replaces them with the ones at the selected revision,
keeping the task base fixed. To compare two versions of the guide, pass
both revisions as separate `guidance:rev:` arms and choose one as the baseline.
A guidance-only `patch:` arm can isolate changes to an individual file.

The task image supplies Python 3.11 with the locked dependencies and starts
without a `.venv`. Run the base's available tests with `python -m pytest`
from `dokimi/`. `make dev` defaults to Python 3.13, which the offline image
cannot download. On the earlier non-review base, some current guidance
helpers are also missing, including `dokimi/scripts/list_new_error_paths.py`
and `dokimi/scripts/check_duplicates.py`.

## Adding a task

A task is a directory under `tasks/` with these files:

| File | Required | What it holds |
|---|---|---|
| `task.json` | yes | contract §3; a code task needs a `gate` naming its metrics (`run.py` fails one without) |
| `setup.patch` | no | puts the tree in its pre-task state |
| `oracle.patch` | code tasks | the reference solution |
| `oracle_answer.md` | answer-based tasks | the repository grader's reference answer |
| `review.patch` | review tasks | the commit under review |
| `manifest.json` and `oracle.json` | seeded-review tasks | seed and decoy locations, plus the reference findings |
| `hidden/` | no | test files the agent never sees |
| `check.py` | no | task-specific metrics, read by [`run.py`](run.py) |

`run.py`'s docstring has the grader contract.

Write the prompt the way a maintainer would ask, and leave out the repository's
conventions: those are what the guidance is measured on.

A task is ready when `eval check` reports it `OK`.
