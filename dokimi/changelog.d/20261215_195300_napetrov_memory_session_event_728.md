<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- `dokimi memory event` builds a versioned Dream event from Claude Code sessions and two frozen snapshots. It explains the paths it selects and lets `memory brief` use the full target when the evidence is incomplete or the snapshot has changed. This includes unsupported tools that explicitly name a path in the memory store.
