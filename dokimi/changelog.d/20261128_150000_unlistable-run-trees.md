<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A host solve whose work tree has a directory that cannot be listed is a run error** — `AgentWorkspace.state` walked the agent's work tree with `os.walk` and no `onerror`, which skips a directory it cannot list (mode `0o111`), so a file written under a directory the agent then made unlistable was missing from the state after the run. The walk now re-raises the `OSError`, and `docker-claude-host` records it as the cell's error (`metrics.error` is `PermissionError: ...` naming the directory, `returncode` 1, no reward) after saving the solver stream and the cost, instead of scoring the run on a smaller tree. The state of a tree that can be listed is unchanged.
