<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **Merged personas keep a fixed order** — when deduplication merged near-identical questions, the kept question's `personas` list was built from a set, so its order followed the process hash seed and two runs on the same input could write different question files. The personas now keep first-seen order (the kept question's own first, then the others in their input order) on every run.
