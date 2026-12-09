<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`subjects run` refuses an unreadable matrix cell file with a message** — when a product's saved cell file cannot be statted or read (for example a parent directory the user cannot search, or a file with mode 000), recording the run now stops with `cannot read <file>: <reason>` instead of a traceback. Nothing is written to `run.json` for that product. Before, the permission error escaped as an uncaught exception. Fix the permissions on the named path and rerun.
