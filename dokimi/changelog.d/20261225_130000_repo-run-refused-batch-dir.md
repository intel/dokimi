### Fixed

- **A refused `repo run` leaves no batch behind.** A `repo run` refused or interrupted before its first cell, for example by an unknown `--task` or an `--arm` whose skill path does not exist, no longer leaves a batch directory behind, so the same `--name` runs once the input is fixed. A batch that held something keeps every entry and its pin, and loses only what the refused run added under `_eval/`. `repo run --json` leaves `artifacts.batch_dir` out when the directory does not exist. (#2196)
