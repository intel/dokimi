<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`skill sensitivity` leaves both ends of a sentence's interval open when every shared query moved by the same amount.** Such a sample gave a zero-width interval at that amount (eight queries that all go from always to never picking the skill gave `[-1.0, -1.0]`, eight unchanged ones `[0.0, 0.0]`), which is no 95% range of the delta: at 5 queries asked once, 4.3% of samples are of this kind, and the interval held a true delta of -0.2 in 92.0% of 2,000 simulated runs. Now `sentences[i].ci_low` and `ci_high` are `null` there, beside the `delta`, and the console prints the delta with `[open]`; the other samples' intervals hold -0.2 in 96.1%. `significant` is computed as before: for such a sample it is the sign test of six or more queries that all moved the same way. The console legend says so (`* = significant: ...`). A reader of a stored result sees `null` ends with a non-null `delta` for such a sentence; a result saved before this change holds the zero-width pair there (#2114).
