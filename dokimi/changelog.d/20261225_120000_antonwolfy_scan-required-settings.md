<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **A repository manifest can name the settings file `repo scan` must read.** The new optional key `guidance.scan_config` of `repo_manifest.v1` takes `.github/dokimi/scan.toml` or `.dokimi/scan.toml`. A scan that read the other file, or none, is `incomplete` with the reason `guidance/scan_config is not the settings file read: the manifest expects .github/dokimi/scan.toml, the scan read none (defaults)`, so `--fail-on fail` exits 1 with or without `--baseline`; before, a pull request that deleted or moved the file passed on the default settings. With `--json` the warning is a `scan-warning` finding at the manifest. The key does not change which file is read, and a manifest without it scans as before (#2223).
