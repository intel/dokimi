<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- `repo inspect` recognizes Node and Python standard-library test runners
  declared by simple GitHub Actions commands when project manifests omit a
  test command. Simple shell quotes are read, `uv run -m` runs a module, a
  `working-directory` with `..` is not read, and the check is published for
  the step's project root.
