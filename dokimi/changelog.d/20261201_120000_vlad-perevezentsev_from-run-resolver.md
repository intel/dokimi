<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`report eval --eval` and `eval score pointwise --answers` take a run as
  well as a file** — the run's directory (one with a `run.json`), or the
  `run_id` or name of a run directory under the runs root (`results/`, or
  `DOKIMI_RUNS_DIR`). The command reads the artifact of its kind that the
  run's `run.json` lists (`eval`, `answers`). A file at the given path still
  wins, so every path reads as before. A run that has not ended `complete`,
  lists no artifact of the kind or more than one, or a name no run has, exits
  2 and says so; the error names the file, whose path reads a stopped run's
  artifact anyway. A run's report takes the answers the run lists for its
  Q&A sidecar. Only `subjects run` writes a run directory so far
  (`docs/run-directories.md`), and it lists no eval or answers; the `run_id`
  that `runs list` shows for an artifact outside a run directory is not a
  run here. See `docs/runs.md`
  ("Reading a run").
