<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`dokimi eval install` measures the AI-Ready Install group** — it reads an AI-Ready scanner manifest, installs each profile through its `channel` (pip index or conda channel with `--override-channels`) into a clean env and runs the golden path; `badge: false` profiles are reported but never counted. `--choice` runs `agent_choice.prompt` `repeats` times per agent, reads the channel from the agent's commands, judges it against `install.recommended` (yes / acceptable / no / none) with Wilson intervals and flags CHOICE-RISK; `--fixed-channel` asks the agent to use one channel. Findings are `INST-<channel>-<n>` and `INST-CHOICE-<n>`.
- Install evaluation validates paid agent routes before coverage, reports metered agent cost, and preserves partial choice verdicts when requested sessions are inconclusive. Channel attribution distinguishes option values and help invocations from package installs and accounts for index settings exported in the same shell. Golden checks can use an identified uv or Poetry project environment.
- Install evaluation records unconfirmed installs, unidentifiable channels, route errors without install evidence, and install timeouts as inconclusive. Dry runs identify profiles for other operating systems and report completed previews in the JSON envelope. Quote dotted Python versions in manifests.
