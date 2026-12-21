<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo inspect` and `repo reach` of a git working tree record the commit it was at** — the `repo` object of `repo_environment.v1` and `guidance_reach.v1` has `repo.head` (the commit `HEAD` pointed at) and `repo.dirty` (a tracked file differs from it, or an untracked file that is not ignored exists), read as `repo scan` reads them: null for a pinned source, for a directory that is no git top level, for a checkout with a content filter or a submodule, and for a SHA-256 repository; a report saved before has neither key and still validates. `repo.sha` stays null for a working tree, so `repo reach --from ... --format receipt` still refuses a probe of one (#1952).
