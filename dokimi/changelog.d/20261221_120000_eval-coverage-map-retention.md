### Fixed

- **`dokimi eval coverage` preserves completed mappings, manual corrections and paid draws for other suites, even when their eval IDs match or they use separate graphs.** Rerunning a suite removes its deleted evals from the map and keeps paid results after an interrupted run. With `--controls-report`, it maps only tasks with valid control evidence. Markdown reports flag incomplete coverage when individual mapping calls fail or the run stops early (#331).
- **A stopped `dokimi eval coverage` rerun with another mapper model or `--draws` count keeps the paid draws of evals it did not reach.** `--set` also records a correction for a task that `--controls-report` excludes; it does not count toward the reported coverage.
- **An `evals.json` with no `evals` list (for example, rows under `cases`) is named instead of silently read as zero evals** by `eval coverage`, `eval skill-coverage` and `eval tasks propose --evals`.
- **The Markdown coverage report says that its figures hold for one saved graph and that its gaps are hints to check by hand.**
