<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo skill-reach`, `tasks run`: `--json`.** Each prints one `cli_output.v1` document. `data` holds the plan or run output, including completed output when a write fails. Input errors exit 2, name the cause, and include the leaf's `--help`. The cost block keeps the known spend and says when part of it is unpriced. For `repo skill-reach` it includes the sign-in preflight when run.
