<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`eval judge agreement`, `eval score checklist`, `report generate`, `eval questions refine`, `answers generate`, `eval leak`, `eval redteam` and `data export --kind questions` exit 2 on a questions file nested too deep to parse.** `load_questions` read a file given without a flag with a bare `json.loads`, so a value of 100,000 nested arrays ended `agreement`, `checklist`, `report generate`, `refine`, `answers generate` and `data export` in a `RecursionError` traceback (exit 5). It now raises `<file> is not valid JSON: maximum recursion depth exceeded ...`, and each command prints it as its other refusals of a questions file (exit 2, before any model call). A file with a JSON syntax error or another fault reads as before (#2038).
