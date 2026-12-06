<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **November sklearnex replay.** `dokimi agent replay` preserves historical scores when distinct rows share a repeat label. It marks those rows as ambiguous and excludes them from strict Usage and all-repeats pass.
