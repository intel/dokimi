<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Do the tests cover the work?

[Feature tree](README.md) · [Detailed guide](../external-content.md) · [Skill for designing evals](../../data/skills/dokimi-design-evals/SKILL.md)

A suite can pass every case and still miss the work users care about. Map real requests to cases, inspect the gaps and check that your grader catches a known failure.

## Create a product skill from user work

Give your coding agent the [product skill intake workflow](../../data/skills/dokimi-design-evals/references/product-skill-intake.md)
and point it to the workspace and sources you authorize. Start with a real
task and what a good result looks like. The agent interviews you about gaps,
inspects the product evidence, and records source decisions in `brief.md` so
the work can resume across sessions.

The handoff includes `skills/NAME/SKILL.md`, reviewed scenario notes exported
as skill-creator `evals.json`, and a plan for a reviewer to keep separate holdout
cases. Run the workflow's local checks and [import the cases as answer questions](../answer-formats.md)
before comparing answers with `baseline` and `skill:` arms. The importer
assigns the skill name to every case, so use a separately labeled set for
[skill selection](../evaluating-treatments.md#skill-selection-does-the-agent-load-the-right-skill).
A [worked example](../../data/skills/dokimi-design-evals/references/product-skill-example.md)
shows the brief, skill, and cases.

<a id="25-build-tasks-from-real-work"></a>

## Build tasks from real work

![Build tasks from real work: Turn changes, reviews and references into eval tasks.](../assets/features/25-build-tasks-from-real-work.webp)

**Availability:** Available on main.

Generate candidate tasks from merged-PR inputs, imported review-thread JSON or SCIP references/derives. Inspect generated tasks and preserve provenance; replay generation does not fetch GitHub threads itself.

**Input:** Merged-PR inputs, imported review-thread JSON or a supported SCIP code index, depending on the generation mode.

**Scope and limits:** --from prs / replay / graph; replay consumes JSON, not GitHub itself.

**Result:** Candidate tasks that still need validation and representative sampling.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Replay tasks](../repo-evaluation-contract.md#46-replay-tasks-from-review-threads) · [Graph tasks](../repo-evaluation-contract.md#47-graph-tasks-from-a-code-index) · [Merged-PR tasks](../repo-evaluation-contract.md#48-authoring-tasks-from-merged-pull-requests) · [Implementation](../../dokimi/commands/tasks_generate.py) · [Back to feature tree](README.md)

<a id="26-test-repository-exploration"></a>

## Test repository exploration

![Test repository exploration: Evaluate whether the agent finds the right code.](../assets/features/26-test-repository-exploration.webp)

**Availability:** Available on main.

Evaluate whether an agent locates the relevant file and line for a repository question. Keep localization evaluation distinct from generating graph-based enumeration tasks.

**Input:** Repository localization questions with their reference file/line targets and configured runner.

**Scope and limits:** ExploreBench localization; separate from graph-generated tasks.

**Result:** Per-arm file and line F1 against each task's reference locations, and the delta to a baseline arm; no grader or judge is involved.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../external-content.md#4-exploration-tasks---tasks-root-plus---repo-root) · [Implementation](../../dokimi/commands/explore.py) · [Back to feature tree](README.md)

<a id="27-generate-evaluation-questions"></a>
<a id="38-assess-documentation"></a>

## Assess documentation and generate questions

![Assess documentation and generate questions: Create a task set grounded in the intended user.](../assets/features/27-generate-evaluation-questions.webp)

**Availability:** Available on main.

Before using documentation as agent context, run documentation metrics on structure, freshness, readability and examples; optional Docling ingestion brings non-Markdown content in. Then use the source docs and personas to draft evaluation questions, deduplicate and validate them. Generated questions still need review for relevance, ambiguity and answerability.

**Input:** A documentation corpus, a benchmark spec selecting metrics, and personas or intended-user descriptions for question generation.

**Scope and limits:** Metrics describe the selected corpus/spec, not agent task improvement; example metrics may execute supported code examples, and Docling needs its own dependencies. Generation is a starting point: inspect the resulting checks.

**Result:** Documentation metrics within each metric's scope, and generated questions that need review before becoming an evaluation set.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../quickstart.md) · [Implementation](../../dokimi/commands/questions.py) · [Static benchmark workflow](../benchmarking-and-comparison.md#static-documentation-benchmark) · [Optional ingestion](../ingestion-docling.md) · [Metrics implementation](../../dokimi/commands/run.py) · [Back to feature tree](README.md)

<a id="28-which-needs-are-untested"></a>

## Which needs are untested?

![Which needs are untested?: Map explicit test labels onto a frozen need graph.](../assets/features/28-which-needs-are-untested.webp)

**Availability:** Available on main.

Provide a frozen need graph. dokimi maps each eval check to the graph nodes it grades (a model call per new check, cached in a sidecar). Inspect uncovered needs, relevance and supported coverage floors. Building the graph is a separate step: `dokimi eval graph` (one paid model call, with one retry for an unusable reply when the cap allows it). Drafting is a separate paid step, `dokimi eval draft-evals EVALS --graph GRAPH --draft-evals OUT`: it needs a complete coverage map (run `eval coverage` first), drafts an eval for each uncovered core and rare_critical node into OUT, never into your evals, and keeps only the drafts its mapper maps back to their own node. Each kept draft records its target node, the graph digest, the model and the prompt version. A rerun drafts every target again; drafting does not resume.

**Input:** A frozen need graph and the eval checks; dokimi maps each check to the graph nodes it grades, in a sidecar file.

**Scope and limits:** Basic eval coverage in main; graph builder on main ([#594](https://github.com/intel/dokimi/pull/594) (merged)); broader [#331](https://github.com/intel/dokimi/issues/331).

For executable tasks, the mapper sees the active instruction and excerpts from
task-local checker and verifier sources. Changes to verifier files invalidate
the task's cached mapping.

Coverage map and report paths must be separate from their inputs and outside
verifier directories. With a controls report, both outputs must live outside
the task directories.
An unwritable destination exits 2. If the map becomes unwritable during a run,
the command attempts to save a recovery map and prints its path. Pass that path
to `--map` to resume. A spend stop keeps completed mappings and draws. The
scorecard keeps Action 5 open while mapping is incomplete or stopped.

**Result:** Coverage gaps within the declared need-space model, not all possible user work. The listed gaps are hints to check by hand, and the figures hold for one saved graph: rebuilding the graph of the same skill moved weighted coverage by about 0.08 (mean range over 5 skills, 3 builds each) and named other gaps.

An `evals.json` with no `evals` list (for example, rows under `cases`) is named in a warning, since no eval is read from it. When nothing else is found, the command exits 2.

**Next step:** Run `eval coverage` with your frozen graph; the mapping goes to `coverage-map.json`, not your eval files. Review the graph that `eval graph` builds separately; its generated needs remain hypotheses.

The map keeps entries by graph path, source path and row ID. It records the graph path relative to the map and the evals file or task directory relative to the graph when possible. Suites can share one map even when they use separate copies of the same graph or their manifests link to the same file. Copying or moving a suite together with its graph and map preserves their mappings when those relative paths stay the same. An external map can also follow an unchanged graph moved with its suite on the same filesystem. Older maps without source or graph paths can reuse model results and paid draws when the saved inputs and settings match. Reapply older corrections with `eval coverage --set` to attach them to the intended suite.

A coverage run removes saved mappings and pending draws for deleted rows in the suite it reads. Its `removed_entries` count reports how many completed mappings were removed. Cleanup of older entries without a graph path requires a matching graph digest and a surviving row that matches a saved entry from the same source. Legacy manual corrections stay available for reassignment. Tasks filtered by `--controls-report` keep their saved map entries and can receive explicit `--set` corrections without contributing to coverage. A stopped rerun with another model or draw count keeps the paid draws of rows it did not reach.

[Coverage command reference](https://intel.github.io/dokimi/reference/cli/eval/) · [Implementation](../../dokimi/commands/eval_coverage.py) · [Back to feature tree](README.md)

<a id="29-which-skill-rules-lack-checks"></a>

## Which skill rules lack checks?

![Which skill rules lack checks?: Suggest missing checks from the skill text.](../assets/features/29-which-skill-rules-lack-checks.webp)

**Availability:** Available on main.

The workflow maps checkable statements in a skill to existing checks and lists unmatched statements as candidates. A model-estimated mapping is not a verified coverage score or a gate.

**Input:** A SKILL.md and existing eval rows or executable task checks to map against its requirements.

**Scope and limits:** LLM-estimated candidates from `eval skill-coverage` ([#441](https://github.com/intel/dokimi/pull/441) (merged)), not a verified coverage score.

**Result:** A rule-to-check mapping for review; see `dokimi eval skill-coverage --help`.

**Next step:** Run `dokimi eval skill-coverage --help`, then confirm each candidate by hand; the mapping is estimated.

[Related existing workflow](../external-content.md) · [Back to feature tree](README.md)

<a id="30-can-the-grader-be-trusted"></a>

## Can the grader be trusted?

![Can the grader be trusted?: A null should fail; an oracle should pass.](../assets/features/30-can-the-grader-be-trusted.webp)

**Availability:** Available on main.

Check that a null solution fails and an oracle passes, and that the task's isolation holds. A passing check does not prove that the grader cannot be fooled. Answer-only question sets have a separate red-team check: `eval redteam` tests whether their grading blocks the answers it should (see [answer formats](../answer-formats.md)).

**Input:** A repository with a `.agent-eval/repo-eval.yaml` manifest whose tasks each have a grader and a reference solution, and Docker; the null step grades the untouched workspace. Harbor and BenchFlow task directories are not accepted.

**Scope and limits:** Self-check of executable tasks (null, oracle and isolation checks). No adversarial controls are implemented; `eval redteam` covers answer-grading blocks, not repository task verifiers. Checks cannot prove perfection.

**Result:** Check results exposing weaknesses in the tested grader.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Grader self-check](../repo-evaluation-contract.md#43-self-check-eval-check-no-llm) · [Implementation](../../dokimi/commands/repo_run.py) · [Back to feature tree](README.md)

<a id="31-is-there-room-to-improve"></a>

## Is there room to improve?

![Is there room to improve?: Check headroom before optimizing on the eval.](../assets/features/31-is-there-room-to-improve.webp)

**Availability:** Partial — implemented core with proposed extensions.

Check whether tasks have useful headroom and protect held-out evaluation material. Keep cached replays separate from fresh repetitions when interpreting repeatability.

**Input:** Recorded arm outcomes, reference question content and repetition/cache provenance.

**Scope and limits:** Headroom and run hygiene; the replay provenance fix ([#596](https://github.com/intel/dokimi/pull/596) (merged)) is on main.

**Result:** Headroom diagnostics identifying cases with little room to distinguish variants.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Headroom command reference](https://intel.github.io/dokimi/reference/cli/eval/) · [Headroom guide](../evaluating-treatments.md#headroom-items-a-comparison-cannot-learn-from) · [Leak gate](../evaluating-treatments.md#leak-gate-and-split-lock-is-the-candidate-skill-carrying-the-answers) · [Implementation](../../dokimi/commands/headroom.py) · [Back to feature tree](README.md)

