<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` warnings reach `report summary` with or without a guidance file** (#1721) — every scan warning is now a `scan-warning` finding of one more subject, named by the manifest `id` and listed after the guidance files, at the file it is about: `.dokimi/scan.toml` for a settings error, the manifest for a guidance glob that matches no file, the guidance file for `guidance file not scanned: <file>: <why>`; a warning with no file stays without one. A scan of a tree with no guidance file used to show no warning in the summary or the annotations, and a settings error was filed under the first guidance file with no location. A scan with no warning has no repository subject. `data.warnings`, `data.incomplete_reasons` and the text output are unchanged.
