<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo skill-reach`, `tasks run`: `--json`.** Each prints one `cli_output.v1` document. `data` holds the plan or run output, including completed output when a write fails. Full skill-reach output carries the `skill_discovery.v1` artifact metadata. An interrupted skill-reach run that produced scenarios exits 1 with `status` set to `partial` and returns those rows as `data.scenarios` with `data.partial` set to `true`. Input errors exit 2, name the cause, and include the leaf's `--help`. The cost block keeps the known spend and says when part of it is unpriced. Skill-reach counts the sign-in preflight when run. Task runs exclude the built-in Docker controls and Harbor and BenchFlow oracle controls from cost unless a custom command overrides them. BenchFlow's self-generated-skill arm still counts toward cost.
