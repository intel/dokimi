<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Dokimi — A/B testing for agent context

[![docs](https://github.com/intel/dokimi/actions/workflows/docs.yml/badge.svg?branch=main)](https://intel.github.io/dokimi/)
[![codecov](https://codecov.io/gh/intel/dokimi/graph/badge.svg?branch=main)](https://codecov.io/gh/intel/dokimi)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/intel/dokimi/badge)](https://scorecard.dev/viewer/?uri=github.com/intel/dokimi)

Find out whether your agent's skills, documentation and repository instructions improve its work. Dokimi runs the same questions or coding tasks under different context conditions, compares the outcomes, and helps you investigate the difference.

![The same eval set runs on agent A as it is and on agent B with one change; the same grader scores both, and the difference with its p-value decides](dokimi/docs/assets/readme/ab-test.png)

**Asked to build a skill for your product?** [Check whether the CLI, library or docs need a fix first](dokimi/docs/start/product-skill.md#choose-what-to-improve). [Give your agent the assignment or try a complete example](dokimi/docs/start/product-skill.md). Start from public `main` and preview the evaluation without API keys. [Follow the worked interview](dokimi/docs/start/create-skill.md) to draft your own skill.

## What did the skill teach this model?

Dokimi asks the same question with and without the skill. Compare the answers to see which claims helped, which the model already knew, and which deserve a closer look.

[![Four possible outcomes for a claim: the skill improves the answer, the model already knows it, the model still misses it, or the answer gets worse.](dokimi/docs/assets/readme/novelty-outcomes.png)](dokimi/docs/skill-novelty.md)

## Explore what Dokimi can measure

| [Is our repository ready for coding agents?](dokimi/docs/start/repositories.md) | [Can we make our skill shorter without losing what matters?](dokimi/docs/features/skills.md#10-shorten-without-losing-value) |
|---|---|
| [![Is our repository ready for coding agents?](dokimi/docs/assets/features/19-check-repository-claims.webp)](dokimi/docs/start/repositories.md) | [![Can we make our skill shorter without losing what matters?](dokimi/docs/assets/features/10-shorten-without-losing-value.webp)](dokimi/docs/features/skills.md#10-shorten-without-losing-value) |
| Scan your repository for stale instructions and missing paths. Fix a finding, then check what guidance an agent actually loads. | Generate shorter versions automatically. Compare token savings and retained knowledge, then try the best candidate on your own tasks. |

| [Does our MCP docs server help agents answer users?](dokimi/docs/evaluating-treatments.md) | [Does our CLI help an agent finish the job?](dokimi/docs/features/experiments.md#05-run-real-coding-tasks) |
|---|---|
| [![Does our MCP docs server help agents answer users?](dokimi/docs/assets/features/02-bring-your-agent-context.webp)](dokimi/docs/evaluating-treatments.md) | [![Does our CLI help an agent finish the job?](dokimi/docs/assets/features/05-run-real-coding-tasks.webp)](dokimi/docs/features/experiments.md#05-run-real-coding-tasks) |
| Run the same questions with and without documentation from your MCP server. Read the paired answers to see where retrieval helped. | Choose a task your CLI is meant to simplify. Run it in matched environments with and without the CLI, then use the same verifier to check the work. |

**[Explore the full feature catalog →](dokimi/docs/features/README.md)** Follow an agent’s trace, compare models and harnesses, find untested rules or catch regressions in CI.

## Choose your starting point

[Skill author or reviewer](dokimi/docs/start/skills.md) · [Repository maintainer](dokimi/docs/start/repositories.md) · [Evaluator or researcher](dokimi/docs/start/experiments.md) · [Agent / CI operator](dokimi/docs/start/automation.md) · [Contributor](dokimi/docs/start/contributors.md)

## Start with a free check

With Python 3.11 or newer:

```bash
pip install dokimi
dokimi repo scan /path/to/your/repository
```

Replace the path with the repository you want to inspect. The scan makes no model calls. To gate CI on broken guidance, add `--json --fail-on=fail`. 0.2.0 does not have that flag: use a later release, or install from a source checkout with `pip install -e ./dokimi` at its root.

To check a skill collection:

```bash
dokimi catalog check --root /path/to/your/catalog --kind skills
```

Then follow [reviewing a skill or repository](dokimi/docs/reviewing.md) for the next step and its cost. Agent experiments need the selected provider or logged-in harness; executable coding tasks also need their supported container environment. Check [harness support](dokimi/docs/coding-harnesses.md) before choosing a runner.

For scored coding-agent sessions and offline pilot replay, use `dokimi agent run` and `dokimi agent replay`. Use `dokimi eval check --controls` to verify the correct and look-alike wrong solutions. Use the `--arms base,assets` option to measure each shipping helper. See [AI-Ready coding-agent tests](dokimi/docs/coding-harnesses.md#ai-ready-coding-agent-test).

Use `dokimi scorecard build` to turn saved evidence into the AI-Ready badge and twelve-action report. See [AI-Ready scorecards](dokimi/docs/ai-ready-scorecards.md).

Use `dokimi scorecard findings` with release, agent and Choice records to publish grouped findings. Use `dokimi recheck` to rerun the release item, agent sessions or Choice answers for one finding. See the [findings guide](dokimi/docs/ai-ready-scorecards.md#publish-findings-and-recheck-a-fix).

For Level 1 checks of installation, retirements, listings and documentation, use `dokimi release check`. See [AI-Ready release checks](dokimi/docs/start/automation.md#ai-ready-release-checks).

For AI recommendation scans and offline Choice replay, see [AI-Ready visibility scans](dokimi/docs/start/experiments.md#ai-ready-visibility-scans).

## Read the evidence

A skill can teach something new without improving a task, and an instruction can exist without being loaded. Dokimi separates these questions. Knowledge novelty suggests edits to test; it does not mean familiar content is safe to delete. Grader controls help expose blind spots; they do not prove a verifier is infallible.

For methods and recorded studies, see [what Dokimi measures](dokimi/docs/what-it-measures.md), [methodology](dokimi/docs/methodology.md) and [skill novelty evidence](dokimi/docs/skill-novelty-evidence.md). Results belong to the evaluated artifact, task set, model, harness and grader.

**Coding agents:** use [reviewing.md](dokimi/docs/reviewing.md) to evaluate content, and [AGENTS.md](AGENTS.md) to change Dokimi. See also [contributing](CONTRIBUTING.md), [the CLI reference](https://intel.github.io/dokimi/reference/cli/) and [the project vision](VISION.md).

## License

Licensed under the [Apache License, Version 2.0](LICENSE); see [NOTICE](NOTICE) for attribution.
