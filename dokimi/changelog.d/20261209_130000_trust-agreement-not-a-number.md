<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **The trust gate's `inter_rater_agreement` fails on an `agreement_score` that is not a finite number** — an eval JSON whose rows all carried a `NaN`, an infinite or a string `agreement_score` left the check out, and the verdict passed (`PASS`, with no mention of the agreement); with one such row among finite ones the mean covered only the readable rows. A row that has an `agreement_score` other than `null` that cannot be read as a finite number now adds the check as failed, with no value (`null`) and a message that counts the rows and names the first value; the verdict is `WARN`. A row with no `agreement_score`, or `null`, is a row with no panel and is left out as before, and finite scores are judged as before.
