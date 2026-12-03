<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Repository evaluation uses the repositories named by the run** even when the caller exports `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, or `GIT_INDEX_FILE`. Source and suite fetches, commit and file lookups, arm checks, and workspace preparation now leave these variables out of the Git calls.
