<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`arms run --reps N`: repeat the question set and pool the repetitions per question.** Each
  repetition is saved as `<out stem>.rep<k>.json` (`arms.v1`, the files `eval headroom` reads);
  `--out` holds a new `arms_reps.v1` artifact with each arm's mean per repetition, each treatment
  arm's per-repetition delta against the baseline, the noise floor (the spread of those deltas),
  per-question deltas and sign agreement, the paired sign-flip test over the per-question means
  (the question is the unit, not question x repetition) and a verdict: `differs`, `within_noise`,
  `not_significant` or `inconclusive`. A pinned `--seed` advances by one per repetition; `--reps`
  above 1 is refused without `--judge`, while `DOKIMI_RESPONSE_CACHE` would replay the first
  repetition, and when repetition files of an earlier run sit beside `--out`.

### Changed

- **The `arms run` report no longer prints a significance verdict from one run.** The **Sig.**
  cell of the paired-significance and interaction tables reads `1 run` where it said `yes` or
  `no`; p, the adjusted p and the interval are kept, and the stored `significant` fields are
  unchanged. Measured with Dokimi, single runs flagged deltas as significant (docs -5.6 at
  p 0.025; +5.8 at p 0.035) that two more repetitions did not reproduce (-0.5, -2.0; -1.6).
