<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval questions review`, `analyze` and `refine` exit 2 on a question whose `text` (or `question`) is a number, a boolean, an array or an object, before any model call.** The file parses, so they used to fail later: `review` and `refine` ended in a traceback (exit 5, `'int' object has no attribute 'strip'`), and `analyze` made a model call and then exited 1 with `question_quality artifact validation failed`. They now print `Error: --questions <file>: question <index> (id '<id>'): `text` is a number, not a string`. `analyze` and `refine` also refuse a record that is not an object when another one is, which ended in a traceback too. The message names the key as the file spells it, also for `refine`, which upgrades the set first; a `null` or an absent text is read as before. The other readers (`answers generate`, `report generate`, ...) load a record whose `question` is a string beside a `text` of another type as before (#2038).
