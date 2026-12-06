<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo skill-reach`, `tasks run`: `--json`.** Each prints one `cli_output.v1` document. `data` holds the dry-run plan or the saved payload (`repo skill-reach`) and the run's output (`tasks run`). A failed run exits 1 with status `failed`. Pre-call input errors name the cause and include the leaf's `--help`. The cost block keeps the known spend and says when it is unpriced.
