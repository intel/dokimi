<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **Code-arm skill calls and the skill-load rate** — a skill read made inside `run_code` counts as a call in `skill.call_count`, `skill.called`, `skill.first_call_iteration` and `avg_skill_calls` even when its output was not printed, so these agree with `tool_call_count`. The arm report's "Skill-load rate" is now the share of skill-offered answers with at least one loaded skill (`skill_loaded_n` / offered): a read the model never saw is a call, not a load. Summaries gain `skill_loaded_n`. Re-summarising a record with `called: true` and no `loaded` key now gives a rate of 0.0. Direct arms are unchanged.
