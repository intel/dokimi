<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **Five ratcheting CI checks for repeat-fix bug classes, and `dokimi.files.walk_tree`.** `scripts/check_tree_walks.py`, `check_deep_parse.py`, `check_test_only_code.py`, `check_test_cross_imports.py` and `check_suppression_reasons.py` run in the `static` job, each against a baseline that only shrinks: `--update` lowers or drops entries and never adds one, `--init` writes a first baseline, and the check fails when the branch added or raised an entry against the base branch's baseline. `dokimi.files.walk_tree(root)` is `os.walk` that raises the `OSError` of a directory it cannot list.
