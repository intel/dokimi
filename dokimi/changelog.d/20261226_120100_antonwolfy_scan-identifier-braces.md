<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks each name of an identifier with a brace.** `` `run_{fast,slow}` `` gave no claim, so the scan passed when `run_slow` was dropped from the code. It is one identifier claim now, `ok` when every alternative is, else with the missing one named in the reason, and the `identifiers` setting treats it as a bare name: `unresolved_identifier` by default, `fail` with `identifiers = "fail"`. A brace that is the whole span (`` `{foo_bar, baz_qux}` ``) gives no claim (#2130).
