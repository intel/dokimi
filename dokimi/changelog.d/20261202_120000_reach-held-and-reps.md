<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo reach` tells an external import held for approval from one that does not load** — Claude Code loads an `@` import of a file outside the working directory only after a one-time per-project approval, which the probe's fresh config never holds, so such a file read `not_loaded`. A profile now declares the gate (`external_import_approval`, set for claude-code), and the cell reads `held` (`H` in the matrix); `--approve-external-imports` writes the approval into each scenario's config so the approved state is measured too. A receipt shows a held file as `unknown`, with a line saying it awaits the approval. Held is decided per rep before a `--reps` vote, follows imports from the path the importer was read at (a link's own folder), only through files the harness loaded by itself (not a tool read), holds only what lies behind the route that crossed the gate, and stops at the profile's `import_max_depth`. A profile with the gate needs `config_dir_env`. A receipt from a Codex probe saved before `guidance.max_bytes` still builds. Without any new flag, claude-code results change: a `reach.json` written before this counts these files as `not_loaded`, so its `summary.by_class` is not comparable.

### Added

- **`repo reach --reps N`** runs each scenario N times; a cell's class is the majority of its reps, with every rep's class and an `agreement` share in `reach.json` and a `split:` line in the matrix for cells whose reps disagreed. Errored reps do not vote, and the matrix names each errored rep of a cell that still had a usable one; `--dry-run` prints the reps and the calls they make.
- **`repo reach --confirm-surprises`** runs a scenario 2 more times when one of its cells contradicts the profile's declared loading rules (a truncated file no declared size limit explains, such as Codex's new `guidance.max_bytes` for the joined chain, or a guidance file loaded outside the cwd's ancestors and the read path that no import active in that scenario reached), and votes only those cells again, marked `confirmed`; the other cells, the prose count and the shadow vote keep the first runs. `--max-usd-per-cell` caps each call, and the run's first line counts the confirmation calls. Only profiles whose rules start from the cwd's ancestors (claude-code, codex) accept it.
