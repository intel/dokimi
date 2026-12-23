<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **A `repo compare` gate row of several cells a task gets an interval that covers 95%.** A gate row whose tasks ran 2 or more times an arm holds shares such as 1/3 and 2/3, and kept the inversion of the sign-flip test, which covered the true delta in 90.1% of 2,000 simulated rows at 12 tasks near a pass rate of 0.9 over 3 runs and 92.0% over 5, short of 94.03% in 10 of 36 cells with an effect (8 to 30 tasks, a pass rate of 0.1, 0.5 and 0.9, 2, 3 and 5 runs). Such a row now takes Tango's score interval on the run pairs its shares imply, divided by the tasks' design effect (`delta.method` `tango_score_clustered`, `dokimi/eval/pass_rate_interval.py`), which covers at least 96.0% of every cell of that grid, with an effect and without, at a mean width from 2% narrower to 36% wider. `p`, `p_holm` and the verdict are unchanged. One task of fewer cells sets the cells for the whole row (twelve tasks over 5 cells and a last over 2: [0.100, 0.645] against [0.229, 0.562] over 5). The interval can now also include 0 where p is below 0.05 (ten tasks each up by one run in five: p 0.002, [-0.010, +0.393]); `interval_p_disagree` flags it and the note under the comparison, and the rule ledger's, say the interval includes 0 but p decides. Rows of other measures, and arms runs, whose values do not record how many runs they pool, keep the inversion; `docs/benchmarking-and-comparison.md` gives the arms' coverage (#2118).
