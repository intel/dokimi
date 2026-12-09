<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A BenchFlow reward that is not a finite number in [0, 1] is an error cell, not a pass** — `rewards.reward` of `Infinity`, `1e999` or `7.5` passed the cell (`reward >= 1.0`) and counted in the suite's `pass_rate`; `NaN` and `-Infinity` failed it with no error. `benchflow:*` harnesses now read such a reward as none, as the Harbor and docker readers of a verifier's reward do: `reward` is null, `metrics.error` says `benchflow: rewards.reward is not a finite number: inf` (or `not between 0 and 1: 7.5`), and the cell is kept out of the paired test. A reward of 0 to 1 is read as before. A result whose `scoring.status` is `complete` and has no usable reward (a missing `rewards.reward`, a string or `true`) no longer says `benchflow: scoring incomplete` but `BenchFlow result.json has no rewards.reward (exit <code>)`; the cell is an error cell as before, and the old message is kept for a scoring that did not complete.
