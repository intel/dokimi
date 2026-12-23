### Fixed

- **`dokimi eval coverage` preserves completed mappings, manual corrections and paid draws for other suites, even when their eval IDs match or they use separate graphs.** Rerunning a suite removes its deleted evals from the map and keeps paid results after an interrupted run. With `--controls-report`, it maps only tasks with valid control evidence. Markdown reports flag incomplete coverage when individual mapping calls fail or the run stops early (#331).
