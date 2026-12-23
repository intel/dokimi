<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` no longer fails a guidance command that only looks like a missing file or module.** `python -m alembic upgrade head` beside `alembic/env.py` (a folder with no `__init__.py`, which an installed package of the name outruns) is `unresolved`, not `fail`, when the folder lacks the module or its `__main__.py`; `--baseline` still fails one that resolved before. A line of a fence with no language that starts with a path (`src/api      HTTP handlers`) is `unresolved` when the tree lacks it or holds a directory, and a code span with an arrow (`src/old.py -> src/new.py`) is no command. `pytest test_a.py::test_x` passes when one of the files named `test_a.py` defines the node; each alternative of a brace must still define it. A line that starts with `> ` (`> app@1.0 build`) no longer makes the rest of a fence pasted output, only a `$ ` prompt does (#2076).
