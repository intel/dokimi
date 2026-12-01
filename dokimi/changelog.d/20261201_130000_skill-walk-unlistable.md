<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A directory that cannot be listed no longer drops the skills under it from `catalog check`, `catalog novelty`, `skill-catalog:` and `--catalog`** — `walk_skill_files` skipped a directory it could not list (mode `0o111`, non-root), so a skill under it was missing with no error. `discover_skills` now raises the `OSError`, which the `skill-catalog:` arm and `catalog trigger-set`, `catalog trigger-probe` and `catalog formats` already report as a refusal naming the folder (exit 2 for the commands). `catalog check` gives a folder above the skills an error row (one inside a skill is that skill's load error), and `catalog novelty` an `error` row of the sweep (exit 1), saying that the skills under it may be missing.
