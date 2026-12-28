<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --baseline` no longer counts a failure in a guidance file the head stopped scanning as fixed.** When the manifest drops an `also_scan` entry, replaces `instructions: all` by `globs` or narrows a glob, or a guidance file drops an `@` import, and the file is still in the tree, its baseline failures are counted in the `baseline` block's new `no_longer_scanned`, not in `fixed`, and one warning names the files (`the scan covers less than at the baseline: docs/dev.md; ...`). The console line, `report summary` and the claims notice of `repo-eval.yml` add `, <n> no longer scanned` when it is above 0. The failures of a deleted guidance file stay `fixed`, and no verdict or exit code changes (#2224).
