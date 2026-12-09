<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`runs import` exits 2 for a target run directory it cannot list** — the check that the target is empty listed it without a guard, so a directory at mode `0o111` ended in `run ...: cannot write: Permission denied` and exit 5. It now prints `Error: cannot make run directory <path>: Permission denied`, exits 2 and writes nothing, as a run's own directory does. An empty directory that lists still takes the run (#1634).
