<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **Five ratcheting CI checks for repeat-fix bug classes, and `dokimi.files.raise_unlistable`.** `scripts/check_tree_walks.py` (a private copy of the `onerror` that raises), `check_deep_parse.py` (a JSON, YAML or TOML parse that can raise `RecursionError`), `check_test_only_code.py`, `check_test_cross_imports.py` and `check_suppression_reasons.py` run in the `static` job, each against a baseline that only shrinks: `--update` lowers or drops entries and never adds one, `--init` writes a first baseline, and the check fails when the branch added or raised an entry against the base branch's baseline; a file renamed since the fork point keeps its entry. `dokimi.files.raise_unlistable` is the `os.walk` `onerror` that raises the `OSError` of a directory it cannot list.

- **One short report for the five gardening checks.** A failing check names only its new problems (at most five one-line annotations each, the rest in a collapsed log group), never the old ones on record. `scripts/ratchet_report.py` turns the five results into a step summary and one sticky PR comment, `cli-interface-comment.yml` posting it as it does the mutation result: a bold plain-words sentence and one collapsed section per check that found something. A clean run posts no comment.
