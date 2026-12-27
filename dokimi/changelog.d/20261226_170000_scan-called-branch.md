<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan --baseline` fails a branch the guidance names once no hook or workflow configures it, even when a directory below the root has its name.** For `` a `release/*` branch `` the claim fell back from `ok` to `ok_suffix` on `docs/release/notes.md` when the pattern was dropped from the `no-commit-to-branch` hook, and the gate passed. A claim directly followed by the word `branch` or `branches`, alone or in a list (`` the `release/*` and `hotfix/*` branches ``), is now `unresolved` instead of `ok_suffix`, so it is `fail_regressed` when it resolved at the baseline. A claim the line does not call a branch, and one whose first directory is at the root, keep their verdict. A repository that calls a branch by a name it configures nowhere sees `fail_regressed` once under a baseline report from an earlier version (#2208).
