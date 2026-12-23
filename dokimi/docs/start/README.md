<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Start here

Choose the outcome you need; you do not need to learn every Dokimi command first.

| Your role | Follow this route |
|---|---|
| Asked to create a product skill from scratch | [Start from public main](product-skill.md) or [follow a worked interview](create-skill.md) |
| Reviewing an existing skill | [Check and improve a skill](skills.md) |
| Repository maintainer | [Check repository guidance](repositories.md) |
| Evaluator, researcher, or docs/MCP author | [Compare context or agent setups](experiments.md) |
| Coding agent or CI operator | [Run repeatable checks](automation.md) |
| Dokimi contributor | [Extend and maintain Dokimi](contributors.md) |

## Install

[Install Dokimi](../installation.md) from PyPI or a source checkout, and check the [system requirements](../system-requirements.md) for the workflow you plan to run.

See [troubleshooting](../troubleshooting.md) for setup and runtime errors or the [FAQ](../faq.md) for common questions.

The guides spell an output file `--out` and an output directory `--out-dir`, as releases after 0.2.0 do. 0.2.0 and earlier spell them `--output` or `--out-json` and `--output-dir`, and a directory `--out` on some `repo` and `eval` commands; see [interface changes](../development/interfaces.md).

These start pages use the installed `dokimi` command. When a linked guide uses `python cli.py …`, you can type `dokimi …` with the package installed. Input and output paths are relative to your current working directory. Use absolute paths to refer to files elsewhere.

## Bring the subject you want to check

Dokimi is the evaluation framework. Your skills, golden question sets and executable tasks usually live in your own checkout. [External content](../external-content.md) explains formats and validation. Paths such as `/path/to/catalog` below are replacements, not bundled examples.

Start with a static check. It needs no model credentials and makes no LLM calls. Model experiments need the selected provider or logged-in CLI; coding tasks also need a supported execution environment. See [credentials and costs](../reviewing.md) and [harness support](../coding-harnesses.md) before launching paid work.

## What to do after a check

Read [results and next steps](results.md). A finding, an incomplete check and a failed agent task need different actions. A free check passing is not evidence that the skill improves outcomes.
