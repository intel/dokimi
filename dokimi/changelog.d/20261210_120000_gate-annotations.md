<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval check --json --fail-on warn` reports a counted warning as an `error` finding** — the gate fails on each warning, but `validate-warning` was a `warn` finding, so `report summary --format annotations` wrote the one `::error` of the failed gate with no file and the counted warning as a `::warning`. Under `--fail-on warn` each warning is now an `error` finding at the manifest file; without it the findings stay `warn` and the exit code is unchanged.
- **`memory lint --json` names each finding at its file and line** — the document had no `subjects`, so `report summary --format annotations` printed only the gate's `::error` with no file for a dead index link or any other finding. It now has one subject per memory file with a finding, named by its path in the store, with a finding per lint result at its file (that path under the directory you passed, from the working directory when the store is inside it, so `docs/memory` gives `docs/memory/MEMORY.md`, and an absolute path when it is outside, so `../memory` gives the absolute path of `memory/MEMORY.md`; a `..` in the path you passed is resolved on the filesystem, so `link/..` with `link` a symlink to `real/sub` names `real/MEMORY.md`) and line: `fail` is an `error`, `warn` is a `warn` (an `error` under `--fail-on warn`, which counts it) and `note` is an `info`. A subject's verdict is `pass` when the gate passed, else null; the `data` document, the exit codes and the text output are unchanged.
