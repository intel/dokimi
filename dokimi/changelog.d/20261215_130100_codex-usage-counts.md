<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A Codex CLI reply whose `usage` carries a count that is not a whole number of 0 or more no longer raises or counts as a number** — the same cause as the `claude -p` counts of #1978: `n/a`, `NaN` or `Infinity` in `input_tokens`, `output_tokens` or `cached_input_tokens` raised out of the call, while a negative, `true` or `3.5` was read as -5, 1 or 3. Each now counts as 0, as in the Claude CLI reply. (#1978)
