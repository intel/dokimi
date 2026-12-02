<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **A run artifact names the dokimi commit that wrote it** (#1531) — the run envelope gains `dokimi_commit` after `dokimi_version`: the 40-digit commit from the PEP 610 `direct_url.json` of an install from a VCS URL when that install is the package that runs, else the HEAD of the git checkout a source tree runs from when it is 40 digits (a `--object-format=sha256` checkout has none), else `null` (an install from an index). Every run-kind schema declares it as an optional `string | null`, so an artifact written before still validates. A `--json` document carries it as `summary.dokimi_commit`, and `report summary` shows its first 12 digits above the table. `plan_digest`, `headroom` and `novelty view` leave it out as they leave out `run_id`. The `datasets export` rows gain a `dokimi_commit` column.
