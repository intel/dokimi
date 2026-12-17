<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Changed

- **`repo scan` checks a name with `*` wildcards, such as `` `time_*` `` or `` `test_*` ``, as an identifier.** The span is an `identifier` claim on the pattern when it has a word character beside each `*` and is an identifier shape with the `*` filled in: `ok` when a word of the tracked non-doc files matches it (the reason names the first match), else `fail` (`unresolved_identifier` under the default `identifiers` setting), or `unresolved` for an ALL_CAPS pattern such as `` `NPY_*` ``. With `identifiers = "fail"`, dropping every name a pattern matches now fails the scan, `--baseline` included. A `*name` span with a letter after its only `*`, such as `` `*app_name` ``, is a C pointer, not a pattern, and gives no claim; `` `*_impl` `` stays a pattern. `*` alone, `**` and a path-like span such as `tests/test_*.py` keep their rules (#2092).
