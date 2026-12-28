<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a lowercase-first mixed-case name after leading underscores as an identifier.** A code span such as `` `_fooBar` ``, `` `__getItem` `` or `` `_fooBAR` `` gave no claim, so its rename passed under `identifiers = "fail"`. It is now an `identifier` claim, `ok` when a tracked non-doc file has it, else `fail` (`unresolved_identifier` under the default `identifiers` setting), and so is a wildcard name of that shape (`` `_fooB*` ``). A repository with `identifiers = "fail"` can see a new failure; an `[[ignore]]` entry in `scan.toml` settles a name the tree does not hold. `` `fooBar` ``, with no underscore, stays plain text (#2138, #2139).
