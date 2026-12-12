<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`evaluate` and `benchmark run|batch` write a run directory.** Each run gets
  `<runs root>/<run_id>/` (`results/`, or `DOKIMI_RUNS_DIR`), or `<runs root>/NAME`
  with the new `--name NAME`, with `run.json`, a plan
  (the baseline and docs arm of each target and rep), `result.v1.json`, and copies of
  the questions, answers, eval and report the run wrote; `--out-dir` and its cached
  personas and questions stay as they were. A run stopped by Ctrl-C or a signal is
  recorded `incomplete` with the cells left `not_run` and the answers checkpoint kept;
  a failed target is `infra_error`. `runs list|show|rm|export` treat the directory as
  one run, and `report eval --eval RUN` reads the eval of an `evaluate` or a one-pass
  `benchmark run`. An `--out-dir` inside a run
  directory is refused (exit 2), and so is a second run of one id: CI steps that share a
  `DOKIMI_RUN_ID` give each `evaluate` or `benchmark` a `--name`. See `docs/run-directories.md` (#94 R2).
