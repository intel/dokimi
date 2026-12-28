<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`arms run --reps` gives a comparison scored 0 or 1 an interval that covers 95%.** The question means of such a comparison are pass rates over the reps (0, 1/3, 2/3 or 1 over 3), and `comparisons.<arm>.test.ci_lo` and `ci_hi` in `arms_reps.v1`, the 95% CI column of its report, were the inversion of the sign-flip test, which covered the true delta in as little as 88.5% of 2,000 simulated comparisons (12 questions over 5 reps near a pass rate of 0.95). When every rep scored every compared question 0 or 1 and a question's mean changed, they are now Tango's score interval on the pass rates with each question one pair, however many reps it has, since the reps of one question can pass or fail together (`ci_method` `tango_score_clustered`, or `tango_score` when every mean is 0 or 1). It covers at least 99.6% of every simulated cell of 5 to 30 questions, and at least 95.7% where the reps of a question move together, at a mean width of 0.71 against the inversion's 0.35. `p`, `p_adjusted`, `significant`, `noise_floor` and `verdict` are unchanged, and the interval can include 0 where p is below 0.05. Graded scores and scores of 0 and 100 keep the inversion, unless every question mean is itself 0 or 1. An `arms_reps.v1` file pooled before this keeps `sign_flip_inversion` and its ends (#2313).
