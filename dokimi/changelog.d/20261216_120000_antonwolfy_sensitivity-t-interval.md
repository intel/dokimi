<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`skill sensitivity` prints a Student-t 95% interval of the per-query deltas, clipped to [-1, 1], and `significant` reads it.** In simulated runs, the paired percentile bootstrap it replaces held a zero delta in 86.0-94.8% of datasets at 5 to 12 queries and 1 to 5 repeats and called up to 15.3% of sentences with no effect significant; the t interval holds it in 94.7-98.4% at 5 to 30 queries, with at most 5.3% called significant. Some sentences marked significant at 5 to 12 queries no longer are. Without SciPy the interval is still the seeded bootstrap (2,000 resamples). Queries that all move by the same amount give a zero-width interval at that amount, as before, but it is marked significant only from 6 queries; deltas that differ by less than the four-decimal rounding of the interval ends still count as different, so five of them keep the five-query floor (an exact sign test on 5 gives p = 0.0625). `significant` reads the interval ends before they are rounded to four places, so an end saved as `0.0` can still be above 0. The result's `ci.method` names the interval the run used, the t interval or, without SciPy or when SciPy is installed but does not load, the bootstrap; every field keeps its name and type (#2042).
