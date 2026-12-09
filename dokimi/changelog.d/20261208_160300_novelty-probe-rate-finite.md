<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **The novelty gate's `probe_wording_fidelity` fails on a malformed rate that is not a finite number** — a `NaN` aggregate `malformed_rate` in the `probes` of a `novelty.json` passed the check with value 0.0 (`max` keeps its first argument over a NaN), while the same `NaN` in one kind's row failed it with value `nan`, which the gate block wrote as a `NaN` token. A rate of the aggregate or of any kind that is not a finite number now fails the check with no value (`null`) and a message that names it. Finite rates are judged as before.
