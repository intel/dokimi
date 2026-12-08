<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer lets an unanchored `.gitignore` rule explain a path under a directory the tree lacks** — `*.cxx` or `build/` settled `pkg/legacy/old.cxx` and `docs/build/` as generated (and, with `gitignored = "ignore"`, as `unresolved_ignored`) although `pkg/legacy/` was removed or `docs/` never existed; such a rule now counts only when the directory above the segment it matched is the root or a directory of the tree, and a glob is judged at its literal directory prefix. An anchored rule is unchanged.
