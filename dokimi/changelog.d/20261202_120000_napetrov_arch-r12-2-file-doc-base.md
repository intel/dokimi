<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`local:` and `okf:` doc sources share one file walk.** Internal refactor with no flag or output changes: both clients now derive from one base class for the constructor, the library id, the tree walk, the size cap and the connection check. The one visible difference is at debug level: `local:` now logs each file it skips for size, as `okf:` already did.
