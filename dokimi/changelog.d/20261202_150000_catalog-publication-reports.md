<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- Catalog checks exclude a skill's root governance card and benchmark report (a `BENCHMARK.md` whose first heading names the report, up to three spaces indented) from unreferenced-file warnings. Benchmark instructions and documents under `references/` still receive the check.
