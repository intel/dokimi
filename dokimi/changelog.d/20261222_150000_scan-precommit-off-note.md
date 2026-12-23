<!--
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

### Fixed

- **`repo scan` says once that the `pre-commit` adapter is off when the guidance names a hook** — with no `.pre-commit-config.yaml` at the root (or `pre-commit` left out of `build_systems`), `pre-commit run gone-hook --all-files` in a scanned file gave no note and its hook id went unchecked without a word, while `make` and `pytest` commands did get one. `adapters_off` now holds a `pre-commit` entry (reason `no .pre-commit-config.yaml at the root`), the text output prints its note, and `--json` adds an `adapter-off` finding. A command that names no hook (`pre-commit run --all-files`, `pre-commit install`) or a computed one (`pre-commit run "$HOOK"`) gives none. The `adapters_off` enum of `repo_readiness.v1` lists `pre-commit` (#2227).
