<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **The `arms run` Summary prints each treatment arm's mean over the questions its delta is over** — when a question was scored in one arm only, the console and the Markdown table printed a mean over every question the arm scored beside a delta over the complete pairs (docs 87.5 and baseline 40.0 beside +50.0). The artifact now also holds `paired_avg_aggregate` and `paired_n` for a treatment arm with a delta, and both printers show them (docs 90.0 over 3 pairs); `avg_aggregate`, `n` and `errors` keep their meaning, and an older artifact prints as before. A note under the summary says so when a treatment arm's pair count differs from the baseline row's n.
