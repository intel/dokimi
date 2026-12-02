<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A directory that cannot be listed no longer drops the skills under it from `catalog check`, `catalog novelty`, `skill-catalog:` and `--catalog`** — `walk_skill_files` skipped a directory it could not list (mode `0o111`, non-root), so a skill under it was missing with no error. `discover_skills` now raises the `OSError`, which the `skill-catalog:` arm and `catalog trigger-set`, `catalog trigger-probe` and `catalog formats` already report as a refusal naming the folder (exit 2 for the commands). `catalog check` gives a folder above the skills an error row (a folder inside a skill that its load error names is that skill's error; a hidden folder inside a skill, which the loader leaves out, is an error row of its own and a `bundle-file-unchecked` note on the skill), and `catalog novelty` an `error` row of the sweep (exit 1), saying that the skills under it may be missing.
- **`catalog check` says when its command, content and script checks could not list a folder of a skill** — their walks skipped a folder they could not list, so the files in it read as checked. A review now gives a `bundle-file-unchecked` note, such as `the script check did not read .h: the folder cannot be listed`, one per row (added to the bundled-file check's note when it gave one). Leave it out with `--ignore bundle-file-unchecked`.
