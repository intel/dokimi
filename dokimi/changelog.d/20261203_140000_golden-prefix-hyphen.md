<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`report eval` counts a golden set whose id prefix has a hyphen as golden** — ids such as `intel-performance-skills-Q001` were read as generated questions, so the Golden (static) row showed 0 and the Dynamic vs Static breakdown and the agreement line compared the wrong groups. A golden id is now any id with a non-empty prefix followed by `-Q` and digits (`^(.+-Q)\d+$`), so the report and the Q&A JSON `source` field split such a set correctly.
