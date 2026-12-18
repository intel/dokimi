<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`content novelty probe`, `content shorten` and the other atoms readers exit 2 on an atoms file with no `atoms` key, before any model call.** `{}` loaded as an empty atom set, and `probe` ended in `KeyError: 'atoms'` (exit 5) when it wrote its record. The file is now refused with `Error: <file> is not a valid atoms file: 'atoms' is not a list of objects`, as an `atoms` that is `null` or another JSON type was already (#2038).
