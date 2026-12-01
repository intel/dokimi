### Fixed

- **Benchmark preflight, question reuse and the comparison example no longer mislead.** A bare `benchmark run` that finds `questions/<target>.json` in the output directory now says it reuses the cached questions, not that it will generate them. `benchmark preflight` reports an existing output directory it cannot write to. `docs/user-flow.md` quotes the `--questions-root` path, gives each comparison run its own `--out-dir`, and says when a bare run generates or reuses questions and that preflight may create the output directory (#1309, #PR_NUMBER).
