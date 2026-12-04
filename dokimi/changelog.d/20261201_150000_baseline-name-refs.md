### Added

- **`--baseline baseline:NAME` reads the run a runs baseline points to** — `arms plugin-delta`, `docs compare`, `repo scan` and `baseline compare` take the name of a `runs baseline save` pointer where they took a file (or, for `baseline compare`, a manifest name), and read that run's `arms.v1`, `docs_run.v1`, `repo_readiness.v1` or `eval.v1` artifact under the runs root. No such baseline, a pointer that holds no run id, and a run with none or several artifacts of that kind exit 2 with a message. A value without the prefix is read as before. See `docs/runs.md`, "Reading a baseline".
