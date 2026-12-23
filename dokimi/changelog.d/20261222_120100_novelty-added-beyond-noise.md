<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`content novelty analyze` writes `added_beyond_noise` in each scoring of the `paired` block when the `no_artifact_repeat` arm ran: whether the gain with the artifact is beyond the repeat draw's.** It is `true` when the atoms with more probes wrong at baseline that are right with the artifact and wrong in the repeat than the reverse outnumber the atoms with the reverse, by an exact one-sided sign test below 0.05 (the test of `degraded_within_noise`, on the gains), `false` when they do not, and `null` when fewer than 5 atoms have a sign. `added_net_of_noise` keeps its name and value; it is a difference of two single draws with no level, above 0.05 in 11% to 37% of simulated runs at 5 to 100 probes where the artifact does nothing, and docs/skill-novelty.md now gives the reading "the direction of the gain is beyond noise across atoms" to `added_beyond_noise`, which is `true` in at most 3.3% of those runs. It counts atoms, not gained probes, so it is no test of `added_net_of_noise`: eight atoms that each gain one probe only with the artifact and one that gains ten only in the repeat give `true` beside an `added_net_of_noise` of -0.1111. It reports only: no gate or exit code reads it. The `novelty.v1` schema gains it as an optional property; a result saved before this change has no such key (#2116).
