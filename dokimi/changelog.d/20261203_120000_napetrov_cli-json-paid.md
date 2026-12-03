<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval personas discover`, `eval skill-coverage`, `tools preference`: `--json`.** Each prints one `cli_output.v1` document. `data` holds the result or the dry-run estimate (item counts for `tools preference`). A budget stop uses `budget_stopped` and preserves the command's exit code. Pre-call input errors name the cause and include the leaf's `--help`. The cost block keeps the known spend when usage is only partly priced.
- `eval skill-coverage` exits 1 when its generated report fails schema validation and keeps the rejected payload for inspection.
