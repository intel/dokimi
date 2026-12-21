<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --baseline` no longer counts a failure that weaker settings hold as fixed.** A baseline failure that still resolves nowhere, and that the head holds as `unresolved_identifier` or as `unresolved_ignored` by an `[[ignore]]` entry or a setting the baseline lacked (a deleted `.github/dokimi/scan.toml`, `identifiers = "unresolved"`, `gitignored = "ignore"`), is counted in the `baseline` block's new `demoted`, not in `fixed`, and the block's new `settings_changed` lists what differs from the baseline's `scan_config`. A change that can only weaken the settings adds one warning that names what changed (`.github/dokimi/scan.toml removed; identifiers fail -> unresolved`); the console line, `report summary` and the claims notice of `repo-eval.yml` add `, <n> demoted`. Of several claims of one key, a claim counts as demoted only in the place of a baseline claim that failed. A baseline whose `scan_config.ignore` is not a list of objects with a string or absent `kind` is refused with exit 2. No verdict changes. The by-name block of `report summary` and the contract now say that with `--baseline` a bare name whose file is renamed or deleted fails; the repositories guide gives the pair of commands that reproduce the counts of a `scan-baseline: base` job locally, and shows how naming `.github/dokimi/scan.toml` in a guidance file makes a pull request that deletes it fail (#2108).
