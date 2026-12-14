<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`eval personas discover` and `eval questions generate|analyze|refine|review` write a run directory with `--out-dir DIR`.** The directory holds `run.json`, a `plan.v1.json` of one cell (the leaf over the product with its model) and a `result.v1.json`, beside the leaf's artifact: `personas.v1.json` (and `persona_analysis.v1.json` with `--save-analysis`), `questions.v2.json`, `question_quality.v1.json` or `question_panel.v1.json`. `--out FILE` is then a copy, written once the run has ended. A Ctrl-C, a signal or a `--max-usd` stop mid-run leaves `run.json` `incomplete` with the cell `not_run`; `questions review` keeps the reviews made so far. A taken `--out-dir` or a `--out` inside a run directory is refused (exit 2) before anything is read; `--dry-run` makes no directory. Without `--out-dir` the leaves write where they wrote before. `eval questions analyze|refine|review --questions RUN` and `eval questions generate --personas RUN` read the artifact a run lists, and `runs list|show|rm|gc` take a run's `questions.v2.json`, which carries no `run_id`, with the run (docs/run-directories.md).
