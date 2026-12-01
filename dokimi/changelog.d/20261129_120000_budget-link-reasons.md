<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo budget` says why a guidance link counted as 0** — a link to a directory is reported as `links to a directory` and a link loop as `symbolic link loop`, not `not found, broken link, or outside tree` (#1331).
