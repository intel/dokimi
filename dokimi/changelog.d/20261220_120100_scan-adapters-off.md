<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Added

- **`repo scan` says once per adapter that is off when the guidance names its commands** — with the `pytest`, `make`, `cmake` or `bazel` adapter off, a command of it (`pytest tests/test_x.py`, `make lint`), a Bazel label or a Starlark fence gives no claim, and the report said only `adapters: none (detected)`. The report now has `adapters_off`, one entry per such adapter with its `places`, their `count` and the `reason` it is off; the text output prints `pytest commands at AGENTS.md:5 are not checked: the pytest adapter is off (no pytest.ini, tox.ini, conftest.py, test file, [tool.pytest] or [tool:pytest]); list it in build_systems` after its first line, and `--json` adds an `info` finding `adapter-off` at the first place. No count, status, `incomplete` or exit code changes (#1750).
