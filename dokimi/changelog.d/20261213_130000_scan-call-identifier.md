<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` checks a backticked call `name()` as the identifier `name`** (#1882) — a code span such as `is_patched()` or `get_version(x, y)` gave no claim, so `identifiers = "fail"` passed a function the code had renamed. The span now is the identifier claim of its head, as the bare `` `is_patched` `` is. A parenthesis inside a quoted argument (`get_version(")", x)`) is not counted as a delimiter. A span that is not exactly `name(...)` (text after the closing parenthesis, unbalanced parentheses, a second argument list) and a call of a plain word (`dlopen(..., RTLD_GLOBAL)`) still give no claim. A dotted name (`pkg.is_patched()`) still gives none.
