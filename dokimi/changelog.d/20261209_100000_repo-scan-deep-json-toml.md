<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer stops on a deeply nested `CMakePresets.json`, `CMakeUserPresets.json` or `scan.toml`.** A tracked preset file of `[` repeated 200000 times raised `RecursionError` out of the CMake adapter, so a scan of that repository aborted. Such a preset file now contributes no presets, as a malformed one does, and the other preset file is still read. A `scan.toml` nested too deeply to parse keeps the default settings and says `nested too deeply to parse` in the scan's settings errors, as a file that is not TOML does (#1519).
