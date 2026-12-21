### Fixed

- **`dokimi eval coverage` preserves completed mappings and paid draws for other evals, including after an interrupted run.** With `--controls-report`, it maps only tasks with valid control evidence. Markdown reports flag incomplete coverage when individual mapping calls fail or the run stops early (#331).
