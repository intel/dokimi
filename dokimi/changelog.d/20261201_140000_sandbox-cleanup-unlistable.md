<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A solve's work tree is removed when the agent made a directory unlistable** — `AgentWorkspace.cleanup` now makes each directory of the tree searchable and writable again (each is opened without following a link and changed through the opened descriptor, so a directory swapped for a link meanwhile is not touched) before it removes the tree, so a `chmod 111`, `555` or `000` directory no longer leaves the tree in the temp directory. When the tree is still there afterwards, `cleanup` logs a warning with the path and the reason; it still never raises.
