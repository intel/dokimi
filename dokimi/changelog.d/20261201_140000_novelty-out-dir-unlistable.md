<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`catalog novelty` refuses a `--summary-out` or `--jsonl` and exits 2 when `--out-dir` exists but cannot be listed** — the error names the directory and the reason. With a mode `0o311` `--out-dir` it answered "not a skill's novelty file", so a `novelty.json` reached through a symlinked skill directory was not refused. A missing `--out-dir`, a file that is no novelty file and a file directly under a skill directory of `--out-dir` are answered as before, without the listing.
