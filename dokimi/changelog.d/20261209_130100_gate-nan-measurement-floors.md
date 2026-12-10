<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A `NaN` measurement floor no longer makes a trust or novelty check measured and passed** — `min_retrieval_coverage` (`retrieval_hit_rate`), `min_frac_read` (`dead_tokens`), `min_atoms_for_kind_agreement` (`probe_kind_agreement`) and `min_conflict_coverage` (`harmful_atoms`, and the reason the novelty report quotes) were compared as `share < floor`, which is false for a `NaN` floor, so a rate read from 1 of 20 evaluations, a 2% remnant of the text, a one-atom sample or 1 of 10 atom pairs was judged and passed. A `NaN` floor now reads as above every share, and the check is reported as not measured, as it is under a finite floor above the share. Finite floors are compared as before.
