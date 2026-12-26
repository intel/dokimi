<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`arms run --reps` gives a comparison scored 0 or 1 an interval that covers 95%.** The question means of such a comparison are pass rates over the reps (0, 1/3, 2/3 or 1 over 3), and `comparisons.<arm>.test.ci_lo` and `ci_hi` in `arms_reps.v1`, the 95% CI column of its report, were the inversion of the sign-flip test, which covered the true delta in as little as 88.5% of 2,000 simulated comparisons (12 questions over 5 reps near a pass rate of 0.95). When every rep scored every compared question 0 or 1, over 2 or more reps a question, they are now Tango's score interval on the pass rates (`ci_method` `tango_score_clustered`, as a `repo compare` gate row of several cells a task has), which covers at least 95.8% of every simulated cell of 5 to 30 questions. `p`, `p_adjusted`, `significant`, `noise_floor` and `verdict` are unchanged, and the interval can include 0 where p is below 0.05. Graded scores, scores of 0 and 100, and a comparison where a question has a single rep keep the inversion, unless every question mean is itself 0 or 1. An `arms_reps.v1` file pooled before this keeps `sign_flip_inversion` and its ends (#2313).
