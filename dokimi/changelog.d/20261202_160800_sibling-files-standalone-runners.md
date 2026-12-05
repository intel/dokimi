<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- `catalog check` resolves an explicitly sibling-owned reference in that
  skill’s folder. `repo inspect` identifies standalone unittest and node:test
  tests from their source when manifests and CI omit a test command.
