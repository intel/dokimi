<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **Five ratcheting CI checks for repeat-fix bug classes, and `dokimi.files.walk_tree`.** `scripts/check_tree_walks.py`, `check_deep_parse.py`, `check_test_only_code.py`, `check_test_cross_imports.py` and `check_suppression_reasons.py` run in the `static` job, each against a baseline that only shrinks: `--update` lowers or drops entries and never adds one, `--init` writes a first baseline, and the check fails when the branch added or raised an entry against the base branch's baseline. `dokimi.files.walk_tree(root)` is `os.walk` that raises the `OSError` of a directory it cannot list.

- **One short report for the five gardening checks.** A failing check names only its new problems (at most five one-line annotations each, the rest in a collapsed log group), never the old ones on record. `scripts/ratchet_report.py` turns the five results into a step summary and one sticky PR comment, `cli-interface-comment.yml` posting it as it does the mutation result: a bold plain-words sentence and one collapsed section per check that found something. A clean run posts no comment.
