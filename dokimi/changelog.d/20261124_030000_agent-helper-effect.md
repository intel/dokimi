<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- `dokimi agent run --arms base,assets --helper NAME=DIR` compares each shipping helper with the baseline on matched sessions. The run exits 1 when any measured helper lowers Usage. Host-mode helpers can overlay the workspace and configure MCP for each supported agent using explicitly referenced credentials.
