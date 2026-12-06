<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A subject descriptor the user cannot probe is refused, not a traceback** — a subject descriptor whose path cannot be probed (a parent directory the user cannot search) printed a traceback and exited 5; it now exits 2 with `cannot read <file>: <reason>`. An awareness `arms.v1` file that is cut short or malformed JSON (such as one an interrupted cell left) is refused with `<file> is not valid JSON: ...` wherever it is read back; `subjects run` already exited 2 for such a file.
