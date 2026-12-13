<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo reach` and `repo skill-reach` start a relocatable Python under the `claude-code` and
  `codex` harness profiles** — an interpreter that finds its `libpython` through `LD_LIBRARY_PATH`
  (macOS: `DYLD_LIBRARY_PATH`), as `actions/setup-python`'s does on a CI runner, did not start under
  their `env_allow`, which dropped both names. With `claude-code`, the `--scenarios bash` hook then
  refused every command, the probe's `cat` too, so no bash scenario read its probe file; a `python3`
  that `codex`'s shell ran on the host failed. Both profiles
  (and the reach suite's `codex`) now pass both names on; the agent in a `repo run` container still
  gets neither. `copilot`, `copilot-review` and `codex-review` start no shell on the host and are
  unchanged. Execution ids of `claude-code` and `codex` move with their env: a `repo run` batch begun
  before this change refuses to resume with them.
