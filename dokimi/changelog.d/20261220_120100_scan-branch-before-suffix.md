<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` reads a branch name or pattern the repository configures as the branch, even when a directory below the root has its name.** A claim such as `` `release/*` `` was `ok_suffix` on `docs/release/notes.md` ("below a directory the text does not name") when the tree held `docs/release/`, so its reason named a file the line is not about. It is now `ok` with the branch reason, as in a tree without that directory (`branch pattern of no-commit-to-branch (.pre-commit-config.yaml:6)`). A name whose first directory is at the root stays a path (#2087).
