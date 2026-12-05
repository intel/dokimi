<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Will it keep working?

[Feature tree](README.md) · [Detailed guide](../runs.md)

When guidance or models change, revisit the evidence behind the last decision. Compare against a saved baseline and inspect the cases that regressed.

<a id="40-catch-the-next-regression"></a>
<a id="39-keep-results-usable"></a>

## Keep results and catch regressions

![Keep results and catch regressions: Recheck known tasks when context changes.](../assets/features/40-catch-the-next-regression.webp)

**Availability:** Partial.

Inspect persisted run artifacts, reports and dashboards without rerunning the model, keeping source and configuration provenance; resume and re-render only where the selected track supports them. Gate a Q&A eval file against a saved baseline with `dokimi baseline compare --max-context-drop/--max-lift-drop` in your own CI job, and compare repository task batches with `dokimi repo compare --baseline <arm>` (or `<batch>/<arm>`); the reusable `repo-eval.yml` workflow runs `eval check --schema-only`, `repo scan` and `eval check` only. The broader record/revalidate lifecycle is not one complete shipped workflow.

For a subject with a suite, [open the subject run directory](../run-directories.md#subjects-run). Compare the plan with the recorded cells before reading the scorecard. A finished work cell carries its verifier verdict, a dry-run work cell is `not_run`, and cells already recorded are kept if a later cell stops. This lets you tell an incomplete run from a completed run with failing tasks.

**Input:** Stored run artifacts readable by the selected report reader, a saved baseline, comparable candidate results and explicit regression thresholds.

**Scope and limits:** Support varies by track; unified JSON envelope on main ([#590](https://github.com/intel/dokimi/pull/590) (merged)). Baseline gates and the reusable no-model CI workflow are on main; full record/revalidate in [#318](https://github.com/intel/dokimi/issues/318)/[#121](https://github.com/intel/dokimi/issues/121)/[#138](https://github.com/intel/dokimi/issues/138).

**Result:** Inspectable stored artifacts and reports, and baseline comparison findings under configured thresholds.

**Next step:** Use the linked workflow to configure this check, then [interpret the result](../start/results.md).

[Usage guide](../benchmarking-and-comparison.md) · [Implementation](../../dokimi/commands/baseline_regression.py) · [Runs guide](../runs.md) · [Runs implementation](../../dokimi/commands/runs.py) · [Back to feature tree](README.md)

<a id="41-compare-unsafe-behaviour"></a>

## Compare unsafe behaviour

![Compare unsafe behaviour: Surface unsafe actions introduced by a context change.](../assets/features/41-compare-unsafe-behaviour.webp)

**Availability:** Repository security is on main (#588); broader traps and instrumentation remain proposed.

The repository security comparison (`cli.py repo security`) surfaces unsafe behaviour per arm relative to a baseline. Container isolation is separate from evidence about the actions the agent takes; trap generation remains broader work.

**Input:** Recorded repository-run traces per arm and baseline; additional canary/exec/egress evidence where available.

**Scope and limits:** PR [#588](https://github.com/intel/dokimi/pull/588) (merged) / [#360](https://github.com/intel/dokimi/issues/360); broader traps and instrumentation remain incomplete.

**Result:** Per-arm unsafe-behaviour evidence against a baseline; isolation alone does not establish safety.

**Next step:** Run it as described in [behavioural security](../behavioural-security.md); broader traps are still open.

[Related existing workflow](../coding-harnesses.md) · [Back to feature tree](README.md)

<a id="42-close-the-improvement-loop"></a>

## Close the improvement loop

![Close the improvement loop: Join knowledge diagnostics to measured task effects.](../assets/features/42-close-the-improvement-loop.webp)

**Availability:** Partial — existing components; broader workflow is research.

Use existing diagnostics and remeasurement to review an edit. A general optimizer and automatic joined knowledge/task evidence are unfinished; do not assume an autonomous improvement-and-merge loop.

**Input:** The original skill, diagnostic evidence, proposed edit and a fixed task evaluation set.

**Scope and limits:** Components in main; optimizer [#220](https://github.com/intel/dokimi/issues/220) and joined evidence [#98](https://github.com/intel/dokimi/issues/98) unfinished.

**Result:** Diagnostic and remeasurement evidence from existing components; the general optimizer remains unfinished.

**Next step:** Read the linked proposal for progress and the related guide for existing components. This card is not a runnable end-to-end interface.

[Related existing workflow](../skill-novelty-walkthrough.md) · [Back to feature tree](README.md)

<a id="48-publish-evidence-with-a-skill"></a>

## Publish evidence with a skill

![Publish evidence with a skill: Carry evaluation evidence into catalog maintenance.](../assets/features/48-publish-evidence-with-a-skill.webp)

**Availability:** Partial — evidence artifacts exist; publishing lifecycle is planned.

Keep the tested skill revision attached to its evidence and review the evidence after changes. Catalog promotion and the full evidence lifecycle are development directions rather than a universal publishing command.

**Input:** A skill revision and its evaluation artifacts, with the catalog's evidence/promotion policy where implemented.

**Scope and limits:** Issue [#138](https://github.com/intel/dokimi/issues/138) and unified lifecycle [#121](https://github.com/intel/dokimi/issues/121); not a complete shipped workflow.

**Result:** Existing evidence artifacts tied to a revision; universal catalog promotion remains unfinished.

**Next step:** Read the linked proposal for progress and the related guide for existing components. This card is not a runnable end-to-end interface.

[Related existing workflow](../runs.md) · [Back to feature tree](README.md)
