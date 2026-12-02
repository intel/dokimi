<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo reach` tells an external import held for approval from one that does not load** — Claude Code loads an `@` import of a file outside the working directory only after a one-time per-project approval, which the probe's fresh config never holds, so such a file read `not_loaded`. A profile now declares the gate (`external_import_approval`, set for claude-code), and the cell reads `held` (`H` in the matrix); `--approve-external-imports` writes the approval into each scenario's config so the approved state is measured too. A receipt shows a held file as `unknown`.
- **`repo reach --reps N`** runs each scenario N times; a cell's class is the majority of its reps, with every rep's class and an `agreement` share in `reach.json` and a `split:` line in the matrix for cells whose reps disagreed. Errored reps do not vote.
- **`repo reach --confirm-surprises`** runs a scenario 2 more times when one of its cells contradicts the profile's declared loading rules (a truncated file, or a guidance file loaded outside the cwd's ancestors, the read path and its imports), and votes only those cells again, marked `confirmed`. Only profiles whose rules start from the cwd's ancestors (claude-code, codex) accept it.
