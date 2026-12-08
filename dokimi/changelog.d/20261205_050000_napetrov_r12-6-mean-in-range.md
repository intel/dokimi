<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **One mean helper** — `eval.stats.mean_in_range` is the single mean with the float-range fallback that `arm_summary` and the eval report use. Behaviour is unchanged. Code that imported `eval.stats._mean` must switch to `mean_in_range`.
