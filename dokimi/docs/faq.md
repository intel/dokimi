<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# FAQ

## What does Dokimi measure?

It measures how an agent's answers or task outcomes change when you add or alter guidance, such as documentation, an MCP source, a skill or an agent profile. See [what Dokimi measures](what-it-measures.md) for the available tracks and how to interpret them.

## Do I need an API key?

You can install Dokimi, read CLI help and run local static checks without an API key. Model-backed evaluations need [provider credentials](reviewing.md) or a [signed-in subscription CLI](subscription-backends.md), depending on the backend you select.

## Do I need Docker or a GPU?

A CPU and Python are enough for local static checks. Docker is required for container-backed execution. See the [system requirements](system-requirements.md) for each workflow.

## Where do I get skills, questions or tasks to evaluate?

Pass in your own content checkout. The [external content guide](external-content.md) lists the supported formats, required input paths and validation steps.

## Why is a command or flag in the docs missing from my installation?

The site follows `main`. Check your installed CLI's help, see the [release notes](https://github.com/intel/dokimi/releases) for your version, or [install from source](installation.md#install-from-source) to use a feature on `main`.

## How do I check a product skill workspace before paying for evaluation?

From the workspace, run `dokimi skill status widget-export --root . --readiness` with
your skill name. This reads `skills/<name>/SKILL.md`, `evals.json` and `brief.md`.
It exits 0 when it finds no local blockers, or 1 with findings on stderr.
`--readiness` prints text and is mutually exclusive with `--json`. Ordinary
workspace status suggests the readiness command before importing or piloting.

Review source claims, permissions, evaluation coverage and leakage before spending.
See the [complete workspace example](features/skills.md#check-a-product-skill-before-paid-evaluation).
