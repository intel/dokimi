<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **Right-answer checks.** `eval redteam` checks answers in `grading.canaries` and names
  questions where right answers were missing or unscored.
- **Required starter files.** Set `verifier.unchanged_files` in a host Usage task
  to fail sessions and controls that alter those files before the checker runs.
