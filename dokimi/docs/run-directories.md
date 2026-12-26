---
depends_on:
  - dokimi/dokimi/runs/rundir.py
  - dokimi/dokimi/commands/pipeline_run.py
  - dokimi/dokimi/commands/harness_rundir.py
  - dokimi/dokimi/schemas/run.v1.json
---
<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Run directories

A run directory keeps one run's record, plan, result and artifacts together, and
it still holds a result when the run is stopped part way: a signal, Ctrl-C or
the spend cap ([#94](https://github.com/intel/dokimi/issues/94) §2.3, stage R2).
The module that writes it is `dokimi/runs/rundir.py`. `subjects run`, `arms run`,
`arms matrix-run`, `answers generate`, `tools preference --out-dir`, `repo scan --out-dir`, `tasks run --out-dir`,
`agent run`, `explore run --out-dir`, `evaluate` and `benchmark run|batch` write one
(see below); the other command families
move to it one by one in later PRs, each with its `--out-dir` and a run name.
`runs export` and `runs import` move one to another machine ([runs.md](runs.md#moving-a-run-runs-export-and-runs-import)).

## Layout

```text
results/20261123T101500Z-1a2b3c4d/
  run.json         the run's record (run.v1)
  plan.v1.json     the cells the run promises to measure, when it has a plan
  result.v1.json   one status per planned cell, written on a stop too
  arms.v1.json     the run's own artifacts, each <schema_version>.json
```

- **Where.** Under the runs root (`results/`, or `DOKIMI_RUNS_DIR`), in a
  directory named by the run's name when it has one, else by its `run_id`
  (`dokimi.artifacts.run_id`). An output directory given to the run
  (`--out-dir`, [#591](https://github.com/intel/dokimi/pull/591)) is the run
  directory itself, in place of either.
- **No clobbering.** A run never writes into another run's directory. The
  directory must not exist yet, or be empty: an empty output directory, or a
  run's directory `runs rm` or `runs gc` emptied, so its name can be used again.
  A name already taken under the root is refused, and so is a `run_id`
  directory that holds a run (two commands sharing one `DOKIMI_RUN_ID`).
  `run.json` is created exclusively, so of two runs that race for one
  directory only one gets it. A name together with an output directory is
  refused: a name is unique only under the root. So is a directory that cannot
  be made: a runs root or a parent of the output directory that is a file.
  When `run.json` itself cannot be written (a full disk), or a stop lands
  while it is written, nothing is left behind, so the same name or output
  directory can be tried again.
- **Names** have the characters of a run id: 1-128 letters, digits, `.`, `_`
  or `-`, starting with a letter or a digit, so a name is one path segment.
- **Artifacts** are `<schema_version>.json` in the directory, one per kind
  (`RunDir.artifact_path`; it refuses `plan`, `result` and `run`, which the
  run writes itself: the plan through `write_plan`). A cell's own artifact may
  sit in a subdirectory; `RunDir.add_artifact` lists it. They carry the run's envelope like any artifact,
  so `runs list` groups them, with `run.json`, as one run.

## `run.json`

`run.v1` (`dokimi/schemas/run.v1.json`), written when the directory is
made and again when the run ends:

| Key | What |
| --- | --- |
| `run_id`, `dokimi_version`, `dokimi_commit` | the run envelope, as on every artifact |
| `name` | the run's name, `null` when it has none |
| `argv` | the command line after the program name, the value of `--github-token` replaced by `<redacted>` |
| `started_at`, `finished_at` | ISO 8601 UTC; `finished_at` is `null` while the run runs |
| `status` | `running`, `complete`, `incomplete` or `failed` |
| `stop` | `{reason, detail}` when the run ended on a stop or an error, else `null` |
| `artifacts` | `[{kind, path}]`, each `path` relative to the directory with `/` separators |

`artifacts` lists the files the run asked a path for and wrote, as the run
ends; while the run runs it is empty.

## How a run ends

| The run | `status` | `stop.reason` | `result.v1.json` |
| --- | --- | --- | --- |
| finishes with every planned cell measured | `complete` | - | every cell's status |
| finishes with cells left unmeasured | `incomplete` | - | the cells left are `not_run` |
| gets SIGTERM or SIGHUP | `incomplete` | `terminated` | the cells left are `not_run` |
| gets Ctrl-C (`KeyboardInterrupt`) | `incomplete` | `interrupted` | the cells left are `not_run` |
| hits its `--max-usd` cap, a call with no price, or its `--max-calls` cap | `incomplete` | `spend_cap`, `no_price`, `call_cap` | the cells left are `not_run` |
| stops on a run-wide CLI failure (a usage limit, no login) | `incomplete` | `run_stopped` | the cells left are `not_run` |
| calls `sys.exit` with 0, 1 (a failed verdict) or 3 (inconclusive) | as its cells say, `complete` or `incomplete` | - | as above |
| raises any other error, or exits with another code | `failed` | `error` | the cells left are `not_run` |

A run without a plan writes no `result.v1.json`: a result is a status per
planned cell, tied to its plan by `plan_digest`. A cell left `not_run` by a stop
says why in its `detail`. `result.v1` has no status of its own;
`runner.plan.completeness` reads a result with `not_run` cells as incomplete, and
a run is refused `complete` while a planned cell has no measured status.

A signal is recorded through the CLI's own handler for SIGTERM and SIGHUP
(`dokimi.process.install_signal_handlers`; a library caller installs it
itself). The handler first tells the run that the signal came, so an end any
thread writes from then on is `terminated`; then it kills the child process
groups and stops the run's block (`dokimi.process_hooks`); the record is written, and the signal is
delivered again, so the process exits as it did before (status 143 for SIGTERM
under the CLI). Only a run opened on the main thread is stopped this way, and a
signal the process ignores stays ignored. A run a signal stopped is recorded
`terminated` even when code in its block caught the stop, and even when the
block then calls `finish` itself. An end another thread is already writing when
the signal comes is kept: it was decided from cells measured before the signal.

## `subjects run`

`subjects run` runs in a run directory: `--out-dir DIR`, else `<runs root>/<run_id>`.
`--out FILE` and `--out-md FILE` also write the scorecard and its report there; a `FILE` in this
run's directory or in another run's (one holding a `run.json`) is refused before any cell runs.
So is a `--work-output-dir` in (or under) another run's directory, or one where a path the work
writes (the task-runs files, a cell's directory, a file a harness writes in it outside the agent's
`work/`) is a symlink into one.

```text
results/20261201T101500Z-1a2b3c4d/
  run.json, plan.v1.json, result.v1.json
  subject_scorecard.v2.json, subject_scorecard.v2.md
  matrix.cells.json                the matrix the cells run
  <product>/matrix-rollup.json     one per suite.products entry, with cells/<matrix cell>.json (arms.v1)
  work/task-runs.json              when suite.tasks run (not under --work-output-dir)
```

A product whose directory name would be one of these names (`result.v1.json`,
`work`, ...) is refused (exit 2) before the run starts.

A planned cell is one awareness arm of one matrix cell over one product's
questions (arm `<matrix cell>/<arm>`, task the product), and one work harness
on one task and rep (arm `work/<harness>`). An awareness arm has no verdict of
its own, so a cell whose arm answered a question is `inconclusive` and one that
answered none, or whose matrix cell stopped on a run-wide failure, is
`infra_error`. Each matrix cell is recorded once its file is saved, so a stop in
a later cell keeps it. A work cell is `pass` or `fail` by its
verifier, `infra_error` when the row has no verdict, `not_run` under
`--work-dry-run`, and is recorded once it ends, so a stop in a later one
keeps it too. A harness named twice in `--work-harnesses` runs once, and
two `suite.tasks` with one name are refused (exit 2), since a plan's cell ids
are unique. A run-wide failure in an arms cell (a usage limit, no login)
exits 1, so the run ends `incomplete` by its cells, with no `stop`.

## `arms run` and `arms matrix-run`

`arms run` and `arms matrix-run` run in a run directory: `--out-dir DIR`, else
`<runs root>/NAME` with `--name NAME`, else `<runs root>/<run_id>`. `--out FILE` and
`--out-md FILE` also get copies of the comparison (of the rollup, for `matrix-run`) and
its report once the run has ended; `--out` alone puts the report's copy beside it, as `.md`.
Before any paid call, the command refuses (exit 2) a directory that is not new or empty or cannot
be made (a runs root or a parent that is a file, no permission), a bad
`--name`, `--name` with `--out-dir`, a `--out` and `--out-md` that name one file or are inside
each other, and a copy that is in a run directory, would hold this run's directory, is a directory
or has a parent it cannot write (at a symlink: the file it points to). A copy that still cannot be
written after the run exits 2, and the run stays recorded by its cells.

```text
results/20261207T101500Z-1a2b3c4d/       arms run
  run.json, plan.v1.json, result.v1.json
  arms.v1.json, arms.v1.md               the comparison and its report
  arms.v1.partial.json                   the answers so far, left by a stop or a crash
  arms.v1.rep<k>.json, arms.v1.rep<k>.md with --reps N, each repetition
  arms_reps.v1.json, arms_reps.v1.md     with --reps N, the pooled comparison
results/oneTBB-matrix/                   arms matrix-run --name oneTBB-matrix
  run.json, plan.v1.json, result.v1.json
  cells/<cell>.json, cells/<cell>.md     one arms.v1 per matrix cell
  matrix-rollup.json, matrix-rollup.md   the rollup
  plugin-delta-<cell>-to-<cell>.json     per no-plugin/plugin pair, with its report
```

A planned cell is one arm over the question set, its task the product: arm `<arm>` for
`arms run` (one cell per rep with `--reps N`), `<matrix cell>/<arm>` for `arms matrix-run`, as in
`subjects run`. The plan's subjects are the arm specs, each pinned by the digest of the
content it reads, and what the arms answer under, pinned by its provider, model, harness and
plugins: for `arms run` one `answerer` subject, for `matrix-run` each matrix cell; its suite is
the question file. An arm has no verdict of its own, so a
cell whose arm answered a question is `inconclusive` (its detail `N of M questions answered`),
and one whose arm answered none, or whose run stopped on a run-wide failure (a usage limit, no
login), is `infra_error`. A cell is recorded once its `arms.v1` file is saved (the run, a
repetition, a matrix cell), so a stop in a later one keeps it.

A run-wide failure exits 1 and the run ends `incomplete` by its cells, with no `stop`; so does a
matrix cell that fails while it runs. Another failure of `arms run` while it answers (a judge
error, say) exits 1 and ends the run `failed`, with `arms.v1.partial.json` listed when it kept
answers. `arms matrix-run` makes the directory only
once every cell is set up, so a cell refused in setup (exit 2) leaves none.

## `answers generate`

`answers generate` runs in a run directory: `--out-dir DIR`, else `<runs root>/NAME` with
`--name NAME`, else `<runs root>/<run_id>`. `--out FILE` writes the answers file there, as before,
and makes no run directory; with `--name` or `--out-dir` it is refused (exit 2). Before the doc
source is built and any paid call, the command refuses (exit 2) a directory that is not new or
empty or cannot be made, a bad `--name`, and `--name` with `--out-dir`, as `arms run` does.

```text
results/20261214T101500Z-1a2b3c4d/
  run.json, plan.v1.json, result.v1.json
  answers.v1.json                  the answers of both conditions
  answers.v1.partial.json          the answers so far (arms.v1), left by a stop or a crash
  answers.v1_ragas.json            with --ragas
```

A planned cell is one arm over the question set: `baseline` (the `without_docs` answers), and
`docs` (`with_docs`) unless `--doc-source none`; its model is `PROVIDER/MODEL` of `--model`, its
task the product. The plan's subjects are the arms (`baseline`, and the docs arm as
`docs:<doc source>`, pinned by the library it reads, as resolved or given by `--context7-id`, by
its retrieval settings (`--top-k`, also from the config, `--rerank-threshold`, `--retrieval-tokens`),
and by the files of a local one) and the `answerer` (provider, model,
harness); its suite is the question file. An arm has no verdict of its own, so a cell whose arm
answered a question is `inconclusive`, and one that answered none, or whose run stopped on a
run-wide failure (a usage limit, no login), is `infra_error`. The cells are recorded once `answers.v1.json` is saved. A run-wide failure
exits 1 and the run ends `incomplete` by its cells, with no `stop`. On Ctrl-C or a signal the
run ends `incomplete` with every cell `not_run`, and `answers.v1.partial.json` keeps the
questions answered before it. `answers generate` has no `--max-usd`, so no spend cap stops it.
`--ragas` runs inside the run, once the cells are recorded: a RAGAS error it prints leaves the run
as its cells say, and a RAGAS result it cannot save (exit 2) ends the run `failed`, with
`answers.v1.json` and the cells' statuses kept.
`eval score pointwise --answers RUN` reads the run's `answers.v1.json` ([runs.md](runs.md#reading-a-run---eval-run)).

## `eval score pointwise`, `reference`, `pairwise` and `checklist`

The four scoring leaves run in a run directory: `--out-dir DIR`, else `<runs root>/NAME` with
`--name NAME`, else `<runs root>/<run_id>`. `--out FILE` writes the leaf's file there (and, for
`pairwise` and `checklist`, its Markdown report beside it), as before, and makes no run directory;
with `--name` or `--out-dir` it is refused (exit 2). Before the answers are read and any paid call,
the leaf refuses (exit 2) a directory that is not new or empty or cannot be made, a bad `--name`,
and `--name` with `--out-dir`, as `arms run` does. `--dry-run` makes no directory.

```text
results/20261214T101500Z-1a2b3c4d/
  run.json, plan.v1.json, result.v1.json
  eval.v1.json                     pointwise; reference on an answers.v1 file
  arms.v1.json                     reference on an arms run: the file with its evaluations
  pairwise.v1.json, pairwise.v1.md pairwise, with its report
  checklist.v1.json, checklist.v1.md checklist, with its report
```

The plan has one cell: the leaf (arm `pointwise`, `reference`, `pairwise` or `checklist`)
scoring the answers file, its model the judge's `PROVIDER/MODEL` (none for `reference
--no-judge`), its task `--product`, else the answers file's `library_name`, else the file's
name. The plan's subjects are the files the leaf reads (`--answers`, and `--questions` for
`reference` and `checklist`), pinned by their content, and the `scorer`, pinned by the
settings that change the scores (`--judge-temperature`, `--judge-placeholder`, `--baseline-arm`,
`--arms`, the escalation judge); its suite is those files. A score has no verdict of its
own, so the cell is `inconclusive` once the leaf's file is saved (its detail what was
scored: `1 of 2 answers judged`), and `infra_error` when nothing got a score. `pairwise`
with every comparison failed exits 1 with the cell `infra_error`, so the run ends
`incomplete` by its cells, with no `stop`. On Ctrl-C or a signal the run ends `incomplete`
with the cell `not_run`; `pointwise` keeps the evaluations so far in `eval.v1.json`, which
`run.json` lists. With `--judge-temperature`, the sampling probe of `pairwise` and `checklist` is
a paid call, so it is the run's first: a setting dokimi's provider table rejects is refused
before the run (exit 2), a stop during the probe leaves the run `incomplete`, and a probe the
judge rejects exits 1 with the cell `infra_error`, its detail the judge's error. A setting only
litellm's table refuses, while it builds the probe request (no call sent), is found in the run:
exit 2, the run `failed`, so a retry needs another `--out-dir` or `runs rm` first.
`report eval --eval RUN` reads a run's `eval.v1.json`
([runs.md](runs.md#reading-a-run---eval-run)).

## `tools preference`

`tools preference --out-dir DIR` runs in the run directory `DIR`; without
`--out-dir` it writes `tool_preference.json` (or `--out FILE`) as before, and
`--dry-run` makes no directory. With `--out-dir`, `--out FILE` gets a copy of
the artifact, written after the run has ended. An `--out-dir` that exists and
is not an empty directory, and a `--out` or `--items-out` file in this run's
directory or in another's (one holding a `run.json`) or that would hold `DIR`
(`--out output --out-dir output/run`), are refused (exit 2) before anything is
written.

```text
out/
  run.json, plan.v1.json, result.v1.json
  tool_preference.v1.json          every call, the summary and the spend
```

A planned cell is one call: one item and rep (arm `<factor>/<treated twin>-<first|last>`,
or `baseline/<first twin>-first`; task the group). A call has no verdict of its own, so
a scored first turn is `inconclusive`, its detail the outcome (`first turn: A`),
and a failed call is `infra_error` with its error. Each call is recorded once it
ends. When `--max-usd` leaves calls unrun, `tool_preference.v1.json` keeps the
calls that ran, `run.json` is `incomplete` with `stop.reason` `spend_cap` (or
`no_price` for a call with no price), the calls left are `not_run`, and the
command exits 3. On Ctrl-C or a signal no queued call starts and the run is
recorded without waiting for the calls in flight: `result.v1.json` and
`tool_preference.v1.json` keep the calls that ended before the stop, with their
usage and cost; the others are `not_run` cells in `result.v1.json` and results
with `skipped: true` in `tool_preference.v1.json`. A call in flight at the
stop is left out of both, though it may still be billed: on Ctrl-C the process
lets it finish before it exits.
When every call fails the command exits 1 and the run is
`incomplete` by its cells.

## `repo scan`

`repo scan --out-dir DIR` runs in the run directory `DIR`; without `--out-dir` it
writes nothing but `--out FILE`, and prints the same text and `--json` document as
before. With `--out-dir`, `--out FILE` gets a copy of the report, written after the
run has ended, the text report ends with the file it wrote in `DIR`, and the `--json`
document's `artifacts` name it (`out`) and the copy (`copy`). An `--out-dir` that
exists and is not an empty directory, a `--out` file in this run's directory or in
another's (one holding a `run.json`), that would hold `DIR` or that cannot be written
(a directory, a parent that is a file or takes no write), and a `--baseline`
that cannot be read are refused (exit 2) before the scan.

```text
out/
  run.json, plan.v1.json, result.v1.json
  repo_readiness.v1.json           the report, as --out writes it
```

The plan has one cell: the scan (arm `scan`, no model, task the manifest's `id`),
its subject the repository (`sha` the commit of a pinned source, else `null`; its
`fingerprint` a digest of the tree's paths and, without a `sha`, of each file's content) and
its suite the guidance the scan reads, pinned by the manifest's globs and by the content
of each file it reads: the files they match, and with the default guidance the rules and
`@` imports Claude Code loads with them; its grader (`l0-claims`) is pinned by a digest
of what decides whether a claim fails: the scan settings it applies (`scan.toml`:
`identifiers`, the ignores and the other policies, not where they sit in the file), the
manifest's `build_systems` and `source` URL, the `--static` document, the `--baseline` report and the `--typecheck` tool and interpreter, and by the manifest's `guidance.scan_config` when it is set. A scan has a verdict only
under `--fail-on fail`, so the cell is `pass` or `fail` as that gate goes, and
`inconclusive` without it; its detail counts the claims that fail and says how many of
them the baseline knows, and whether the scan is incomplete or a `--static` output was not merged. The gate's exit 1
leaves the run `complete`; a scan that raises (a `--typecheck` tool that cannot
run, exit 2) ends it `failed`, the cell `not_run`.

## `tasks run`, `agent run` and `explore run`

`tasks run --out-dir DIR`, `agent run --out-dir DIR` (the flag is required) and
`explore run --out-dir DIR` run in the run directory `DIR`. The files each wrote
in `DIR` before stay where they were, beside `run.json`, the plan and the result:
each cell's own directory, and the artifact that `run.json` lists (`task_runs.json`
with its report `task_runs.md`, `agent-run.json`, `explore_runs.json`). Without
`--out-dir`, `tasks run` writes to `results/task-runs` and `explore run` to
`results/explore-runs` as before, with no run directory, and so does
`tasks run --resume`, whose journal is the existing `--out-dir`. Then they refuse (exit 2)
an output directory, `--out` or `--out-md` that holds a `run.json` or is inside a directory
that does, rather than overwrite a run made there with `--out-dir`. With `--out-dir`,
`--out FILE` gets a copy of the artifact once the run has ended (for `tasks run`
`--out-md FILE` a copy of the report, beside `--out` by default), and
`explore run --out-md FILE` writes the report then. Before any cell runs, the command refuses
(exit 2) a `DIR` that is not new or empty or cannot be made, a copy in a run directory, holding
`DIR` or that cannot be written, a task whose directory would be one of the
run's own files (`run.json`, `task_runs.json`, ...), an `explore run` task named
twice, and an `agent run` `DIR` inside a task directory.

```text
out/                                     tasks run --out-dir out
  run.json, plan.v1.json, result.v1.json
  task_runs.json, task_runs.md           the matrix and its report
  <task>/<harness>/run<rep>/             each cell's output
  swe-bench-tasks/<instance>/            with --swe-bench, the staged rows
out/                                     agent run --out-dir out
  run.json, plan.v1.json, result.v1.json
  agent-run.json                         the sessions, controls and Usage
  session-<n>/                           each session's session.json and transcript
out/                                     explore run --out-dir out
  run.json, plan.v1.json, result.v1.json
  explore_runs.json                      the scored answers
  <task>/<arm>/                          a command arm's output
```

The cells' output (`<task>/<harness>/run<rep>/`, `swe-bench-tasks/`, `session-<n>/`,
`<task>/<arm>/`) is not an artifact and run.json does not list it: `runs rm` removes the
artifacts above and leaves it, so the directory is not empty and its name stays taken until
you remove it.

A `tasks run` cell is one harness on one task and rep (arm `<harness>`, its model
`--model`): `pass` or `fail` by the task's verifier, `infra_error` for a cell with
no verdict (the harness raised, the solver made no attempt), `not_run` under
`--dry-run`. The plan's subjects are the harnesses, pinned by `--command-template`,
`--network` and the content of the skill directory a harness names
(`docker-claude-skill:<skill>`, `benchflow-skill:<agent>:<dir>`, ...); its suite is the tasks, pinned by their content. An `agent run`
cell is one session (arm `<agent>/<arm>`, `base` or a helper's name; its model the
agent's): `pass`, `fail` or `inconclusive` as its checker decided, the reason in
its detail. Its subjects are the agents, pinned by the mode and the model route,
and the helpers, pinned by their content. An `explore run` cell is one arm on one
task; it has scores and no verdict, so a cell is `inconclusive` with its file F1,
or `infra_error` when the explorer failed; its subjects are the arm specs, pinned by their
text, and its suite is the task files, pinned by their content and by the content of the
`--repo-root` tree each is scored against (as git stores it, the run directory left out; a tree that is not there is pinned as absent, and a tree
with a part that cannot be read is refused, exit 2, before the run directory is made). Each cell is recorded once it ends, so
a stop keeps the cells before it. The artifact is written once every cell has run:
a run stopped by Ctrl-C or a signal has `result.v1.json`, and no `task_runs.json`,
`agent-run.json` or `explore_runs.json`. Of the three only `agent run` has caps (`--max-usd`, `--max-calls`):
one stops it before the next session, `incomplete` with the cap as `stop.reason`, and its `agent-run.json`
keeps the sessions before the stop, marked `partial`. A
verdict's exit (1 for a failed cell or an incomplete matrix, 3 for an inconclusive
`agent run`) ends the run by its cells; a `tasks run` preflight that fails (no
`bench`, no Docker Compose) ends it `failed`.

## `eval personas discover` and `eval questions`

`eval personas discover --out-dir DIR` and `eval questions generate|analyze|refine|review
--out-dir DIR` write their run files in `DIR`. Without `--out-dir`, each writes to
`--out FILE` or its default path. With `--out-dir`, `--out FILE` gets
a copy of the artifact, written after the run has ended. An `--out-dir` that exists and
is not an empty directory, and a `--out` file in this run's directory or in another's,
that would hold `DIR` or that cannot be written, are refused (exit 2) before anything
is read. `--dry-run`, and a `--max-usd` that refuses the run before its first call,
make no directory.

```text
out/
  run.json, plan.v1.json, result.v1.json
  personas.v1.json                 eval personas discover (persona_analysis.v1.json with --save-analysis)
  questions.v2.json                eval questions generate and eval questions refine
  question_quality.v1.json         eval questions analyze
  question_panel.v1.json           eval questions review, rewritten after each question
```

The plan has one cell. Its arm stores the command name without the `eval` prefix,
its task stores the product (`--product`), and its model is `PROVIDER/MODEL`.
For `eval questions refine` without `--fill-gaps`, the model is `null`. Its subjects are what the
leaf read, by flag, pinned by a digest of their content (`--questions`, `--personas`
and the topics, the repository analysis or `--description` of `eval personas discover`);
its grader by the settings that change the artifact (`--count`, `--reviewers`,
`--limit`, the refine targets and `--sim-threshold`, ...). A generated or reviewed set
has no verdict of its own, so the cell is `inconclusive` once the artifact is saved,
its detail what came out (`2 questions`, `3 of 3 questions classified`), and
`infra_error` when every call failed or no persona came back, which leaves the run
`incomplete` by its cell; the exit code is the leaf's own, as before (1 for a failed
persona generation or for analyze and review calls that failed). A set the save
refuses is `invalid` (exit 1).
On Ctrl-C or a signal the cell is `not_run` and the run `incomplete`. A `--max-usd`
stop mid-run ends it `incomplete` with `stop.reason` `spend_cap`: `eval questions review`
exits 3 with the reviews so far in `question_panel.v1.json` and its `--out` copy (1 when none was saved),
and `eval questions analyze` exits 1 and writes no report.

A question set (`questions`) is an input kind and carries no `run_id`
(`artifacts.INPUT_KINDS`), so `run.json` is what puts `questions.v2.json` in the run:
`runs list`, `runs show`, `runs rm`, `runs gc` and `runs export` take the files of an input kind
that the run's own `run.json` lists. `eval questions analyze|refine|review --questions
RUN` reads a run's `questions` and `eval questions generate --personas RUN` its
`personas` ([runs.md](runs.md#reading-a-run---eval-run)).

## `evaluate` and `benchmark`

`evaluate`, `benchmark run` and `benchmark batch` run in a run directory
under the runs root: `<runs root>/NAME` with `--name NAME`, else
`<runs root>/<run_id>`. Steps that share one `DOKIMI_RUN_ID` (a CI job's)
take a `--name` each: the second run of one id is refused (exit 2), as
above. Their `--out-dir` is the
pipeline's output directory as before, not the run directory: the personas
and questions cached there for the next run, and the answers, eval and report
at the same paths (`answers/<target>.json`, ...). Once a pipeline run ends, the
files it wrote there are copied into the run directory. A run that returns keeps
each file as it was when it returned (another process writing the same
`--out-dir` later does not change that copy). A stopped or failed run never
returns: its files are copied at its end, so a write there before then is kept.
A file it did not write (one an earlier run left) is not, nor one that holds
another run's `run_id` (another run wrote the same path after this one did), which a warning
names. `benchmark`'s default `--out-dir`,
`results/<target>_final`, is under the default runs root, so `runs show` lists
both copies of the run's answers and eval, and `runs rm` removes both, as it
removed the output directory's files before; `baseline:NAME` reads the one in
the run directory. An `--out-dir` in a run directory (in
or under a directory holding a `run.json`), or one whose `personas/`,
`questions/`, `answers/`, `eval/` or `reports/` is one, is refused (exit 2)
before the run starts.

```text
results/20261209T101500Z-1a2b3c4d/
  run.json, plan.v1.json, result.v1.json
  questions.v2.json, answers.v1.json, eval.v1.json
  report.md                        the report, copied but not listed: it has no artifact kind
  answers.partial.json             on a stop while answering: the questions answered so far (arms.v1)
```

`benchmark run --reps N` keeps each pass in `rep<i>/` (as it keeps it in
`<out>_run<i>`), and `benchmark batch` each library in `<key>/`; a library
named twice in `--libraries`, in any case, runs once. Two libraries whose keys
make one directory name (`foo+bar` and `foo-bar`: other characters than letters,
digits, `-`, `_` and `.` become `-`) are refused (exit 2) before the run, and so
is a key named as a file of the run's own (`run.json`, `plan.v1.json`,
`result.v1.json`) or `.` or `..`.

A planned cell is one arm, `baseline` or `docs`, of one pipeline run: one
target (task: the `--product` or registry key) and rep; its model is
`PROVIDER/MODEL` of `--model`, as the grader is of `--judge`, so one model on
two providers makes two plans. Its subject is the doc source, and with
`evaluate --context7-id ID`, or in `benchmark run|batch` the registry's
`context7_id` of a `context7` source or an `mcp:` source without its own `;id=`,
the source and the library (`context7;id=ID`), so two libraries make two plans. A pipeline run has
scores and no verdict, so both cells of one that ends are `inconclusive`, their
detail the arm's average score; both are `infra_error` when it raises an
error. `evaluate` then exits 1, `benchmark batch` goes on to the next library
and exits 1 at the end; either way the run ends `incomplete` by its cells,
with no `stop`. In `evaluate` and `benchmark run`, an input the pipeline
refuses only once it runs (a cached question set it cannot read or that
differs from the golden set, an empty reused one) exits 2 and ends the run `failed` with that error. Any other
error in a `benchmark run` pass ends it `failed` too, and stops the command. On Ctrl-C or a signal the cells left are `not_run`. Since a
run directory with one eval is what `--eval RUN` reads (docs/runs.md), a
finished `evaluate` or one-pass `benchmark run` can be given to `report eval
--eval RUN`.

## In code

```python
from dokimi.runs.rundir import open_run
from dokimi.runs.scan import runs_root

with open_run(runs_root().path, name="nightly-7") as run:
    run.write_plan(plan)                     # plan.v1, saved as plan.v1.json
    for cell in plan["cells"]:
        status = measure(cell)               # pass, fail, inconclusive, ...
        run.record_cell(cell["cell_id"], status)
    save_artifact("arms", arms, run.artifact_path("arms"))
# the block ended: run.json says complete, result.v1.json has every cell
```

A block that ends normally finishes the run unless it called
`run.finish(status)` itself: `complete` when every planned cell has a measured
status, else `incomplete`. A block that raises records the stop and lets the
exception go on. A run ends once: a second `finish`, or a `write_plan` or
`record_cell` after the end, is refused.

A block that waits on a thread pool cancels the work still queued as it
unwinds (`pool.shutdown(wait=False, cancel_futures=True)`, then the exception
goes on): a `ThreadPoolExecutor`'s own exit waits for every queued item, so
after a signal the record, and the exit, would come only once the whole queue
has run.
