<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Dokimi: see what your agent does differently

Should you ship the new skill, shorten it, or spend the next afternoon fixing a misleading instruction? Dokimi runs your agent on the same questions or coding tasks with and without the change. You can see which answers improved, which tests started passing, and what the extra context cost.

**One example from a real repository.** On eight oneDAL coding tasks run twice with Haiku 4.5, the agent passed the formatting check in **5 of 16 runs** with the original setup. With named formatting and check commands plus one line in the repository instructions, it passed **12 of 16**. Hidden-test passes moved from **11 to 12**. That gives a maintainer a specific reason to keep the change: it helped this agent produce patches that met the formatting requirement. [See the experiment, controls and newer-model results](preparing-a-repository-evidence.md#e1).

## What could you change next?

- **Help the agent find the right skill.** Two skills in your catalog might both sound right for a request. Test them alongside the actual alternatives, see which one gets picked, then try a different description on the same requests. [Test skill selection](features/discovery.md#14-will-it-choose-the-right-skill) · [Find the sentence that changes selection](skill-sensitivity.md).
- **Trim a skill without guessing what to cut.** Start from a passage the model appears to know already. Compare the full skill with a shorter candidate and check what the model loses before you adopt the edit. [Follow one skill from its first probe through shortening](skill-novelty-walkthrough.md).
- **Find out why a repository rule had no effect.** A coding agent missed the build instruction again. Check whether the harness loaded the file, fetched it later or truncated it. Then compare task results under different guidance. [Probe your own repository](start/repositories.md#2-check-that-instructions-reach-the-agent) · [Run a repository evaluation](repo-evaluation-contract.md).
- **Turn a pile of reports into a fix list.** Bring existing catalog, documentation or evaluation findings together. Dokimi ranks the fixes so you can choose the first change to make, using the evidence you already collected. [Build a ranked list of opportunities](opportunities.md).

## Try a check on a bundled skill

From the `dokimi/` project directory in a source checkout, run:

```bash
python cli.py skill check --root data/skills fastcontext
```

The checker reads the skill locally and prints `description-no-when` for this fixture. Its description names the capability but gives the agent no explicit cue for when to select it. You can act on that finding without an API key. To find out whether a revised description changes real selections, [test it against competing skills](features/discovery.md#14-will-it-choose-the-right-skill).

## Start with your task

| What do you want to find out? | What you need and what you get |
|---|---|
| [Did documentation quality change?](benchmarking-and-comparison.md#static-documentation-benchmark) | Score a local documentation tree for coverage, freshness, readability and runnable examples. Save the snapshot to compare the next revision. |
| [Do docs, an MCP source or a skill improve answers?](evaluating-treatments.md) | Give the same questions to a model with and without the context. Compare the judged answers against baseline. |
| [Which passages in a skill are worth revisiting?](skill-novelty.md#plan-a-first-measurement) | Probe a model with and without the skill. Inspect the annotated passages where answers improved or degraded. |
| [Does guidance improve coding task completion?](coding-harnesses.md#plan-one-run-from-a-source-checkout) | Run the same executable tasks under each condition and compare verifier pass rates. |
| [Do repository instructions match the code?](start/repositories.md#follow-one-finding-through-a-fix) | Scan the paths, symbols and commands named in guidance files and review findings at their source. |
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

[Evaluate a shipped product](delivery.md) covers release contracts and paired AX scans for a binary-only delivery.
