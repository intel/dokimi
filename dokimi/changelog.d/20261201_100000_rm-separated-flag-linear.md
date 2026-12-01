<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo security` reads `rm -a;b -r -r -r ... x` in linear time** — the `destructive-delete` rule tried the target after every recursive flag that follows a flag word holding `;`, `&` or `|`, so a long run of such flags with no target cost time quadratic in the flags. It now tries the target once per run of flag words between separator words. Which commands the rule flags does not change.
