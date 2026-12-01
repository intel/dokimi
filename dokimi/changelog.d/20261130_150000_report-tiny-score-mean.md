<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo report` no longer rounds a score mean below 5e-5 to `0.0`** — the summary and its JSON now hold such a mean at 2 significant digits, as `repo compare` does, so three reps of `4e-5` read `score 4e-05` in the table instead of `score 0.00`. A stored `repo report` JSON differs from a new one only on score rows below 5e-5.
