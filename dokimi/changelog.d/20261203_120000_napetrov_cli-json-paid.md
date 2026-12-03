<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval personas discover`, `eval skill-coverage`, `tools preference`: `--json`.** Each prints one `cli_output.v1` document: the dry-run estimate (item counts for `tools preference`), a `--max-usd` refusal as `budget_stopped` (exit 3), the result under `data`, and an input error with the leaf's `--help` as its next step.
