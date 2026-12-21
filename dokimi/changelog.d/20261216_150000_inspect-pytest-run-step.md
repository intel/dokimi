<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo inspect` reads a one-line `pytest` or `python -m pytest` workflow step as the pytest check of its project root** — the step (also `python3`, `python3.12` and the `uv run` forms) now declares `pytest` with the workflow as its evidence, as `python -m unittest` does, so a root whose only test file is not collected by default (`tests/helpers.py`) no longer prints `test: none found` and `checks.test.runner-unknown` when its workflow runs pytest. `pytest-cov`, `pip install pytest`, `-h`/`--help`, `-V`/`--version` (also in a cluster of short flags such as `-qV`), `--co`/`--collect-only`, `--fixtures`/`--funcargs`/`--fixtures-per-test`, `--setup-plan`/`--setup-only`, a step with several lines and a `uv run --directory` step declare nothing (#1926).
