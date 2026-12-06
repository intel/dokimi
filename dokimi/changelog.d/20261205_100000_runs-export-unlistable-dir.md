<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`runs export` names a directory of the run it cannot list in its left-out note** — the walk that names the files `run.json` does not list skipped a directory it could not list (mode `0o111`) without a word, so the note was missing. It now prints `left out: 1 directory in the run directory that cannot be listed (first: ...)` after the file line. The bundle and the exit code are unchanged (#1618).
