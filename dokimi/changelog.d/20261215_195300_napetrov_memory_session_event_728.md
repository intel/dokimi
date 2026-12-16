<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **Derive Dream scope from Claude Code sessions.** `dokimi memory event` builds a versioned Dream event from session logs and two frozen snapshots. It explains the paths it selects, including Grep and Glob calls that explicitly name a path in the memory store. `memory brief` uses the full target when the evidence is incomplete or the snapshot has changed.
