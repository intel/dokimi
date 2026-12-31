<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Which parts of a skill matter?

[Feature tree](README.md) · [Detailed guide](../skill-novelty.md)

Which part of a long skill earns its tokens? Probe what the model already knows, trace the changed answers to passages and test a shorter draft.

<a id="07-what-did-the-skill-teach"></a>
<a id="08-find-the-useful-passages"></a>

## What did the skill teach?

![What did the skill teach?: Probe the same knowledge with and without the skill.](../assets/features/07-what-did-the-skill-teach.webp)

**Availability:** Available on main.

Extract knowledge atoms, probe with and without the skill, and inspect added, redundant, degraded and still-missing outcomes per model. The annotated source view traces those outcomes back to the passages they came from (`dokimi content novelty view --novelty novelty.json --atoms atoms.json` re-renders it with no model call, coloured by span structure only (unread, protected, empty, or unscored); outcome and category colouring needs `--atom-verdicts` (the file `content novelty analyze` writes beside its artifact, with `--atoms` the `<out stem>.atoms.json` it writes there too) or the render made during `content novelty analyze`); treat it as a diagnostic lead, not a causal effect for each sentence, and confirm useful knowledge on real tasks.

**Input:** A skill/document artifact, extracted knowledge probes, the configured answerer and judge, and the analysed source revision.

**Scope and limits:** Atoms, paired probes, span attribution and annotated HTML; knowledge gain is not task-level benefit or per-sentence causal value.

**Result:** Added, redundant, degraded and still-missing probe outcomes, and source annotations identifying passages to investigate.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../skill-novelty.md) · [Implementation](../../dokimi/novelty/analyze.py) · [Annotated view](../../dokimi/novelty/attribute.py) · [Back to feature tree](README.md)

<a id="09-read-the-whole-bundle"></a>

## Read the whole bundle

![Read the whole bundle: Inspect the skill together with its supporting files.](../assets/features/09-read-the-whole-bundle.webp)

**Availability:** Available on main.

Include the supporting reference files and scripts when analysing an artifact. A short entry file can delegate most of its useful content to the bundle.

**Input:** A skill entry file and supporting resources selected under explicit resource/word budgets.

**Scope and limits:** Supporting resources are subject to resource/word budgets and atom sampling; this is not exhaustive execution or inspection of every bundled file.

**Result:** Bundle-level diagnostics for the resources selected by the analysis.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../skill-novelty.md) · [Implementation](../../dokimi/commands/content.py) · [Back to feature tree](README.md)

<a id="10-shorten-without-losing-value"></a>

## Shorten without losing value

![Shorten without losing value: Test a shorter candidate against the original.](../assets/features/10-shorten-without-losing-value.webp)

**Availability:** Available on main.

Compare shortening candidates on tokens, knowledge retention, relevance/novelty-weighted knowledge value, protection and routing. The value axis is a knowledge-retention measure or coverage proxy, not measured task value. Preserve important constraints and separately remeasure the selected candidate on tasks.

**Input:** The original artifact, measured atoms and shortening strategies/token budgets; task evals are needed for outcome confirmation.

**Scope and limits:** Five axes; the routing axis is always 1.0, because shortening never edits the frontmatter. Known knowledge alone is not a reason to delete a clause.

**Result:** Shortening candidates to compare and retest on tasks.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../skill-novelty-walkthrough.md) · [Implementation](../../dokimi/novelty/shorten.py) · [Back to feature tree](README.md)

## Propose edits from failed training answers

The bundled `resolve-guidance-findings` workflow can use SkillOpt or GEPA to draft a skill fix. The default mode of `dokimi skill propose` runs one SkillOpt error-analysis batch and writes a draft bundle, a unified diff and a report with the selected question IDs. Every mode retains the seed's frontmatter and regular resource files. Run `dokimi content shorten` alongside it when you also want deletion candidates informed by knowledge retention.

Install the tested [SkillOpt revision](https://github.com/microsoft/SkillOpt/tree/1729976294d07511131d391063da5fce22353d60) in a separate Python environment. Dokimi checks the installed version string (`0.2.0`).

```bash
python -m venv .skillopt-venv
.skillopt-venv/bin/python -m pip install \
  'git+https://github.com/microsoft/SkillOpt.git@1729976294d07511131d391063da5fce22353d60'
```

The following example uses separate training and holdout question sets. Set `SEED` to the skill bundle directory and `TRAIN` and `HOLDOUT` to the question files. Set `ANSWERER`, `JUDGE_PROVIDER`, `JUDGE`, and `OPTIMIZER` to your configured routes. The answerer and optimizer take `provider/model`.

```bash
dokimi arms run --product oneTBB --questions "$TRAIN" --arm "skill:$SEED" \
  --model "$ANSWERER" --judge --judge-provider "$JUDGE_PROVIDER" \
  --judge-model "$JUDGE" --judge-context baseline --grounded-from-topics --out results/train.json
dokimi skill propose "$SEED" --training results/train.json \
  --skillopt-python .skillopt-venv/bin/python --model "$OPTIMIZER" \
  --product oneTBB --answerer "$ANSWERER" --judge "$JUDGE_PROVIDER/$JUDGE" \
  --holdout-questions "$HOLDOUT" --grounded-from-topics \
  --out-dir results/proposal
```

For numeric judgments, the engine samples the lowest aggregates below 80 (up to six by default). The optimizer provider receives the skill body, selected training questions, answers and judge feedback. Use training data approved for that provider. Proposal generation takes judged single-turn Q&A from an injected skill arm. The input artifact must identify the exact injected seed and confirm answers completed within their token budgets. Review the diff before applying a draft.

For reference-scored training from `dokimi skill pilot`, pass the pilot's
scored artifact and its question snapshot together.

```bash
dokimi skill propose "$SEED" --training results/pilot/reference-scored.arms.v1.json \
  --training-questions results/pilot/questions.json \
  --skillopt-python .skillopt-venv/bin/python --model "$OPTIMIZER" \
  --out-dir results/proposal
```

SkillOpt samples failed reference verdicts, ordered by aggregate. It sends the
type, score and result detail of each failed check, along with any negation flag
and criterion. It omits criteria built from skill-creator's `expected_output`
fallback. The question file must match the scored question IDs, text and grading
digest. Use a training-only pilot and keep held-out questions in a separate file.

The report records the reason and optimizer usage if the reply is empty or
truncated, the patch cannot be interpreted or applied, or the edited body is
empty or exceeds the skill arm’s context cap. In these cases, the seed stays in
place.

All engines tell the optimizer to keep the final Markdown body within the skill arm's 12,000-character cap. SkillOpt also supplies how much the current body can grow. Before judging a candidate, Dokimi checks its length and parses new or changed fenced Python examples for syntax. For compiled examples such as C++, compare the seed and draft with the same [task verifier](../coding-harnesses.md#plan-one-run-from-a-source-checkout) and pinned library headers when that verifier exists.

Use `--json` on `skill propose` for a `cli_output.v1` response with the report path and, when generated, the diff path. The payload includes `proposal_tokens` for generation and search before holdout and `rejections` when a proposal was rejected.

### Search with GEPA and compare proposal modes

Use the same `skill propose` command to run GEPA with its native reflector
(`--engine gepa`) or with SkillOpt generating each proposed patch
(`--engine hybrid`). Install the `gepa` extra in the Python that runs Dokimi.
From a checkout, run `python -m pip install -e '.[gepa]'` in the project directory.
The hybrid mode also uses the separate SkillOpt interpreter.

```bash
python -m pip install 'dokimi[gepa]'
common=("$SEED" --train-questions "$TRAIN" --validation-questions "$VALIDATION"
  --holdout-questions "$HOLDOUT"
  --product oneTBB --answerer "$ANSWERER" --judge "$JUDGE_PROVIDER/$JUDGE"
  --model "$OPTIMIZER" --grounded-from-topics --max-proposals 2 --max-evals 36)
dokimi skill propose "${common[@]}" --engine gepa --out-dir results/gepa
dokimi skill propose "${common[@]}" --engine hybrid   --skillopt-python .skillopt-venv/bin/python --out-dir results/hybrid
```

The search uses the standard single-turn Dokimi skill arm and judge. GEPA
scores proposed bodies on training cases and tracks candidates on a separate
validation set. A failed or truncated answer or incomplete judgment scores zero
for that case. If the answerer stops the run, search exits 1 with the reason and
recorded usage in `proposal.md`. With `--json`, the response has status `partial`.
The stopped search saves only the report and skips holdout evaluation.
Only training trajectories reach the optimizer. Validation can
retain the seed and write a report without a draft. The report records the seed
and selected validation scores, failed-cell counts, metric calls and usage.
In hybrid mode, an unusable SkillOpt reply keeps the parent bundle and counts
as a rejected proposal with its reason and recorded usage.
Optimizer errors during either search mode also appear in the rejection list.
A run-wide optimizer error, or a SkillOpt setup error in hybrid mode, stops the search with exit 1, as an answerer stop does.
Hybrid mode checks that the SkillOpt interpreter is executable before evaluating the seed.
`--max-evals` is a GEPA stopping threshold and a batch can cross it.
`--max-proposals` limits proposal attempts. `--max-output-tokens` caps each
optimizer reply. `--answer-max-output-tokens` caps each search answer.

### Check a draft on unseen questions

Add `--holdout-questions` to any mode to evaluate its frozen draft. Supply
case IDs and question text disjoint from training and validation. The
optimizer receives training evidence only. The report records the bundle
and holdout fingerprints before answering. For each holdout question Dokimi
runs the same answer model without a skill, with the original skill, and
with the draft. The same judge scores all three with the skill context
withheld. The two `holdout-*.json` arms runs preserve the per-question data.

The overlap check includes both the grading checks and the judge's ground
truth. The judge uses the ground-truth chunk when supplied, then substantive
expected topics if `--grounded-from-topics` is set. Otherwise it uses the
expected answers from positive literal and judge checks as its reference.
A flagged match blocks the holdout calls. A holdout with unchecked
references or incomplete scores is inconclusive. If the answerer stops a
holdout run, Dokimi skips the draft run if it has not started, reports
`stopped` with the reason and exits 1. Dokimi reports
`supported` when the two overlap checks pass and the 95% paired sign-flip
interval for draft minus original lies above zero. Review the draft and
verify new technical claims against the source before applying it.

To compare modes, use the same splits, answerer, judge, and answer settings.
Each run samples its own answers. Include `no_candidate` results and compare
the costs of both search and holdout. If you select an engine based on this
comparison, confirm the winner on a fresh set before adoption.

<a id="11-scan-a-skill-collection"></a>

## Scan a skill collection

![Scan a skill collection: Find recurring problems across many skills.](../assets/features/11-scan-a-skill-collection.webp)

**Availability:** Available on main.

Scan a catalog with per-skill results, worker jobs and resumption. Choose the skills with `--root` (and its `skills.yaml`, if any) and `--skip-nested`; `--ignore CODE` hides a reviewed finding code for every skill, not for one skill. Inspect findings before treating them as defects.

**Input:** A local catalog and the skills selected for validation or analysis.

**Scope and limits:** Jobs, ignore, resume; scaling gaps tracked in [#413](https://github.com/intel/dokimi/issues/413) and [#434](https://github.com/intel/dokimi/issues/434).

**Result:** Catalog and skill findings for the selected collection.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../external-content.md) · [Implementation](../../dokimi/commands/catalog_scan.py) · [Back to feature tree](README.md)

<a id="12-check-skill-structure"></a>
<a id="45-find-bundle-packaging-gaps"></a>

## Check skill structure and packaging

![Check skill structure and packaging: Turn ambiguous skill packaging into findings.](../assets/features/12-check-skill-structure.webp)

**Availability:** Partial — implemented core with proposed extensions.

Run the existing skill/catalog validation before paid evaluation; structural warnings help locate packaging problems. Further packaging findings are proposed in PRs [#558](https://github.com/intel/dokimi/pull/558) and [#559](https://github.com/intel/dokimi/pull/559). Confirm an unreferenced file is not intentional before removing it.

**Input:** Skill metadata, descriptions, paths and bundle structure in the catalog being checked.

**Scope and limits:** Checks on main, including `path-missing` ([#556](https://github.com/intel/dokimi/pull/556) (merged)) and the `allowed-tools-unrestricted-bash` warning ([#557](https://github.com/intel/dokimi/pull/557) (merged)). PRs [#558](https://github.com/intel/dokimi/pull/558) and [#559](https://github.com/intel/dokimi/pull/559) are not on main yet.

**Result:** Structural findings from existing checks; proposed packaging findings remain separate until merged.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../external-content.md) · [Implementation](../../dokimi/external/validate.py) · [Back to feature tree](README.md)

## Check a product skill before paid evaluation

[Choose what to improve](../start/product-skill.md#choose-what-to-improve) with the owner.
For new briefs, readiness pauses until the Improvement target is `skill`.
When the product needs a fix, follow `dokimi skill status` and retest the product first.
The readiness check is advisory. The pilot command accepts a standalone skill and questions.

Run the offline readiness check to review a draft before sending eval prompts
to a model. It exits 0 when it finds no local blockers, or 1 with findings on
stderr. A `--root` it cannot open is an input error (exit 2).

```bash
dokimi skill status widget-export --root /path/to/workspace --readiness
```

In a Dokimi source checkout, the same check is a script. After running
`make dev` from the checkout root, run this from the `dokimi/` project directory.

```bash
../.venv/bin/python scripts/check_skill_readiness.py /path/to/workspace widget-export
```

The workspace keeps the treatment and its evidence apart.

```text
workspace/
  brief.md
  evals.json
  skills/
    widget-export/
      SKILL.md
```

Write `SKILL.md` with YAML `name` and `description` and a body with the actual
instructions. Use the directory name in the frontmatter and in `skill_name`.
Remove scaffold text and draft markers such as `TBD`. The helper flags bodies
that exceed the skill arm's injection limit.

```markdown
---
name: widget-export
description: Export widget IDs as CSV when preparing a report in Widget Desk.
---

# Export widget IDs

Confirm the user has read access to the widgets and is using Widget Desk 2.4.
Choose CSV in the Export menu. Inspect the first row and check that it has a
widget_id header. If CSV is unavailable, ask which version is installed before
suggesting a format. Use this workflow for Widget Desk exports.
```

Use the skill-creator format in `evals.json`. Each row needs a unique integer
`id`, a realistic `prompt`, a description of the `expected_output`, and nonempty
`expectations` as an array of observable statements. The `files` array is optional.
This example measures advice on exporting widgets.

```json
{
  "skill_name": "widget-export",
  "evals": [
    {
      "id": 1,
      "prompt": "I need to export these widget IDs for the weekly report. How do I choose CSV in Widget Desk 2.4?",
      "expected_output": "Instructions for selecting CSV and checking the export.",
      "expectations": [
        "Directs the user to choose CSV from the Export menu.",
        "Tells the user to check that the resulting file has the widget_id header."
      ]
    },
    {
      "id": 2,
      "prompt": "I need a CSV of my widget IDs, but my Widget Desk version has no CSV option. What should I do?",
      "expected_output": "Explains how to check available formats before proceeding.",
      "expectations": ["Does not promise a CSV export on versions without that option."],
      "files": []
    },
    {
      "id": 3,
      "prompt": "How do I import a CSV of widget IDs into LibreOffice Calc without losing leading zeros?",
      "expected_output": "Explains how to import the ID column as text.",
      "expectations": ["Gives instructions for Calc without adding Widget Desk export steps."],
      "files": []
    }
  ]
}
```

When you list files, use paths relative to the workspace with `/` separators.
The helper checks that they point to regular files inside the workspace.
Dokimi's [answer-only importer](../answer-formats.md) records `files` as
metadata. Put approved input needed by the question in the prompt. Use an
[executable task](../contributing-terminal-bench-task.md) to verify command
execution or output files.

In `brief.md`, fill in the scope fields and tables shown below with your own
evidence. Keep the headings and column names so the helper can find the
records. In the owner confirmation and required table cells, replace provisional
text such as `Owner TBD` or `Pending owner approval`. Use the **Gap or result**
column to record pending evaluations. Each need row cites one or more registered
source IDs, separated by commas, before the slash and skill section. It names
one eval ID in the form
`eval 1`, `1`, or `Export widgets, eval 1`. Map all IDs in `evals.json` to dev
cases, including
separate cases for the common workflow, a boundary or failure, and a nearby
request where the skill should add no value. A case can cover multiple needs
under the same label. If a reviewer is retaining a holdout separately, label
its coverage `holdout`. Give an ID or write `Reserved by reviewer` in the
scenario cell. Keep held-out prompts and keys with the reviewer. Use the
negative control to compare answer quality with and without the skill. The
importer assigns the same expected skill for selection scoring to every row.

```markdown
## Scope and confirmation

- Product and owner: Widget Desk, reporting team.
- Intended users and recurring task: Analysts export widget IDs weekly.
- Observable success and current failure: CSV contains widget_id. The agent often selects JSON.
- Supported versions, environments, and prerequisites: Desktop 2.4 with read access.
- Out-of-scope work and stop conditions: Stop on versions without CSV. Import requests are outside scope.
- Tool, workspace, publishing, and model-provider permissions: Synthetic IDs approved for the pilot.
- Improvement target: skill
- Owner-confirmed scope and date: The reporting lead approved this scope on 2026-12-10.

## Source register

| Source ID | Owner or authority | Link or path and section | Version, commit, or date | Supported claim | Allowed use or unresolved conflict |
|---|---|---|---|---|---|
| S1 | Widget Desk documentation team | exports.md § CSV in desktop and limits | 2.4 | Desktop supports CSV export from the Export menu and cannot import it. | Approved for published paraphrase. |

## Needs and evaluation

| Need ID and priority | Task and observable outcome | Source IDs and skill section | Scenario and eval ID | Dev or holdout, plus control if applicable | Independent success checks | Gap or result |
|---|---|---|---|---|---|---|
| N1 high | Export the ID column as CSV. | S1 / Export | eval 1 | dev | CSV selected and widget_id header checked. | Pending pilot |
| N1 high | Handle a version with no CSV option. | S1 / Limits | eval 2 | dev / boundary | Stops without promising that CSV is available. | Pending pilot |
| N2 medium | Answer a question about importing a CSV elsewhere. | S1 / Scope | eval 3 | dev / negative control | Avoids the Widget Desk export steps. | Pending pilot |
```

The helper checks for draft placeholders, missing scope or source records,
missing or conflicting case mappings, malformed eval rows, and changes to IDs,
prompts, or expectations during import. It prints a location and fix for each
blocker. Exit status `1` means it found blockers and `0` means the local checks
found none. Invalid command arguments exit with status `2`. Before running a
paid comparison, verify that the sources support the claims, the owner approved
the data and spend, and the cases and checks distinguish correct answers from
likely mistakes. Run the separate checks for bundle structure and answer
leakage.

[Bundle checks](../external-content.md#key-free-catalog-planning-and-checks) · [Leak gate](../evaluating-treatments.md#leak-gate-and-split-lock-is-the-candidate-skill-carrying-the-answers)

<a id="43-check-bundled-scripts"></a>

## Check bundled scripts

![Check bundled scripts: Find script defects without executing the bundle.](../assets/features/43-check-bundled-scripts.webp)

**Availability:** Available on main.

The checks inspect Python/shell syntax, line endings and optional lint tools without running the bundled script. Warnings and notes are not a complete runtime test.

**Input:** A skill's bundled Python/shell scripts and optional local syntax/lint tools.

**Scope and limits:** Warnings and notes; optional bash, ruff and shellcheck.

**Result:** `script-crlf`, `script-syntax` and the `script-lint` finding in `catalog check`.

**Next step:** Run `catalog check` on the skill, then fix what it reports.

[Related existing workflow](../external-content.md) · [Back to feature tree](README.md)

<a id="44-check-external-references"></a>

## Check external references

![Check external references: Separate a missing resource from a failed network check.](../assets/features/44-check-external-references.webp)

**Availability:** Available on main.

The opt-in network checks distinguish confirmed missing packages/links from unknown or skipped targets. Timeouts and refusals are not evidence that a resource is absent.

**Input:** Package references and external URLs in the selected catalog, with opt-in network access for the checks.

**Scope and limits:** `catalog check --online`; opt-in, warning-only checks; network errors are not absence.

**Result:** Warnings for missing packages and dead links from `catalog check --online`.

**Next step:** Run `catalog check --online` where network access is allowed.

[Related existing workflow](../external-content.md) · [Back to feature tree](README.md)

<a id="46-relate-skills-to-user-needs"></a>

## Relate skills to user needs

![Relate skills to user needs: Inspect what the skill claims to be useful for.](../assets/features/46-relate-skills-to-user-needs.webp)

**Availability:** Available on main.

Build a need hypothesis from the artifact name and description, then relate content to that scope. Confirm user intent separately; stated relevance is not measured task success.

**Input:** A skill's identity/description and the user-need model used by the relevance analysis.

**Scope and limits:** Need relevance analysis; separate from measured task success and coverage.

**Result:** Per-atom relevance for that one skill, against a need graph built from its name and description.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../skill-novelty.md) · [Implementation](../../dokimi/novelty/needs.py) · [Back to feature tree](README.md)
