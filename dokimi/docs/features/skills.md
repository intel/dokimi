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

The bundled `dokimi-fix-opportunities` workflow can use SkillOpt or GEPA to draft a skill fix. The default mode of `dokimi skill propose` runs one SkillOpt error-analysis batch and writes a draft bundle, a unified diff and a report with the selected question IDs. Every mode retains the seed's frontmatter and regular resource files. Run `dokimi content shorten` alongside it when you also want deletion candidates informed by knowledge retention.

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

The engine samples the lowest judged aggregates below 80 (up to six by default). The optimizer provider receives the skill body, selected training questions, answers and judge feedback. Use training data approved for that provider. Proposal generation takes judged single-turn Q&A from an injected skill arm. The input artifact must identify the exact injected seed and confirm answers completed within their token budgets. Review the diff before applying a draft.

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
