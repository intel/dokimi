<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`subjects run` refuses an unreadable matrix cell file with a message** — when a product's saved cell file cannot be statted or read (for example a parent directory the user cannot search, or a file with mode 000), recording the run now stops with `cannot read <file>: <reason>` instead of a traceback; a cell file that is not UTF-8 or not valid JSON (for example one cut short) stops with `<file> is not valid JSON: <reason>` or `<file> is not UTF-8 text: <reason>`. Nothing is written to `run.json` for that product. Before, a stat permission error raised an uncaught exception on Python 3.13 and earlier and silently skipped the cell on Python 3.14. Fix the permissions on the named path, or rerun the cell that wrote the broken file, and rerun.
