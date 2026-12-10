<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Markdown report tables keep their rows when an arm, harness, run, model, product, task or condition name holds a pipe.** The name cells of the arms, plugin-delta, task-run, subject scorecard, model-comparison, single-condition and delivery tables are now escaped as table cells: a `|` prints as `\|`, a line break as a space. Before, such a name added columns to its row. The other identifier cells that can hold such a value (question ids in `single_condition_report`, matrix cells, plugin sets and artifact refs in `subject_report`, providers and judges in `model_compare`, the answer provider in `single_condition_report`) are escaped the same way. Numbers and the other cells print as before.
