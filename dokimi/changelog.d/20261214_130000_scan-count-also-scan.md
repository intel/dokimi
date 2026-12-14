<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` counts the `also_scan` docs apart from the guidance files** — the first line said `3 guidance files` for a manifest whose `guidance.globs` match one file and whose `also_scan` lists two docs, while `eval check` printed `guidance files: 1`. It now says `1 guidance file and 2 also_scan docs in ...` (the singular for one, `also_scan docs` left out when there are none). `repo_readiness.v1` adds the optional `also_scan_files` list; `files` still lists every file the scan read, and the `summary` of `repo scan --json` keeps `files` and adds `also_scan_files` when it is above 0. A report saved before the field prints as before. No claim count, `incomplete` or exit code changes.
