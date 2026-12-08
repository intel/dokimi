<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- `catalog check` resolves an explicitly sibling-owned reference in that
  skill’s folder. `repo inspect` identifies standalone unittest and node:test
  tests from their source when manifests and CI omit a test command.
  Each project root without a test check of its own gets its runner, so a
  check in one root no longer hides another root's runner, and `uv run`
  options before the command (`uv run --frozen python -m unittest`) are read.
- `catalog check` reads a generated-output or absent-file cue whose path is
  wrapped onto the next line (`The runner emits` / `` `resources/plan.json` ``)
  as on one line, and no longer reports that path as missing.
