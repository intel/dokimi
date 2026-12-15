### Fixed

- **`tool_preference.v1.json` names the interval it holds.** Its description said the factor effects carry a 95% bootstrap CI over groups; since #1590 it is a 95% Student-t CI over groups (clipped to [-1, 1]), and a percentile bootstrap of the groups only when SciPy is not installed. The description now says so. No keyword that validates changed, so no artifact is refused and the schema keeps its version (#1982).
