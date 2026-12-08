<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` reads `scan.toml` from `.github/dokimi/` first, then `.dokimi/`** — a repository that keeps its manifest in `.github/dokimi/` keeps the scan settings there too; with both files the scan reads `.github/dokimi/scan.toml` and warns that it left `.dokimi/scan.toml` out, and the identifier check does not read `.github/dokimi/scan.toml` as code.
