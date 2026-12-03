<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **Exploration metrics are computed in stages, with no output change.** The exploration summary
  (`dokimi/harnesses/exploration.py`) is built from per-stage helpers instead of one function. The
  metrics dict for a given operation stream is identical; nothing to do for users.
