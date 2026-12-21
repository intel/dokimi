<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Feature tree

If an agent ignores a skill, rewriting its contents may solve the wrong problem. Start with discovery to see whether the agent can find it, selection to see whether the agent chooses it, and a task comparison to see what changes when it does. Each illustrated card links to the workflow for that question.

**Availability lives in each card:** “Available on main” means implemented in the reviewed source, not verified in every published release. “Partial” names the implemented portion and its unfinished extension. “Open PR” and “Research” describe development work, not shipped interfaces. An open umbrella issue may contain already implemented pieces.

Reviewed against [ae08a920](https://github.com/intel/dokimi/tree/ae08a92063d4bd180f8e03515ab3068f0c71c291) and open feature PRs on 11 November 2026. Cards that say a PR is on main were rechecked against intel/main on 14 November 2026. This is a capability guide, not a release guarantee. A source checkout reports the last release number, so confirm a development feature with `dokimi <command> --help`, not `--version`, and check the linked PR.

## Browse by question

- **[Does the context help?](experiments.md)**
    - [Does the context help?](experiments.md#01-does-the-context-help) — Compare answers to the same questions with and without guidance. Inspect the pairs behind the average.
    - [Bring your agent context and combine treatments](experiments.md#02-bring-your-agent-context) — Combine docs, skills, profiles and tools in one experiment to see which combination earned its cost.
    - [Compare models & harnesses](experiments.md#04-compare-models-harnesses) — Repeat fixed work across supported setups and compare the cells that returned usable results.
    - [Run real coding tasks](experiments.md#05-run-real-coding-tasks) — Give an agent a coding task and let the task verifier score the work it produced.
    - [Make cost visible](experiments.md#06-make-cost-visible) — Read recorded usage by condition to see what an improvement cost where pricing is available.
- **[Which parts of a skill matter?](skills.md)**
    - [What did the skill teach?](skills.md#07-what-did-the-skill-teach) — Find claims the model learned, already knew, still missed or answered worse after reading the skill.
    - [Read the whole bundle](skills.md#09-read-the-whole-bundle) — Include referenced material and scripts in the measurement when the entry file delegates the work.
    - [Shorten without losing value](skills.md#10-shorten-without-losing-value) — Score shorter candidates and retest the passages or rules most at risk from an edit.
    - [Scan a skill collection](skills.md#11-scan-a-skill-collection) — Inspect a checkout of skills to find entries that need individual review.
    - [Check skill structure and packaging](skills.md#12-check-skill-structure) — Find structural and packaging problems before spending money on a model run.
    - [Check a product skill before paid evaluation](skills.md#check-a-product-skill-before-paid-evaluation) — Check the skill, evidence brief and eval cases locally.
    - [Check bundled scripts](skills.md#43-check-bundled-scripts) — Find line-ending, syntax and lint problems in scripts distributed with a skill.
    - [Check external references](skills.md#44-check-external-references) — Run the online checks to find missing packages or dead links in the skill’s references.
    - [Relate skills to user needs](skills.md#46-relate-skills-to-user-needs) — Compare extracted claims with the needs implied by the skill’s name and description.
- **[Will the agent use it?](discovery.md)**
    - [Will the agent discover and load it?](discovery.md#13-will-the-agent-discover-it) — Check which placements a harness discovers and which instructions actually reach a session.
    - [Will it choose the right skill?](discovery.md#14-will-it-choose-the-right-skill) — Try real requests against competing skills and see which descriptions win or lose.
    - [Why did it choose that tool?](discovery.md#15-why-did-it-choose-that-tool) — Vary tool names, wording and order to see how often each tool is chosen.
    - [Is the docs index agent-ready?](discovery.md#49-check-an-llms-txt-index) — Check an llms.txt index for actionable failures and warnings using the prototype scanner.
    - [Split or merge skills?](discovery.md#18-split-or-merge-skills) — Find candidate overlaps with free hints. Testing whether a split improves routing remains research.
- **[Does repository guidance work?](repositories.md)**
    - [Check repository claims](repositories.md#19-check-repository-claims) — Locate instructions that name missing paths, commands or symbols and inspect the finding in context.
    - [Understand repository scope](repositories.md#20-understand-repository-scope) — Inventory the repository and its tooling before deciding which tasks and guidance to evaluate.
    - [Own a repeatable repo eval](repositories.md#21-own-a-repeatable-repo-eval) — Keep tasks and graders with the repository and compare guidance revisions on repeatable work.
    - [Keep a rule ledger](repositories.md#23-keep-a-rule-ledger) — Connect each rule to the failure it should prevent and review the evidence for keeping it.
    - [Review code with a grader](repositories.md#24-review-code-with-a-grader) — Score a review against a grading contract to see which expected findings the agent caught.
- **[Do the tests cover the work?](eval-design.md)**
    - [Build tasks from real work](eval-design.md#25-build-tasks-from-real-work) — Turn examples of real work into candidate tasks, then validate the reference solution and grader.
    - [Test repository exploration](eval-design.md#26-test-repository-exploration) — Score the files and lines an agent locates against known references without a model judge.
    - [Assess documentation and generate questions](eval-design.md#27-generate-evaluation-questions) — Measure documentation quality and generate questions for a human to review before evaluation.
    - [Which needs are untested?](eval-design.md#28-which-needs-are-untested) — Map cases to declared user needs and identify gaps where the suite offers little evidence.
    - [Which skill rules lack checks?](eval-design.md#29-which-skill-rules-lack-checks) — Map requirements from a skill to checks and see which rules lack a named check.
    - [Can the grader be trusted?](eval-design.md#30-can-the-grader-be-trusted) — Challenge the grader with known outcomes before relying on it to distinguish agent setups.
    - [Is there room to improve?](eval-design.md#31-is-there-room-to-improve) — Identify questions where baseline performance leaves little room to distinguish treatments.
- **[Can the grades be trusted?](judging.md)**
    - [Choose the grading method](judging.md#32-choose-the-grading-method) — Choose how answers will be scored and inspect the evidence supporting the verdict.
    - [Check the judges](judging.md#33-check-the-judges) — Compare judges on shared cases and investigate disagreements before quoting an aggregate.
    - [Ground novelty checks](judging.md#34-ground-novelty-checks) — Check claimed identifiers against tool evidence. Broader execution and source checks are proposed.
- **[What did the agent do?](traces.md)**
    - [Budget and inspect the context](traces.md#35-inspect-the-context-window) — Estimate guidance volume before a run and inspect startup load, tool results and compaction afterward.
    - [Compare execution paths](traces.md#36-compare-execution-paths) — Compare repeated sessions to see whether similar outcomes came from similar tool calls.
    - [Find candidates for ablation](traces.md#37-find-candidates-for-ablation) — Use observed sessions to shortlist instructions for a controlled removal experiment.
- **[Will it keep working?](continuous-evaluation.md)**
    - [Keep results and catch regressions](continuous-evaluation.md#40-catch-the-next-regression) — Save a baseline and inspect regressions against the thresholds you configured.
    - [Compare unsafe behaviour](continuous-evaluation.md#41-compare-unsafe-behaviour) — Compare observed unsafe behaviour across conditions using the supported repository checks.
    - [Close the improvement loop](continuous-evaluation.md#42-close-the-improvement-loop) — Use diagnostics to choose an edit and rerun the measurement. The general optimizer remains research.
    - [Publish evidence with a skill](continuous-evaluation.md#48-publish-evidence-with-a-skill) — Tie an evidence artifact to the tested revision. Automated catalog promotion is still planned.

## Start from an artifact you already have

| In hand | What you can learn |
|---|---|
| A set of questions from users | [Measure what a model knows before you give it documentation](../knowledge-runs.md). Use the per-question results to find gaps to investigate. |
| A Claude Code memory directory | [Check the memory index](../memory.md#memory-lint) for broken links, unlisted files and entries beyond the startup loading limit. |
| A release candidate and a consumer project | [Exercise the shipped product](../delivery.md) in a pinned environment. Check whether the installer, consumer and documented examples work together. |
| Reports from previous checks | [Rank the findings](../opportunities.md) to choose the next fix without another model run. |
| A documentation revision | [Compare static snapshots](../benchmarking-and-comparison.md#static-documentation-benchmark) for changes in coverage, readability, freshness and runnable examples. |
| A pull request | [Run checks from a PR comment](../pr-command.md) and keep the findings with the change being reviewed. |
| A subject descriptor and a suite | [Inspect the subject run directory](../run-directories.md#subjects-run) for the planned comparisons, completed cells and scorecard. Completed cells survive a later interruption. |
| A directory of earlier runs | [Find a run and choose a baseline](../runs.md), or [replay a product experiment](../product-experiment-replay.md) against a fixed setup. |
| Results to share outside Dokimi | [Export task results](../coding-harnesses.md#report-and-raw-data) as JSONL or Parquet, or [generate a dashboard](../quickstart.md#step-6--dashboard-optional). |
| A coding-agent CLI account | [Check the subscription backend](../subscription-backends.md) before starting an experiment that needs the local client. |
| A copied or recently edited skill | [Trace its upstream revision](../external-content.md#provenance-which-upstream-a-copy-came-from-catalog-provenance) and [compare findings before and after an edit](../external-content.md#repair-receipt-catalog-repair-receipt) to see what cleared, appeared or persisted. |
| An evaluation set and a candidate skill | [Check for leaked answers and lock the split](../evaluating-treatments.md#leak-gate-and-split-lock-is-the-candidate-skill-carrying-the-answers) before interpreting a score increase. |
| A PDF or office document | [Materialize Markdown](../ingestion-docling.md) so the same content can enter a documentation experiment. |

## Read a card

The illustration explains one question using concrete documents, task outcomes or trace evidence. Every leaf has its own card, scope and illustration. The text is the accessible equivalent and supplies the limits that cannot fit into the artwork. All examples are fictional; outcome marks illustrate a comparison, not a measured improvement in Dokimi.

Use [reviewing](../reviewing.md) for a cheapest-first workflow, [what Dokimi measures](../what-it-measures.md) for the measurement model, and [user journeys](../user-journeys/README.md) for acceptance criteria. The tree is the capability navigation; those pages serve different purposes.

## Maintaining the cards

When a feature changes, update its availability and working boundary in the owning card. The tree links to that card and deliberately does not duplicate its status. Verify code and release availability separately. Keep open-PR and research links beside the unfinished capability. Do not embed volatile statuses into the illustrations. Preserve card anchors when renaming a title, and link a new topic page from both the [documentation index](../documentation-index.md) and site navigation.

The artwork was generated for this documentation and exported as individual scene crops. It is not a screenshot of a Dokimi GUI. Source-like fragments are visual explanations; use the linked guides for executable commands, manifests and schemas. Illustrations use the repository's navy, blue and cyan palette, with green for positive evidence and orange for findings. Text labels carry the meaning as well as colour.

[Development directions](../development/README.md) expands the plans behind these cards. [Interface migrations](../development/interfaces.md) and [known limitations](../development/limitations.md) explain how open work affects users.
