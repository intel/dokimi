<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval score checklist` prints an interval that covers 95%, also when every question scored alike.** `summary.arms.<arm>.coverage` (the 95% CI column) and `vs_baseline.delta` were Student-t intervals over the questions: five questions with every point covered gave `[1.0, 1.0]`, and near a coverage of 0.95 with one point a question the interval held the true coverage in 22.2% of 2,000 simulated runs of 5 questions. `coverage` now has a Clopper-Pearson interval that counts each question once (`[0.4782, 1.0]` for those five; `method` `clopper_pearson`, or `wilson` without SciPy), and `delta` Tango's score interval (`tango_score`, `tango_score_clustered`); they cover at least 94.5% and 96.1% of every simulated cell of 5 to 30 questions. Both ends of `delta` are `null` (`method` `none`) when no question changed or only one was compared. The means, wins, losses and `p_sign` are unchanged. A report written before this keeps its `student_t` or `degenerate` ends; `eval judge agreement --checklist` recomputes from the points (#2312).
