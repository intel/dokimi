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

## What did the skill teach this model?

Dokimi asks the same question with and without the skill. Compare the answers to see which claims helped, which the model already knew, and which deserve a closer look.

[![Four possible outcomes for a claim: the skill improves the answer, the model already knows it, the model still misses it, or the answer gets worse.](dokimi/docs/assets/readme/novelty-outcomes.png)](dokimi/docs/skill-novelty.md)

## Explore what Dokimi can measure

| [What did the skill teach?](dokimi/docs/features/skills.md#07-what-did-the-skill-teach) | [Will the agent pick the right skill?](dokimi/docs/features/discovery.md#14-will-it-choose-the-right-skill) |
|---|---|
| [![What did the skill teach?](dokimi/docs/assets/features/07-what-did-the-skill-teach.webp)](dokimi/docs/features/skills.md#07-what-did-the-skill-teach) | [![Will the agent pick the right skill?](dokimi/docs/assets/features/14-will-it-choose-the-right-skill.webp)](dokimi/docs/features/discovery.md#14-will-it-choose-the-right-skill) |
| See which claims the model learned, already knew, still missed or answered worse after reading the skill. | Give it a real request and competing skills. Change a description and see which requests switch. |

| [Does better guidance lead to better code?](dokimi/docs/features/experiments.md#05-run-real-coding-tasks) | [Can you trust the grader?](dokimi/docs/features/eval-design.md#30-can-the-grader-be-trusted) |
|---|---|
| [![Does better guidance lead to better code?](dokimi/docs/assets/features/05-run-real-coding-tasks.webp)](dokimi/docs/features/experiments.md#05-run-real-coding-tasks) | [![Can you trust the grader?](dokimi/docs/assets/features/30-can-the-grader-be-trusted.webp)](dokimi/docs/features/eval-design.md#30-can-the-grader-be-trusted) |
| Run the same coding task with both versions of the instructions and let the task verifier check each result. | Give the grader a known failure and check whether it catches the mistake before you rely on its scores. |

**[Explore the full feature catalog →](dokimi/docs/features/README.md)** Follow an agent’s trace, compare models and harnesses, find untested rules or catch regressions in CI.

## Choose your starting point

[Skill author or reviewer](dokimi/docs/start/skills.md) · [Repository maintainer](dokimi/docs/start/repositories.md) · [Evaluator or researcher](dokimi/docs/start/experiments.md) · [Agent / CI operator](dokimi/docs/start/automation.md) · [Contributor](dokimi/docs/start/contributors.md)

## Start with a free check

With Python 3.11 or newer:

```bash
pip install dokimi
dokimi repo scan /path/to/your/repository
```

Replace the path with the repository you want to inspect. The scan makes no model calls. To gate CI on broken guidance, add `--json --fail-on=fail`; until a release after 0.2.0 ships that flag, install from a source checkout with `pip install -e ./dokimi` at its root.

To check a skill collection:

```bash
dokimi catalog check --root /path/to/your/catalog --kind skills
```

Then follow [reviewing a skill or repository](dokimi/docs/reviewing.md) for the next step and its cost. Agent experiments need the selected provider or logged-in harness; executable coding tasks also need their supported container environment. Check [harness support](dokimi/docs/coding-harnesses.md) before choosing a runner.

For scored coding-agent sessions and offline pilot replay, use `dokimi agent run` and `dokimi agent replay`. See [AI-Ready coding-agent tests](dokimi/docs/coding-harnesses.md#ai-ready-coding-agent-test).

## Read the evidence

A skill can teach something new without improving a task, and an instruction can exist without being loaded. Dokimi separates these questions. Knowledge novelty suggests edits to test; it does not mean familiar content is safe to delete. Grader controls help expose blind spots; they do not prove a verifier is infallible.

For methods and recorded studies, see [what Dokimi measures](dokimi/docs/what-it-measures.md), [methodology](dokimi/docs/methodology.md) and [skill novelty evidence](dokimi/docs/skill-novelty-evidence.md). Results belong to the evaluated artifact, task set, model, harness and grader.

**Coding agents:** use [reviewing.md](dokimi/docs/reviewing.md) to evaluate content, and [AGENTS.md](AGENTS.md) to change Dokimi. See also [contributing](CONTRIBUTING.md), [the CLI reference](https://intel.github.io/dokimi/reference/cli/) and [the project vision](VISION.md).

## License

Licensed under the [Apache License, Version 2.0](LICENSE); see [NOTICE](NOTICE) for attribution.
