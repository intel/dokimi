<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Dokimi: see what your agent does differently

Should you ship the new skill, shorten it, or spend the next afternoon fixing a misleading instruction? Dokimi runs your agent on the same questions or coding tasks with and without the change. You can see which answers improved, which tests started passing, and what the extra context cost.

The latest PyPI release is [Dokimi 0.3.0](https://pypi.org/project/dokimi/0.3.0/). This site is built from the `main` branch and can cover changes that are still in development. [Release notes and upgrades](release-notes.md)

**One example from a real repository.** On eight oneDAL coding tasks run twice with Haiku 4.5, the agent passed the formatting check in **5 of 16 runs** with the original setup. With named formatting and check commands plus one line in the repository instructions, it passed **12 of 16**. Hidden-test passes moved from **11 to 12**. That gives a maintainer a specific reason to keep the change: it helped this agent produce patches that met the formatting requirement. [See the experiment, controls and newer-model results](preparing-a-repository-evidence.md#e1).

## Choose the question you need answered

| When you are deciding… | What Dokimi shows you |
|---|---|
| **Should we fix the product or write a skill?** | [Reproduce the task without a skill](start/product-skill.md#choose-what-to-improve). Compare a [CLI or MCP change](tool-study.md) or [verify library behavior](product-experiment-replay.md) before adding instructions. |
| **How do I create my first product skill?** | [Give your agent an assignment or try a sample](start/product-skill.md). [Follow the interview](start/create-skill.md) and preview the cost of comparing the draft with a baseline. |
| **Should we ship this context?** | Compare [answers with and without docs, MCP, skills or a profile](evaluating-treatments.md#quick-start). Read the changed answers alongside the aggregate score and cost. For code, [run a task verifier](coding-harnesses.md#plan-one-run-from-a-source-checkout). |
| **What should I change in this skill?** | [Probe and shorten a skill](features/skills.md). See what the model learned, what it already knew and what a shorter version loses. Check bundled scripts and references before a paid run. |
| **Why did the agent ignore my tool or skill?** | [Test discovery and selection](features/discovery.md) against real alternatives. [Change a sentence in the description](skill-sensitivity.md) and see which requests switch. |
| **Does the repository give the agent usable instructions?** | [Find and fix a stale instruction](start/repositories.md#follow-one-finding-through-a-fix), then [check what actually loads and compare task outcomes](features/repositories.md). |
| **What does our eval suite miss?** | [Build cases from real work](features/eval-design.md), find uncovered needs and skill rules, and identify tasks that are already too easy to distinguish variants. |
| **Can I trust this score?** | [Check the grading method and judges](features/judging.md). Inspect disagreements and test whether the grader catches a known failure before using it to select a winner. |
| **Why did this run take more work?** | [Inspect the agent’s trace](features/traces.md) for tool calls, context growth and compaction. Compare repeated runs to see where their paths diverged. |
| **Did a later change undo the improvement?** | [Compare saved results with a baseline](features/continuous-evaluation.md), [run checks on a PR](pr-command.md) and [rank findings](opportunities.md) to choose the next fix. |

**Already have an artifact?** [Check a documentation snapshot](benchmarking-and-comparison.md#static-documentation-benchmark), [test a release candidate as a consumer](delivery.md), [lint a Claude Code memory directory](memory.md), or [measure a model’s starting knowledge](knowledge-runs.md). For a completed or interrupted experiment, [open its plan, recorded cells and scorecard](run-directories.md#subjects-run).

[Browse every illustrated feature and its limits](features/README.md) · [Installation](installation.md) · [System requirements](system-requirements.md) · [Troubleshooting](troubleshooting.md) · [FAQ](faq.md) · [Bring your own evaluation content](external-content.md)

## Try a check on a bundled skill

From the `dokimi/` project directory in a source checkout, run:

```bash
python cli.py skill check --root data/skills fastcontext
```

The checker reads the skill locally and prints `description-no-when` for this fixture. Its description names the capability but gives the agent no explicit cue for when to select it. You can act on that finding without an API key. To find out whether a revised description changes real selections, [test it against competing skills](features/discovery.md#14-will-it-choose-the-right-skill).

<a id="start-with-your-task"></a>

For a workflow from setup through interpretation, choose a guide for [skill authors](start/skills.md), [repository maintainers](start/repositories.md), [evaluators](start/experiments.md), [automation and CI](start/automation.md), or [contributors](start/contributors.md).

## Understand the result

![One context change compared on the same tasks](assets/features/01-does-the-context-help.webp)

A static check finds structural problems. A loading check establishes what reached the agent. A knowledge probe diagnoses what the context adds. A task comparison measures outcomes on the tested work. These answer different questions; a pass in one does not establish a pass in the others.

[Read results and choose the next step](start/results.md) · [Measurement concepts](what-it-measures.md) · [Methods and evidence](methodology.md)

## Explore further

- [All guides](documentation-index.md): the complete document index.
- [CLI reference](https://intel.github.io/dokimi/reference/cli/): commands and options generated from code.
- [Source and contribution guidance](https://github.com/intel/dokimi).

The illustrations explain examples, not measured results. Feature cards distinguish implemented functionality from proposed extensions. A source checkout reports the last release number, so confirm a development feature with `dokimi <command> --help`, not `--version`.

<a id="what-it-is"></a>
<a id="which-parts-help-novelty"></a>
<a id="shorten-the-skill-without-losing-what-matters"></a>
<a id="are-the-evals-good-enough"></a>
<a id="what-measuring-shows"></a>
<a id="what-can-be-compared-arms"></a>
<a id="example-results"></a>
<a id="explore"></a>

[Follow a question from generation through judging and reporting](how-evaluation-works.md).

<a id="dokimi-measure-what-actually-helps-an-agent"></a>
<a id="content-novelty-which-parts-help"></a>
<a id="repositories-as-subjects-does-the-repos-own-guidance-land"></a>
<a id="documentation-index"></a>
<a id="user-journeys"></a>
<a id="using-dokimi"></a>
<a id="content-novelty"></a>
<a id="repository-evaluation"></a>
<a id="extending-dokimi"></a>

[Features in development](development/README.md) describes the work underway and its limits; [known limitations](development/limitations.md) helps interpret current results.
