### Fixed

- **`dokimi eval coverage` preserves completed mappings, manual corrections and paid draws for other suites, even when their eval IDs match.** It keeps paid results after an interrupted run. With `--controls-report`, it maps only tasks with valid control evidence. Markdown reports flag incomplete coverage when individual mapping calls fail or the run stops early (#331).
