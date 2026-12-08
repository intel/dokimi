<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **A list of regexes in a `trace consistency --contract` action is checked one element at a time.** The list was joined with `|`, each element wrapped in `(?:...)`, and only the joined pattern was compiled, so `["a)|(?:b"]` was accepted (it joins to two groups) though `a)|(?:b` is not a regex. Each element is now compiled on its own, and a bad one is refused by name as `bad regex`. A list whose wrapped alternation compiles keeps the same pattern as before. A global flag such as `(?i)` still fails inside a wrapped element. The behaviour change: a list in which one element refers to a group of another (`["(a)", "\1"]`, `["(?P<x>a)", "(?P=x)"]`) is now refused, since that element is not a regex on its own; it was accepted before. The same holds for a list whose elements are each invalid alone but join to a valid pattern (`["(a", "b)"]`): it is now refused.
