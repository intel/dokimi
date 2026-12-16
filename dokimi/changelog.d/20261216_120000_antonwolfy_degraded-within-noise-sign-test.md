<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`degraded_within_noise` in the novelty `paired` block is `false` only when an exact sign test over atoms shows the artifact degrades more of them than a repeat draw (p < 0.05).** Over the probes all three arms answered, each atom gets the sign of its probes right at baseline that degrade with the artifact and not in the `no_artifact_repeat` draw, minus those that degrade in the repeat and not with the artifact; the atoms with a positive sign are compared with those with a negative one by an exact two-sided sign test, so the wordings of one atom count once. Before, it compared the with-artifact `degraded` count with one repeat draw's, and was `false` in 28-45% of runs where the artifact did nothing (#2044).
