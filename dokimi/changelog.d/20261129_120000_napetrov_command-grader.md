<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`dokimi:command`: a repository task graded by its own argv commands, with no grader code in the repository.**
  A task names `commands` (argv lists, run in one grading container as a script of steps, each under `timeout`),
  and may name `regression` (reported as `regress_pass`), `cleanup` (run last), `hidden_files` (copied from `hidden/`
  first; a BUILD file is stored as `<path>.oracle`), `artifact` (a workspace glob that must match a regular file),
  `root_cause` (a file content check, reported only), `forbid_commands` (words the agent's trace must not run,
  including inside literal `sh -c` scripts),
  `answer_must_contain` and `oracle_answer` (the final answer must name the expected string). The oracle applies
  `oracle_patch` or reverses the setup patches. `entry_points.grade` is not needed for such a task. Its grade adds
  `commands_pass`, `regress_pass`, `strict_pass`, `artifact_ok`, `forbidden_run`, `answer_ok` and `root_cause_fixed`.
- **`dokimi:mutation`: a test-writing task graded by seeded bugs.** The agent's targets (its final answer's
  `{"targets": [...]}`) must pass against the starting library in a disposable workspace. A mutant counts as
  killed when its test exits 3 and the patch reverts successfully. The workspace has the submitted test and build
  changes. Metrics include `baseline_pass`, `kill_rate`, `n_mutants`, `n_killed`, `n_build_error`, `n_apply_error`,
  and `incomplete`. `min_kill` defaults to 0.6.
