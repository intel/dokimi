<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`dashboard generate` refuses a results directory with a subdirectory it cannot list** — `ResultsAggregator.aggregate` found the result files with `Path.rglob`, which skips a subdirectory it cannot list (mode `0o111`) without an error, so a `eval_*.json` file below it was missing from the dashboard and nothing said so. It now lists the tree strictly and `dashboard generate` exits 2 naming the directory. A tree that can be listed gives the same files, and an `eval` or `evaluations` that is a symlink to a directory is still read through.
- **`repo hits judge` and `repo hits sheet` refuse a batch whose exported eval content has a directory they cannot list** — the task directory was found with `Path.rglob("task.json")`, which skips a directory it cannot list, so a task below it was reported as `no directory of task ... with a task.json`, blaming a missing task. Both commands now exit 2 naming the directory and the OS reason, before any judge call. A task that is really absent is reported as before.
- **`eval inspect` reports a directory it cannot list instead of skipping it** — the tree scan listed a directory with `iterdir()` inside `except OSError: return`, so the tasks below a directory it could not list (mode `0o111`) were left out without a word. The directory is now an `unknown` item with a `cannot read:` problem, as a `task.md` the scan cannot read already was, and the rest of the tree is still reported. The exit code is unchanged (0). A tree that can be listed gives the same items.
