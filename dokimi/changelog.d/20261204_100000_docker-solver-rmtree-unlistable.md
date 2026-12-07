<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A kept agent work tree is replaced when the previous one has a directory the agent made unlistable** — the docker solver cleared a previous run's `work` directory (and a staged directory) with `shutil.rmtree(..., ignore_errors=True)`, so a `chmod 111`, `555` or `000` directory left the old tree in place silently; the `shutil.copytree` that follows then failed with `FileExistsError`, which the solver logged, and the old snapshot was kept without the new files. It now removes the tree the way `AgentWorkspace.cleanup` does (the shared `remove_tree`): each directory is made searchable and writable first, and a tree that still stays is logged with its path and the reason; it still never raises.
