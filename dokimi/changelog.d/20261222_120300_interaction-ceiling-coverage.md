<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Documentation

- **The interaction contrast's interval says where it falls short on pass/fail scores.** Near a pass rate of 0 or 1, with few questions, the 95% CI of a factorial interaction (the inversion of its sign-flip test) covered the true contrast in 82.0% of 2,000 simulated runs at 8 questions near 0.9, 85.7% at 12 and 89.0% at 8 near 0.1; none of the intervals tried (a Student-t over the contrasts, score and empirical-likelihood intervals) holds every cell of 8 to 30 questions at pass rates of 0.1, 0.5 and 0.9, so the interval is unchanged. `docs/benchmarking-and-comparison.md` gives the cells, and the report's interaction table now says under its heading that `Sig.`, from the sign-flip p, decides the contrast, not the CI (#2119).
