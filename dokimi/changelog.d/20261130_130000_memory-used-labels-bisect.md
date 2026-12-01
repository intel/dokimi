### Fixed

- **A memory index with many links on one line no longer takes quadratic time to lint** — `memory lint` tested each label of a line against every link span of that line; it now looks the label up by bisection in the sorted spans, with the same labels counted as used (#1262).
