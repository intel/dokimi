<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A host solve whose work tree has a directory that cannot be listed is a run error** — `AgentWorkspace.state` walked the agent's work tree with `os.walk` and no `onerror`, which skips a directory it cannot list (mode `0o111`), so a file written under a directory the agent then made unlistable was missing from the state after the run. The walk now re-raises the `OSError`, and `docker-claude-host` records it as the cell's error (`metrics.error` is `PermissionError: ...` naming the directory, `returncode` 1, no reward) after saving the solver stream and the cost, instead of scoring the run on a smaller tree. The state of a tree that can be listed is unchanged.
- **The `dokimi:typecheck` grader refuses a directory it cannot list** — `_reachable` walked the graded workspace with no `onerror`, so a stub or a silencing comment under a directory it cannot list was never checked, and the oracle's `rglob` over `reference/` skipped such a directory, so a link inside it passed the link check and `shutil.copytree` failed with a `shutil.Error`. The workspace walk now raises the `OSError` (the run is not graded, with the error in `grade.json`), and the oracle raises a `ValueError` naming the `reference/` directory, as it does for a link. A dot directory the grader prunes (`.venv`, `.git`) is still not walked, so one it cannot list is no error.
- **The held-guidance link table raises when a workspace directory cannot be listed** — `HeldGuidance._walk` used `os.walk` with no `onerror`, so a link inside a directory it could not list was missing from the table and its alias was not followed, while the directory itself was still recorded. The walk now raises the `OSError` naming the directory. `repo run` records it as the cell's error (`PermissionError: ...`, as for any other `OSError` of a cell), and `repo security` refuses the batch with it.
