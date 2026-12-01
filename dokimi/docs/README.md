<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Dokimi: find out what helps your agent

Dokimi evaluates skills, documentation and repository instructions. Check that the content is usable, compare agent outcomes with and without it, and use the evidence to decide what to improve.

## Start with your task

| What do you want to find out? | What you need and what you get |
|---|---|
| [Did documentation quality change?](benchmarking-and-comparison.md#static-documentation-benchmark) | Score a local documentation tree for coverage, freshness, readability and runnable examples. Save the snapshot to compare the next revision. |
| [Do docs, an MCP source or a skill improve answers?](evaluating-treatments.md) | Give the same questions to a model with and without the context. Compare the judged answers against baseline. |
| [Which passages in a skill are worth revisiting?](features/skills.md#07-what-did-the-skill-teach) | Probe a model with and without the skill. Inspect the annotated passages where answers improved or degraded. |
| [Does guidance improve coding task completion?](features/experiments.md#05-run-real-coding-tasks) | Run the same executable tasks under each condition and compare verifier pass rates. |
| [Do repository instructions match the code?](features/repositories.md#19-check-repository-claims) | Scan the paths, symbols and commands named in guidance files and review findings at their source. |
| [What filled the agent’s context window?](features/traces.md#35-inspect-the-context-window) | Inspect a recorded Claude Code trace to see startup load, tool results and compaction. |

[Install Dokimi](start/README.md#install) · [Bring your own evaluation content](external-content.md) · [Browse all features](features/README.md)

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

How the evaluation flows, what each part answers and why it matters: [how the evaluation works](how-evaluation-works.md).

Earlier overview topics now live in [measurement concepts](what-it-measures.md), [results](start/results.md), and the [complete guide index](documentation-index.md).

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

[Evaluate a shipped product](delivery.md) covers release contracts and paired AX scans for a binary-only delivery.
