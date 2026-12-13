<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`eval questions analyze` and `eval questions review` exit 1 after failed model calls with or without `--json`.** A saved report with failed classifications or votes now exits 1 in the human output as well, not only under `--json`. The human output prints `N of M model calls failed` to stderr; the `--json` document is `partial` if any call succeeded and `failed` if every call failed. A run whose calls all succeed still exits 0, and the exit codes of a budget stop are unchanged.
