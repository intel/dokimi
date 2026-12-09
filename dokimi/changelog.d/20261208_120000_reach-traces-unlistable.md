<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo reach` names a `traces/` directory it cannot list** — clearing the trace files of an earlier run listed `<out>/traces/` without a guard, so a directory at mode `0o111` ended in a `PermissionError` traceback and exit 5. It now prints `✗ cannot list <out>/traces: Permission denied` and exits 1, as `repo skill-reach` does, before any scenario runs (#1633).
