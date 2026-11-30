<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`dokimi:command`: a repository task graded by its own argv commands, with no grader code in the repository.**
  A task names `commands` (each an argv list, run in its own container of the grading image), and may name
  `regression` (run too, reported as `regress_pass`), `cleanup` (run last), `hidden_files` (copied from `hidden/`
  first), `artifact` (a workspace glob that must match a regular file) and `root_cause` (a file content check,
  reported only). The oracle applies `oracle_patch` or reverses the setup patches. `entry_points.grade` is not needed
  for such a task. Its grade adds `commands_pass`, `regress_pass`, `strict_pass`, `artifact_ok` and `root_cause_fixed`.
