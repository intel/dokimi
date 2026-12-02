<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Repo workspace git calls no longer read or fetch another repository when `GIT_DIR` (or `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_INDEX_FILE`) is set in the caller's environment** — the bare cache's `rev-parse`, `cat-file`, `clone`, `fetch` and `rev-parse --verify` in the repo workspace and suite ran with the caller's environment, so a hook or pre-commit that exported one of those variables made a run resolve a task base or an arm against another repository's commits. Those four variables are now left out of these git calls, as the other git callers in dokimi already do. Without them the output is unchanged.
