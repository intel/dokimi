### Fixed

- **`skill sensitivity` takes the two ends of its paired interval as symmetric order statistics.** `ci_low` and `ci_high` of a sentence were read at the naive indices 50 and 1950 of the 2,000 sorted resamples, so 50 resamples lay below the low end and 49 above the high end. They now come from the same `percentile_bounds` as the other bootstrap intervals (indices 50 and 1949), so each tail leaves 50 outside. The high end can move by one order statistic; the interval is still the paired percentile bootstrap over queries.
