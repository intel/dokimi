<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`skill routing`, `catalog routing` and `skill sensitivity` save versioned artifacts.** The
  `--out` file now opens with `schema_version` (`routing.v1`, `skill_sensitivity.v1`) and the run
  envelope (`run_id`, `dokimi_version`, `dokimi_commit`), is checked against its schema in
  `dokimi/schemas/` and written atomically, so `runs list` (`--kind routing`,
  `--kind skill_sensitivity`) finds it. A `partial`, `no_queries` or `failed` record is still saved,
  with its `status`, and `load_artifact` refuses it as not a finished measurement; an all-vs-all
  run with a failed model call is now `partial` too, as a one-skill run already was. A `partial`
  or `failed` result goes to `<out stem>.partial.json` instead of replacing a finished result at
  `--out`.
  `catalog routing-compare` still reads a file saved before, without `schema_version`. The `--json`
  document's `data` is the saved file, envelope included.
