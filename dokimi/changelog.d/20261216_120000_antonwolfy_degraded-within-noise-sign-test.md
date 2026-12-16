<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`degraded_within_noise` in the novelty `paired` block is `false` only when an exact sign test shows the artifact degrades more probes than a repeat draw (p < 0.05).** Over the probes all three arms answered, it compares the probes right at baseline that degrade with the artifact and not in the `no_artifact_repeat` draw against those that degrade in the repeat and not with the artifact, by an exact two-sided sign test. Before, it compared the with-artifact `degraded` count with one repeat draw's, and was `false` in 28-45% of runs where the artifact did nothing (#2044).
